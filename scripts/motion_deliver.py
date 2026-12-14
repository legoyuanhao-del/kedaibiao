#!/usr/bin/env python3
"""Vendor-neutral completed-animation HTTP delivery. Never invokes a model or SSH."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
from urllib.parse import urlsplit, unquote
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
from app.core.video_key import motion_identity, parse_video_key, make_video_key

MAX_TOTAL = 50 * 1024 * 1024
MAX_FILE = 10 * 1024 * 1024
EXTENSIONS = {'.html','.js','.css','.json','.svg','.png','.jpg','.jpeg','.webp','.gif','.woff','.woff2','.mp4','.webm','.mp3','.wav','.txt'}

def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def save(path, value):
    temporary = path.with_suffix('.next')
    temporary.write_bytes(canonical(value))
    temporary.chmod(0o600)
    os.replace(temporary, path)

@contextmanager
def transaction(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / 'delivery.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield

def origin(value):
    u = urlsplit(value)
    if not u.hostname or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment:
        raise ValueError('base URL must be an origin without credentials')
    if u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('127.0.0.1','localhost','::1')):
        raise ValueError('HTTPS required outside loopback')
    return value.rstrip('/')

def credential(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError('token file must be a private regular file (0600)')
    value = path.read_text().strip()
    if not re.fullmatch(r'ma_[A-Za-z0-9_-]{43}', value):
        raise ValueError('invalid motion credential format')
    return value

def source_for(state, directory):
    raw = (directory / 'input.json').read_bytes()
    if sha(raw) != state['claim']['inputSha256']:
        raise ValueError('frozen input changed')
    source = json.loads(raw)
    if source['video']['id'] != state['videoId']:
        raise ValueError('claimed video does not match requested video')
    if state.get('videoKey') and state['videoKey'] != motion_identity(source['video']).get('videoKey'):
        raise ValueError('frozen input does not match requested BV/part')
    return source

async def request(client, method, path, **kwargs):
    response = await client.request(method, path, **kwargs)
    response.raise_for_status()
    return response

async def get_receipt(client, auth, state, directory):
    claim = state['claim']
    result = (await request(client, 'GET', '/api/motion-agent/v1/tasks/' + claim['taskId'] + '/receipt', headers=auth)).json()
    for key, expected in [('taskId', claim['taskId']), ('videoId', state['videoId']), ('inputSha256', claim['inputSha256'])]:
        if result.get(key) != expected:
            raise ValueError('receipt identity mismatch: ' + key)
    article = urlsplit(result.get('articlePath', ''))
    if not re.fullmatch(r'/video/[A-Za-z0-9:_-]+', unquote(article.path)) or article.netloc or article.scheme:
        raise ValueError('receipt article path mismatch')
    save(directory / 'receipt.json', result)
    return result

def active(receipt, sealed=False):
    transport = sealed and receipt['status'] in ('produced','uploaded','validating')
    if receipt['status'] not in ('leased','producing','produced','uploaded','validating') or (receipt.get('leaseExpired') and not transport):
        raise ValueError('task cannot continue; inspect receipt, never replace its state')

def lease_headers(auth, state):
    claim = state['claim']
    return {**auth, 'X-Motion-Lease-Id': claim['leaseId'], 'X-Motion-Attempt': str(claim['attempt'])}

async def beat(client, auth, state, completed=False):
    claim = state['claim']
    body = {'leaseId': claim['leaseId'], 'attempt': claim['attempt'], 'phase': 'produced' if completed else 'producing'}
    if completed:
        body.update(packageSha256=state['packageSha256'], uploadKey=state['uploadKey'], productionStopped=True)
    return (await request(client, 'POST', '/api/motion-agent/v1/tasks/' + claim['taskId'] + '/heartbeat', headers=auth, json=body)).json()

def checked_video(value):
    bvid, page = parse_video_key(value)
    if page is None or make_video_key(bvid, page) != value:
        raise ValueError('--video requires canonical BV_pN')
    return value


def matches_video(state, video=None, video_id=None):
    if video is not None and state.get('videoKey') != checked_video(video):
        raise ValueError('state belongs to another video/part')
    if video_id is not None and state.get('videoId') != video_id:
        raise ValueError('state belongs to another video ID')


async def prepare_local(client, token, directory, base_url, video, input_file, *, audit_sha=None):
    if video is None:
        raise ValueError('local intake requires --video BV_pN')
    checked_video(video)
    source = json.loads(input_file.read_bytes())
    if motion_identity(source['video']).get('videoKey') != video:
        raise ValueError('offline input belongs to another video/part')
    expected = {'origin': origin(base_url), 'videoKey': video,
                'bindingSha256': sha(canonical(source['binding']))}
    if audit_sha is not None:
        expected['machineAuditSha256'] = audit_sha
    journal = directory / 'local-intake.json'
    if journal.exists():
        saved = json.loads(journal.read_bytes())
        if any(saved.get(k) != v for k, v in expected.items()) or saved.get('machineAuditSha256') != audit_sha:
            raise ValueError('intake belongs to another origin, video or source')
    else:
        if (directory / 'state.json').exists():
            raise ValueError('state already belongs to an assigned task')
        saved = {**expected, 'requestId': str(uuid.uuid4())}
        save(journal, saved)
    if 'taskId' not in saved:
        body = {key: saved[key] for key in ('videoKey', 'bindingSha256', 'requestId')}
        if audit_sha is not None:
            body['machineAuditSha256'] = audit_sha
        result = await request(client, 'POST', '/api/motion-agent/v1/local-tasks',
                               headers={'X-Motion-Agent-Token': token}, json=body)
        assigned = result.json()
        if assigned.get('videoKey') != video:
            raise ValueError('local task response has a different video/part')
        saved['taskId'] = str(uuid.UUID(assigned['taskId']))
        save(journal, saved)
    result = await prepare(client, token, directory, None, base_url, saved['taskId'], video)
    if result['status'] == 'idle':
        return {'status': 'waiting_for_claim', 'taskId': saved['taskId'], 'videoKey': video}
    return result


async def prepare(client, token, directory, video_id, base_url, task_id=None, video=None):
    directory = Path(directory)
    journal = directory / 'local-intake.json'
    if journal.exists():
        local = json.loads(journal.read_bytes())
        if not task_id or task_id != local.get('taskId') or local['origin'] != origin(base_url) or video != local['videoKey']:
            raise ValueError('resume the original local intake')
    if task_id is not None:
        task_id = str(uuid.UUID(task_id))
    expected_identity = {}
    if video is not None:
        checked_video(video)
        if not task_id: raise ValueError('--video requires assigned --task-id; never claim a random video')
        assigned = (await request(client, 'GET', '/api/motion-agent/v1/tasks/' + task_id + '/receipt', headers={'X-Motion-Agent-Token': token})).json()
        expected_identity = motion_identity({'bvid': assigned.get('bvid'), 'page_number': assigned.get('pageNumber', assigned.get('page_number'))})
        if assigned.get('taskId') != task_id or expected_identity.get('videoKey') != video:
            raise ValueError('assigned task does not match BV/part')
        if video_id is not None and assigned.get('videoId') != video_id: raise ValueError('video ID mismatch')
        video_id = assigned['videoId']
    path = directory / 'state.json'
    state = json.loads(path.read_bytes()) if path.exists() else {'claimKey': str(uuid.uuid4()), 'uploadKey': str(uuid.uuid4()), 'videoId': video_id, 'origin': origin(base_url), 'targetTaskId': task_id}
    if state['videoId'] != video_id or state['origin'] != origin(base_url) or state.get('targetTaskId') != task_id:
        raise ValueError('state belongs to another origin/video')
    if expected_identity: state.update(expected_identity)
    auth = {'X-Motion-Agent-Token': token}
    save(path, state)  # Claim key survives a lost claim response.
    if 'claim' not in state:
        claim_path = '/api/motion-agent/v1/tasks/' + task_id + '/claim' if task_id else '/api/motion-agent/v1/claims'
        response = await request(client, 'POST', claim_path, headers=auth, json={'claimKey': state['claimKey'], 'mode': 'manual'})
        if response.status_code == 204:
            return {'status': 'idle'}
        claim = response.json()
        uuid.UUID(claim['taskId']); uuid.UUID(claim['leaseId'])
        if (task_id and claim['taskId'] != task_id) or claim['mode'] != 'manual' or type(claim['attempt']) is not int or claim['attempt'] < 1:
            raise ValueError('invalid manual claim')
        state['claim'] = claim
        save(path, state)
    receipt = await get_receipt(client, auth, state, directory)
    if receipt['status'] == 'integrated':
        return receipt
    active(receipt, bool(state.get('packageSha256')))
    if not (directory / 'input.json').exists():
        response = await request(client, 'GET', '/api/motion-agent/v1/tasks/' + state['claim']['taskId'] + '/input', headers=lease_headers(auth,state))
        if sha(response.content) != state['claim']['inputSha256'] or response.headers.get('X-Motion-Input-Sha256') != state['claim']['inputSha256']:
            raise ValueError('input digest/header mismatch')
        (directory / 'input.json').write_bytes(response.content)
        (directory / 'input.json').chmod(0o600)
    source = source_for(state, directory)
    state.update(motion_identity(source['video']))
    save(path, state)
    return receipt

def build_package(state, source, assets_dir, qa_path, title, scope, producer):
    assets_dir = Path(assets_dir)
    if assets_dir.is_symlink() or not assets_dir.is_dir():
        raise ValueError('assets must be a regular directory')
    interface = None
    if (assets_dir/'interface-lock.json').exists() or state.get('sceneInterface') or 'scene-interface-v1' in producer.get('version',''):
        verify_assembled = runpy.run_path(str(Path(__file__).with_name('motion_scene_interface.py')))['verify_assembled']
        interface = verify_assembled(assets_dir)
        if state.get('sceneInterface') and interface['interfaceLockSha256'] != state['sceneInterface']['interfaceLockSha256']:
            raise ValueError('SCENE_ASSEMBLY_STATE_CHANGED')
    files, contents, total = [], {}, 0
    for path in sorted(assets_dir.rglob('*'), key=lambda p: p.relative_to(assets_dir).as_posix()):
        if path.is_symlink():
            raise ValueError('symlink in assets')
        if path.is_dir():
            continue
        name = path.relative_to(assets_dir).as_posix()
        if not path.is_file() or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,239}',name) or any(p in ('','.','..') for p in name.split('/')) or path.suffix.lower() not in EXTENSIONS or name == 'manifest.json':
            raise ValueError('unsafe/unsupported asset: ' + name)
        if path.stat().st_size > MAX_FILE:
            raise ValueError('asset exceeds file limit')
        raw = path.read_bytes(); total += len(raw)
        if len(raw) > MAX_FILE or total > MAX_TOTAL or len(files) >= 500:
            raise ValueError('asset limits exceeded')
        contents[name] = raw
        files.append({'path': name, 'bytes': len(raw), 'sha256': sha(raw)})
    if 'index.html' not in contents or len({p.casefold() for p in contents}) != len(contents):
        raise ValueError('missing index.html or case-colliding assets')
    qa = json.loads(Path(qa_path).read_bytes())
    if qa.get('schema') != 'motion-qa/v1' or qa.get('passed') is not True or qa.get('articleSha256') != source['binding']['articleSha256'] or qa.get('filesSha256') != sha(canonical(files)):
        raise ValueError('QA is absent, failed, stale or for different assets')
    if not 1 <= len(title) <= 160 or not 1 <= len(scope) <= 4000 or any(not isinstance(producer.get(k),str) or not 1 <= len(producer[k]) <= 120 for k in ('name','version')):
        raise ValueError('invalid title/scope/producer')
    binding = qa.get('binding', source['binding'])
    expected = source['binding']
    if not isinstance(binding, dict) or binding.get('analysisId') != expected['analysisId'] or binding.get('articleSha256') != expected['articleSha256'] or not isinstance(binding.get('components'), list) or not 1 <= len(binding['components']) <= 256 or any(c not in expected['components'] for c in binding['components']):
        raise ValueError('QA component binding is outside frozen source')
    ids = [c.get('componentId') for c in binding['components']]
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate component selection')
    manifest = {'schema': 'motion-package/v1', 'entry': 'index.html', 'taskId': state['claim']['taskId'], 'inputSha256': state['claim']['inputSha256'],
                'binding': binding, 'title': title, 'scope': scope, 'producer': producer, 'files': files, 'qa': qa}
    # J28 text is immutable package content, not an executable message from the scene.
    if 'presentation.json' not in contents:
        raise ValueError('new packages require presentation.json for the website host')
    validate_presentation = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'server/app/services/motion_presentation.py'))['validate']
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError('duplicate presentation key')
            value[key] = item
        return value
    presentation = json.loads(contents['presentation.json'], object_pairs_hook=pairs,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite presentation')))
    manifest['presentation'] = validate_presentation(presentation, binding)
    manifest['adapterVersion'] = 'j28-standard-v1' if 'j28-standard' in producer.get('version', '') else 'j28-om-v1'
    if interface:
        if manifest['presentation']['binding'] != json.loads((assets_dir/'presentation.json').read_bytes())['binding']:
            raise ValueError('assembled presentation differs from frozen QA binding')
        manifest['adapterVersion'] = 'j28-standard-v1'
        manifest['sceneInterface'] = interface
    if 'assets/form-declaration.json' in contents:
        validator = runpy.run_path(str(Path(__file__).resolve().parents[1]/'server/app/services/motion_content_form.py'))
        manifest['contentForm'] = validator['validate'](json.loads(contents['assets/form-declaration.json']), manifest['presentation'], contents.__getitem__, source)
    manifest_raw = canonical(manifest)
    if len(manifest_raw) > 256 * 1024 or total + len(manifest_raw) > MAX_TOTAL:
        raise ValueError('manifest/expanded package too large')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, raw in {**contents, 'manifest.json': manifest_raw}.items():
            info = zipfile.ZipInfo(name, date_time=(2026,1,1,0,0,0)); info.external_attr = 0o100444 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, raw)
    result = buffer.getvalue()
    if len(result) > MAX_TOTAL:
        raise ValueError('compressed package too large')
    return result

async def deliver(client, token, directory, assets_dir, qa_path, title, scope, producer):
    directory = Path(directory); state_path = directory / 'state.json'
    state = json.loads(state_path.read_bytes()); auth = {'X-Motion-Agent-Token': token}
    receipt = await get_receipt(client, auth, state, directory)
    source = source_for(state, directory)
    raw = build_package(state, source, assets_dir, qa_path, title, scope, producer)
    digest = sha(raw)
    if state.get('packageSha256') and state['packageSha256'] != digest:
        raise ValueError('attempt already bound to different package; preserve original state')
    if receipt['status'] == 'integrated':
        if receipt.get('packageSha256') != digest or not receipt.get('artifactId'):
            raise ValueError('integrated receipt package mismatch')
        return receipt
    active(receipt, bool(state.get('packageSha256')))
    package = directory / 'package.zip'
    if package.exists() and sha(package.read_bytes()) != digest:
        raise ValueError('saved ZIP differs from completed assets/QA')
    if not package.exists():
        package.write_bytes(raw); package.chmod(0o600)
    state['packageSha256'] = digest; save(state_path, state)
    await beat(client, auth, state, completed=True)
    claim = state['claim']; base = '/api/motion-agent/v1/tasks/' + claim['taskId']
    uploaded = (await request(client, 'PUT', base + '/artifact', content=raw, headers={**lease_headers(auth,state), 'Content-Type': 'application/zip',
                          'X-Motion-Package-Sha256': digest, 'X-Motion-Upload-Key': state['uploadKey']})).json()
    receipt = await get_receipt(client, auth, state, directory)
    if receipt['status'] != 'integrated' or receipt.get('packageSha256') != digest or not receipt.get('artifactId') or receipt['artifactId'] != uploaded.get('artifactId'):
        raise ValueError('upload not integrated; inspect saved receipt before continuing')
    return receipt

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url'); parser.add_argument('--token-file', type=Path)
    parser.add_argument('--state-dir', type=Path)
    video_args = parser.add_mutually_exclusive_group()
    video_args.add_argument('--video', type=checked_video, help='标准业务键，例如 BV1MKbY6JECF_p1')
    video_args.add_argument('--video-id', type=int, help='旧数字ID兼容入口')
    commands = parser.add_subparsers(dest='command', required=True)
    preparation = commands.add_parser('prepare')
    source = preparation.add_mutually_exclusive_group()
    source.add_argument('--task-id')
    source.add_argument('--local-input', type=Path, help='本机动画线程按离线 input.json 申请对应视频任务')
    commands.add_parser('receipt'); commands.add_parser('heartbeat')
    delivery = commands.add_parser('deliver')
    delivery.add_argument('--production-stopped', action='store_true', required=True)
    delivery.add_argument('--assets-dir', type=Path, required=True); delivery.add_argument('--qa-file', type=Path, required=True)
    delivery.add_argument('--title', required=True); delivery.add_argument('--scope', required=True)
    delivery.add_argument('--producer-name', required=True); delivery.add_argument('--producer-version', required=True)
    assembly = commands.add_parser('assemble', help='只提交场景/素材/步骤数据，自动带入固定J28接口；不联网')
    assembly.add_argument('--state-dir', dest='assemble_state_dir', type=Path)
    assembly.add_argument('--scene-dir', type=Path, required=True); assembly.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'assemble':
            directory = args.assemble_state_dir or args.state_dir
            if directory is None:raise ValueError('SCENE_STATE_DIR_REQUIRED')
            if not (directory/'state.json').is_file() or not (directory/'input.json').is_file():
                raise ValueError('SCENE_PREPARE_REQUIRED')
            with transaction(directory):
                try:state = json.loads((directory/'state.json').read_bytes())
                except (json.JSONDecodeError,UnicodeError):raise ValueError('SCENE_PREPARE_REQUIRED') from None
                if (not isinstance(state,dict) or not isinstance(state.get('claim'),dict)
                        or not re.fullmatch(r'[0-9a-f]{64}',str(state['claim'].get('inputSha256','')))):
                    raise ValueError('SCENE_PREPARE_REQUIRED')
                if state.get('packageSha256'):raise ValueError('SCENE_ATTEMPT_ALREADY_SEALED')
                try:source = source_for(state, directory)
                except ValueError as exc:
                    code='SCENE_SOURCE_SHA_MISMATCH' if str(exc)=='frozen input changed' else 'SCENE_FROZEN_INPUT_INVALID'
                    raise ValueError(code) from None
                except (KeyError,TypeError):raise ValueError('SCENE_FROZEN_INPUT_INVALID') from None
                assemble_scene = runpy.run_path(str(Path(__file__).with_name('motion_scene_interface.py')))['assemble_scene']
                result = assemble_scene(args.scene_dir, args.output_dir, source)
                state['sceneInterface'] = result; save(directory/'state.json', state)
            print(json.dumps(result,ensure_ascii=False));return
        if not args.base_url or args.token_file is None or args.state_dir is None or (args.video_id is None and args.video is None):
            raise ValueError('base-url/token-file/state-dir and video or video-id required for delivery')
        base_url = origin(args.base_url); token = credential(args.token_file)
        if args.video_id is not None and args.video_id < 1:
            raise ValueError('positive video ID required')
        async def run():
            import httpx
            async with httpx.AsyncClient(base_url=base_url, timeout=60, follow_redirects=False) as client:
                if args.command == 'prepare':
                    if args.local_input is not None:
                        return await prepare_local(client, token, args.state_dir, base_url, args.video, args.local_input)
                    return await prepare(client,token,args.state_dir,args.video_id,base_url,args.task_id,args.video)
                state = json.loads((args.state_dir/'state.json').read_bytes())
                matches_video(state,args.video,args.video_id)
                if state['origin'] != base_url:
                    raise ValueError('state belongs to another origin/video')
                if args.command == 'deliver':
                    return await deliver(client,token,args.state_dir,args.assets_dir,args.qa_file,args.title,args.scope,{'name':args.producer_name,'version':args.producer_version})
                receipt = await get_receipt(client,{'X-Motion-Agent-Token':token},state,args.state_dir)
                if args.command == 'heartbeat':
                    active(receipt, bool(state.get('packageSha256'))); return await beat(client,{'X-Motion-Agent-Token':token},state,completed=bool(state.get('packageSha256')))
                return receipt
        with transaction(args.state_dir):
            result = asyncio.run(run())
        print(json.dumps(result,ensure_ascii=False))
        if result.get('status') == 'waiting_for_claim':
            raise SystemExit(3)
        if result.get('status') in ('superseded','rejected','cancelled','failed','execution_unknown') or (result.get('status') == 'integrated' and result.get('selected') is not True):
            raise SystemExit(2)
    except Exception as exc:
        # Deliberately do not print request URLs, headers, token or source contents.
        code = getattr(exc, 'scene_interface_code', None)
        if not code and isinstance(exc, ValueError) and str(exc).startswith('SCENE_'):code=str(exc)
        reason = code if isinstance(code, str) and re.fullmatch(r'SCENE_[A-Z_]+', code) else type(exc).__name__
        response = getattr(exc, 'response', None)
        if response is not None:
            status = response.status_code
            if status == 401:
                reason = 'HTTP 401：动画制作凭据无效、已停用或已到期；请核对本机制作身份'
            elif args.command == 'prepare' and args.local_input and response.request.url.path.endswith('/local-tasks'):
                try:
                    detail = response.json().get('detail')
                except (ValueError, AttributeError):
                    detail = None
                code = detail.get('code') if isinstance(detail, dict) else ''
                reasons = {'MOTION_LOCAL_AGENT_NOT_ENABLED': '服务器尚未授权这个本机制作身份建单',
                           'MOTION_LOCAL_SOURCE_CHANGED': '线上正文或组件已更新，请重新核对冻结输入',
                           'MOTION_LOCAL_TASK_EXISTS': '该视频已有进行中的任务，请沿原任务继续'}
                reason = f'HTTP {status}：' + reasons.get(code, '本机建单未成功，请保留原状态目录')
                if code == 'MOTION_LOCAL_TASK_EXISTS' and re.fullmatch(r'[0-9a-f-]{36}', str(detail.get('taskId', ''))):
                    reason += ' ' + detail['taskId']
            else:
                reason = f'HTTP {status}，请保留原状态目录并核对任务回执'
        print('motion delivery stopped: ' + reason, file=sys.stderr)
        raise SystemExit(1)

if __name__ == '__main__':
    main()
