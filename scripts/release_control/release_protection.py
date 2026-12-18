#!/usr/bin/env python3
"""Fixed v2 publication protection. No Restic imports, commands or legacy writes.

Operational paths are fixed or read from root-owned policy. This module is also
imported by the pinned root and worker; the compatibility names at the bottom
only implement the existing ledger/free-space interface, not a backup engine.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager, closing, ExitStack
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

MODE_V2 = True
ROOT = Path('/var/lib/bili-release-channel')
RR = Path('/home/ubuntu/bili-learning-hub-releases')
STATE = RR / '.release-channel'
DATA = Path('/home/ubuntu/bili-learning-hub/data')
POLICY = ROOT / 'policy.json'
SQL_ROOT = Path('/var/backups/bili-db-pre-release-v2')
FULL_ROOT = Path('/var/backups/bili-release-full-v2')
LEGACY_ROOT = Path('/var/backups')
M5_CONFIG = Path('/etc/bili-m5/paths.json')
UID = 1000
GID = 1001
MOUNT = '/'
M = 1024**2
SCHEMA = 'bili-release-channel/v2'
NAME = re.compile(r'release-[A-Za-z0-9][A-Za-z0-9._-]{0,119}')
HEX = re.compile('[a-f0-9]{64}')
SHARING = 'deduplication.json'
SHARING_SCHEMA = 'bili-release-backup-sharing/v1'
SHARING_READER = 'bili-release-backup-sharing/v1'
SHARING_OWNER = 0
SHARING_STAGE = '.deduplication-file'
SHARING_SPLIT = '.deduplication-split'
SHARING_RETIRED = '.deduplication-retiring'
SQLITE_SIDECARS = ('-wal', '-shm', '-journal')


def need(ok, code):
    if not ok:
        raise RuntimeError(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def plain_path(path, owner=None):
    path = Path(path).absolute()
    for p in (path, *path.parents):
        if os.path.lexists(p):
            s = p.lstat()
            need(not stat.S_ISLNK(s.st_mode), 'PROTECTION_SYMLINK')
            need(stat.S_ISDIR(s.st_mode) or p == path and stat.S_ISREG(s.st_mode), 'PROTECTION_SPECIAL')
    if owner is not None:
        need(path.stat().st_uid == owner, 'PROTECTION_OWNER')
    return path


def file_pin(path):
    p = plain_path(path)
    s = p.stat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, 'PROTECTION_FILE')
    h = hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda: f.read(M), b''):
            h.update(b)
    t = p.stat()
    need((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) ==
         (t.st_dev, t.st_ino, t.st_size, t.st_mtime_ns, t.st_ctime_ns), 'PROTECTION_CHANGED')
    return {'sha256': h.hexdigest(), 'bytes': s.st_size, 'ino': s.st_ino}


def json_limit(path):
    # Register the new full point before retiring the oldest verified point.
    # Only this index needs room for all three sets of per-file digests.
    if path in (SQL_ROOT/SHARING, FULL_ROOT/SHARING):
        return 16*M
    return 8*M if path == FULL_ROOT/'registry.json' else 4*M


def read(path, owner=None):
    p = plain_path(path, owner)
    need(p.stat().st_size <= json_limit(p), 'PROTECTION_JSON_SIZE')
    def pairs(rows):
        value = {}
        for k, v in rows:
            need(k not in value, 'PROTECTION_DUPLICATE')
            value[k] = v
        return value
    return json.loads(p.read_bytes(), object_pairs_hook=pairs,
                      parse_constant=lambda _: need(False, 'PROTECTION_NONFINITE'))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, value):
    path = plain_path(path)
    tmp = path.with_name(path.name + '.next')
    need(not os.path.lexists(tmp), 'PROTECTION_PENDING_WRITE')
    raw = canonical(value)
    need(len(raw) <= json_limit(path), 'PROTECTION_JSON_SIZE')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(raw); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path); sync_dir(path.parent)


def validate_protection(value):
    need(type(value) is dict and set(value) == {'mode', 'change'}, 'PROTECTION_FIELDS')
    need(value['mode'] in ('sqlite', 'full') and value['change'] in ('code', 'migration'), 'PROTECTION_MODE')
    need(value['change'] != 'migration' or value['mode'] == 'full', 'MIGRATION_REQUIRES_FULL')
    return value


def policy():
    p = read(POLICY, 0)
    cfg = p.get('releaseProtection')
    need(type(cfg) is dict and set(cfg) == {'schema','defaultMode','allowedModes','legacyNewRequests','sqliteKeep','sqliteRoot','fullKeep','fullRoot','legacyResticReadonly'}, 'PROTECTION_POLICY')
    need(cfg == {'schema':'bili-release-protection-policy/v1','defaultMode':'sqlite','allowedModes':['sqlite','full'],'legacyNewRequests':False,'sqliteKeep':5,'sqliteRoot':str(SQL_ROOT),'fullKeep':2,'fullRoot':str(FULL_ROOT),'legacyResticReadonly':True}, 'PROTECTION_POLICY_VALUES')
    return p


def plan_sha(q):
    return digest({k:v for k,v in q.items() if k != 'action'})


def check_plan(q):
    need(q.get('schema') == SCHEMA, 'PROTECTION_SCHEMA')
    validate_protection(q.get('protection'))
    need(str(uuid.UUID(q['requestId'])) == q['requestId'], 'PROTECTION_REQUEST')
    for k in ('expectedCurrent', 'releaseId'):
        need(isinstance(q.get(k), str) and NAME.fullmatch(q[k]), 'PROTECTION_RELEASE')
    need(q['expectedCurrent'] != q['releaseId'], 'PROTECTION_SAME_RELEASE')
    # Startup/data transformation code requires explicit full protection. This is
    # a conservative admission gate, not a claim to statically prove arbitrary SQL.
    if q['protection']['mode'] == 'sqlite':
        migration = ('server/app/core/database.py', 'server/app/services/library.py',
                     'server/app/main.py', 'server/app/services/jobs.py')
        need(not any(f['path'] in migration and f.get('sha256') != f.get('oldSha256')
                     or '/migrations/' in f['path'] for f in q['files']), 'STARTUP_CHANGE_REQUIRES_FULL')
    return q


def action_root(q, action, kind='sqlite'):
    need(action in ('activate','rollback'), 'PROTECTION_ACTION')
    base = SQL_ROOT if kind == 'sqlite' else FULL_ROOT
    return plain_path(base / (q['requestId'] + '-' + action))


def journal_path(q, action):
    return STATE / q['requestId'] / ('protection-' + action + '.json')


def identity(q, action):
    old, new = q['expectedCurrent'], q['releaseId']
    if action == 'rollback': old, new = new, old
    return {'requestId':q['requestId'], 'planSha256':plan_sha(q), 'action':action,
            'protection':q['protection'], 'old':old, 'new':new}


def maintenance_enabled():
    need(read(DATA / 'runtime/maintenance.json').get('enabled') is True, 'MAINTENANCE_REQUIRED')


def idle():
    maintenance_enabled()
    with closing(sqlite3.connect((DATA / 'app.db').as_uri() + '?mode=ro', uri=True)) as c:
        c.execute('PRAGMA query_only=ON')
        jobs = c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        leases = c.execute("SELECT count(*) FROM motion_tasks WHERE lease_expires_at > ? AND status IN ('leased','producing','produced','uploaded','validating','execution_unknown')", (time.time(),)).fetchone()[0]
        need(jobs == 0 and leases == 0, 'WRITERS_NOT_DRAINED')


def integrity(path):
    plain_path(path)
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro&immutable=1', uri=True)) as c:
        c.execute('PRAGMA query_only=ON')
        need(c.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'SQLITE_INTEGRITY')


def sqlite_snapshot(source, target, binding):
    source, target = plain_path(source), plain_path(target)
    need(source != target and source.parent != target.parent, 'SNAPSHOT_SAME_SOURCE')
    record = target.with_suffix('.json')
    if record.exists():
        r = read(record)
        need(r['binding'] == binding, 'SNAPSHOT_BINDING_CHANGED')
        if target.parent.parent == SQL_ROOT:
            verify_registered_snapshot(target, r)
        else:
            need(r['file'] == file_pin(target), 'SNAPSHOT_BINDING_CHANGED')
        integrity(target)
        return r
    need(not target.exists(), 'SNAPSHOT_UNATTESTED')
    part = target.with_suffix('.part')
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    start = time.time()
    source_pin = {'device':source.stat().st_dev, 'ino':source.stat().st_ino}
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
        src.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(str(part))) as dst:
            src.backup(dst, pages=256, sleep=.01)
            dst.commit()
            need(dst.execute('PRAGMA journal_mode=DELETE').fetchone()[0]=='delete','SNAPSHOT_JOURNAL_MODE')
    integrity(part)
    need(not any(os.path.lexists(str(part)+s) for s in ('-wal','-journal','-shm')), 'SNAPSHOT_SIDECAR')
    with part.open('rb') as f: os.fsync(f.fileno())
    os.rename(part, target); sync_dir(target.parent)
    r = {'schema':'bili-pre-release-sqlite/v2','binding':binding,'source':source_pin,
         'file':file_pin(target),'integrity':'ok','startedAt':start,'finishedAt':time.time()}
    atomic(record, r)
    return r


def code_tree(path):
    path = plain_path(path)
    need(path.parent == RR / 'releases' and NAME.fullmatch(path.name), 'CODE_TREE_ROOT')
    rows = []
    skip = {'data','config','node_modules','.git','__pycache__','.venv','.pytest_cache'}
    for base, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in skip)
        for d in dirs: need(not (Path(base)/d).is_symlink(), 'CODE_TREE_LINK')
        for name in sorted(files):
            if name.endswith(('.pyc','.pyo')): continue
            p = Path(base)/name
            rows.append([str(p.relative_to(path)), file_pin(p)['sha256']])
            need(len(rows) <= 12000, 'CODE_TREE_LIMIT')
    return {'ino':path.stat().st_ino,'sha256':digest(rows),'files':len(rows)}


def load_journal(q, action):
    r = read(journal_path(q, action))
    need(r.get('schema') == 'bili-code-binding/v2' and r.get('binding') == identity(q, action), 'CODE_BINDING_IDENTITY')
    return r


def save_phase(q, action, record, phase):
    record['phase'] = phase
    atomic(journal_path(q, action), record)


def verify_snapshot(q, action, record):
    s = record['snapshot']
    p = action_root(q, action) / 'app.db'
    verify_registered_snapshot(p, s)
    need(read(p.with_suffix('.json')) == s, 'SNAPSHOT_RECEIPT_CHANGED')
    need(s['binding'] == record['binding'] and s['integrity'] == 'ok', 'SNAPSHOT_WRONG_REQUEST')
    if q['protection']['mode'] == 'full':
        full = action_root(q, action, 'full')
        need(backup_manifest(FULL_ROOT, full/'point') == record['full']['files'], 'FULL_FILES_CHANGED')


def tree_manifest(root):
    root = plain_path(root)
    rows = {}
    for p in sorted(root.rglob('*')):
        need(not p.is_symlink(), 'FULL_SYMLINK')
        if p.is_file(): rows[str(p.relative_to(root))] = {k:v for k,v in file_pin(p).items() if k != 'ino'}
    return rows


def full_checkpoint(q, action):
    """Delegate to the pinned M5 exporter/weekly/restore via a fixed adapter.
    Each request owns a private root. The artificial week is INTERNAL to that
    root and never intersects the live M5 weekly or hourly namespaces.
    """
    cfg = read(M5_CONFIG, 0)
    base = action_root(q, action, 'full')
    need(base.is_dir(), 'FULL_ROOT_NOT_REGISTERED')
    cfg_repo = Path(cfg['repo'])
    need(cfg_repo == (RR/'current').resolve(strict=True), 'FULL_BASELINE_NOT_CURRENT')
    ops = plain_path(Path(cfg['operations']))
    # Exact installed adapter source fingerprint list is root-owned external config.
    pins = read(ROOT/'full-operations-pins.json', 0)
    need(pins['operations'] == str(ops) and pins['repo'] == str(cfg_repo), 'FULL_OPERATIONS_BINDING')
    for name, h in pins['files'].items():
        need(Path(name).name == name and file_pin(ops/name)['sha256'] == h, 'FULL_OPERATIONS_PIN')
    need(set(p.name for p in ops.glob('*.py')) <= set(pins['files']), 'FULL_UNPINNED_MODULE')
    need(set(pins.get('runtime',{}))=={'python','node'},'FULL_RUNTIME_PIN')
    for v in pins['runtime'].values():
        need(set(v)=={'path','sha256'} and file_pin(v['path'])['sha256']==v['sha256'],'FULL_RUNTIME_CHANGED')
    receipt = base/'complete.json'
    if receipt.exists():
        r = read(receipt)
        need(r['binding'] == identity(q, action) and r['files'] == backup_manifest(FULL_ROOT, base/'point'), 'FULL_REPLAY_CHANGED')
        return r
    # All imported source remains fixed and no unverified-mount escape is used.
    oldpath = sys.path[:]
    sys.path.insert(0, str(ops))
    try:
        import export_bundle, transfer, weekly_backup, restore_point
        export = base/'export'; cache = base/'cache'; store = base/'store'
        store.mkdir(exist_ok=True)
        export_bundle.build(DATA, export, repo_root=cfg_repo, allowed_roots=[str(base)], allowed_mounts=[MOUNT])
        transfer.run(export, cache, root=store, repo_root=cfg_repo)
        week = '2000-W01'
        weekly_backup.run(cache, store, week, 2, allowed_roots=[str(base)], allowed_mounts=[MOUNT], repo_root=cfg_repo)
        point = store/'weekly'/week
        restored = base/'verified-restore'
        restore_point.restore(point, restored, allowed_roots=[str(base)], allowed_mounts=[MOUNT])
        need(tree_manifest(restored) == tree_manifest(point), 'FULL_RESTORE_MISMATCH')
        point.rename(base/'point'); sync_dir(base)
        r = {'schema':'bili-release-full/v2','binding':identity(q, action),
             'files':tree_manifest(base/'point'),'verifiedAt':time.time(),
             'code':code_tree(cfg_repo),'operationsPinsSha256':digest(pins),
             'runtime':pins['runtime']}
        atomic(receipt, r)
        for own in [export, cache, store, restored]:
            if own.exists(): shutil.rmtree(own)
        return r
    finally: sys.path[:] = oldpath


def prepare(q, action):
    check_plan(q); idle()
    jp = journal_path(q, action)
    binding = identity(q, action)
    old = RR/'releases'/binding['old']; new = RR/'releases'/binding['new']
    need((RR/'current').resolve(strict=True) == old, 'CODE_CURRENT_CHANGED')
    out = action_root(q, action)
    if jp.exists():
        r = load_journal(q, action)
        need(r['phase'] in ('prepared','snapshot-ready'), 'PREPARE_REPLAY_UNKNOWN')
        need(code_tree(old)==r['oldTree'] and code_tree(new)==r['newTree'],'CODE_CHANGED')
        if r['phase']=='snapshot-ready':
            verify_snapshot(q, action, r)
            return r
        r['snapshot']=sqlite_snapshot(DATA/'app.db',out/'app.db',binding)
        if q['protection']['mode']=='full':r['full']=full_checkpoint(q,action)
        save_phase(q,action,r,'snapshot-ready');return r
    out = action_root(q, action)
    need(out.is_dir(), 'SNAPSHOT_ROOT_NOT_REGISTERED')
    r = {'schema':'bili-code-binding/v2','binding':binding,'phase':'prepared',
         'oldTree':code_tree(old),'newTree':code_tree(new)}
    atomic(jp, r)
    r['snapshot'] = sqlite_snapshot(DATA/'app.db', out/'app.db', binding)
    if q['protection']['mode'] == 'full': r['full'] = full_checkpoint(q, action)
    save_phase(q, action, r, 'snapshot-ready')
    return r


def replace_current(old, new):
    link = RR/'current'; pending = RR/'current.v2-next'
    need(link.is_symlink() and link.resolve(strict=True) in (old,new), 'CURRENT_OUTSIDE_BINDING')
    if os.path.lexists(pending):
        need(pending.is_symlink() and os.readlink(pending) == str(new), 'CURRENT_PENDING_UNKNOWN')
    elif link.resolve(strict=True) != new:
        os.symlink(str(new), pending); sync_dir(RR)
    if link.resolve(strict=True) != new:
        os.replace(pending, link); sync_dir(RR)
    elif pending.is_symlink(): pending.unlink(); sync_dir(RR)


def binding_action(q, action, operation):
    r = load_journal(q, action); b = r['binding']
    old = RR/'releases'/b['old']; new = RR/'releases'/b['new']
    need(code_tree(old) == r['oldTree'] and code_tree(new) == r['newTree'], 'CODE_CHANGED')
    verify_snapshot(q, action, r)
    if operation == 'activate':
        need(r['phase'] in ('snapshot-ready','switching','switched'), 'CODE_NOT_READY')
        save_phase(q, action, r, 'switching'); replace_current(old,new)
        save_phase(q, action, r, 'switched')
    elif operation == 'commit':
        need(r['phase'] in ('switched','committed') and (RR/'current').resolve(strict=True) == new, 'CODE_NOT_SWITCHED')
        save_phase(q, action, r, 'committed')
    elif operation == 'rollback':
        need(r['phase'] in ('snapshot-ready','switching','switched','rolling-back','rolled-back'), 'CODE_ROLLBACK_PHASE')
        save_phase(q, action, r, 'rolling-back'); replace_current(new,old)
        save_phase(q, action, r, 'rolled-back')
    else: need(False, 'CODE_OPERATION')
    return r


def verify_result(q, action, success):
    r = load_journal(q, action)
    verify_snapshot(q, action, r)
    expected_phase = 'committed' if success else 'rolled-back'
    need(r['phase'] == expected_phase, 'CODE_TERMINAL_REQUIRED')
    dest = r['binding']['new' if success else 'old']
    need((RR/'current').resolve(strict=True) == RR/'releases'/dest, 'CODE_TERMINAL_CURRENT')
    need(read(DATA/'runtime/maintenance.json').get('enabled') is False, 'MAINTENANCE_NOT_CLOSED')
    need(code_tree(RR/'releases'/dest) == r['newTree' if success else 'oldTree'], 'CODE_TERMINAL_CHANGED')
    return {'mode':q['protection']['mode'],'planSha256':plan_sha(q),'journalSha256':digest(r),
            'snapshotSha256':r['snapshot']['file']['sha256'],'action':action}


def allocate(q, action):
    """Root dispatcher only: precreate exactly this request's private output."""
    need(os.geteuid() == 0, 'ALLOCATION_ROOT_REQUIRED')
    for base in (SQL_ROOT, FULL_ROOT):
        state = sharing_state(base)
        need(state['phase'] == 'ready' and not os.path.lexists(base/SHARING_RETIRED)
             and not os.path.lexists(base/SHARING_SPLIT)
             and not os.path.lexists(base/SHARING_STAGE), 'SHARING_MAINTENANCE_PENDING')
        if state['files'] and (base/'retirement.json').exists():
            key = read(base/'retirement.json', 0)['entry']
            need(os.path.lexists(base/key) or not any(Path(rel).parts[0] == key for rel in state['files']),
                 'SHARING_RETENTION_PENDING')
    if action not in ('activate','rollback'): return
    for kind in (['sqlite','full'] if q['protection']['mode']=='full' else ['sqlite']):
        base = SQL_ROOT if kind=='sqlite' else FULL_ROOT
        need(base.is_dir(), 'PROTECTION_BASE_MISSING')
        # Keep failed/active stages bounded; do not delete them to make room.
        registered = read(base/'registry.json', 0)
        need(len(registered['entries']) <= (5 if kind=='sqlite' else 2),'PROTECTION_RETENTION_PENDING')
        incomplete = [p for p in base.iterdir() if p.is_dir() and p.name not in registered['entries']]
        need(len(incomplete) <= 1 and all(p == action_root(q,action,kind) for p in incomplete), 'PROTECTION_UNSETTLED_SLOT')
        p = action_root(q, action, kind)
        if not p.exists():
            p.mkdir(mode=0o700); os.chown(p,UID,GID); sync_dir(base)


