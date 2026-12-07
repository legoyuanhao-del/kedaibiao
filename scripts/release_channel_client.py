#!/usr/bin/env python3
"""Pinned project-only code-release channel. No shell, infrastructure key or retries."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import uuid

WIRE_SCHEMA = 'bili-release-channel/v1'
V2_SCHEMA = 'bili-release-channel/v2'
RECEIPT_SCHEMA = 'bili-release-channel-receipt/v1'
CONFIG_SCHEMA = 'bili-release-channel-client/v1'
STATE_SCHEMA = 'bili-release-channel-state/v1'
MAX_WIRE = 24 * 1024 * 1024
MAX_SOURCE = 16 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_RECEIPT = 128 * 1024
ACTIONS = ('prepare-build', 'status', 'activate', 'rollback')
REMOTE_COMMANDS = {action: 'release-' + action for action in ACTIONS}
EXPECTED_STATUS = {'prepare-build': 'ready', 'activate': 'activated', 'rollback': 'rolled_back'}
RELEASE_ID = re.compile(r'release-[A-Za-z0-9][A-Za-z0-9._-]{0,119}')
DIGEST = re.compile(r'[0-9a-f]{64}')
ROOT = Path(__file__).resolve().parents[1]
REPORT_ROOT = ROOT / 'data/reports/motion-delivery-20261106'


class ChannelError(Exception):
    """Messages contain fixed codes, never credentials, SSH stderr or file contents."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ChannelError('DUPLICATE_JSON_KEY')
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ChannelError('NONFINITE_JSON')))
    except (UnicodeError, ValueError, TypeError):
        raise ChannelError('INVALID_JSON') from None


def regular(path, *, private=False):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError:
        raise ChannelError('FILE_UNAVAILABLE') from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ChannelError('FILE_NOT_OWNED_REGULAR')
    if info.st_mode & (0o077 if private else 0o022):
        raise ChannelError('FILE_PERMISSION_UNSAFE')
    return info


