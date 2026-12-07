#!/usr/bin/env python3
"""Fixed Bili release worker. The VPS-owned dispatcher supplies the bounded unit.

No SSH server, root launcher, backup engine or arbitrary command API lives here.
Only the installed policy and root-owned inbox select a reviewed source overlay.
"""
from __future__ import annotations
import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import UUID

SCHEMA='bili-release-channel/v1'
RECEIPT='bili-release-channel-receipt/v1'
RR=Path('/home/ubuntu/bili-learning-hub-releases')
ASSETS=RR/'shared/build-assets'
STATE=RR/'.release-channel'
INBOX=Path('/var/lib/bili-release-channel/requests')
POLICY=Path('/var/lib/bili-release-channel/policy.json')
HISTORY=Path('/var/lib/bili-release-channel/history.json')
INSTALLED=Path('/usr/local/libexec/bili-release-channel')
ENGINE=Path('/home/ubuntu/bili-learning-hub/scripts/restic_backup.py')
RETENTION=ENGINE.with_name('backup_retention.py')
BK=Path('/var/backups/bili-learning-hub')
CODE=Path('/var/backups/bili-learning-hub-code')
M=1024**2
PINS={'shared_build.py':'ad1c900f0701d689c7eb043e8b00c89e6a0f06e5053ba316dd186196c2fd18a5',
      'release_remote.sh':'6443dbeb4679b9a3afd8e2f4293ef5f9c6404446898485c5889ab4b2dedc1b43',
      'release_assets.py':'4862f3fe679a9dd2bd6c398c6215985ae8202e30c490e1580a3707fda35f7bb5'}
ENGINE_SHA='d370971e002a6787cd09c885b2a2e1a010774b10cd2b5f45ca2c900c214182d9'
RETENTION_SHA='6c66020c4a6b8a8d3386e3636eec2406d8b1977f19f22eb9d9fd00f689b1420f'
# Transport bounds protect the receiver, not a product-wide storage quota.
MAX_FILES=1024
MAX_FILE=8*M
MAX_SOURCE=16*M
MAX_WIRE=24*M
SOURCE_ROOTS=('server/app/','web/src/','web/public/','extension/')
SOURCE_FILES=frozenset(('requirements.txt','web/index.html','web/motion-embed.html','web/package.json','web/package-lock.json',
    'web/vite.config.js','scripts/export_component_motion_input.py','scripts/verify_static_migration.py'))
def source_path(n):
    if not isinstance(n,str) or not 1<=len(n)<=240 or not re.fullmatch(r'[A-Za-z0-9_./@+-]+',n):return False
    parts=n.split('/')
    if any(p in ('','.','..','node_modules','__pycache__','dist','.git') or p.startswith('.env') or p in ('.npmrc','id_rsa','id_ed25519') or p.endswith(('.pem','.key','.p12','.db','.sqlite','.sqlite3')) for p in parts):return False
    return n in SOURCE_FILES or n.startswith(SOURCE_ROOTS)
M4_VERIFIER_SHA='ccb0d2fc8c686552e89dd3ba81db62f0ab6f6bdd6d19e9387aee2ce2ac3d273b'
M4_REMOTE_SHA='17cdb7130cc5836c9893af6fc7667ef75cd0391638b4afde421214bb8a164f7e'
M4_SKIP=('web/public/component-motion/articles','web/public/component-motion/presentations','web/public/component-motion/standard-258','web/public/component-motion/pilot','web/public/component-motion/bindings.json','web/public/component-motion/manifest.json','web/public/component-motion/manifest-j28.json','web/public/component-motion/runtime/dynamic-player-bridge.js')
ACTIONS=('prepare-build','status','activate','rollback')
SKIP=('data','config','.venv','.git','.claude','graft','web/dist','web/node_modules','node_modules')
ENV={'PATH':'/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','HOME':'/home/ubuntu',
     'USER':'ubuntu','LOGNAME':'ubuntu','LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1'}

class Refused(RuntimeError):pass

def need(condition,code):
    if not condition:raise Refused(code)
def canonical(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def strict(raw):
    def pairs(items):
        d={}
        for k,v in items:
            need(k not in d,'DUPLICATE_JSON_KEY');d[k]=v
        return d
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:need(False,'NONFINITE_JSON'))
def ident(value):
    need(isinstance(value,str) and str(UUID(value))==value,'REQUEST_ID');return value
def release_id(value):
    need(isinstance(value,str) and re.fullmatch(r'release-[A-Za-z0-9][A-Za-z0-9._-]{0,119}',value),'RELEASE_ID');return value