def register(q, action):
    """Only called by root after supervisor-verified terminal success."""
    need(os.geteuid() == 0, 'REGISTER_ROOT_REQUIRED')
    for kind in (['sqlite','full'] if q['protection']['mode']=='full' else ['sqlite']):
        base = SQL_ROOT if kind=='sqlite' else FULL_ROOT
        p = action_root(q,action,kind)
        pin = tree_manifest(p)
        registry = read(base/'registry.json',0)
        entry = {'path':str(p),'files':pin,'createdAt':p.stat().st_mtime,
                 'requestId':q['requestId'],'action':action,'releases':[q['expectedCurrent'],q['releaseId']],'settled':True,'protected':False}
        old = registry['entries'].get(p.name)
        if old: need(old['files']==pin and old['path']==str(p), 'REGISTRY_CHANGED'); continue
        registry['entries'][p.name] = entry
        atomic(base/'registry.json',registry)
        # Snapshot is sensitive; root seals it after the writer has terminated.
        for item in [*p.rglob('*'),p]: os.chown(item,0,GID); os.chmod(item,0o750 if item.is_dir() else 0o640)
    if action=='activate':
        code=ROOT/'code-records'/ (q['releaseId']+'.json')
        value={'schema':'bili-code-retirement-proof/v2','protectionKind':'sqlite-code-v2',
               'requestId':q['requestId'],'planSha256':plan_sha(q),'releaseId':q['releaseId'],
               'tree':code_tree(RR/'releases'/q['releaseId']),'supervisorVerified':True,'settled':True}
        if code.exists():need(read(code,0)==value,'CODE_REGISTRY_CHANGED')
        else:atomic(code,value)


