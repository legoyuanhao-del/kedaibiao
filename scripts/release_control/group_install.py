#!/usr/bin/env python3
"""Administrator-only, CAS adoption of the finite v2 control group.

Not reachable from the project SSH gateway. No business data or Restic writes.
Caller holds no locks; this module takes dispatcher then worker serial, in order.
"""
import ast,base64,fcntl,hashlib,json,os,re,stat,uuid
from contextlib import contextmanager
from pathlib import Path

CONTROL=Path('/var/lib/bili-release-channel')
INSTALL=Path('/usr/local/libexec/bili-release-channel')
RR=Path('/home/ubuntu/bili-learning-hub-releases')
BACKUP_ROOTS=tuple(Path('/var/backups')/name for name in ('bili-db-pre-release-v2','bili-release-full-v2'))
SHARING_SCHEMA='bili-release-backup-sharing/v1'
TARGETS={'root_entry.py':INSTALL/'root_entry.py','release_channel.py':INSTALL/'release_channel.py',
         'release_protection.py':INSTALL/'release_protection.py','release_remote_v2.sh':INSTALL/'release_remote_v2.sh',
         'policy.json':CONTROL/'policy.json','full-operations-pins.json':CONTROL/'full-operations-pins.json'}

def need(value,code):
    if not value:raise RuntimeError(code)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def regular(p):
    for q in (p,*p.parents):
        if os.path.lexists(q):need(not q.is_symlink(),'INSTALL_SYMLINK')
    s=p.stat();need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==0 and not s.st_mode&0o022,'INSTALL_FILE_BOUNDARY')
    return p.read_bytes()
def atomic(p,raw,mode=0o640):
    temp=p.with_name(p.name+'.adoption-next')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,'wb') as f:
        os.fchown(f.fileno(),0,1001);os.fchmod(f.fileno(),mode);f.write(raw);f.flush();os.fsync(f.fileno())
    os.replace(temp,p)
    fd=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
@contextmanager
def locked():
    fds=[]
    try:
        for p in (CONTROL/'dispatcher.lock',RR/'.release-channel/serial.lock'):
            fd=os.open(p,os.O_RDWR|os.O_NOFOLLOW);fds.append(fd);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        for fd in reversed(fds):os.close(fd)
def snapshot():
    out={}
    for name,p in TARGETS.items():
        if os.path.lexists(p):
            raw=regular(p);s=p.stat();out[name]={'sha256':sha(raw),'data':base64.b64encode(raw).decode(),'mode':stat.S_IMODE(s.st_mode)}
        else:out[name]=None
    return out
def check_idle(expected):
    need((RR/'current').is_symlink() and (RR/'current').resolve(strict=True).name==expected,'INSTALL_CURRENT_CHANGED')
    ledger=json.loads(regular(CONTROL/'reservation.json'));need(ledger['active'] is None,'INSTALL_ACTIVE_REQUEST')
def verify_group(files):
    need(set(files)==set(TARGETS),'INSTALL_FILE_SET')
    raw={k:base64.b64decode(v['data'],validate=True) for k,v in files.items()}
    for k,v in files.items():
        need(sha(raw[k])==v['sha256'] and len(raw[k])<1024*1024,'INSTALL_PAYLOAD_SHA')
        if k.endswith('.py'):ast.parse(raw[k])
        if k.endswith('.json'):json.loads(raw[k])
    need(("WORKER_SHA='"+sha(raw['release_channel.py'])+"'").encode() in raw['root_entry.py'],'INSTALL_WORKER_PIN')
    need(("PROTECTION_SHA='"+sha(raw['release_protection.py'])+"'").encode() in raw['release_channel.py'],'INSTALL_HELPER_PIN')
    need(("V2_REMOTE_SHA='"+sha(raw['release_remote_v2.sh'])+"'").encode() in raw['release_channel.py'],'INSTALL_SHELL_PIN')
    return raw
def verify_backup_reader(files):
    marker = "SHARING_READER = '" + SHARING_SCHEMA + "'"
    for base in BACKUP_ROOTS:
        for stage in ('.deduplication-file','.deduplication-split','.deduplication-retiring'):
            need(not os.path.lexists(base/stage), 'INSTALL_SHARED_BACKUPS_PENDING')
        p = base/'deduplication.json'
        if not os.path.lexists(p):
            continue
        need(p.lstat().st_size <= 16*1024**2, 'INSTALL_SHARED_BACKUPS_LIMIT')
        state = json.loads(regular(p))
        need(state['schema'] == SHARING_SCHEMA and state['phase'] == 'ready',
             'INSTALL_SHARED_BACKUPS_PENDING')
        if state['files']:
            helper = files['release_protection.py']
            need(helper is not None and marker.encode() in base64.b64decode(helper['data'], validate=True),
                 'INSTALL_SHARED_BACKUPS_READER')

def apply_files(files):
    # Root dispatcher goes last. Both dispatcher and worker locks stay held.
    order=[k for k in TARGETS if k!='root_entry.py']+['root_entry.py']
    for k in order:
        p=TARGETS[k];v=files[k]
        if v is None:
            if p.exists():p.unlink()
        else:atomic(p,base64.b64decode(v['data'],validate=True),v['mode'])
def adopt(request,expected,current_sha,files):
    need(os.geteuid()==0 and str(uuid.UUID(request))==request,'INSTALL_ROOT_REQUEST')
    verify_group(files)
    with locked():
        check_idle(expected);verify_backup_reader(files);before=snapshot()
        need({k:v['sha256'] if v else None for k,v in before.items()}==current_sha,'INSTALL_CAS_CHANGED')
        folder=CONTROL/'adoption-backups'/request
        folder.mkdir(mode=0o700,parents=True,exist_ok=False)
        record={'schema':'bili-control-adoption/v2','current':expected,'before':before,'after':files,'phase':'prepared'}
        atomic(folder/'group.json',json.dumps(record).encode(),0o600)
        try:apply_files(files)
        except BaseException:
            apply_files(before);raise
        need(snapshot()==files,'INSTALL_AFTER_CHANGED')
        record['phase']='adopted';atomic(folder/'group.json',json.dumps(record).encode(),0o600)
        return {'requestId':request,'phase':'adopted','files':{k:v['sha256'] for k,v in files.items()},'backup':str(folder)}
def restore(request):
    need(os.geteuid()==0 and str(uuid.UUID(request))==request,'INSTALL_ROOT_REQUEST')
    with locked():
        path=CONTROL/'adoption-backups'/request/'group.json';record=json.loads(regular(path));check_idle(record['current'])
        observed=snapshot()
        need(record['phase'] in ('adopted','prepared'),'INSTALL_RESTORE_PHASE')
        need(all(observed[k] in (record['before'][k],record['after'][k]) for k in TARGETS),'INSTALL_RESTORE_CHANGED')
        verify_backup_reader(record['before'])
        apply_files(record['before']);need(snapshot()==record['before'],'INSTALL_RESTORE_VERIFY')
        record['phase']='restored';atomic(path,json.dumps(record).encode(),0o600)
        return {'phase':'restored','requestId':request}
