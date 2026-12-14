#!/usr/bin/env python3
"""Fixed v2 publication protection. No Restic imports, commands or legacy writes.

Operational paths are fixed or read from root-owned policy. This module is also
imported by the pinned root and worker; the compatibility names at the bottom
only implement the existing ledger/free-space interface, not a backup engine.
"""
import argparse
from contextlib import contextmanager, closing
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
        need(r['binding'] == binding and r['file'] == file_pin(target), 'SNAPSHOT_BINDING_CHANGED')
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
    need(s['file'] == file_pin(p), 'SNAPSHOT_CHANGED')
    need(read(p.with_suffix('.json')) == s, 'SNAPSHOT_RECEIPT_CHANGED')
    need(s['binding'] == record['binding'] and s['integrity'] == 'ok', 'SNAPSHOT_WRONG_REQUEST')
    if q['protection']['mode'] == 'full':
        full = action_root(q, action, 'full')
        need(tree_manifest(full / 'point') == record['full']['files'], 'FULL_FILES_CHANGED')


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
        need(r['binding'] == identity(q, action) and r['files'] == tree_manifest(base/'point'), 'FULL_REPLAY_CHANGED')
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
        protected_entries(base);result[base.name]=rotate(base,keep)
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
                if not os.path.lexists(e['path']):_finish_retirement(base,registry,key,e)
    candidates=rotation_plan(registry['entries'],keep)
    # All candidates checked before first deletion. Legacy imported single files
    # have a distinct flag and never authorize deleting their parent directory.
    for key in candidates:
        e=registry['entries'][key];p=plain_path(e['path'])
        if e.get('legacy'):
            need(base==SQL_ROOT and p.name.startswith('app-pre-') and p.suffix=='.db' and p.parent.parent==LEGACY_ROOT and p.parent.name.startswith('bili-db-pre-release-'), 'LEGACY_SNAPSHOT_BOUNDARY')
            need(file_pin(p)==e['pin'], 'RETENTION_FILE_CHANGED')
        else:
            need(p.parent==base and p.name==key and tree_manifest(p)==e['files'], 'RETENTION_TREE_CHANGED')
    for key in candidates:
        e=registry['entries'][key];p=Path(e['path'])
        atomic(base/'retirement.json',{'entry':key,'before':e,'phase':'checked'})
        if e.get('legacy'):p.unlink()
        else:shutil.rmtree(p)
        _finish_retirement(base,registry,key,e)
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


def cli():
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