def finalize_retention():
    need(os.geteuid()==0 and lt_publication_reservation()['active'] is None,'RETENTION_BUSY')
    result={}
    for base,keep in ((SQL_ROOT,5),(FULL_ROOT,2)):
        protected_entries(base)
        result[base.name] = rotate(base, keep)
        if sharing_state(base)['enabled']:
            merge_sharing(base, keep)
    return result


def rotation_plan(entries, keep):
    need(type(keep) is int and keep > 0, 'RETENTION_COUNT')
    ordered=sorted(entries.items(),key=lambda x:(x[1]['createdAt'],x[0]),reverse=True)
    retained={k for k,_ in ordered[:keep]} | {k for k,v in ordered if v.get('protected') or not v.get('settled')}
    need(len(retained) <= keep, 'RETENTION_PROTECTED_OVERFLOW')
    return [k for k,_ in ordered if k not in retained]


def rotate(base, keep):
    need(os.geteuid()==0 and base in (SQL_ROOT,FULL_ROOT), 'RETENTION_ROOT')
    registry=read(base/'registry.json',0)
    redo=base/'retirement.json'
    if redo.exists():
        pending=read(redo,0)
        if pending['phase']=='checked':
            key=pending['entry'];e=pending['before']
            if key not in registry['entries']:
                need(any(x['entry']==key and x['evidenceSha256']==digest(e) for x in registry['retired']),'RETENTION_REDO_UNKNOWN')
                atomic(redo,{'entry':key,'beforeSha256':digest(e),'phase':'retired'})
            else:
                need(registry['entries'][key]==e,'RETENTION_REDO_CHANGED')
                staged = base/SHARING_RETIRED
                if os.path.lexists(staged):
                    need(not e.get('legacy') and e['path'] == str(base/key)
                         and not os.path.lexists(e['path']), 'SHARING_RETIREMENT_STAGE')
                    sharing_directory(staged, base.stat().st_dev)
                    shutil.rmtree(staged)
                    sync_dir(base)
                if not os.path.lexists(e['path']):_finish_retirement(base,registry,key,e)
        pending = read(redo,0)
        if pending['phase'] == 'retired':
            key = pending['entry']
            need(key not in registry['entries'] and not os.path.lexists(base/key)
                 and any(x['entry'] == key and x['evidenceSha256'] == pending['beforeSha256']
                         for x in registry['retired']), 'RETENTION_REDO_UNKNOWN')
            forget_sharing(base, key)
    candidates=rotation_plan(registry['entries'],keep)
    shares = BackupSharing(base)
    # All candidates checked before first deletion. Legacy imported single files
    # have a distinct flag and never authorize deleting their parent directory.
    for key in candidates:
        e=registry['entries'][key];p=plain_path(e['path'])
        if e.get('legacy'):
            need(base==SQL_ROOT and p.name.startswith('app-pre-') and p.suffix=='.db' and p.parent.parent==LEGACY_ROOT and p.parent.name.startswith('bili-db-pre-release-'), 'LEGACY_SNAPSHOT_BOUNDARY')
            need(file_pin(p)==e['pin'], 'RETENTION_FILE_CHANGED')
        else:
            need(p.parent==base and p.name==key and backup_manifest(base,p,shares)==e['files'], 'RETENTION_TREE_CHANGED')
    for key in candidates:
        e=registry['entries'][key];p=Path(e['path'])
        atomic(base/'retirement.json',{'entry':key,'before':e,'phase':'checked'})
        if e.get('legacy'):
            p.unlink()
        elif any(Path(rel).parts[0] == key for rel in shares.rows):
            staged = base/SHARING_RETIRED
            need(not os.path.lexists(staged), 'SHARING_RETIREMENT_STAGE')
            os.rename(p, staged)
            sync_dir(base)
            shutil.rmtree(staged)
            sync_dir(base)
        else:
            shutil.rmtree(p)
        _finish_retirement(base,registry,key,e)
        forget_sharing(base,key)
    return candidates