def read_file(path, limit, *, private=False):
    before = regular(path, private=private)
    if before.st_size > limit:
        raise ChannelError('FILE_TOO_LARGE')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as source:
            opened = os.fstat(source.fileno())
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns):
                raise ChannelError('FILE_CHANGED')
            raw = source.read(limit + 1)
            after = os.fstat(source.fileno())
        if (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(raw) != opened.st_size:
            raise ChannelError('FILE_CHANGED')
    except OSError:
        raise ChannelError('FILE_READ_FAILED') from None
    return raw


def load_config(path):
    config = strict_json(read_file(path, 16384, private=True))
    keys = {'schema', 'keyFile', 'knownHostsFile', 'sshUser', 'host'}
    if not isinstance(config, dict) or set(config) != keys or config['schema'] != CONFIG_SCHEMA:
        raise ChannelError('CONFIG_IDENTITY_INVALID')
    host = config['host']
    if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', host):
        raise ChannelError('CONFIG_HOST_INVALID')
    if host != os.environ.get('BILI_VPS_HOST', '').strip():
        raise ChannelError('CONFIG_IDENTITY_INVALID')
    user = config['sshUser']
    if not isinstance(user, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', user) or user in ('root', 'ubuntu') or user.startswith('infra'):
        raise ChannelError('PROJECT_SSH_USER_REQUIRED')
    for name, private in (('keyFile', True), ('knownHostsFile', False)):
        value = config[name]
        if not isinstance(value, str) or not Path(value).is_absolute() or '\n' in value or '\r' in value:
            raise ChannelError('CONFIG_PATH_INVALID')
        regular(value, private=private)
    return config


def ssh_argv(config, action):
    if action not in ACTIONS:
        raise ChannelError('ACTION_INVALID')
    return ['/usr/bin/ssh', '-F', '/dev/null', '-T', '-p', '22',
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none',
            '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile="' + config['knownHostsFile'].replace('\\', '\\\\').replace('"', '\\"') + '"',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ForwardAgent=no',
            '-o', 'ClearAllForwardings=yes', '-o', 'ForwardX11=no', '-o', 'ForwardX11Trusted=no',
            '-o', 'PermitLocalCommand=no', '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
            '-o', 'ControlMaster=no', '-o', 'ControlPath=none', '-o', 'ControlPersist=no',
            '-o', 'ConnectionAttempts=1', '-o', 'ConnectTimeout=15',
            '-i', config['keyFile'], config['sshUser'] + '@' + config['host'], REMOTE_COMMANDS[action]]


def valid_path(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 240 or '\\' in value or '\x00' in value or any(ord(c) < 32 for c in value):
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and path.as_posix() == value and all(p not in ('', '.', '..') for p in value.split('/'))


def no_symlink_chain(path):
    path = Path(os.path.abspath(path))
    for part in [*reversed(path.parents), path]:
        if part.is_symlink():
            raise ChannelError('SYMLINK_FORBIDDEN')
    return path


def manifest_metadata(files):
    return [{key: item[key] for key in ('path', 'oldSha256', 'sha256', 'bytes')} for item in files]


def validate_plan(plan):
    expected = {'schema', 'requestId', 'expectedCurrent', 'releaseId', 'files', 'manifestSha256'}
    if isinstance(plan, dict) and plan.get('schema') == V2_SCHEMA:
        expected.add('protection')
        v = plan.get('protection')
        if not isinstance(v, dict) or set(v) != {'mode','change'} or v['mode'] not in ('sqlite','full') or v['change'] not in ('code','migration') or (v['change']=='migration' and v['mode']!='full'):
            raise ChannelError('PROTECTION_INVALID')
    if not isinstance(plan, dict) or set(plan) != expected or plan['schema'] not in (WIRE_SCHEMA,V2_SCHEMA):
        raise ChannelError('PLAN_SCHEMA_INVALID')
    try:
        if str(uuid.UUID(plan['requestId'])) != plan['requestId']:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ChannelError('REQUEST_ID_INVALID') from None
    if any(not isinstance(plan[k], str) or not RELEASE_ID.fullmatch(plan[k]) for k in ('releaseId', 'expectedCurrent')) or plan['releaseId'] == plan['expectedCurrent']:
        raise ChannelError('RELEASE_ID_INVALID')
    files = plan['files']
    if not isinstance(files, list) or not 1 <= len(files) <= 1024:
        raise ChannelError('MANIFEST_COUNT_INVALID')
    seen = set()
    for item in files:
        if not isinstance(item, dict) or set(item) != {'path', 'oldSha256', 'sha256', 'bytes', 'dataBase64'} or not valid_path(item['path']):
            raise ChannelError('MANIFEST_ITEM_INVALID')
        if item['path'].casefold() in seen:
            raise ChannelError('MANIFEST_DUPLICATE_PATH')
        seen.add(item['path'].casefold())
        if not isinstance(item['sha256'], str) or not DIGEST.fullmatch(item['sha256']) or (item['oldSha256'] is not None and (not isinstance(item['oldSha256'], str) or not DIGEST.fullmatch(item['oldSha256']))):
            raise ChannelError('MANIFEST_DIGEST_INVALID')
        if type(item['bytes']) is not int or not 0 < item['bytes'] <= MAX_FILE or not isinstance(item['dataBase64'], str):
            raise ChannelError('MANIFEST_BYTES_INVALID')
        try:
            raw = base64.b64decode(item['dataBase64'], validate=True)
        except (ValueError, TypeError):
            raise ChannelError('MANIFEST_BASE64_INVALID') from None
        if len(raw) != item['bytes'] or sha(raw) != item['sha256'] or base64.b64encode(raw).decode('ascii') != item['dataBase64']:
            raise ChannelError('MANIFEST_CONTENT_MISMATCH')
    if [item['path'] for item in files] != sorted(item['path'] for item in files):
        raise ChannelError('PATH_ORDER')
    if sum(item['bytes'] for item in files) > MAX_SOURCE:
        raise ChannelError('SOURCE_PAYLOAD_TOO_LARGE')
    if plan['manifestSha256'] != sha(canonical(manifest_metadata(files))):
        raise ChannelError('MANIFEST_HASH_MISMATCH')
    for action in ACTIONS:
        if len(canonical({**plan, 'action': action})) > MAX_WIRE:
            raise ChannelError('WIRE_TOO_LARGE')
    return plan


def build_plan(manifest_path, source_root, expected_current, release_id, request_id=None, *, protection="sqlite", change="code"):
    source_root = no_symlink_chain(source_root)
    if source_root != ROOT or not source_root.is_dir():
        raise ChannelError('SOURCE_MUST_BE_THIS_WORKTREE')
    metadata = strict_json(read_file(manifest_path, 256 * 1024))
    if not isinstance(metadata, list) or not 1 <= len(metadata) <= 512:
        raise ChannelError('MANIFEST_LIST_REQUIRED')
    files = []
    for item in metadata:
        if not isinstance(item, dict) or set(item) != {'path', 'oldSha256', 'sha256', 'bytes'} or not valid_path(item['path']):
            raise ChannelError('MANIFEST_ITEM_INVALID')
        path = no_symlink_chain(source_root / item['path'])
        raw = read_file(path, MAX_FILE)
        if type(item['bytes']) is not int or len(raw) != item['bytes'] or sha(raw) != item['sha256']:
            raise ChannelError('REVIEWED_SOURCE_MISMATCH')
        if sum(f['bytes'] for f in files) + len(raw) > MAX_SOURCE:
            raise ChannelError('SOURCE_PAYLOAD_TOO_LARGE')
        files.append({**item, 'dataBase64': base64.b64encode(raw).decode('ascii')})
        if sum(len(f['dataBase64']) for f in files) > MAX_WIRE:
            raise ChannelError('WIRE_TOO_LARGE')
    files.sort(key=lambda item:item['path'])
    metadata=manifest_metadata(files)
    plan = {'schema': V2_SCHEMA, 'protection': {'mode': protection, 'change': change}, 'requestId': str(uuid.uuid4()) if request_id is None else request_id,
            'expectedCurrent': expected_current, 'releaseId': release_id, 'files': files,
            'manifestSha256': sha(canonical(metadata))}
    return validate_plan(plan)


def save(path, value):
    raw = canonical(value)
    temporary = path.with_suffix('.next')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(raw); output.flush(); os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def state_lock(directory):
    directory = no_symlink_chain(directory)
    if not directory.is_relative_to(REPORT_ROOT) or directory == REPORT_ROOT:
        raise ChannelError('STATE_OUTSIDE_TASK_REPORT')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / 'channel.lock'
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ChannelError('STATE_BUSY') from None
        yield directory


def validate_receipt(raw, plan, action):
    if len(raw) > MAX_RECEIPT:
        raise ChannelError('RECEIPT_TOO_LARGE')
    receipt = strict_json(raw)
    if not isinstance(receipt, dict) or receipt.get('schema') != RECEIPT_SCHEMA or receipt.get('requestId') != plan['requestId'] or receipt.get('action') != action or receipt.get('manifestSha256') != plan['manifestSha256']:
        raise ChannelError('RECEIPT_IDENTITY_MISMATCH')
    if receipt.get('status') not in ('not_started', 'running_or_unknown', 'ready', 'activated', 'rolled_back', 'failed', 'rejected', 'rejected_or_unknown', 'unknown'):
        raise ChannelError('RECEIPT_STATUS_INVALID')
    result = {key: receipt[key] for key in ('schema', 'requestId', 'action', 'manifestSha256', 'status')}
    if 'supervisorVerified' in receipt:
        if type(receipt['supervisorVerified']) is not bool:
            raise ChannelError('SUPERVISOR_FLAG_INVALID')
        result['supervisorVerified'] = receipt['supervisorVerified']
    operation = action if action != 'status' else receipt.get('operation')
    if 'operation' in receipt:
        if receipt['operation'] not in EXPECTED_STATUS or (action != 'status' and receipt['operation'] != action):
            raise ChannelError('RECEIPT_OPERATION_INVALID')
        result['operation'] = receipt['operation']
    if 'unit' in receipt:
        permitted_operations = (operation,) if operation in EXPECTED_STATUS else tuple(EXPECTED_STATUS) if action == 'status' else ()
        if receipt['unit'] not in {'bili-release-' + plan['requestId'] + '-' + op + '.service' for op in permitted_operations}:
            raise ChannelError('RECEIPT_UNIT_INVALID')
        result['unit'] = receipt['unit']
    if 'invocationId' in receipt:
        if not isinstance(receipt['invocationId'], str) or not re.fullmatch(r'[0-9a-f]{32}', receipt['invocationId']):
            raise ChannelError('RECEIPT_INVOCATION_INVALID')
        result['invocationId'] = receipt['invocationId']
    if 'bootId' in receipt:
        try:
            if not isinstance(receipt['bootId'], str) or str(uuid.UUID(receipt['bootId'])) != receipt['bootId']:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise ChannelError('RECEIPT_BOOT_INVALID') from None
        result['bootId'] = receipt['bootId']
    for key in ('current', 'releaseId', 'expectedCurrent'):
        if key in receipt:
            if not isinstance(receipt[key], str) or not RELEASE_ID.fullmatch(receipt[key]):
                raise ChannelError('RECEIPT_RELEASE_INVALID')
            if key != 'current' and receipt[key] != plan[key]:
                raise ChannelError('RECEIPT_RELEASE_MISMATCH')
            result[key] = receipt[key]
    for key in ('sourceTreeSha256', 'distTreeSha256', 'assetId'):
        if key in receipt:
            if not isinstance(receipt[key], str) or not DIGEST.fullmatch(receipt[key]):
                raise ChannelError('RECEIPT_DIGEST_INVALID')
            result[key] = receipt[key]
    if 'storage' in receipt:
        storage = receipt['storage']
        allowed = {'observedBytes', 'peakBytes', 'controlsBytes', 'observedPeakBytes'}
        if not isinstance(storage, dict) or not set(storage).issubset(allowed) or any(type(value) is not int or value < 0 for value in storage.values()):
            raise ChannelError('RECEIPT_STORAGE_INVALID')
        result['storage'] = storage
    if result['status'] in EXPECTED_STATUS.values():
        verified = result.get('supervisorVerified') is True and all(key in result for key in ('unit', 'invocationId', 'bootId'))
        if action == 'status':
            verified = verified and operation in EXPECTED_STATUS
        if not verified or EXPECTED_STATUS.get(operation) != result['status']:
            result['status'] = 'unknown'
    for key in ('code', 'stage'):
        value = receipt.get(key)
        if isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,95}', value):
            result[key] = value
    if type(receipt.get('admitted')) is bool:
        result['admitted'] = receipt['admitted']
    if plan.get('schema') == V2_SCHEMA and result['status'] in ('activated','rolled_back'):
        proof=receipt.get('protectionProof')
        if not isinstance(proof,dict) or set(proof)!={'mode','planSha256','journalSha256','snapshotSha256','action'} or proof['mode']!=plan['protection']['mode'] or proof['planSha256']!=sha(canonical(plan)) or proof['action']!=operation or not all(isinstance(proof[k],str) and DIGEST.fullmatch(proof[k]) for k in ('journalSha256','snapshotSha256')):
            raise ChannelError('PROTECTION_RECEIPT_INVALID')
        result['protectionProof']=proof
    return result


def load_state(directory):
    state = strict_json(read_file(directory / 'state.json', MAX_WIRE + 65536, private=True))
    if not isinstance(state, dict) or state.get('schema') != STATE_SCHEMA:
        raise ChannelError('STATE_SCHEMA_INVALID')
    validate_plan(state.get('plan'))
    if state.get('planSha256') != sha(canonical(state['plan'])):
        raise ChannelError('SAVED_PLAN_CHANGED')
    return state


def run_action(config, directory, state, action, *, resume=False, runner=subprocess.run):
    """One SSH dispatch; ambiguous outcomes are saved and never automatically retried."""
    plan = validate_plan(state['plan'])
    if state.get('lastReceipt'):
        previous = state['lastReceipt']
        state['lastReceipt'] = validate_receipt(canonical(previous), plan, previous.get('action'))
    effective = 'status' if resume else action
    if effective not in ACTIONS:
        raise ChannelError('ACTION_INVALID')
    pending = state.get('pendingAction')
    if pending or (effective == 'prepare-build' and state.get('lastReceipt', {}).get('status') not in (None, 'not_started')):
        effective = 'status'
    if effective != 'status':
        prior = state.get('lastReceipt', {})
        status = prior.get('status')
        if effective == 'prepare-build' and status not in (None, 'not_started'):
            raise ChannelError('PREPARE_ALREADY_DISPATCHED_QUERY_STATUS')
        if effective == 'activate' and status != 'ready':
            raise ChannelError('READY_RECEIPT_REQUIRED')
        if effective == 'rollback' and status != 'activated':
            raise ChannelError('ACTIVATED_RECEIPT_REQUIRED')
        state['pendingAction'] = effective
        state['outcome'] = 'unknown'
        save(directory / 'state.json', state)  # Persist before the first byte can leave.
    wire = canonical({**plan, 'action': effective})
    try:
        completed = runner(ssh_argv(config, effective), input=wire, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=600, check=False)
        receipt = validate_receipt(completed.stdout, plan, effective)
        if completed.returncode != 0:
            # SSH may carry the server's explicit failure exit after a complete
            # authenticated receipt. Only this fully bound terminal failure can
            # resolve a pending action despite the nonzero transport result.
            verified_failure = (receipt['status'] == 'failed' and receipt.get('supervisorVerified') is True
                                and all(key in receipt for key in ('unit', 'invocationId', 'bootId')))
            # A bound pre-admission rejection has no execution unit: it proves
            # this exact prepare never entered the worker, even with exit 1.
            verified_rejection = (receipt['status'] == 'rejected'
                                  and receipt.get('supervisorVerified') is True
                                  and receipt.get('admitted') is False
                                  and receipt.get('stage') == 'PRE_ADMISSION'
                                  and receipt.get('operation') == 'prepare-build'
                                  and bool(receipt.get('code')))
            if not (verified_failure or verified_rejection):
                raise ChannelError('TRANSPORT_UNKNOWN')
    except (OSError, subprocess.SubprocessError, ChannelError):
        state['outcome'] = 'unknown'
        save(directory / 'state.json', state)
        raise ChannelError('DISPATCH_UNKNOWN_QUERY_STATUS') from None
    state['lastReceipt'] = receipt
    state['outcome'] = receipt['status']
    if effective == 'status':
        # Only an explicit server status can clear an ambiguous prior action.
        if receipt['status'] in ('not_started', 'ready', 'activated', 'rolled_back', 'failed', 'rejected'):
            state.pop('pendingAction', None)
    elif receipt['status'] == EXPECTED_STATUS[effective] or receipt['status'] in ('failed','rejected'):
        state.pop('pendingAction', None)
    save(directory / 'state.json', state)
    save(directory / 'receipt.json', receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-file', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--resume', action='store_true', help='only query status, never repeat a mutation')
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare')
    prepare.add_argument('--manifest', type=Path)
    prepare.add_argument('--source-root', type=Path)
    prepare.add_argument('--expected-current')
    prepare.add_argument('--release-id')
    prepare.add_argument('--protection', choices=('sqlite','full'))
    prepare.add_argument('--change', choices=('code','migration'))
    for action in ('status', 'activate', 'rollback'):
        commands.add_parser(action)
    args = parser.parse_args()
    try:
        config = load_config(args.config_file)
        with state_lock(args.state_dir) as directory:
            state_path = directory / 'state.json'
            if state_path.exists():
                state = load_state(directory)
                if args.command == 'prepare' and (args.protection is not None or args.change is not None):
                    frozen=state['plan'].get('protection',{})
                    if (args.protection is not None and args.protection!=frozen.get('mode')) or (args.change is not None and args.change!=frozen.get('change')):
                        raise ChannelError('EXISTING_PLAN_PROTECTION_CHANGED')
                if args.command == 'prepare' and any(getattr(args, k, None) is not None for k in ('manifest', 'source_root', 'expected_current', 'release_id')):
                    if (args.expected_current is not None and args.expected_current != state['plan']['expectedCurrent']) or (args.release_id is not None and args.release_id != state['plan']['releaseId']) or (args.source_root is not None and no_symlink_chain(args.source_root) != ROOT):
                        raise ChannelError('EXISTING_PLAN_USE_ORIGINAL_STATE')
            else:
                if args.command != 'prepare' or args.resume or not all((args.manifest, args.source_root, args.expected_current, args.release_id)):
                    raise ChannelError('INITIAL_PREPARE_ARGUMENTS_REQUIRED')
                plan = build_plan(args.manifest, args.source_root, args.expected_current, args.release_id, protection=args.protection or 'sqlite', change=args.change or 'code')
                state = {'schema': STATE_SCHEMA, 'plan': plan, 'planSha256': sha(canonical(plan)), 'outcome': 'not_started'}
                save(state_path, state)
            action = 'prepare-build' if args.command == 'prepare' else args.command
            receipt = run_action(config, directory, state, action, resume=args.resume)
        # Validated receipt may contain non-secret public state only; server owns its contract.
        print(json.dumps(receipt, ensure_ascii=False))
        if receipt['status'] != EXPECTED_STATUS.get(receipt['action'], receipt['status']) or receipt['status'] in ('unknown', 'failed', 'rejected', 'rejected_or_unknown', 'running_or_unknown'):
            raise SystemExit(2)
    except ChannelError as exc:
        print('release channel stopped: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, TypeError, KeyError):
        print('release channel stopped: LOCAL_VALIDATION_FAILED', file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