def read_regular(path,limit=8*M,owner=None):
    path=Path(path)
    # Pin the complete parent chain; no symlink parent is an accepted read/write root.
    parent=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.absolute().parts[1:-1]:
            nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent);os.close(parent);parent=nxt
        fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
        try:
            before=os.fstat(fd)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_size<=limit,'REGULAR_FILE_BOUNDARY')
            if owner is not None:need(before.st_uid==owner and not before.st_mode&0o022,'FILE_OWNER')
            with os.fdopen(fd,'rb',closefd=False) as stream:raw=stream.read(limit+1)
            same=lambda s:(s.st_dev,s.st_ino,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
            need(len(raw)==before.st_size and same(before)==same(os.fstat(fd))==same(os.stat(path.name,dir_fd=parent,follow_symlinks=False)),'FILE_CHANGED')
            return raw
        finally:os.close(fd)
    finally:os.close(parent)

V2_SCHEMA='bili-release-channel/v2'
PROTECTION_SHA='9b0ef8d9377bded075b76e6a6971454a86b376b648ba944da2f92c33640b9a2a'
V2_REMOTE_SHA='84ac5c33a1754f97466650456031c28e223addcb3635ba2e0cc31bc1aa6660cf'
def protection_v2():
    return load_module('release_protection',INSTALLED/'release_protection.py',PROTECTION_SHA)

def validate_envelope(q):
    need(type(q) is dict,'REQUEST_FIELDS')
    expected={'schema','requestId','action','expectedCurrent','releaseId','files','manifestSha256'}
    if q.get('schema')==V2_SCHEMA:expected.add('protection')
    need(set(q)==expected,'REQUEST_FIELDS')
    if q.get('schema')==V2_SCHEMA:protection_v2().check_plan(q)
    need(q['schema'] in (SCHEMA,V2_SCHEMA) and q['action'] in ACTIONS,'REQUEST_SCHEMA')
    ident(q['requestId']);release_id(q['expectedCurrent']);release_id(q['releaseId'])
    need(q['expectedCurrent']!=q['releaseId'],'SAME_RELEASE')
    need(isinstance(q['manifestSha256'],str) and re.fullmatch('[0-9a-f]{64}',q['manifestSha256']),'MANIFEST_SHA')
    return q

def validate_plan(q):
    validate_envelope(q)
    files=q['files'];need(type(files) is list and 1<=len(files)<=MAX_FILES,'FILE_COUNT')
    seen=set();metadata=[];total=0
    for f in files:
        need(type(f) is dict and set(f)=={'path','oldSha256','sha256','bytes','dataBase64'},'FILE_FIELDS')
        n=f['path'];need(source_path(n) and n.casefold() not in seen,'PATH_NOT_APPROVED');seen.add(n.casefold())
        need(f['oldSha256'] is None or isinstance(f['oldSha256'],str) and re.fullmatch('[0-9a-f]{64}',f['oldSha256']),'OLD_SHA')
        need(type(f['bytes']) is int and 0<=f['bytes']<=MAX_FILE,'FILE_SIZE')
        raw=base64.b64decode(f['dataBase64'],validate=True)
        if f['sha256'] is None:
            need(f['bytes']==0 and raw==b'' and f['dataBase64']=='' and f['oldSha256'] is not None,'DELETE_CONTRACT')
            need(n.startswith(SOURCE_ROOTS),'DELETE_RUNTIME_FORBIDDEN')
        else:need(len(raw)==f['bytes'] and sha(raw)==f['sha256'],'NEW_SHA')
        total+=len(raw);need(total<=MAX_SOURCE,'SOURCE_LIMIT')
        metadata.append({k:f[k] for k in ('path','oldSha256','sha256','bytes')})
    need([f['path'] for f in files]==sorted(f['path'] for f in files),'PATH_ORDER')
    need(sha(canonical(metadata))==q['manifestSha256'],'MANIFEST_SHA')
    return q

def candidate_file_matches(root,f):
    path=root/f['path']
    if f['sha256'] is None:return not os.path.lexists(path)
    return sha(read_regular(path,MAX_FILE))==f['sha256']

def apply_overlay(target,files,check):
    for f in files:
        path=target/f['path'];parent=target
        for part in Path(f['path']).parts[:-1]:
            parent=parent/part
            if not os.path.lexists(parent):
                if f['sha256'] is None:break
                check(8192);parent.mkdir(mode=0o755)
            st=parent.lstat();need(stat.S_ISDIR(st.st_mode),'PATCH_PARENT')
        need(not path.is_symlink(),'PATCH_PARENT')
        if f['sha256'] is None:
            if path.exists():
                need(sha(read_regular(path,MAX_FILE))==f['oldSha256'],'DELETE_BASE_CHANGED');path.unlink()
        else:
            raw=base64.b64decode(f['dataBase64']);check(len(raw)+4096);path.write_bytes(raw)
        need(candidate_file_matches(target,f),'PATCH_CHANGED')

def load_policy():
    p=strict(read_regular(POLICY,16384,owner=0))
    expected={'schema','cachedAssetId','peakBytes','controlBytes','historySha256','directRollback','reservationSchema'}
    if p.get('schema')=='bili-release-channel-policy/v2':expected.add('releaseProtection')
    need(type(p) is dict and set(p)==expected,'POLICY_FIELDS')
    if 'releaseProtection' in p:protection_v2().policy()
    need(p['schema'] in ('bili-release-channel-policy/v1','bili-release-channel-policy/v2') and re.fullmatch('[0-9a-f]{64}',p['cachedAssetId']),'POLICY_IDENTITY')
    need(type(p['peakBytes']) is int and p['peakBytes']>=0,'POLICY_PEAK')
    need(type(p['controlBytes']) is int and 0<p['controlBytes']<=32*M,'POLICY_CONTROL')
    need(isinstance(p['historySha256'],str) and re.fullmatch('[0-9a-f]{64}',p['historySha256']),'HISTORY_PIN')
    need(p['reservationSchema']=='bili-release-reservation/v1','RESERVATION_SCHEMA')
    release_id(p['directRollback'])
    return p

def load_history(policy):
    raw=read_regular(HISTORY,16384,owner=0)
    need(sha(raw)==policy['historySha256'],'HISTORY_PIN')
    data=strict(raw);rows=data.get('releases') if type(data) is dict else None
    need(type(rows) is list and len(rows)<=20,'HISTORY_FORMAT')
    frozen={}
    for row in rows:
        need(type(row) is dict and set(row)=={'name','directory','symlink','ino'} and row['directory'] is True and row['symlink'] is False,'HISTORY_ENTRY')
        name=release_id(row['name']);need(name not in frozen and type(row['ino']) is int and row['ino']>0,'HISTORY_IDENTITY')
        frozen[name]=row['ino']
    aliases=data.get('compatibilityAliases',[])
    need(type(aliases) is list and len(aliases)<=20,'DATA_ALIAS_FORMAT')
    names=set();anchor=Path('/home/ubuntu/bili-learning-hub/data')
    for alias in aliases:
        need(type(alias) is dict and set(alias)=={'name','kind','dataTarget'},'DATA_ALIAS_FIELDS')
        name=alias['name'];need(name in frozen and name not in names and alias['kind']=='persistent-data-alias' and alias['dataTarget']==str(anchor),'DATA_ALIAS_BINDING');names.add(name)
        root=RR/'releases'/name;st=root.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,'DATA_ALIAS_OWNER')
        need({p.name for p in root.iterdir()}=={'data'} and (root/'data').is_symlink() and (root/'data').resolve(strict=True)==anchor and anchor.is_dir() and not anchor.is_symlink(),'DATA_ALIAS_LAYOUT')
    return frozen


def registered_releases():
    known={}
    for p in STATE.glob('*/release.json'):
        record=strict(read_regular(p,16384))
        need(type(record) is dict and set(record)=={'releaseId','ino'},'RELEASE_RECORD')
        name=release_id(record['releaseId']);inode=record['ino']
        need(inode is None or type(inode) is int and inode>0,'RELEASE_INODE')
        need(name not in known,'DUPLICATE_RELEASE_RECORD')
        known[name]=inode
    return known


def release_inventory(policy,prospective=None):
    """Slots only. Root total accounting is a required, not yet connected boundary."""
    frozen=load_history(policy);known=registered_releases();root=RR/'releases';root_stat=root.lstat()
    need(stat.S_ISDIR(root_stat.st_mode),'RELEASE_ROOT')
    observed={}
    for path in root.iterdir():
        st=path.lstat();need(stat.S_ISDIR(st.st_mode) and st.st_dev==root_stat.st_dev,'RELEASE_DIRECTORY')
        if path.name in frozen:need(st.st_ino==frozen[path.name],'FROZEN_HISTORY_REPLACED')
        else:need(path.name in known and known[path.name] is not None and st.st_ino==known[path.name],'UNKNOWN_RELEASE_DIRECTORY')
        observed[path.name]=st.st_ino
    aliases={v['name'] for v in strict(read_regular(HISTORY,16384,owner=0)).get('compatibilityAliases',[])}
    current=(RR/'current').resolve(strict=True)
    need(current.parent==root and current.name in observed and current.name not in aliases,'CURRENT_RELEASE_BOUNDARY')
    rollback=policy['directRollback'];need(rollback in observed and rollback not in aliases,'ROLLBACK_RELEASE_MISSING')
    managed={current.name,rollback}|((set(known)&set(observed))-aliases)
    if prospective is not None:
        release_id(prospective);need(prospective not in frozen and prospective not in known,'RELEASE_NAME_ALREADY_USED');managed.add(prospective)
    need(len(managed)<=5,'RELEASE_RETENTION_FULL')
    return {'managed':sorted(managed),'historical':sorted((set(observed)&set(frozen))-aliases),'compatibilityAliases':sorted(aliases&set(observed)),'current':current.name,'directRollback':rollback}