def _finish_retirement(base,registry,key,e):
    registry['retired'].append({'entry':key,'evidenceSha256':digest(e),'retiredAt':time.time()})
    registry['retired']=registry['retired'][-32:]
    del registry['entries'][key];atomic(base/'registry.json',registry)
    atomic(base/'retirement.json',{'entry':key,'beforeSha256':digest(e),'phase':'retired'})


def import_legacy_snapshot(path,release_id):
    need(os.geteuid()==0,'IMPORT_ROOT_REQUIRED')
    p=plain_path(path)
    need(p.parent.parent==LEGACY_ROOT and p.parent.name.startswith('bili-db-pre-release-') and p.name.startswith('app-pre-') and p.suffix=='.db' and NAME.fullmatch(release_id),'LEGACY_IMPORT_BOUNDARY')
    need(not any(Path(str(p)+suffix).exists() and Path(str(p)+suffix).stat().st_size for suffix in ('-wal','-journal')),'LEGACY_UNCHECKPOINTED')
    integrity(p)
    entry={'legacy':True,'path':str(p),'pin':file_pin(p),'createdAt':p.stat().st_mtime,
           'releases':[release_id],'settled':True,'protected':False}
    r=read(SQL_ROOT/'registry.json',0);key='legacy-'+digest(str(p))[:20]
    if key in r['entries']:need(r['entries'][key]==entry,'LEGACY_IMPORT_CHANGED')
    else:r['entries'][key]=entry;atomic(SQL_ROOT/'registry.json',r)
    return key


def protected_entries(base):
    """Protect one newest qualified point per current/rollback, plus explicit holds."""
    p=policy();r=read(base/'registry.json',0)
    releases={(RR/'current').resolve(strict=True).name,p['directRollback']}
    for e in r['entries'].values():e['protected']=bool(e.get('hold'))
    for release in releases:
        rows=[(k,v) for k,v in r['entries'].items() if release in v.get('releases',[]) and v.get('settled')]
        if rows:max(rows,key=lambda x:x[1]['createdAt'])[1]['protected']=True
    atomic(base/'registry.json',r)


def retirement_preflight(target,record,policy_value,m5_repo,active_refs=(),legacy_archive=None,legacy_index=None):
    target=plain_path(target)
    need(target.parent==RR/'releases' and target.name==record['releaseId'] and target.stat().st_ino==record['ino'],'RETIRE_INODE')
    protected={(RR/'current').resolve(strict=True),RR/'releases'/policy_value['directRollback'],Path(m5_repo),*map(Path,active_refs)}
    need(target not in protected,'RETIRE_PROTECTED')
    # Operational caller must supply complete process/DB/config reference audit.
    need(record.get('referenceAudit')=={'process':0,'database':0,'activeTransaction':0,'config':0},'RETIRE_REFERENCE_AUDIT')
    if record.get('protectionKind')=='sqlite-code-v2':
        need(record.get('supervisorVerified') is True and record.get('settled') is True and record.get('tree')==code_tree(target),'RETIRE_V2_PROOF')
    else:
        need(legacy_archive and legacy_index and legacy_archive.get('status')=='complete' and legacy_archive.get('snapshot_id') in legacy_index.get('snapshot_ids',[]) and legacy_index.get('partial') is None,'RETIRE_LEGACY_ARCHIVE')
    return {'releaseId':target.name,'ino':target.stat().st_ino,'eligible':True}


# Minimal shared ledger/free-space adapter. Never visits legacy Restic paths.
def lt_config(_):
    return policy()['releaseProtection']


def lt_publication_reservation():
    p=policy();r=read(ROOT/'reservation.json',0)
    need(set(r)=={'schema','revision','heldBytes','controlHeldBytes','active'} and r['schema']==p['reservationSchema'],'LEDGER_SCHEMA')
    need(type(r['revision']) is int and r['revision']>=1 and 0<r['controlHeldBytes']<=r['heldBytes'] and r['controlHeldBytes']<=p['controlBytes'],'LEDGER_LIMIT')
    a=r['active']
    if a is not None:
        need(set(a)=={'requestId','planSha256','action','unit','bootId','phase'},'LEDGER_FIELDS')
        need(str(uuid.UUID(a['requestId']))==a['requestId'] and HEX.fullmatch(a['planSha256']),'LEDGER_IDENTITY')
        need(a['action'] in ('prepare-build','activate','rollback') and a['phase'] in ('admitted','running','unknown'),'LEDGER_PHASE')
        need(a['unit']=='bili-release-'+a['requestId']+'-'+a['action']+'.service','LEDGER_UNIT')
    return r


@contextmanager
def repository_lock(_):
    fd=os.open(ROOT/'protection.lock',os.O_RDWR|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);yield
    finally:os.close(fd)


def lt_joint_budget(owner,cfg):
    def meter(additional=0,additional_misc=0):
        s=os.statvfs(RR);free=s.f_bavail*s.f_frsize
        need(free-additional>=1024*M,'REAL_DISK_FREE_FLOOR')
        owner.longterm_joint_report={'ordinary_free_bytes':free,'actual_added_bytes':None,'observation_status':'not-sampled','complete_runtime_peak_measured':False}
        return 0
    def observe():
        meter()
        return {'ordinary_free_bytes':owner.longterm_joint_report['ordinary_free_bytes']}
    meter.observe=observe
    return meter


def lt_budget_facts(exc): return getattr(exc,'longterm_budget',None)


def sharing_state(base):
    path = base/SHARING
    if not os.path.lexists(path):
        return {'schema': SHARING_SCHEMA, 'enabled': False, 'phase': 'ready', 'files': {}}
    dev = plain_path(base).stat().st_dev
    sharing_directory(base, dev)
    st = plain_path(path, SHARING_OWNER).stat()
    need(stat.S_ISREG(st.st_mode) and st.st_dev == dev and st.st_gid == GID and stat.S_IMODE(st.st_mode) == 0o640
         and st.st_nlink == 1, 'SHARING_RECORD_BOUNDARY')
    value = read(path, SHARING_OWNER)
    need(type(value) is dict and set(value) == {'schema', 'enabled', 'phase', 'files'}
         and value['schema'] == SHARING_SCHEMA and type(value['enabled']) is bool
         and value['phase'] in ('ready', 'merge', 'split')
         and type(value['files']) is dict, 'SHARING_RECORD')
    return value


def save_sharing(base, state):
    path = base/SHARING
    pending = path.with_suffix('.json.next')
    need(os.geteuid() == 0, 'SHARING_ROOT')
    dev = plain_path(base).stat().st_dev
    sharing_directory(base, dev)
    if os.path.lexists(pending):
        s = plain_path(pending, SHARING_OWNER).stat()
        # Only a root-owned, private write that never became the active record.
        need(stat.S_ISREG(s.st_mode) and s.st_dev == dev and s.st_nlink == 1
             and not s.st_mode & 0o027, 'SHARING_RECORD_TEMP')
        pending.unlink()
    raw = canonical(state)
    need(len(raw) <= json_limit(path), 'SHARING_RECORD_SIZE')
    fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as f:
        os.fchown(f.fileno(), SHARING_OWNER, GID)
        os.fchmod(f.fileno(), 0o640)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(pending, path)
    sync_dir(base)


def sharing_directory(path, dev):
    s = path.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_dev == dev and s.st_uid == SHARING_OWNER
         and s.st_gid == GID and stat.S_IMODE(s.st_mode) in (0o750, 0o700), 'SHARING_DIRECTORY_BOUNDARY')


def sharing_name(base, rel):
    p = Path(rel)
    parts = p.parts
    need(len(parts) >= 2 and not p.is_absolute() and str(p) == rel and '..' not in parts
         and re.fullmatch(r'[0-9a-f-]{36}-(activate|rollback)', parts[0]), 'SHARING_PATH')
    if base == SQL_ROOT:
        need(parts[1:] == ('app.db',), 'SHARING_SQLITE_PATH')
    else:
        need(base == FULL_ROOT and parts[1] == 'point' and len(parts) > 2
             and full_payload(str(Path(*parts[2:]))), 'SHARING_FULL_PATH')
    return parts[0]


def full_payload(rel):
    return rel not in ('manifest.json', 'meta.json') and not rel.endswith(SQLITE_SIDECARS)


def sqlite_quiet(path):
    for suffix in SQLITE_SIDECARS:
        sidecar = path.with_name(path.name+suffix)
        if os.path.lexists(sidecar):
            st = sidecar.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size:
                return False
    return True


def sharing_stat(path, dev, modes=(0o440, 0o640)):
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_dev == dev and s.st_uid == SHARING_OWNER
         and s.st_gid == GID and stat.S_IMODE(s.st_mode) in modes, 'SHARING_FILE_BOUNDARY')
    return s


def inode_id(s):
    return [s.st_dev, s.st_ino]


def sharing_stamp(s):
    return (*inode_id(s), s.st_mode, s.st_uid, s.st_gid, s.st_size,
            s.st_nlink, s.st_mtime_ns, s.st_ctime_ns)


def sharing_content(path, expected):
    h = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        need(sharing_stamp(os.fstat(f.fileno())) == sharing_stamp(expected), 'SHARING_FILE_CHANGED')
        for data in iter(lambda: f.read(M), b''):
            h.update(data)
        need(sharing_stamp(os.fstat(f.fileno())) == sharing_stamp(path.lstat())
             == sharing_stamp(expected), 'SHARING_FILE_CHANGED')
    return {'sha256': h.hexdigest(), 'bytes': expected.st_size}


class BackupSharing:
    def __init__(self, base, state=None, transition=False):
        self.base = base
        self.state = sharing_state(base) if state is None else state
        need(transition or self.state['phase'] == 'ready', 'SHARING_MAINTENANCE_PENDING')
        self.rows = self.state['files']
        self.dev = plain_path(base).stat().st_dev if self.rows else None
        self.stats = {}
        self.content = {}
        self.directories = set()
        identities = Counter()
        for rel, row in self.rows.items():
            s = self.stat(rel)
            need(set(row) == {'old', 'live', 'content', 'snapshotReceiptSha256'}
                 and (row['old'] == row['live'] or transition)
                 and inode_id(s) in (row['old'], row['live'])
                 and row['content']['bytes'] == s.st_size, 'SHARING_INODE_CHANGED')
            self.stats[rel] = s
            identities[tuple(inode_id(s))] += 1
        for s in self.stats.values():
            count = identities[tuple(inode_id(s))]
            need(s.st_nlink == count and (count == 1 or stat.S_IMODE(s.st_mode) == 0o440),
                 'SHARING_LINK_SCOPE')
        self.identities = identities

    def stat(self, rel):
        sharing_name(self.base, rel)
        p = self.base/rel
        for parent in p.parents:
            if parent in self.directories:
                break
            sharing_directory(parent, self.dev)
            self.directories.add(parent)
            if parent == self.base:
                break
        return sharing_stat(p, self.dev)

    def checked_content(self, rel):
        s = self.stats[rel]
        stamp = sharing_stamp(s)
        if stamp not in self.content:
            self.content[stamp] = sharing_content(self.base/rel, s)
        need(self.content[stamp] == self.rows[rel]['content'], 'SHARING_CONTENT_CHANGED')
        return self.content[stamp]


def verify_registered_snapshot(path, receipt, shares=None):
    base = SQL_ROOT
    if not os.path.lexists(base/SHARING):
        need(receipt['file'] == file_pin(path), 'SNAPSHOT_CHANGED')
        return
    shares = BackupSharing(base) if shares is None else shares
    rel = str(path.relative_to(base))
    if rel not in shares.rows:
        need(receipt['file'] == file_pin(path), 'SNAPSHOT_CHANGED')
        return
    need(sqlite_quiet(path) and digest(receipt) == shares.rows[rel]['snapshotReceiptSha256']
         and {k: receipt['file'][k] for k in ('sha256', 'bytes')} == shares.checked_content(rel),
         'SNAPSHOT_CHANGED')