def target_and_stages_absent(q):
    target=RR/'releases'/q['releaseId'];key=sha(os.fsencode(target))[:12]
    stage_root=ASSETS/'.staging'
    need(not stage_root.is_symlink() and (not stage_root.exists() or stage_root.is_dir()),'CLEANUP_STAGE_ROOT_UNKNOWN')
    return not os.path.lexists(target) and not list((ASSETS/'.staging').glob('build-'+key+'-*'))


def zero_object_cleanup(q,work,children_terminal):
    need(children_terminal is True,'CLEANUP_CHILDREN_UNKNOWN')
    need(not (work/'activate.intent.json').exists(),'CLEANUP_ACTIVATION_PROTECTED')
    need((RR/'current').resolve(strict=True)!=RR/'releases'/q['releaseId'],'CLEANUP_CURRENT_PROTECTED')
    need(target_and_stages_absent(q),'CLEANUP_OBJECTS_OR_RISK_REMAIN')
    return {'candidateRemoved':True,'stageRemoved':True,'childrenTerminal':True,'settled':True,'proof':'no_objects'}


def verified_708_recovery(prior):
    # Only root can certify the one fixed failed parent's separate recovery.
    request='708e6c1f-78a8-467d-9415-a4c07167495d'
    if prior.get('requestId')!=request:return False
    folder=INBOX.parent/'recovery-708-1';reference=folder/'settled-reference.json'
    if not os.path.lexists(reference):return False
    for p in (folder,*folder.parents):
        st=p.lstat();need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,'RECOVERY_REFERENCE_PARENT')
    ref=strict(read_regular(reference,16384,owner=0))
    need(set(ref)=={'schema','requestId','planSha256','releaseId','manifestSha256','rootRecoverySha256','unit','invocationId','bootId','ledgerRevision'},'RECOVERY_REFERENCE_FIELDS')
    need(ref['schema']=='bili-708-recovery-reference/v1' and ref['requestId']==request and ref['planSha256']=='8501090a777374029977e3a227c9436f58c631f52300dcc47325ce3fdc72225b' and ref['releaseId']=='release-20261106-a-motion-compact-tab-02' and ref['manifestSha256']==prior.get('manifestSha256'),'RECOVERY_REFERENCE_IDENTITY')
    raw=read_regular(folder/'result.json',16384,owner=0);result=strict(raw)
    need(sha(raw)==ref['rootRecoverySha256'] and result.get('schema')=='bili-708-recovery-result/v1' and result.get('status')=='activated' and result.get('supervisorVerified') is True,'RECOVERY_REFERENCE_RESULT')
    for key in ('requestId','planSha256','releaseId','manifestSha256','unit','invocationId','bootId'):
        need(result.get(key)==ref[key],'RECOVERY_REFERENCE_BINDING')
    need(result['unit']=='bili-recovery-708-1.service' and isinstance(result['invocationId'],str) and re.fullmatch('[0-9a-f]{32}',result['invocationId']) and isinstance(result['bootId'],str) and re.fullmatch('[0-9a-f-]{36}',result['bootId']),'RECOVERY_REFERENCE_UNIT')
    ledger=result.get('redo',{}).get('ledgerAfter',{})
    need(ledger.get('active') is None and ledger.get('revision')==ref['ledgerRevision'] and type(ref['ledgerRevision']) is int,'RECOVERY_REFERENCE_SETTLEMENT')
    failed=read_regular(INBOX.parent/'transactions'/request/'activate.result.json',16384,owner=0)
    need(sha(failed)=='c59660381a176dacc9a0e71b18d275de15223c7731bb639f75d90f67ff91cb06','RECOVERY_ORIGINAL_FAILED_CHANGED')
    return True


def verified_failed_closeout(prior):
    request=ident(prior['requestId']);folder=INBOX.parent/'transactions'/request
    for op in ('activate','rollback'):
        path=folder/(op+'.failed-closeout.json')
        if not path.exists():continue
        for parent in (folder,*folder.parents):
            st=parent.lstat();need(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,'FAILED_REFERENCE_PARENT')
        proof=strict(read_regular(path,16384,owner=0));failed_raw=read_regular(folder/(op+'.result.json'),16384,owner=0);failed=strict(failed_raw)
        need(proof.get('schema') in ('bili-failed-publication-closeout/v1','bili-failed-publication-closeout/v2') and proof.get('status')=='failed' and proof.get('publicationClosed') is True and proof.get('supervisorVerified') is True,'FAILED_REFERENCE_FLAGS')
        need(proof.get('originalFailedSha256')==sha(failed_raw) and failed.get('status')=='failed' and failed.get('supervisorVerified') is True,'FAILED_REFERENCE_ORIGINAL')
        plan=strict(read_regular(folder/'plan.json',16384,owner=0))
        if proof['schema']=='bili-failed-publication-closeout/v2':
            pp=proof.get('protectionProof',{})
            need(plan.get('schema')==V2_SCHEMA and pp.get('mode')==plan.get('protection',{}).get('mode') and pp.get('planSha256')==plan.get('planSha256') and pp.get('action')==op,'FAILED_V2_PROTECTION')
        need(proof.get('requestId')==request and proof.get('manifestSha256')==prior.get('manifestSha256'),'FAILED_REFERENCE_REQUEST')
        for key in ('requestId','releaseId','expectedCurrent','manifestSha256','planSha256'):need(proof.get(key)==plan.get(key),'FAILED_REFERENCE_PLAN')
        for key in ('requestId','releaseId','expectedCurrent','manifestSha256','unit','invocationId','bootId'):need(proof.get(key)==failed.get(key),'FAILED_REFERENCE_BINDING')
        need(proof.get('unit')==unit_name(request,op),'FAILED_REFERENCE_UNIT')
        after=proof.get('rootSettlement',{}).get('ledgerAfter',{});ledger=strict(read_regular(INBOX.parent/'reservation.json',16384,owner=0))
        need(type(after.get('revision')) is int and after.get('active') is None and type(after.get('heldBytes')) is int and after['heldBytes']>0,'FAILED_REFERENCE_LEDGER')
        need(ledger.get('revision',-1)>=after['revision'] and (ledger['revision']!=after['revision'] or ledger==after) and not (ledger.get('active') and ledger['active'].get('requestId')==request),'FAILED_REFERENCE_NOT_COMMITTED')
        return True
    return False


def prior_slot_complete(prior):
    old=STATE/ident(prior['requestId'])
    for op in ('activate','rollback'):
        path=old/(op+'.result.json')
        if path.exists():
            r=strict(read_regular(path,16384))
            if r['status'] in ('activated','rolled_back'):return True
    if verified_708_recovery(prior) or verified_failed_closeout(prior):return True
    failed=old/'prepare-build.result.json'
    if not failed.exists():return False
    r=strict(read_regular(failed,16384));cleanup=r.get('cleanup',{})
    if (r.get('status')!='failed' or cleanup.get('settled') is not True or cleanup.get('childrenTerminal') is not True
            or cleanup.get('candidateRemoved') is not True or cleanup.get('stageRemoved') is not True or cleanup.get('cleanupError')):return False
    q={'releaseId':release_id(r['releaseId'])}
    try:zero_object_cleanup(q,old,True)
    except (Refused,OSError):return False
    return True

def unit_name(request_id,action):
    ident(request_id);need(action in ACTIONS and action!='status','UNIT_ACTION')
    return 'bili-release-'+request_id+'-'+action+'.service'


def launch_spec(request_id,action):
    """VPS root dispatcher consumes this fixed spec, never a client command/env."""
    unit=unit_name(request_id,action)
    return ['/usr/bin/systemd-run','--unit='+unit,'--pipe','--wait','--collect',
        '--property=Type=exec','--property=User=ubuntu','--property=Group=1001',
        '--property=WorkingDirectory=/','--property=UMask=0077','--property=KillMode=control-group',
        '--property=TimeoutStopSec=5s','--property=RuntimeMaxSec=2400s',
        '--property=MemoryMax=805306368','--property=TasksMax=96','--property=Delegate=no',
        '/usr/bin/python3','-I','-S','-B','/usr/local/libexec/bili-release-channel/release_channel.py',action,request_id]

def verify_unit(request_id,action):
    need(os.getuid()==1000 and os.getgid()==1001,'WORKER_IDENTITY')
    expected=unit_name(request_id,action)
    group=next(l.split(':',2)[2] for l in Path('/proc/self/cgroup').read_text().splitlines() if l.startswith('0::'))
    need(group.endswith('/'+expected) and re.fullmatch('[0-9a-f]{32}',os.environ.get('INVOCATION_ID','')),'BOUNDED_UNIT_REQUIRED')
    return {'unit':expected,'invocationId':os.environ['INVOCATION_ID'],'bootId':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}

def load_module(name,path,pin):
    raw=read_regular(path,196608);need(sha(raw)==pin,'ENGINE_PIN_'+name)
    spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec)
    # Real path is retained: no dummy __file__, AST transplant or embedded helper.
    sys.modules[name]=module;spec.loader.exec_module(module)
    need(Path(module.__file__).resolve()==Path(path).resolve() and sha(read_regular(path,196608))==pin,'MODULE_PATH_CHANGED')
    return module

def originals(mother,v2=False):
    read_regular(RETENTION,196608);need(sha(read_regular(RETENTION,196608))==RETENTION_SHA,'RETENTION_PIN')
    engine=protection_v2() if v2 else load_module('restic_backup',ENGINE,ENGINE_SHA)
    scripts=mother/'scripts'
    sys.path.insert(0,str(scripts))
    sb=load_module('shared_build',scripts/'shared_build.py',PINS['shared_build.py'])
    assets=load_module('release_assets',scripts/'release_assets.py',PINS['release_assets.py'])
    need(sha(read_regular(scripts/'release_remote.sh',65536))==PINS['release_remote.sh'],'REMOTE_PIN')
    return engine,sb,assets

@contextmanager
def locked(path):
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        need(stat.S_ISREG(os.fstat(fd).st_mode),'LOCK_TYPE');fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);yield
    finally:os.close(fd)

def save(path,value,once=False):
    raw=canonical(value);need(len(raw)<=16384,'RECEIPT_SIZE')
    temp=path.with_name(path.name+'.next')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb',closefd=False) as f:f.write(raw);f.flush();os.fsync(f.fileno())
    finally:os.close(fd)
    try:
        if once:os.link(temp,path,follow_symlinks=False);temp.unlink()
        else:os.replace(temp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:temp.unlink(missing_ok=True)

def _allocated(root):
    if not root.exists():return 0
    total=0;seen=set();count=0
    for base,dirs,files in os.walk(root,followlinks=False):
        for p in [Path(base),*[Path(base)/f for f in files],*[Path(base)/d for d in dirs if (Path(base)/d).is_symlink()]]:
            s=p.lstat();count+=1;need(count<=20000,'INVENTORY_LIMIT')
            need(stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode) or stat.S_ISLNK(s.st_mode),'SPECIAL_NODE')
            key=(s.st_dev,s.st_ino)
            if key not in seen:seen.add(key);total+=max(s.st_size,s.st_blocks*512)
    return total

def allocated(root, *, owned_temporary=False):
    if not root.exists():return 0
    try:before=root.lstat()
    except FileNotFoundError:
        if owned_temporary:return 0
        raise
    try:return _allocated(root)
    except FileNotFoundError:
        try:after=root.lstat()
        except FileNotFoundError:
            if owned_temporary:return 0
            raise
        need((before.st_dev,before.st_ino,before.st_mode)==(after.st_dev,after.st_ino,after.st_mode),'INVENTORY_ROOT_CHANGED')
        return _allocated(root)

@contextmanager
def cached_builder_identity():
    # Match the already-reviewed cached asset, not the control/state permissions.
    previous=os.umask(0o002)
    try:yield
    finally:os.umask(previous)