def backup_manifest(base, root, shares=None):
    if shares is None and not os.path.lexists(base/SHARING):
        return tree_manifest(root)
    shares = BackupSharing(base) if shares is None else shares
    rows = {}
    for p in sorted(plain_path(root).rglob('*')):
        need(not p.is_symlink(), 'FULL_SYMLINK')
        if p.is_file():
            rel = str(p.relative_to(base))
            pin = shares.checked_content(rel) if rel in shares.rows else file_pin(p)
            rows[str(p.relative_to(root))] = {k: v for k,v in pin.items() if k != 'ino'}
    return rows


def audit_preswitch_snapshot(base, output, entry, tx, plan, result, journal, journal_path):
    """Verify the retained SQLite point from the root-attested pre-switch exit."""
    rid = entry['requestId']
    expected = plan['expectedCurrent']
    action = entry['action']
    binding = journal['binding']
    need(base == SQL_ROOT and action == 'activate' and entry.get('failedBeforeSwitch') is True
         and entry.get('fullRecoveryPointCreated') is False and entry['releases'] == [expected]
         and result['status'] == 'failed' and result.get('supervisorVerified') is True
         and result.get('reservationSettled') is False and 'protectionProof' not in result
         and result.get('unit') == f'bili-release-{rid}-{action}.service'
         and journal['phase'] == 'prepared' and 'snapshot' not in journal and 'full' not in journal
         and binding['old'] == expected and binding['new'] == plan['releaseId']
         and binding['protection']['mode'] == 'full', 'SHARING_FAILED_POINT_SCOPE')
    failed_path = tx/(action+'.failed-closeout.json')
    audit_path = tx/(action+'.pre-switch-exit.json')
    need(os.path.lexists(failed_path) and os.path.lexists(audit_path), 'SHARING_FAILED_CLOSEOUT_MISSING')
    failed = read(failed_path, 0)
    audit = read(audit_path, 0)
    need(type(failed) is dict and type(audit) is dict, 'SHARING_FAILED_CLOSEOUT_CHANGED')
    original_sha = file_pin(tx/(action+'.result.json'))['sha256']
    need(failed['schema'] == 'bili-failed-publication-closeout/v2'
         and failed['status'] == 'failed' and failed['supervisorVerified'] is True
         and failed['publicationClosed'] is True and failed['requestId'] == rid
         and failed['originalFailedSha256'] == original_sha
         and failed['planSha256'] == plan['planSha256']
         and all(failed[field] == result[field] for field in
                 ('manifestSha256','releaseId','expectedCurrent','unit','invocationId','bootId')),
         'SHARING_FAILED_CLOSEOUT_CHANGED')
    ledger = failed['rootSettlement']
    before, after = ledger['ledgerBefore'], ledger['ledgerAfter']
    reservation = before.get('active')
    need(type(reservation) is dict and after['active'] is None and before['revision'] == ledger['priorRevision'] == after['revision']-1
         and before['schema'] == after['schema'] == 'bili-release-reservation/v1'
         and before['controlHeldBytes'] == after['controlHeldBytes']
         and reservation['requestId'] == rid and reservation['action'] == action
         and reservation['planSha256'] == plan['planSha256']
         and reservation.get('phase') in ('admitted','running','unknown')
         and reservation['unit'] == result['unit'] and reservation['bootId'] == result['bootId'],
         'SHARING_FAILED_SETTLEMENT_CHANGED')
    need(audit['schema'] == 'bili-pre-switch-failure-exit/v1' and audit['status'] == 'verified'
         and audit['requestId'] == rid and audit['phase'] == 'prepared'
         and audit['originalFailedSha256'] == original_sha
         and audit['journalSha256'] == file_pin(journal_path)['sha256']
         and audit['currentUnswitched'] == expected and audit['fullRecoveryPointCreated'] is False
         and audit['candidateTree'] == journal['newTree']
         and audit['candidatePath'] == str(RR/'releases'/plan['releaseId'])
         and audit['candidateRetainedByRequest'] is False, 'SHARING_FAILED_EXIT_CHANGED')
    db, receipt_path = output/'app.db', output/'app.json'
    snapshot = read(receipt_path, 0)
    proof = failed['protectionProof']
    need(proof['mode'] == 'full' and proof['action'] == action and proof['planSha256'] == plan['planSha256']
         and proof['exitStage'] == 'prepared-before-full-checkpoint'
         and proof['currentNeverSwitched'] is True and proof['fullRecoveryPointCreated'] is False
         and proof['failureExitAuditSha256'] == digest(audit)
         and proof['snapshotSha256'] == snapshot['file']['sha256']
         and audit['sqliteSnapshot'] == snapshot['file']
         and snapshot['schema'] == 'bili-pre-release-sqlite/v2' and snapshot['integrity'] == 'ok'
         and snapshot['binding'] == binding, 'SHARING_FAILED_SNAPSHOT_PROOF')
    dev = plain_path(base).stat().st_dev
    sharing_directory(output, dev)
    for path in (db, receipt_path):
        sharing_stat(path, dev)
    need({p.name for p in output.iterdir()} == {'app.db','app.json'} and sqlite_quiet(db),
         'SHARING_FAILED_SNAPSHOT_LAYOUT')
    pins = {'app.db':file_pin(db), 'app.json':file_pin(receipt_path)}
    need(pins['app.db'] == snapshot['file']
         and {name:{k:v for k,v in pin.items() if k != 'ino'} for name,pin in pins.items()} == entry['files'],
         'SHARING_FAILED_SNAPSHOT_CHANGED')
    integrity(db)


def qualified_files(base, keep, independent=None):
    """Read the settled register and bind eligible payloads to the original receipts."""
    entries = read(base/'registry.json', 0)['entries']
    need(len(entries) <= keep and all(e.get('settled') is True for e in entries.values()),
         'SHARING_REGISTRY_UNSETTLED')
    need(all(not p.is_dir() or p.name in entries or p.name == SHARING_SPLIT
             for p in base.iterdir()), 'SHARING_UNSETTLED_OUTPUT')
    for key, entry in sorted(entries.items()):
        if entry.get('legacy'):
            continue
        rid, action = entry['requestId'], entry['action']
        need(str(uuid.UUID(rid)) == rid and action in ('activate', 'rollback')
             and key == rid + '-' + action and entry['path'] == str(base/key), 'SHARING_ENTRY')
        output = base/key
        tx = ROOT/'transactions'/rid
        plan = read(tx/'plan.json', 0)
        result = read(tx/(action+'.result.json'), 0)
        journal_path = STATE/rid/('protection-'+action+'.json')
        journal = read(journal_path)
        binding = journal['binding']
        need(plan.get('schema') == SCHEMA and plan['requestId'] == rid
             and plan['planSha256'] == binding['planSha256']
             and plan['protection'] == binding['protection']
             and all(plan[field] == result[field] for field in ('manifestSha256','releaseId','expectedCurrent'))
             and result['requestId'] == binding['requestId'] == rid
             and result['action'] == binding['action'] == action
             and journal['schema'] == 'bili-code-binding/v2', 'SHARING_TERMINAL_BINDING')
        if result['status'] == 'failed':
            audit_preswitch_snapshot(base, output, entry, tx, plan, result, journal, journal_path)
            if independent is not None:
                independent.add(key)
            continue
        proof = result.get('protectionProof')
        need(type(proof) is dict and type(journal.get('snapshot')) is dict, 'SHARING_TERMINAL_PROOF')
        snapshot = journal['snapshot']
        need(not entry.get('failedBeforeSwitch') and entry['releases'] == [plan['expectedCurrent'], plan['releaseId']]
             and proof['planSha256'] == plan['planSha256'] and proof['action'] == action
             and result['status'] == {'activate': 'activated', 'rollback': 'rolled_back'}[action]
             and result['supervisorVerified'] is True and result['reservationSettled'] is True
             and result['rootSettlement']['ledgerAfter']['active'] is None
             and journal['phase'] == 'committed'
             and proof['journalSha256'] == digest(journal)
             and proof['snapshotSha256'] == snapshot['file']['sha256']
             and snapshot['schema'] == 'bili-pre-release-sqlite/v2' and snapshot['integrity'] == 'ok'
             and snapshot['binding'] == binding, 'SHARING_TERMINAL_PROOF')
        if base == SQL_ROOT:
            receipt = read(output/'app.json', 0)
            file = {k: snapshot['file'][k] for k in ('sha256', 'bytes')}
            need(receipt == snapshot and entry['files']['app.db'] == file, 'SHARING_SQLITE_RECEIPT')
            need(sqlite_quiet(output/'app.db'), 'SHARING_SQLITE_SIDECAR')
            yield key+'/app.db', file, digest(snapshot), snapshot['file']['ino']
        else:
            complete = read(output/'complete.json', 0)
            need(complete == journal['full'] and complete['schema'] == 'bili-release-full/v2'
                 and complete['binding'] == binding and binding['protection']['mode'] == 'full'
                 and complete['files'] == {rel[6:]:v for rel,v in entry['files'].items()
                                           if rel.startswith('point/')}, 'SHARING_FULL_RECEIPT')
            for rel, pin in complete['files'].items():
                if full_payload(rel) and (not rel.endswith('.db') or sqlite_quiet(output/'point'/rel)):
                    yield key+'/point/'+rel, pin, None, None