class OwnedBuildMeter:
    """Only this registered candidate and build-key roots; never a generic FNF opt-out."""
    def __init__(self,candidate,stage_parent,key,reserve,*,uid=None):
        self.candidate=Path(candidate);self.stage_parent=Path(stage_parent);self.key=key
        self.uid=os.geteuid() if uid is None else uid;self.reserve=reserve
        need(type(reserve) is int and reserve>0 and re.fullmatch('[0-9a-f]{12}',key),'MUTABLE_REGISTRATION')
        self.anchors={};self.ancestor_pins={};self.roots={};self.role_history={};self.output_exchanges=0;self.baseline={};self.partial_total=0;self.partial_consecutive=0;self.observed_high=0;self.charge_high=0;self.samples=0;self.last={}
        for path in (self.candidate,self.stage_parent):
            fd=self._absolute(path,register=True)
            try:self.anchors[str(path)]=self._identity(os.fstat(fd))
            finally:os.close(fd)
        fd=self._anchor(self.stage_parent)
        try:need(not os.listdir(fd),'MUTABLE_SLOT_NOT_EMPTY')
        finally:os.close(fd)
        fd=self._anchor(self.candidate)
        try:self._walk(fd,'candidate','',False,baseline=True)
        finally:os.close(fd)
    @staticmethod
    def _identity(s):return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_gid)
    @staticmethod
    def _file_pin(s):return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_gid,s.st_nlink,s.st_size,s.st_blocks,s.st_mtime_ns,s.st_ctime_ns)
    def _absolute(self,path,*,register=False):
        need(path.is_absolute() and all(x not in ('.','..') for x in path.parts),'MUTABLE_PATH')
        fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);prefix=Path('/')
        try:
            # Every ancestor is registered once, then compared, not merely opened NoFollow.
            for part in path.parts[1:]:
                identity=self._identity(os.fstat(fd));name=str(prefix);known=self.ancestor_pins.get(name)
                if register and known is None:self.ancestor_pins[name]=identity
                else:need(known==identity,'MUTABLE_ANCESTOR_CHANGED')
                nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nxt;prefix=prefix/part
            s=os.fstat(fd);need(s.st_uid==self.uid,'MUTABLE_OWNER');return fd
        except BaseException:os.close(fd);raise
    def _anchor(self,path):
        fd=self._absolute(path)
        try:need(self._identity(os.fstat(fd))==self.anchors[str(path)],'MUTABLE_ROOT_CHANGED');return fd
        except BaseException:os.close(fd);raise
    @staticmethod
    def _mutable(rel):
        return rel=='web/dist' or rel.startswith('web/dist/') or bool(re.match(r'^web/\.shared-build-dist-[0-9]+(?:/|$)',rel))
    def _names(self,fd,scope,rel):return sorted(os.listdir(fd))
    def _lost(self,scope,rel):
        need(scope=='stage' or self._mutable(rel),'IMMUTABLE_NODE_MISSING');self._partial=True
    def _begin_root(self):
        self._nodes=0;self._root_count+=1
        # At most one candidate plus the bounded stage namespace; each retains
        # the original per-root 20k allowance, rather than sharing one 20k pool.
        need(self._root_count<=20001,'MUTABLE_ROOT_COUNT_LIMIT')
    def _count(self,s):
        self._nodes+=1;self._total_nodes+=1
        need(self._nodes<=20000,'MUTABLE_NODE_LIMIT')
        need(self._total_nodes<=20000*self._root_count,'MUTABLE_TOTAL_NODE_LIMIT')
        need(stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode),'MUTABLE_SPECIAL_NODE')
        k=(s.st_dev,s.st_ino)
        if k not in self._seen:self._seen.add(k);self._bytes+=max(s.st_size,s.st_blocks*512)
        self.observed_high=max(self.observed_high,self._bytes);self.charge_high=max(self.charge_high,self.reserve,self._bytes)
        # Observation may exceed the initial estimate; identity checks remain.
    @staticmethod
    def _output_role(rel):
        return rel=='web/dist' or bool(re.fullmatch(r'web/\.shared-build-dist-[0-9]+',rel))
    def _register_output(self,rel,s):
        need(stat.S_ISDIR(s.st_mode) and s.st_uid==self.uid,'MUTABLE_ROOT_LINK_OR_TYPE')
        identity=self._identity(s);old=self.roots.get(('candidate',rel))
        if old not in (None,identity):
            roles=self.role_history.get(identity,set());opposite=any((x=='web/dist')!=(rel=='web/dist') for x in roles)
            need(opposite and self.output_exchanges<2,'MUTABLE_ROOT_CHANGED');self.output_exchanges+=1
        self.roots[('candidate',rel)]=identity;self.role_history.setdefault(identity,set()).add(rel)
    def _directory_observation(self,scope,rel,expected,observed):
        if self._identity(expected)==self._identity(observed):return
        # Only the two registered output roles may exchange between stat/open
        # or during recursion. The held FD still measures its original tree;
        # a partial sample is charged conservatively and remains bounded.
        need(scope=='candidate' and self._output_role(rel),'MUTABLE_DIRECTORY_CHANGED')
        need(self._identity(observed) in self.role_history,'MUTABLE_ROOT_CHANGED')
        self._register_output(rel,observed);self._partial=True
    def _walk(self,fd,scope,rel,mutable,*,baseline=False):
        own=os.fstat(fd)
        if not baseline:self._count(own)
        try:names=self._names(fd,scope,rel)
        except FileNotFoundError:
            need(not baseline,'BASELINE_CHANGED');self._lost(scope,rel);return
        for name in names:
            child=name if not rel else rel+'/'+name;dynamic=scope=='stage' or self._mutable(child)
            try:s=os.stat(name,dir_fd=fd,follow_symlinks=False)
            except FileNotFoundError:
                need(not baseline,'BASELINE_CHANGED');self._lost(scope,child);continue
            directory=stat.S_ISDIR(s.st_mode)
            if baseline:
                need(not dynamic,'MUTABLE_CANDIDATE_NOT_FRESH');self.baseline[child]=self._identity(s) if directory else self._file_pin(s)
            elif not dynamic:
                need(child in self.baseline and self.baseline[child]==(self._identity(s) if directory else self._file_pin(s)),'IMMUTABLE_SOURCE_CHANGED');self._immutable_seen.add(child)
            if dynamic:
                need(s.st_uid==self.uid,'MUTABLE_OWNER')
                # Top mutable roots cannot be symlinks; leaf links are measured without following.
                top=scope=='candidate' and self._output_role(child)
                if top:self._register_output(child,s)
            if directory:
                try:nextfd=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                except FileNotFoundError:
                    need(not baseline,'BASELINE_CHANGED');self._lost(scope,child);continue
                try:
                    opened=os.fstat(nextfd);self._directory_observation(scope,child,s,opened);self._walk(nextfd,scope,child,dynamic,baseline=baseline)
                    try:after=os.stat(name,dir_fd=fd,follow_symlinks=False)
                    except FileNotFoundError:
                        need(not baseline,'BASELINE_CHANGED');self._lost(scope,child)
                    else:self._directory_observation(scope,child,opened,after)
                finally:os.close(nextfd)
            elif not baseline:self._count(s)
    def sample(self):
        self._seen=set();self._bytes=0;self._nodes=0;self._total_nodes=0;self._root_count=0;self._partial=False;self._immutable_seen=set();self.samples+=1;self.sample_finished=False
        fd=self._anchor(self.candidate)
        try:self._begin_root();self._walk(fd,'candidate','',False)
        finally:os.close(fd)
        need(self._immutable_seen==set(self.baseline),'IMMUTABLE_NODE_MISSING');candidate_bytes=self._bytes
        fd=self._anchor(self.stage_parent)
        try:
            stage_names=self._names(fd,'stage-parent','');need(len(stage_names)<=20000,'MUTABLE_STAGE_NAMESPACE_LIMIT')
            for name in stage_names:
                need(bool(re.fullmatch('build-'+self.key+r'-[A-Za-z0-9_-]{6,32}',name)),'UNKNOWN_BUILD_STAGE')
                try:s=os.stat(name,dir_fd=fd,follow_symlinks=False)
                except FileNotFoundError:self._partial=True;continue
                need(stat.S_ISDIR(s.st_mode) and s.st_uid==self.uid,'MUTABLE_ROOT_LINK_OR_OWNER');identity=self._identity(s);old=self.roots.get(('stage',name));need(old in (None,identity),'MUTABLE_ROOT_CHANGED');self.roots[('stage',name)]=identity
                try:rootfd=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                except FileNotFoundError:self._partial=True;continue
                try:
                    need(self._identity(os.fstat(rootfd))==identity,'MUTABLE_ROOT_CHANGED');self._begin_root();self._walk(rootfd,'stage',name,True)
                    try:after=os.stat(name,dir_fd=fd,follow_symlinks=False)
                    except FileNotFoundError:self._partial=True
                    else:need(self._identity(after)==identity,'MUTABLE_ROOT_CHANGED')
                finally:os.close(rootfd)
        finally:os.close(fd)
        for path in (self.candidate,self.stage_parent):fd=self._anchor(path);os.close(fd)
        self.partial_consecutive=self.partial_consecutive+1 if self._partial else 0;self.partial_total+=int(self._partial)
        need(self.partial_consecutive<=8 and self.partial_total<=32,'MUTABLE_SAMPLING_UNSETTLED')
        self.observed_high=max(self.observed_high,self._bytes);self.charge_high=max(self.charge_high,self.reserve,self._bytes)
        self.sample_finished=True
        self.last={'candidateObservedBytes':candidate_bytes,'stageObservedBytes':self._bytes-candidate_bytes,'observedLowerBoundBytes':self._bytes,'observationComplete':not self._partial,'conservativeChargedBytes':max(self.reserve,self._bytes),'reservedComponentCeilingBytes':self.reserve,'visitedRoots':self._root_count,'visitedNodes':self._total_nodes,'perRootNodeLimit':20000,'samples':self.samples,'partialSamples':self.partial_total,'maximumConsecutivePartial':8,'maximumTotalPartial':32}
        return dict(self.last)