def sharing_plan(base, keep, state):
    shares = BackupSharing(base, state)
    shares.dev = plain_path(base).stat().st_dev
    eligible = {}
    groups = defaultdict(list)
    for rel, pin, receipt, old_ino in qualified_files(base, keep):
        sharing_name(base, rel)
        if rel in shares.rows:
            need(pin == shares.rows[rel]['content'] and receipt == shares.rows[rel]['snapshotReceiptSha256'],
                 'SHARING_REGISTER_CHANGED')
        eligible[rel] = (pin, receipt, old_ino)
        if pin['bytes']:
            groups[(pin['sha256'], pin['bytes'])].append(rel)
    need(set(shares.rows) <= set(eligible), 'SHARING_UNREGISTERED_FILE')
    rows = shares.rows.copy()
    for group in groups.values():
        if len(group) < 2:
            continue
        if all(rel in shares.stats for rel in group) and len({tuple(inode_id(shares.stats[rel]))
                                                              for rel in group}) == 1:
            continue
        for rel in group:
            pin, receipt, original_ino = eligible[rel]
            if rel in shares.rows:
                shares.checked_content(rel)
            else:
                s = shares.stat(rel)
                need(s.st_nlink == 1 and (original_ino is None or s.st_ino == original_ino),
                     'SHARING_SOURCE_CHANGED')
                actual = sharing_content(base/rel, s)
                need(actual == pin, 'SHARING_SOURCE_CHANGED')
                shares.content[sharing_stamp(s)] = actual
                if base == SQL_ROOT:
                    integrity(base/rel)
                shares.stats[rel] = s
        # Prefer an existing shared inode. This keeps later migration work bounded.
        source = max(group, key=lambda rel: shares.stats[rel].st_nlink)
        live = inode_id(shares.stats[source])
        for rel in group:
            pin, receipt, _ = eligible[rel]
            rows[rel] = {'old': inode_id(shares.stats[rel]), 'live': live, 'content': pin,
                         'snapshotReceiptSha256': receipt}
    return rows, shares.content


def forget_sharing(base, key):
    state = sharing_state(base)
    need(state['phase'] == 'ready', 'SHARING_MAINTENANCE_PENDING')
    files = {rel: row for rel, row in state['files'].items() if Path(rel).parts[0] != key}
    if files != state['files']:
        save_sharing(base, {**state, 'files': files})


def finish_sharing(base, state, checked=None):
    mode = state['phase']
    stage = base/SHARING_STAGE
    split = base/SHARING_SPLIT
    dev = base.stat().st_dev
    if os.path.lexists(stage):
        s = sharing_stat(stage, dev, (0o440,))
        need(mode == 'merge' and any(inode_id(s) == row['live'] for row in state['files'].values()),
             'SHARING_STAGE_CHANGED')
        stage.unlink()
        sync_dir(base)
    shares = BackupSharing(base, state, transition=True)
    sources = {tuple(inode_id(s)):base/rel for rel,s in shares.stats.items()
               if inode_id(s) == shares.rows[rel]['live']}
    shares.content.update(checked or {})
    moving = {inode for row in shares.rows.values() if row['old'] != row['live']
              for inode in (tuple(row['old']), tuple(row['live']))}
    for rel, st in shares.stats.items():
        if tuple(inode_id(st)) in moving:
            shares.checked_content(rel)
    if mode == 'merge':
        for inode, source in sources.items():
            if inode not in moving:
                continue
            if stat.S_IMODE(source.stat().st_mode) != 0o440:
                source.chmod(0o440)
                with source.open('rb') as f:
                    os.fsync(f.fileno())
    result = {'changed': 0, 'bytes': 0}
    for rel, row in shares.rows.items():
        dst = base/rel
        if inode_id(shares.stats[rel]) == row['live']:
            continue
        if mode == 'merge':
            source = sources[tuple(row['live'])]
            need(stat.S_IMODE(source.stat().st_mode) == 0o440, 'SHARING_SOURCE_NOT_SEALED')
            os.link(source, stage, follow_symlinks=False)
        else:
            sharing_directory(split, dev)
            stage = split/str(row['live'][1])
            s = sharing_stat(stage, dev, (0o440,))
            need(inode_id(s) == row['live'] and s.st_nlink == 1
                 and sharing_content(stage, s) == row['content'], 'SHARING_SPLIT_CHANGED')
        os.replace(stage, dst)
        sync_dir(dst.parent)
        sync_dir(stage.parent)
        result['changed'] += 1
        result['bytes'] += row['content']['bytes']
    # Retire staging before publishing the ready state. A resumed split can finish
    # after this rmdir by recognizing that its copies are already in place.
    if mode == 'split' and os.path.lexists(split):
        split.rmdir()
        sync_dir(base)
    stable = {rel:{**row, 'old':row['live']} for rel,row in state['files'].items()}
    final = {**state, 'phase': 'ready', 'files': stable}
    BackupSharing(base, final)
    if mode == 'split':
        remaining = {}
        if base == SQL_ROOT:
            for rel,row in stable.items():
                receipt = read((base/rel).with_suffix('.json'), 0)
                need(digest(receipt) == row['snapshotReceiptSha256'], 'SHARING_SQLITE_RECEIPT')
                if receipt['file']['ino'] != row['live'][1]:
                    remaining[rel] = row
        final['files'] = remaining
    save_sharing(base, final)
    return result


def merge_sharing(base, keep, dry_run=False):
    state = sharing_state(base)
    if state['phase'] == 'merge' and not dry_run:
        return finish_sharing(base, state)
    need(state['phase'] == 'ready' and not os.path.lexists(base/SHARING_SPLIT), 'SHARING_MAINTENANCE_PENDING')
    rows, checked = sharing_plan(base, keep, state)
    changes = [row for row in rows.values() if row['old'] != row['live']]
    result = {'changed': len(changes), 'bytes': sum(row['content']['bytes'] for row in changes)}
    if dry_run:
        return result
    if changes:
        state = {**state, 'enabled': True, 'phase': 'merge', 'files': rows}
        save_sharing(base, state)
        return finish_sharing(base, state, checked)
    if not state['enabled']:
        save_sharing(base, {**state, 'enabled': True})
    return result


def split_sharing(base):
    state = sharing_state(base)
    if state['phase'] == 'split':
        # Reopen a completed copy plan, never re-copy or trust an unrecorded inode.
        return finish_sharing(base, state)
    shares = BackupSharing(base, state)
    split = base/SHARING_SPLIT
    if os.path.lexists(split):
        # Interrupted before the plan: no visible backup was touched.
        s = split.lstat()
        dev = base.stat().st_dev
        need(stat.S_ISDIR(s.st_mode) and s.st_dev == dev and s.st_uid == SHARING_OWNER
             and s.st_gid in (GID, os.getegid()) and stat.S_IMODE(s.st_mode) == 0o700,
             'SHARING_SPLIT_STAGE')
        for staged in split.iterdir():
            s = staged.lstat()
            need(stat.S_ISREG(s.st_mode) and s.st_dev == dev and s.st_uid == SHARING_OWNER
                 and s.st_gid in (GID, os.getegid()) and stat.S_IMODE(s.st_mode) in (0o600, 0o440)
                 and s.st_nlink == 1 and (staged.name == 'copying' or staged.name == str(s.st_ino)),
                 'SHARING_SPLIT_STAGE')
            staged.unlink()
        split.rmdir()
        sync_dir(base)
    if not shares.rows:
        if state['enabled']:
            save_sharing(base, {**state, 'enabled':False})
        return {'changed':0, 'bytes':0}
    seen = set()
    materialize = []
    for rel, s in shares.stats.items():
        shares.checked_content(rel)
        inode = tuple(inode_id(s))
        if inode in seen:
            materialize.append(rel)
        seen.add(inode)
    required = sum(shares.rows[rel]['content']['bytes'] for rel in materialize)
    if required:
        required += json_limit(base/SHARING)
        free = os.statvfs(base)
        need(free.f_bavail*free.f_frsize - required >= 1024*M, 'REAL_DISK_FREE_FLOOR')
    if materialize:
        split.mkdir(mode=0o700)
        os.chown(split, SHARING_OWNER, GID)
        sync_dir(base)
    rows = shares.rows.copy()
    for rel in materialize:
        copy = split/'copying'
        fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as out, (base/rel).open('rb') as src:
            os.fchown(out.fileno(), SHARING_OWNER, GID)
            shutil.copyfileobj(src, out, M)
            os.fchmod(out.fileno(), 0o440)
            out.flush()
            os.fsync(out.fileno())
        s = sharing_stat(copy, shares.dev, (0o440,))
        need(sharing_content(copy, s) == rows[rel]['content'], 'SHARING_SPLIT_CHANGED')
        copy.rename(split/str(s.st_ino))
        rows[rel] = {**rows[rel], 'live':inode_id(s)}
    if materialize:
        sync_dir(split)
    state = {**state, 'enabled': False, 'phase': 'split', 'files': rows}
    save_sharing(base, state)
    return finish_sharing(base, state)


def audit_sharing(base, keep):
    shares = BackupSharing(base)
    entries = read(base/'registry.json', 0)['entries']
    independent = set()
    eligible = set()
    for rel, pin, receipt_hash, _ in qualified_files(base, keep, independent):
        need(rel not in shares.rows or shares.rows[rel]['content'] == pin
             and shares.rows[rel]['snapshotReceiptSha256'] == receipt_hash, 'SHARING_REGISTER_CHANGED')
        eligible.add(rel)
    need(set(shares.rows) <= eligible, 'SHARING_UNREGISTERED_FILE')
    for key, entry in entries.items():
        if key in independent:
            continue  # The strict pre-switch audit has already validated this point.
        p = plain_path(entry['path'])
        if entry.get('legacy'):
            need(file_pin(p) == entry['pin'], 'RETENTION_FILE_CHANGED')
        else:
            need(backup_manifest(base, p, shares) == entry['files'], 'SHARING_REGISTER_CHANGED')
            if base == SQL_ROOT:
                receipt = read(p/'app.json', 0)
                verify_registered_snapshot(p/'app.db', receipt, shares)
                integrity(p/'app.db')
            else:
                integrity(p/'point/app.db')
                integrity(p/'point/llm_calls.db')
    return {'points':len(entries), 'eligibleFiles':len(eligible), 'sharingEnabled':shares.state['enabled'],
            'trackedFiles':len(shares.rows), 'independentPreswitchSQLitePoints':len(independent)}


def sharing_admin(operation):
    need(os.geteuid() == 0 and operation in ('audit','plan','merge','disable','split','resume-retention'), 'SHARING_ADMIN')
    with ExitStack() as locks:
        for lock in (ROOT/'dispatcher.lock', STATE/'serial.lock'):
            fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
            locks.callback(os.close, fd)
            s = os.fstat(fd)
            need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not s.st_mode & 0o002,
                 'SHARING_LOCK_BOUNDARY')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locks.enter_context(repository_lock(None))
        need(lt_publication_reservation()['active'] is None, 'SHARING_PUBLICATION_BUSY')
        if operation == 'resume-retention':
            return finalize_retention()
        need(all(not os.path.lexists(base/SHARING_RETIRED) for base in (SQL_ROOT,FULL_ROOT)),
             'SHARING_RETIREMENT_STAGE')
        if operation == 'audit':
            return {base.name:audit_sharing(base, keep) for base,keep in ((SQL_ROOT,5),(FULL_ROOT,2))}
        if operation == 'disable':
            bases = (SQL_ROOT, FULL_ROOT)
            states = [sharing_state(base) for base in bases]
            need(all(state['phase'] == 'ready' for state in states), 'SHARING_MAINTENANCE_PENDING')
            for base,state in zip(bases,states):
                if state['enabled']:
                    save_sharing(base, {**state, 'enabled':False})
            return {base.name:{'enabled':False} for base in bases}
        if operation == 'split':
            return {base.name:split_sharing(base) for base in (SQL_ROOT,FULL_ROOT)}
        return {base.name:merge_sharing(base, keep, dry_run=(operation == 'plan'))
                for base, keep in ((SQL_ROOT,5),(FULL_ROOT,2))}


def cli():
    if len(sys.argv) == 3 and sys.argv[1] == '--backup-sharing':
        print(json.dumps(sharing_admin(sys.argv[2]), sort_keys=True))
        return
    ap=argparse.ArgumentParser();ap.add_argument('request');ap.add_argument('action',choices=['activate','rollback']);ap.add_argument('operation',choices=['prepare','activate','commit','rollback'])
    a=ap.parse_args();need(str(uuid.UUID(a.request))==a.request,'PROTECTION_REQUEST')
    q=read(ROOT/'requests'/(a.request+'.json'),0)
    check_plan(q);need(q['requestId']==a.request and q['action']==a.action,'PROTECTION_ACTIVE_REQUEST')
    summary=read(ROOT/'transactions'/a.request/'plan.json',0)
    need(summary['planSha256']==plan_sha(q),'PROTECTION_FROZEN_PLAN')
    active=lt_publication_reservation()['active']
    need(active and active['requestId']==a.request and active['planSha256']==plan_sha(q) and active['action']==a.action,'PROTECTION_RESERVATION')
    with repository_lock(None):
        result=prepare(q,a.action) if a.operation=='prepare' else binding_action(q,a.action,a.operation)
    print(json.dumps({'phase':result['phase'],'requestId':a.request,'action':a.action}))


if __name__=='__main__':cli()