class Worker:
    def __init__(self,q,policy,engine,sb,assets,identity):
        self.q=q;self.policy=policy;self.engine=engine;self.sb=sb;self.assets=assets;self.identity=identity
        self.mother=RR/'releases'/q['expectedCurrent'];self.target=RR/'releases'/q['releaseId']
        self.work=STATE/q['requestId'];self.peak=None;self.last_observation=None;self.children_terminal=True;self.extra_reserve=policy['peakBytes'];self.build_meter=None;self.build_meter_summary=None;self.failure_phase='initialization';self.failure_component='initialization'
        cache=STATE/'cache-baseline.json'
        if not cache.exists():save(cache,{'bytes':allocated(ASSETS/'.npm-cache')+allocated(ASSETS/'.tmp')},once=True)
        self.cache_baseline=strict(read_regular(cache,16384))['bytes']
        cfg=engine.lt_config('/etc/bili-learning-hub/longterm-backup.json')
        self.cfg=cfg;self.meter_owner=SimpleNamespace(command=['/home/ubuntu/bili-learning-hub/tools/restic','-r','/var/backups/bili-learning-hub-restic'])
        self.meter=engine.lt_joint_budget(self.meter_owner,cfg)

    def observe_storage(self,controls):
        # A partial stable sample is not a complete runtime peak. Omit unknown numbers.
        result={'controlsBytes':controls}
        if not self.children_terminal:return result
        note={'schema':'bili-space-observation/v1','status':'unknown','observedBytes':None,
              'observedSampleHighBytes':self.peak,'completeRuntimePeakMeasured':False,
              'warning':'SPACE_OBSERVATION_UNAVAILABLE'}
        try:
            retained=sum(allocated(RR/'releases'/strict(read_regular(p,16384))['releaseId']) for p in STATE.glob('*/release.json'))
            key=sha(os.fsencode(self.target))[:12]
            stage=sum(allocated(p) for p in (ASSETS/'.staging').glob('build-'+key+'-*'))
            cache_growth=max(0,allocated(ASSETS/'.npm-cache')+allocated(ASSETS/'.tmp')-self.cache_baseline)
            observed=retained+stage+controls+cache_growth+allocated(INSTALLED)
        except (OSError,Refused) as error:
            note['errorType']=type(error).__name__
        else:
            self.peak=observed if self.peak is None else max(self.peak,observed)
            note.update(status='observed',observedBytes=observed,observedSampleHighBytes=self.peak,warning=None)
            result.update(observedBytes=observed,observedPeakBytes=self.peak)
        self.last_observation=note
        try:
            need(len(canonical(note))<=2048,'OBSERVATION_RECORD_SIZE')
            if controls+8192<=self.policy['controlBytes']:save(self.work/'space-observation.json',note)
        except (OSError,Refused):pass # An observation-record failure must not kill the operation.
        return result

    def check(self,pending=0,*,observe=False):
        self.failure_component='inventory';release_inventory(self.policy)
        self.failure_component='control';controls=allocated(STATE)+allocated(INBOX.parent)
        need(controls<=self.policy['controlBytes'],'CONTROL_LIMIT')
        need(type(pending) is int and pending>=0,'SPACE_OBSERVATION_ARGUMENT')
        self.failure_component='parent-budget'
        grant=self.engine.lt_publication_reservation()
        need(grant['active'] is not None and grant['active']['requestId']==self.q['requestId'] and grant['active']['action']==self.q['action'],'ROOT_RESERVATION_LOST')
        need(controls<=grant['controlHeldBytes'],'ROOT_CONTROL_RESERVATION')
        # Pure occupancy observation does not participate in the execution guard.
        self.meter(additional=pending,additional_misc=0)
        m=self.meter_owner.longterm_joint_report
        need(m['ordinary_free_bytes']-pending>=1024*M,'REAL_DISK_FREE_FLOOR')
        result=self.observe_storage(controls) if observe and self.children_terminal else {'controlsBytes':controls}
        self.failure_component='child'
        return result

    def receipt(self,action,status,**extra):
        return {'schema':RECEIPT,'requestId':self.q['requestId'],'action':action,'manifestSha256':self.q['manifestSha256'],
                'status':status,'releaseId':self.q['releaseId'],'expectedCurrent':self.q['expectedCurrent'],**self.identity,**extra}

    def command(self,argv,phase):
        self.failure_phase=phase;self.check();log=self.work/(phase+'.log')
        caught=None
        # Only fixed metadata-producing phases use a bounded streaming summary.
        # Build and all other commands retain their original 64KiB output gate.
        summary=phase.startswith('inspect-') or phase in ('activate','rollback')
        stream_limit=8*M if summary else 65536
        counts={'stdout':0,'stderr':0};hashes={k:hashlib.sha256() for k in counts}
        heads={k:bytearray() for k in counts};tails={k:bytearray() for k in counts}
        eof={k:False for k in counts};total=0;output=None
        self.children_terminal=False
        p=subprocess.Popen(argv,cwd='/',env=ENV,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if summary else subprocess.STDOUT,start_new_session=True,umask=0o002 if phase=='build' else 0o077)
        sel=selectors.DefaultSelector();sel.register(p.stdout,selectors.EVENT_READ,'stdout')
        if summary:sel.register(p.stderr,selectors.EVENT_READ,'stderr')
        try:
            output=log.open('xb')
            deadline=time.monotonic()+2250
            while sel.get_map():
                self.check();need(time.monotonic()<deadline,'CHILD_TIMEOUT')
                for event,_ in sel.select(.25):
                    kind=event.data;data=os.read(event.fileobj.fileno(),8192)
                    if not data:eof[kind]=True;sel.unregister(event.fileobj);continue
                    total+=len(data)
                    if summary:
                        counts[kind]+=len(data);hashes[kind].update(data)
                        cap=4096 if kind=='stdout' else 8192
                        heads[kind].extend(data[:max(0,cap-len(heads[kind]))])
                        tails[kind].extend(data);del tails[kind][:-cap]
                        need(total<=stream_limit,'CHILD_OUTPUT_LIMIT')
                    else:
                        need(total<=stream_limit,'CHILD_OUTPUT_LIMIT');output.write(data);output.flush()
            child_exit=p.wait(timeout=10);self.failure_component='command-exit';need(child_exit==0,'COMMAND_FAILED_'+phase)
        except BaseException as exc:
            caught=exc;raise
        finally:
            sel.close()
            # Preserve the original whole-process-group cleanup and unknown guard.
            try:os.killpg(p.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=5)
            deadline=time.monotonic()+5
            while True:
                try:os.killpg(p.pid,0)
                except ProcessLookupError:self.children_terminal=True;break
                if time.monotonic()>=deadline:
                    try:os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    break
                time.sleep(.05)
            p.stdout.close()
            if summary:p.stderr.close()
            if summary and output is not None:
                streams={}
                for kind in counts:
                    n=counts[kind];head=bytes(heads[kind]);tail_len=min(len(tails[kind]),max(0,n-len(head)))
                    tail=bytes(tails[kind][-tail_len:]) if tail_len else b''
                    streams[kind]={'bytes':n,'sha256':hashes[kind].hexdigest(),'sha256Complete':eof[kind],
                        'truncated':n>len(head)+len(tail),'headBase64':base64.b64encode(head).decode(),
                        'tailBase64':base64.b64encode(tail).decode()}
                record={'schema':'bili-command-log/v1','phase':phase,'exitCode':p.returncode,'streams':streams,
                    'stdoutTail':bytes(tails['stdout'][-1024:]).decode(errors='replace'),
                    'stderrTail':bytes(tails['stderr'][-2048:]).decode(errors='replace'),
                    'childrenTerminal':self.children_terminal,'streamLimitBytes':stream_limit,'diskLimitBytes':65536}
                raw=canonical(record)+b'\n';need(len(raw)<=65536,'LOG_SUMMARY_LIMIT')
                output.write(raw);output.flush();os.fsync(output.fileno())
            if output is not None:output.close()
            need(self.children_terminal,'CHILD_GROUP_NOT_TERMINAL')

    def prepare(self):
        need((RR/'current').resolve(strict=True)==self.mother,'CURRENT_CHANGED')
        need(not self.target.exists() and not self.target.is_symlink(),'TARGET_EXISTS')
        release_inventory(self.policy,prospective=self.q['releaseId'])
        need(not list((ASSETS/'.staging').iterdir()) and not list((ASSETS/'.tmp').iterdir()),'BUILD_SLOT_BUSY')
        before=self.assets.scan(self.mother,SKIP)
        need(len(before)<=7000,'SOURCE_NODE_BOUNDS')
        need(not any(e['path']!='.' and any(part.startswith('.env') or part in ('.npmrc','id_rsa','id_ed25519') or part.endswith(('.pem','.key','.p12')) for part in Path(e['path']).parts) for e in before),'SECRET_LIKE_SOURCE')
        for f in self.q['files']:
            path=self.mother/f['path']
            if f['oldSha256'] is None:need(not path.exists() and not path.is_symlink(),'BASE_FILE_EXISTS')
            else:need(sha(read_regular(path,MAX_FILE))==f['oldSha256'],'BASE_FILE_CHANGED')
        # Complete old/new coexistence before copying, not only the next mkdir.
        source_plan=sum(((e.get('bytes',0)+4095)//4096)*4096+8192 for e in before)
        self.check(source_plan)
        save(self.work/'release.json',{'releaseId':self.q['releaseId'],'ino':None},once=True)
        # Never copy migrated works into the candidate. Shared framework remains code.
        for p in M4_SKIP:
            for e in before:
                if e['path']==p or e['path'].startswith(p+'/'):
                    if e.get('type')=='file':
                        need(any(f['path']==e['path'] and f['sha256'] is None for f in self.q['files']),'M4_REMOVAL_NOT_DECLARED')
        self.assets.copy_tree(self.mother,self.target,SKIP+M4_SKIP,self.copy_budget)
        apply_overlay(self.target,self.q['files'],self.check)
        need(sha(read_regular(self.target/'scripts/verify_static_migration.py',MAX_FILE))==M4_VERIFIER_SHA,'M4_CANDIDATE_VERIFIER_PIN')
        # The candidate may legitimately change package/lock; check its prepared cache.
        with cached_builder_identity():
            _,_,_,_,request=self.sb.runtime_inputs(self.target/'web',ASSETS)
            self.sb.require_cached_asset(ASSETS,request,self.policy['cachedAssetId'])
        self.command(['/usr/bin/python3','-I','-S','-B',str(self.mother/'scripts/shared_build.py'),'build','--release-dir',str(self.target),'--assets-root',str(ASSETS),'--require-cached-asset',self.policy['cachedAssetId']],'build')
        self.inspect()
        need(self.assets.scan(self.mother,SKIP)==before,'MOTHER_CHANGED')
        build=strict(read_regular(self.target/'web/dist/release-build.json',M))
        need(self.sb.tree_sha(self.sb.source_entries(self.target/'web'))==build['source_tree_sha256'],'SOURCE_DIST_BINDING')
        need(self.sb.tree_sha(self.sb.dist_entries(self.target/'web/dist'))==build['dist_tree_sha256'],'DIST_BINDING')
        self.check()
        return {'sourceTreeSha256':build['source_tree_sha256'],'distTreeSha256':build['dist_tree_sha256'],'assetId':build['asset_id']}

    def copy_budget(self,pending=0):
        marker=self.work/'release.json';record=strict(read_regular(marker,16384))
        if record['ino'] is None and self.target.exists():
            st=self.target.lstat();need(stat.S_ISDIR(st.st_mode),'COPY_TARGET_TYPE')
            save(marker,{'releaseId':self.q['releaseId'],'ino':st.st_ino})
        return self.check(pending)

    def clean_failed_prepare(self):
        need(self.children_terminal,'CLEANUP_CHILDREN_UNKNOWN')
        marker=self.work/'release.json'
        if not marker.exists():return zero_object_cleanup(self.q,self.work,self.children_terminal)
        record=strict(read_regular(marker,16384));need(record.get('releaseId')==self.q['releaseId'],'CLEANUP_IDENTITY')
        if self.target.exists():need(type(record.get('ino')) is int and self.target.lstat().st_ino==record['ino'],'CLEANUP_IDENTITY_CHANGED')
        need((RR/'current').resolve(strict=True)!=self.target,'CLEANUP_CURRENT_PROTECTED')
        need(not (self.work/'activate.intent.json').exists(),'CLEANUP_ACTIVATION_PROTECTED')
        paths=[self.target]
        key=sha(os.fsencode(self.target))[:12]
        paths.extend((ASSETS/'.staging').glob('build-'+key+'-*'))
        reclaimed=0
        for path in paths:
            if not path.exists():continue
            need(path.is_dir() and not path.is_symlink(),'CLEANUP_DIRECTORY')
            reclaimed+=allocated(path);shutil.rmtree(path)
        result=zero_object_cleanup(self.q,self.work,self.children_terminal);result['retiredAllocatedBytes']=reclaimed;return result

    def inspect(self):
        self.command([str(RR/'shared/.venv/bin/python'),'-B',str(self.mother/'scripts/release_assets.py'),'inspect','--release-dir',str(self.target)],'inspect-'+str(time.time_ns()))

    def switch(self,action):
        # The build slot was returned before readiness. Reserve retained code/control
        # and bounded logs, while the unchanged engine reserves its recovery stages.
        key=sha(os.fsencode(self.target))[:12]
        need(not list((ASSETS/'.staging').glob('build-'+key+'-*')),'BUILD_STAGE_REMAINS')
        ready=strict(read_regular(self.work/'prepare-build.result.json',16384))
        need(ready['status']=='ready' and ready['manifestSha256']==self.q['manifestSha256'],'NOT_READY')
        for f in self.q['files']:need(candidate_file_matches(self.target,f),'CANDIDATE_CHANGED')
        need(sha(read_regular(self.target/'scripts/release_remote.sh',65536))==PINS['release_remote.sh'],'CANDIDATE_REMOTE_PIN')
        self.inspect()
        expected=self.mother if action=='activate' else self.target
        need((RR/'current').resolve(strict=True)==expected,'CURRENT_CHANGED')
        dest=self.target if action=='activate' else self.mother
        v2=self.q['schema']==V2_SCHEMA
        entry=INSTALLED/('release_remote_v2.sh' if v2 else 'release_remote_m4.sh')
        need(sha(read_regular(entry,65536,owner=0))==(V2_REMOTE_SHA if v2 else M4_REMOTE_SHA),'M4_REMOTE_PIN')
        need(sha(read_regular(INSTALLED/'verify_static_migration.py',65536,owner=0))==M4_VERIFIER_SHA,'M4_VERIFIER_PIN')
        args=['/bin/bash',str(entry),'activate' if action=='activate' else 'rollback','--release-dir',str(dest)]
        if v2:args+=['--protection-request',self.q['requestId']]
        self.command(args,action)
        need((RR/'current').resolve(strict=True)==dest,'CURRENT_NOT_TARGET')
        return {'current':dest.name}


def status(q,action='status'):
    folder=STATE/q['requestId']
    for op in ('rollback','activate','prepare-build'):
        result=folder/(op+'.result.json')
        if result.exists():
            r=strict(read_regular(result,16384));need(r['requestId']==q['requestId'] and r['manifestSha256']==q['manifestSha256'],'RESULT_BINDING')
            if action=='status':r={**r,'action':'status','operation':op}
            return r
        if (folder/(op+'.intent.json')).exists():
            return {'schema':RECEIPT,'requestId':q['requestId'],'manifestSha256':q['manifestSha256'],'action':action,'status':'running_or_unknown','operation':op}
    return {'schema':RECEIPT,'requestId':q['requestId'],'manifestSha256':q['manifestSha256'],'action':action,'status':'not_started'}


def run(action,request_id):
    ident(request_id);need(action in ACTIONS,'ACTION')
    policy=load_policy();q=validate_plan(strict(read_regular(INBOX/(request_id+'.json'),MAX_WIRE,owner=0)))
    need(q['requestId']==request_id,'INBOX_ID')
    if action=='status':return status(q)
    identity=verify_unit(request_id,action);os.umask(0o077)
    need(STATE.is_dir() and not STATE.is_symlink() and STATE.stat().st_uid==1000 and not STATE.stat().st_mode&0o077,'STATE_BOUNDARY')
    with locked(STATE/'serial.lock'):
        work=STATE/request_id
        if not work.exists():work.mkdir(mode=0o700)
        else:need(work.is_dir() and not work.is_symlink(),'WORK_BOUNDARY')
        slot=STATE/'slot.json'
        if slot.exists():
            prior=strict(read_regular(slot,16384))
            if prior['requestId']!=request_id:
                need(action=='prepare-build' and prior_slot_complete(prior),'PUBLICATION_SLOT_HELD')
        save(slot,{'requestId':request_id,'manifestSha256':q['manifestSha256']})
        terminal=work/(action+'.result.json')
        if terminal.exists():
            prior=strict(read_regular(terminal,16384))
            need(prior['requestId']==request_id and prior['manifestSha256']==q['manifestSha256'] and prior['action']==action,'RESULT_IDENTITY')
            return prior
        save(work/(action+'.intent.json'),{'requestId':request_id,'manifestSha256':q['manifestSha256'],**identity},once=True)
        worker=None
        try:
            engine,sb,assets=originals(RR/'releases'/q['expectedCurrent'],q['schema']==V2_SCHEMA)
            lock_owner=SimpleNamespace(command=['restic','-r','/var/backups/bili-learning-hub-restic'],
                lock_file=Path('/var/backups/.bili-learning-hub-restic.biliup.lock'),longterm_profile=True)
            with engine.repository_lock(lock_owner):
                grant=engine.lt_publication_reservation()
                active=grant['active']
                expected={'requestId':request_id,'planSha256':sha(canonical({k:v for k,v in q.items() if k!='action'})),
                          'action':action,'unit':identity['unit'],'bootId':identity['bootId'],'phase':'admitted'}
                need(active==expected,'ROOT_RESERVATION_BINDING')
            worker=Worker(q,policy,engine,sb,assets,identity)
            details=worker.prepare() if action=='prepare-build' else worker.switch(action)
            result=worker.receipt(action,{'prepare-build':'ready','activate':'activated','rollback':'rolled_back'}[action],**details,storage=worker.check(observe=True))
        except BaseException as exc:
            if worker is not None:
                import traceback
                name=getattr(exc,'filename',None);safe_name=None
                if isinstance(name,str) and len(name)<=240 and not any(x in name.lower() for x in ('.env','.npmrc','secret','credential','.pem','.key')):
                    path=Path(name)
                    if not path.is_absolute() and '..' not in path.parts:safe_name=name
                    else:
                        for base in (worker.target,ASSETS/'.staging'):
                            try:safe_name=str(path.relative_to(base));break
                            except ValueError:pass
                diagnostic={'phase':worker.failure_phase,'component':worker.failure_component,'exception':type(exc).__name__,'errno':getattr(exc,'errno',None),'safeRelativeFilename':safe_name,'stack':[{'function':f.name,'line':f.lineno} for f in traceback.extract_tb(exc.__traceback__)[-5:]],'buildSampling':worker.build_meter_summary}
                budget=engine.lt_budget_facts(exc)
                if budget:diagnostic['budget']=budget
                try:
                    need(len(canonical(diagnostic))<=4096,'DIAGNOSTIC_BOUND');save(work/'failure-diagnostic.json',diagnostic,once=True)
                except BaseException:pass  # Never replace the original failed command with a diagnostic-write failure.
            cleanup={'retained':True}
            if action=='prepare-build':
                try:cleanup=worker.clean_failed_prepare() if worker is not None else zero_object_cleanup(q,work,True)
                except BaseException as cleanup_error:cleanup={'retained':True,'cleanupError':type(cleanup_error).__name__}
            result={'schema':RECEIPT,'requestId':request_id,'action':action,'manifestSha256':q['manifestSha256'],
                'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],**identity,'status':'failed','cleanup':cleanup,
                'code':str(exc) if isinstance(exc,Refused) else type(exc).__name__,
                'storage':{'observedPeakBytes':worker.peak} if worker is not None and worker.peak is not None else {},'retained':cleanup.get('settled') is not True}
            save(terminal,result,once=True);return result
        save(terminal,result,once=True);return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=ACTIONS);parser.add_argument('request_id')
    args=parser.parse_args()
    try:
        result=run(args.action,args.request_id);print(json.dumps(result,ensure_ascii=False))
        return 0 if result['status'] in ('ready','activated','rolled_back','not_started') else 1
    except Exception as exc:
        print(json.dumps({'schema':RECEIPT,'requestId':args.request_id,'action':args.action,'status':'rejected_or_unknown','code':str(exc) if isinstance(exc,Refused) else type(exc).__name__}));return 1
    return 0
if __name__=='__main__':raise SystemExit(main())
