#!/usr/bin/env bash
# 长期镜像候选；只有显式配置才运行，不改现有rolling，不发送源ACK。
set -euo pipefail
exec /usr/bin/python3 -B - "$0" <<'PYMIRROR'
import datetime as dt
import fcntl, hashlib, json, os, re, select, shutil, signal, stat, subprocess, sys, time
from pathlib import Path

MIB=1024*1024
ADDED_LIMIT=512*MIB
REPO_LIMIT=384*MIB
META_RESERVE=MIB
KNOWN_OTHER_R=116608480
CANDIDATE_R=9*MIB
STATE_LIMIT=16384
PACKET_LIMIT=65536
COVERAGE={'databases','library','motion','config','code','runtime'}
CONTROL={'.copy.lock','mirror-state.json','mirror-status.json','mirror.log','mirror.log.1'}

def need(ok,code):
    if not ok:raise ValueError(code)
def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()
def digest(value):return hashlib.sha256(encoded(value)).hexdigest()
def sha(value):need(type(value) is str and re.fullmatch('[0-9a-f]{64}',value) is not None,'HASH')
def integer(value,minimum=0):need(type(value) is int and value>=minimum,'INTEGER')
def stamp(value):
    need(type(value) is str and len(value)<=64,'TIME')
    parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'));need(parsed.tzinfo is not None,'TIME')
    return parsed.timestamp()
def now():return dt.datetime.now(dt.timezone.utc).isoformat()
def source_age(value):return max(0,time.time()-stamp(value))
def source_stale(age,limit):return age>limit
def freshness_policy(value):need(type(value) is int and 3600<=value<=108000,'FRESHNESS_POLICY')
def source_eligible(packet):
    need(packet['partial'] is None and packet['current'] is not None and packet['current']['generation']<=packet['generation'],'SOURCE_HELD')
def path(value):
    need(type(value) is str and value.startswith('/') and '..' not in Path(value).parts and not any(ord(c)<32 for c in value),'PATH')
    result=Path(value)
    for p in (result,*result.parents):need(not p.is_symlink(),'LINK_PATH')
    return result
def name(value):
    need(type(value) is str and re.fullmatch('[A-Za-z0-9._-]{1,128}',value) is not None and value not in ('.','..'),'NAME')
    return value

def read_json(p,limit):
    p=path(str(p));fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        s=os.fstat(fd);need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=limit,'FILE')
        raw=os.read(fd,limit+1);need(len(raw)==s.st_size and len(raw)<=limit,'FILE_LIMIT')
        need((os.fstat(fd).st_ino,os.fstat(fd).st_size)==(s.st_ino,s.st_size),'FILE_CHANGED')
        value=json.loads(raw);encoded(value);return value
    finally:os.close(fd)
def sync_dir(p):
    fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def atomic(root,file,value,limit):
    raw=encoded(value);need(len(raw)<=limit,'METADATA_LIMIT')
    temporary=root/('.'+file+'.next')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        view=memoryview(raw)
        while view:
            n=os.write(fd,view);need(n>0,'SHORT_WRITE');view=view[n:]
        os.fsync(fd)
    finally:os.close(fd)
    os.replace(temporary,root/file);sync_dir(root)

def validate_point(p):
    need(type(p) is dict and set(p)=={'id','source_id','generation','snapshot_id','manifest_sha256','source_window','coverage','evidence_sha256','code','runtime','verification','created_at'},'POINT')
    for k in ('id','snapshot_id','manifest_sha256','evidence_sha256'):sha(p[k])
    integer(p['generation'],1);need(type(p['source_id']) is str and 0<len(p['source_id'])<=128,'SOURCE')
    need(p['id']==digest({k:p[k] for k in ('source_id','generation','snapshot_id','manifest_sha256')}),'POINT_ID')
    need(set(p['coverage'])==COVERAGE and all(v is True for v in p['coverage'].values()),'COVERAGE')
    need(set(p['source_window'])=={'started_at','ended_at'} and stamp(p['source_window']['started_at'])<=stamp(p['source_window']['ended_at'])<=time.time()+300,'WINDOW')
    stamp(p['created_at']);need(p['verification']=='integrity','VERIFICATION')
    for role in ('code','runtime'):
        need(type(p[role]) is dict and set(p[role])=={'snapshot_id','manifest_sha256','tree_sha256'},'DEPENDENCY')
        for value in p[role].values():sha(value)
    return p

def validate_packet(p):
    fields={'format','source_id','generation','current','previous','points','protected','partial','snapshot_ids','index_sha256','repository_identity','collection','pin_sha256'}
    need(type(p) is dict and set(p)==fields and p['format']=='biliup-backup-collection-v1' and len(encoded(p))<=PACKET_LIMIT,'PACKET')
    sha(p['pin_sha256']);need(p['pin_sha256']==digest({k:v for k,v in p.items() if k!='pin_sha256'}),'PIN')
    index={k:v for k,v in p.items() if k not in ('repository_identity','collection','index_sha256','pin_sha256')}
    need(p['index_sha256']==digest(index),'INDEX_SHA');integer(p['generation'],1)
    need(type(p['points']) is list and len(p['points'])<=32,'POINT_LIMIT')
    for point in p['points']:
        validate_point(point);need(point['source_id']==p['source_id'] and point['generation']<=p['generation'],'POINT_GENERATION')
    need(len({point['id'] for point in p['points']})==len(p['points']),'DUPLICATE_POINT')
    if p['current'] is not None:
        validate_point(p['current']);need(p['current'] in p['points'] and p['current']['source_id']==p['source_id'],'CURRENT')
    if p['previous'] is not None:
        validate_point(p['previous']);need(p['previous'] in p['points'] and p['previous']['source_id']==p['source_id'],'PREVIOUS')
    if p['current'] is not None:
        need(all(point['generation']<=p['current']['generation'] for point in p['points']),'CURRENT_ORDER')
        if p['previous'] is not None:need(p['previous']['generation']<p['current']['generation'],'PREVIOUS_ORDER')
    for k in ('snapshot_ids','protected'):
        need(type(p[k]) is list and len(p[k])<=256 and p[k]==sorted(set(p[k])),'SNAPSHOT_SET')
        for value in p[k]:sha(value)
    need(set(p['protected'])<=set(p['snapshot_ids']),'PROTECTED_SOURCE')
    need({ref for point in p['points'] for ref in (point['snapshot_id'],point['code']['snapshot_id'],point['runtime']['snapshot_id'])}<=set(p['snapshot_ids']),'POINT_SNAPSHOTS')
    col=p['collection'];need(type(col) is dict and set(col)=={'sha256','files','dirs','bytes','max_files','max_dirs'},'COLLECTION')
    sha(col['sha256'])
    for k in ('files','dirs','bytes','max_files','max_dirs'):integer(col[k])
    need(1<=col['dirs']<=col['max_dirs']<=1024 and col['files']<=col['max_files']<=8192 and col['bytes']<=REPO_LIMIT,'SOURCE_GROWTH')
    need(type(p['repository_identity']) is dict and set(p['repository_identity'])=={'device','inode'},'REPO_IDENTITY')
    for value in p['repository_identity'].values():integer(value)
    return p

def same_generation(state,packet):
    old=state.get('current')
    if not old:return False
    need(packet['current']['generation']>=old['point']['generation'],'GENERATION_REGRESSION')
    if packet['current']['generation']!=old['point']['generation']:return False
    need(packet['current']==old['point'],'SAME_GENERATION_CONFLICT')
    if packet['pin_sha256']==old['pin_sha256']:return True
    # Only an index generation gap permits a fresh full copy, never a no-copy success.
    need(packet['generation']>packet['current']['generation'],'SAME_GENERATION_CONFLICT')
    return False

def capacity(actual,baseline,reserve=REPO_LIMIT):
    for n in (actual,baseline,reserve):integer(n)
    need(reserve<=REPO_LIMIT and actual+reserve+META_RESERVE<=baseline+ADDED_LIMIT,'ADDED_MONITOR_LIMIT')
    return {'scope':'this-mirror-root-only','actual_bytes':actual,'baseline_bytes':baseline,'added_bytes':max(0,actual-baseline),'admitted_full_repo_bytes':reserve,'added_monitor_limit_bytes':ADDED_LIMIT,'os_hard_limit':False}

def validate_reservations(c):
    need(type(c.get('other_reserved_bytes')) is int and c['other_reserved_bytes']==KNOWN_OTHER_R,'OTHER_RESERVATION_CONFIG')
    need(type(c.get('candidate_reserved_bytes')) is int and c['candidate_reserved_bytes']==CANDIDATE_R,'CANDIDATE_RESERVATION_CONFIG')
    integer(c.get('ssd_floor_bytes'));sha(c.get('reservation_evidence_sha256'))

def free_capacity(free,added,c,writing=False):
    integer(free);integer(added);validate_reservations(c)
    undrawn=max(0,ADDED_LIMIT-added) if writing else ADDED_LIMIT
    remaining=free-c['other_reserved_bytes']-c['candidate_reserved_bytes']-undrawn
    need(remaining>=c['ssd_floor_bytes']+META_RESERVE,'SSD_RESERVATIONS')
    return {'fresh_free_bytes':free,'other_reserved_bytes':KNOWN_OTHER_R,'candidate_reserved_bytes':CANDIDATE_R,'undrawn_this_mirror_bytes':undrawn,'floor_bytes':c['ssd_floor_bytes'],'metadata_margin_bytes':META_RESERVE,'reservation_atomic':False}

def validate_protections(c):
    need(type(c['protections']) is list and len(c['protections'])==4,'PROTECTION_REQUIRED')
    need(sum(p['role']=='offline-independent' for p in c['protections'])==1 and sum(p['role']=='pinned' for p in c['protections'])==3,'PROTECTION_REQUIRED')
    need(len({p['snapshot_id'] for p in c['protections'] if p['role']=='pinned'})==3,'PINNED_DISTINCT')
    for p in c['protections']:
        need(set(p)=={'role','directory','snapshot_id','manifest_sha256','verification','evidence_sha256'},'PROTECTION')
        need(name(p['directory']) in {x['name'] for x in c['adopted'] if x['type']=='directory'},'PROTECTION_DIRECTORY')
        for k in ('snapshot_id','manifest_sha256','evidence_sha256'):sha(p[k])
        need(p['verification'] in ('integrity','business-restore'),'PROTECTION_LEVEL')
        if p['role']=='offline-independent':need(p['verification']=='business-restore','OFFLINE_PROOF_LEVEL')

def protected_names(c):return {p['directory'] for p in c['protections']}
def retire_plan(state,c):
    old=state.get('previous')
    if not old:return []
    if old['directory'] in {x['name'] for x in c['adopted']} or old['directory'] in protected_names(c):return []
    need(re.fullmatch(r'generation-[0-9]+-[0-9a-f]{16}',old['directory']) is not None and old['directory'] not in {p['name'] for p in c['adopted']},'LEGACY_NOT_RECLAIMABLE')
    need(old['directory'] not in protected_names(c) and old['verification']=='integrity','PROTECTED_FULL')
    return [old]
def state_names(state):
    result=set()
    for role in ('current','previous'):
        if state.get(role):result.add(state[role]['directory'])
    pending=state.get('partial')
    if pending:
        result.add('.partial')
        if pending.get('target_directory'):result.add(pending['target_directory'])
        if pending.get('produced'):result.add(pending['produced']['directory'])
    return result

def assert_directory(p,identity=None):
    p=path(str(p));s=p.lstat();need(stat.S_ISDIR(s.st_mode),'DIRECTORY')
    if identity is not None:need([s.st_dev,s.st_ino]==identity,'DIRECTORY_CHANGED')
    return [s.st_dev,s.st_ino]
def known_inventory(root,c,state):
    need(not any((root/x).exists() for x in ('.mirror-state.json.next','.mirror-status.json.next')),'METADATA_UNKNOWN')
    allowed=CONTROL|{x['name'] for x in c['adopted']}|state_names(state)
    need({x.name for x in root.iterdir()}<=allowed,'UNKNOWN_RESIDUAL')
    for item in c['adopted']:
        p=root/item['name'];s=p.lstat()
        need([s.st_dev,s.st_ino]==[item['device'],item['inode']],'ADOPTED_CHANGED')
        need(('directory' if stat.S_ISDIR(s.st_mode) else 'symlink' if stat.S_ISLNK(s.st_mode) else 'file' if stat.S_ISREG(s.st_mode) else 'special')==item['type'],'ADOPTED_TYPE')
    for role in ('current','previous'):
        if state.get(role):assert_directory(root/state[role]['directory'],state[role]['identity'])

def usage(root):
    identity=lambda s:(s.st_dev,s.st_ino,s.st_uid,s.st_mode)
    expected=identity(root.lstat());need(stat.S_ISDIR(root.lstat().st_mode),'USAGE_ROOT')
    for attempt in range(2):
        need(identity(root.lstat())==expected and not root.is_symlink(),'USAGE_ROOT_CHANGED')
        result=subprocess.run(['/usr/bin/du','-sk',str(root)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=30)
        need(identity(root.lstat())==expected and not root.is_symlink(),'USAGE_ROOT_CHANGED')
        if result.returncode==0:
            need(len(result.stdout)<=4096,'USAGE_OUTPUT');return int(result.stdout.split()[0])*1024
    raise ValueError('USAGE_UNKNOWN')

def event(root,code,detail=None):
    raw=encoded({'time':now(),'code':code,'detail':detail or {}})+b'\n';need(len(raw)<=2048,'LOG_EVENT')
    p=root/'mirror.log';old=root/'mirror.log.1'
    for x in (p,old):
        if x.exists():
            s=x.lstat();need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=16384,'LOG_UNKNOWN')
    if p.exists() and p.stat().st_size+len(raw)>16384:os.replace(p,old);sync_dir(root)
    fd=os.open(p,os.O_WRONLY|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:need(os.write(fd,raw)==len(raw),'LOG_WRITE');os.fsync(fd)
    finally:os.close(fd)

def stop_process(process):
    # 所有调用均private session；退出清理有界，失败只标unknown，不盖过首错。
    try:os.killpg(process.pid,signal.SIGKILL)
    except ProcessLookupError:pass
    except OSError:return False
    try:process.wait(timeout=3)
    except (subprocess.TimeoutExpired,OSError):return False
    deadline=time.monotonic()+1
    while time.monotonic()<deadline:
        try:os.killpg(process.pid,0)
        except ProcessLookupError:return True
        except OSError:return False
        time.sleep(.05)
    return False

PROCESS_LABELS={'PROCESS','SOURCE_INDEX','RESTIC_SNAPSHOTS','RESTIC_DUMP','RESTIC_CHECK','LOCAL_WRITERS'}
def failure_detail(error):
    detail={'error':str(error) if type(error) is ValueError and re.fullmatch('[A-Z_]+',str(error)) else type(error).__name__,'source_ack':False}
    label=getattr(error,'command_label',None);code=getattr(error,'exit_code',None)
    if label in PROCESS_LABELS:detail['command']=label
    if type(code) is int and -255<=code<=255:detail['exit_code']=code
    process_detail=getattr(error,'process_detail',None)
    if type(process_detail) is dict:detail['process']=process_detail
    detail['cleanup_unknown']=bool(getattr(error,'cleanup_unknown',False))
    return detail

def limited_output(argv,limit,seconds=120,environment=None,label='PROCESS',accepted_codes=(0,),require_empty_stderr=False):
    need(label in PROCESS_LABELS and accepted_codes in ((0,),(0,1)),'PROCESS_LABEL')
    need(type(limit) is int and 0<limit<=MIB and 0<seconds<=3600,'PROCESS_BOUNDS')
    started=time.monotonic();deadline=started+seconds;process=None;first_error=None
    raw=bytearray();err=bytearray();opened={};exited_at=None
    detail={'phase':'spawn','stdout_bytes':0,'stderr_bytes':0,'stdout_eof':False,'stderr_eof':False,'child_exit_code':None}
    try:
        process=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment,close_fds=True,start_new_session=True)
        for stream,kind in ((process.stdout,'stdout'),(process.stderr,'stderr')):
            os.set_blocking(stream.fileno(),False);opened[stream.fileno()]=kind
        while True:
            code=process.poll();detail['child_exit_code']=code
            if code is not None and exited_at is None:exited_at=time.monotonic()
            if not opened and code is not None:break
            detail['phase']='drain' if opened else 'wait-exit'
            remaining=deadline-time.monotonic();need(remaining>0,'PROCESS_TIMEOUT')
            need(exited_at is None or not opened or time.monotonic()-exited_at<1,'PROCESS_PIPE_HELD')
            ready=select.select(list(opened),[],[],min(.1,remaining))[0]
            for fd in ready:
                kind=opened[fd]
                try:block=os.read(fd,16384)
                except BlockingIOError:continue
                if not block:
                    detail[kind+'_eof']=True;del opened[fd];continue
                detail[kind+'_bytes']+=len(block)
                if kind=='stdout':
                    need(len(raw)+len(block)<=limit,'OUTPUT_LIMIT');raw.extend(block)
                else:
                    need(len(err)+len(block)<=16384,'STDERR_LIMIT');err.extend(block)
        if require_empty_stderr:need(detail['stderr_bytes']==0,'PROCESS_STDERR')
        if code not in accepted_codes:
            error=ValueError('PROCESS_FAILED');error.exit_code=code;raise error
        detail['phase']='complete';return bytes(raw)
    except BaseException as error:
        error.command_label=label;error.process_detail=detail;first_error=error;raise
    finally:
        detail['elapsed_ms']=int((time.monotonic()-started)*1000)
        lower=bytes(err).lower()
        detail['stderr_categories']=[category for token,category in ((b'permission denied','permission'),(b'operation not permitted','permission'),(b'locked','lock'),(b'password','password'),(b'no such file','missing'),(b'input/output error','io'),(b'out of memory','memory')) if token in lower]
        detail['stderr_categories']=sorted(set(detail['stderr_categories']))
        if process is not None:
            clean=stop_process(process)
            for stream in (process.stdout,process.stderr):
                try:stream.close()
                except OSError:clean=False
            detail['terminated_exit_code']=process.returncode
            if not clean:
                if first_error is not None:first_error.cleanup_unknown=True
                else:
                    unknown=ValueError('PROCESS_CLEANUP_UNKNOWN');unknown.cleanup_unknown=True;unknown.command_label=label;unknown.process_detail=detail;raise unknown

def ssh_argv(c):
    need(re.fullmatch('[A-Za-z0-9.-]+',c['host']) is not None and re.fullmatch('[A-Za-z0-9_-]+',c['user']) is not None,'SSH_TARGET')
    return ['/usr/bin/ssh','-q','-i',str(path(c['ssh_key'])),'-o','BatchMode=yes','-o','ConnectTimeout=20','-o','StrictHostKeyChecking=yes','-o','IdentitiesOnly=yes','-o','ServerAliveInterval=30','-o','ServerAliveCountMax=3']
def index(c):
    raw=limited_output(ssh_argv(c)+[c['user']+'@'+c['host'],'bili-backup-index-v1'],PACKET_LIMIT,label='SOURCE_INDEX')
    value=json.loads(raw);need(raw in (encoded(value),encoded(value)+b'\n'),'PACKET_CANONICAL')
    return validate_packet(value)
def restic(c,repo,args,limit=512*1024,*,copy_lock=None):
    # Only read commands on our stable local stage, under the real copy EX lock.
    need(args and args[0] in ('snapshots','dump','check'),'READ_COMMAND_ONLY')
    need(type(copy_lock) is int,'COPY_LOCK_REQUIRED')
    root=path(c['copy_root']);repo=path(str(repo));need(repo.parent==root and repo.name=='.partial','LOCAL_STAGE_ONLY')
    actual=(root/'.copy.lock').lstat();held=os.fstat(copy_lock)
    need(stat.S_ISREG(held.st_mode) and held.st_nlink==1 and held.st_uid==os.getuid() and (held.st_dev,held.st_ino)==(actual.st_dev,actual.st_ino),'COPY_LOCK_IDENTITY')
    fcntl.flock(copy_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    environment={'PATH':'/usr/bin:/bin','LANG':'C','RESTIC_PASSWORD_FILE':str(path(c['password_file'])),'GOMAXPROCS':'2','RESTIC_READ_CONCURRENCY':'2'}
    label={'snapshots':'RESTIC_SNAPSHOTS','dump':'RESTIC_DUMP','check':'RESTIC_CHECK'}[args[0]]
    seconds=900 if args[0]=='check' else 60
    # No cache or restic lock writes; content checks before/after remain mandatory.
    return limited_output([str(path(c['restic_bin'])),'--no-cache','--no-lock','--repo',str(repo),*args],limit,seconds,environment,label=label)

def collection(repo,expected_identity):
    # 逐文件64KiB读取；最多8192文件/1024目录/4MiB元数据RAM；不持久逐pack清单。
    parent=os.open(repo.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    root=os.open(repo.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
    rows=[];files=0;dirs=0;size=0;metadata=0;physical=0;deadline=time.monotonic()+180
    def resources():
        import resource
        rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform!='darwin':rss*=1024
        need(rss<=128*MIB and time.monotonic()<=deadline,'COLLECTION_RESOURCE_LIMIT')
    def root_check():
        s=os.stat(repo.name,dir_fd=parent,follow_symlinks=False)
        need(stat.S_ISDIR(s.st_mode) and [s.st_dev,s.st_ino]==expected_identity and [os.fstat(root).st_dev,os.fstat(root).st_ino]==expected_identity,'COPY_ROOT_CHANGED')
    def walk(fd,rel,depth):
        nonlocal files,dirs,size,metadata,physical
        resources();need(depth<=32,'DEPTH');root_check();info=os.fstat(fd)
        dirs+=1;need(dirs<=1024,'DIRECTORY_LIMIT')
        row={'path':rel,'type':'directory','mode':stat.S_IMODE(info.st_mode)};rows.append(row);metadata+=len(encoded(row))
        physical+=max(info.st_size,info.st_blocks*512)
        with os.scandir(fd) as entries:
            for entry in entries:
                need(len(entry.name)<=255 and not any(ord(x)<32 for x in entry.name),'OBJECT_NAME')
                name=entry.name if rel=='.' else rel+'/'+entry.name;need(len(name)<=1024,'OBJECT_PATH')
                s=os.stat(entry.name,dir_fd=fd,follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode):
                    child=os.open(entry.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    try:need((os.fstat(child).st_dev,os.fstat(child).st_ino)==(s.st_dev,s.st_ino),'OBJECT_CHANGED');walk(child,name,depth+1)
                    finally:os.close(child)
                else:
                    need(stat.S_ISREG(s.st_mode),'OBJECT_TYPE');files+=1;need(files<=8192,'FILE_LIMIT')
                    child=os.open(entry.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                    try:
                        before=os.fstat(child);need((before.st_dev,before.st_ino,before.st_size)==(s.st_dev,s.st_ino,s.st_size),'OBJECT_CHANGED')
                        h=hashlib.sha256();n=0
                        while True:
                            resources();block=os.read(child,65536)
                            if not block:break
                            n+=len(block);need(size+n<=REPO_LIMIT,'SOURCE_GROWTH');h.update(block)
                        after=os.fstat(child);need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns) and n==before.st_size,'OBJECT_CHANGED')
                        os.fsync(child)
                    finally:os.close(child)
                    size+=n;physical+=max(s.st_size,s.st_blocks*512)
                    row={'path':name,'type':'file','mode':stat.S_IMODE(s.st_mode),'bytes':n,'sha256':h.hexdigest()};metadata+=len(encoded(row));rows.append(row)
                need(metadata<=4*MIB and physical<=REPO_LIMIT,'COLLECTION_LIMIT')
        os.fsync(fd);root_check()
    try:
        root_check();walk(root,'.',0);rows.sort(key=lambda x:x['path'])
        h=hashlib.sha256();h.update(b'[')
        for n,row in enumerate(rows):
            if n:h.update(b',')
            h.update(encoded(row))
        h.update(b']');root_check()
        return {'sha256':h.hexdigest(),'files':files,'dirs':dirs,'bytes':size,'max_files':8192,'max_dirs':1024}
    finally:os.close(root);os.close(parent)

# 本机固定历史记录；独立 proof 放在历史 evidence 同级，不更改历史文件。
OLD_ENTRY_SHA='b6c5a3adf2a16a34acae9b290d2a9af0dc0ed985aac18c362d569b6fe92812a9'
OLD_CONFIG_SHA='29a62d187a775763025f80b99b4ab1df504a4de28c371d700626864012f75cfc'
OLD_EVIDENCE_SHA='097f8f8eb9991f1573984167ba6f1263709319ae5dd96f048b739e13c52ef4ee'
OLD_TRANSACTION_SHA='370ceede351421d7e8bb36a7e64e967d2c89a2d70da23e47785bb824b83d263b'

def validate_inheritance(c,evidence_path,evidence,entry):
    parent=evidence_path.parent
    ps=parent.lstat()
    need(stat.S_ISDIR(ps.st_mode) and ps.st_uid==os.getuid() and not ps.st_mode&0o077,'PROOF_PARENT')
    p=path(str(parent/'mirror-policy-inheritance.json'))
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o600 and st.st_size<=8192,'PROOF_FILE')
        raw=os.read(fd,8193);end=os.fstat(fd);same=p.lstat()
        need(len(raw)==st.st_size and (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_mode,st.st_uid,st.st_nlink)==(end.st_dev,end.st_ino,end.st_size,end.st_mtime_ns,end.st_mode,end.st_uid,end.st_nlink)==(same.st_dev,same.st_ino,same.st_size,same.st_mtime_ns,same.st_mode,same.st_uid,same.st_nlink),'PROOF_CHANGED')
    finally:os.close(fd)
    adoption_path=path(str(parent/'mirror-policy-adoption.json'))
    adoption_fd=os.open(adoption_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        a=os.fstat(adoption_fd)
        need(stat.S_ISREG(a.st_mode) and a.st_nlink==1 and a.st_uid==os.getuid() and stat.S_IMODE(a.st_mode)==0o600 and a.st_size<=4096,'ADOPTION_FILE')
        adoption_raw=os.read(adoption_fd,4097);b=os.fstat(adoption_fd);q=adoption_path.lstat()
        need(len(adoption_raw)==a.st_size and (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns,a.st_mode,a.st_uid,a.st_nlink)==(b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns,b.st_mode,b.st_uid,b.st_nlink)==(q.st_dev,q.st_ino,q.st_size,q.st_mtime_ns,q.st_mode,q.st_uid,q.st_nlink),'ADOPTION_CHANGED')
    finally:os.close(adoption_fd)
    adoption=json.loads(adoption_raw,object_pairs_hook=lambda items:no_duplicate_pairs(items))
    need(type(adoption) is dict and set(adoption)=={'format','proof_sha256','old_entry_sha256','new_entry_sha256'} and adoption['format']=='mirror-policy-adoption-v1' and adoption['proof_sha256']==hashlib.sha256(raw).hexdigest() and adoption['old_entry_sha256']==OLD_ENTRY_SHA and adoption['new_entry_sha256']==hashlib.sha256(Path(entry).read_bytes()).hexdigest(),'PROOF_APPROVAL_UNKNOWN')
    pairs=json.loads(raw,object_pairs_hook=lambda pairs: no_duplicate_pairs(pairs))
    keys={'format','old_entry_sha256','new_entry_sha256','old_evidence_sha256','old_transaction_sha256','old_config_sha256','new_config_sha256','old_state_sha256','new_state_sha256','old_max_age','new_max_age'}
    need(type(pairs) is dict and set(pairs)==keys and pairs['format']=='mirror-policy-inheritance-v1','PROOF_SCHEMA')
    for k in keys-{'format','old_max_age','new_max_age'}:sha(pairs[k])
    need(type(pairs['old_max_age']) is int and pairs['old_max_age']==7200 and type(pairs['new_max_age']) is int and pairs['new_max_age']==108000,'PROOF_AGE')
    old=dict(c,entry_sha256=OLD_ENTRY_SHA,source_max_age_seconds=7200)
    need(evidence['mac_entry_sha256']==OLD_ENTRY_SHA and c['local_recovery_evidence_sha256']==OLD_EVIDENCE_SHA and pairs['old_entry_sha256']==OLD_ENTRY_SHA and pairs['new_entry_sha256']==hashlib.sha256(Path(entry).read_bytes()).hexdigest() and pairs['new_entry_sha256']==c['entry_sha256'] and pairs['old_evidence_sha256']==OLD_EVIDENCE_SHA and pairs['old_transaction_sha256']==OLD_TRANSACTION_SHA and pairs['old_config_sha256']==OLD_CONFIG_SHA and digest(old)==OLD_CONFIG_SHA and pairs['new_config_sha256']==digest(c) and c['source_max_age_seconds']==108000,'PROOF_BINDING')
    after_parent=parent.lstat();need((ps.st_dev,ps.st_ino,ps.st_mode,ps.st_uid)==(after_parent.st_dev,after_parent.st_ino,after_parent.st_mode,after_parent.st_uid),'PROOF_PARENT_CHANGED')
    transaction=read_json(evidence_path.with_name('transaction.json'),16384)
    need(hashlib.sha256(evidence_path.with_name('transaction.json').read_bytes()).hexdigest()==OLD_TRANSACTION_SHA and transaction.get('phase')=='default-qualified' and transaction.get('accepted') is True,'PROOF_TRANSACTION')
    return pairs

def no_duplicate_pairs(pairs):
    value={}
    for key,item in pairs:
        need(key not in value,'PROOF_DUPLICATE');value[key]=item
    return value

def config(entry):
    value=os.environ.get('BILI_LONGTERM_MIRROR_CONFIG');need(bool(value),'EXPLICIT_CONFIG_REQUIRED')
    config_path=path(value);s=config_path.lstat();need(s.st_uid==os.getuid() and stat.S_IMODE(s.st_mode)==0o600,'CONFIG_OWNER')
    c=read_json(config_path,65536)
    need(c.get('format')=='biliup-longterm-mirror-config-v1','CONFIG')
    need(c.get('entry_sha256')==hashlib.sha256(Path(entry).read_bytes()).hexdigest(),'ENTRY_BINDING')
    root=path(c['copy_root']);mount=path(c['mount_path']);need(mount.is_dir() and os.path.ismount(mount),'MOUNT_MISSING')
    need(root!=mount and root.resolve().is_relative_to(mount.resolve()),'MOUNT_ESCAPE')
    s=root.lstat();need(stat.S_ISDIR(s.st_mode) and s.st_uid==os.getuid() and not s.st_mode&0o022 and s.st_dev==mount.stat().st_dev==c['expected_device'] and s.st_ino==c['expected_root_inode'],'MOUNT_IDENTITY')
    need(type(c['source_id']) is str and 0<len(c['source_id'])<=128,'SOURCE')
    integer(c['baseline_bytes']);sha(c['baseline_evidence_sha256']);sha(c['source_installation_evidence_sha256'])
    if 'local_recovery_evidence_path' in c:
        evidence_path=path(c['local_recovery_evidence_path']);evidence=read_json(evidence_path,8192)
        need(hashlib.sha256(evidence_path.read_bytes()).hexdigest()==c['local_recovery_evidence_sha256'],'RECOVERY_EVIDENCE_BINDING')
        need(evidence['source_installation_evidence_sha256']==c['source_installation_evidence_sha256'],'RECOVERY_EVIDENCE_BINDING')
        if evidence['mac_entry_sha256']!=c['entry_sha256']:
            validate_inheritance(c,evidence_path,evidence,entry)
        if evidence.get('schema')=='biliup-mac-retention/v1':
            retired=evidence['retired_held']
            need(retired=={'device':16777244,'inode':10393378,'name':'held-gen3-10393378','type':'directory'} and retired not in c['adopted'] and not (root/retired['name']).exists() and not (root/retired['name']).is_symlink(),'RETIREMENT_BINDING')
            need(evidence['retained_good'] in c['adopted'],'RECOVERY_ADOPTION_BINDING')
            sha(evidence['equivalence_sha256']);sha(evidence['previous_recovery_evidence_sha256'])
        else:
            need(evidence['held'] in c['adopted'] and evidence['retained_good'] in c['adopted'],'RECOVERY_ADOPTION_BINDING')
        transaction=read_json(evidence_path.with_name('transaction.json'),16384)
        ready=transaction.get('phase')=='default-qualified' and transaction.get('accepted') is True
        if transaction.get('phase')=='default-attempt-claimed':
            ready=transaction.get('executor_parent_pid')==os.getppid() and hashlib.sha256((root/'mirror-state.json').read_bytes()).hexdigest()==transaction.get('allowed_start_state_sha256')
        need(ready,'RECOVERY_NOT_READY')
    need(type(c['adopted']) is list and len(c['adopted'])<=32,'ADOPTION_LIMIT')
    for item in c['adopted']:
        need(set(item)=={'name','type','device','inode'},'ADOPTION');name(item['name']);need(item['name'] not in CONTROL and item['name']!='.partial','ADOPTION_RESERVED')
    need(len({x['name'] for x in c['adopted']})==len(c['adopted']),'ADOPTION_DUPLICATE')
    validate_reservations(c)
    validate_protections(c)
    freshness_policy(c['source_max_age_seconds'])
    if c.get('bootstrap_link_directory') is not None:need(c['bootstrap_link_directory'] in protected_names(c),'BOOTSTRAP_UNVERIFIED')
    need(re.fullmatch('/[A-Za-z0-9_./-]+',c['remote_repository']) is not None,'REMOTE_REPOSITORY')
    return c,root

def external_writer_check(root):
    raw=limited_output(['/usr/sbin/lsof','-nP','-F','pfa','+D',str(root)],MIB,30,label='LOCAL_WRITERS',accepted_codes=(0,1),require_empty_stderr=True)
    pid=None
    for line in raw.decode('ascii').splitlines():
        if line.startswith('p'):pid=int(line[1:])
        if line.startswith('a') and line[1:] in ('w','u'):need(pid==os.getpid(),'EXTERNAL_WRITER')

def refused_status(c,root,state,before,error):
    current=state.get('current') if state else None
    pending=state.get('partial') if state else None
    value={'time':now(),'result':'held-after-produced' if pending and pending.get('produced') else 'refused','source_ack':False,'failure':failure_detail(error),'source_state_known':before is not None,'current_generation':current['point']['generation'] if current else None,'local_verified_at':current['verified_at'] if current else None,'pending_generation':pending.get('generation') if pending else None}
    if current:
        value['mirror_data_ended_at']=current['point']['source_window']['ended_at'];value['mirror_age_seconds']=max(0,time.time()-stamp(value['mirror_data_ended_at']));value['mirror_stale']=source_stale(value['mirror_age_seconds'],c['source_max_age_seconds'])
    if before and before.get('current'):
        value['source_generation']=before['current']['generation'];value['source_data_ended_at']=before['current']['source_window']['ended_at'];value['source_age_seconds']=max(0,time.time()-stamp(value['source_data_ended_at']));value['source_stale']=source_stale(value['source_age_seconds'],c['source_max_age_seconds'])
    atomic(root,'mirror-status.json',value,8192)

def run(c,root,entry):
    lock=os.open(root/'.copy.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    state=None;before=None;acquired=False
    try:
        s=os.fstat(lock);need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==os.getuid(),'LOCK')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);acquired=True
        locked_c,locked_root=config(entry)
        need(locked_c==c and locked_root==root,'CONFIG_CHANGED')
        state=read_json(root/'mirror-state.json',STATE_LIMIT) if (root/'mirror-state.json').exists() else {'format':'biliup-longterm-mirror-state-v1','policy_sha256':digest(c),'current':None,'previous':None,'partial':None}
        need(state['format']=='biliup-longterm-mirror-state-v1' and state['policy_sha256']==digest(c),'POLICY_CHANGED');known_inventory(root,c,state)
        need(state['partial'] is None,'PARTIAL_HELD')
        before=index(c);need(before['source_id']==c['source_id'],'SOURCE_IDENTITY')
        source_eligible(before)
        need({p['snapshot_id'] for p in c['protections'] if p['role']=='pinned'}<=set(before['protected']),'PINNED_PROTECTION_MISSING')
        age=source_age(before['current']['source_window']['ended_at'])
        need(not source_stale(age,c['source_max_age_seconds']),'SOURCE_STALE')
        if same_generation(state,before):
            status={'time':now(),'result':'same-generation-no-copy','source_generation':before['current']['generation'],'source_index_generation':before['generation'],'source_age_seconds':age,'source_stale':source_stale(age,c['source_max_age_seconds']),'source_ack':False,'local_verified_at':state['current']['verified_at']}
            atomic(root,'mirror-status.json',status,8192);event(root,'SAME_GENERATION',status);return
        retire=retire_plan(state,c);budget=capacity(usage(root),c['baseline_bytes'])
        fs=os.statvfs(root);free_capacity(fs.f_bavail*fs.f_frsize,budget['added_bytes'],c)
        pending={'generation':before['generation'],'point':before['current'],'reserved_bytes':REPO_LIMIT,'target_directory':'generation-'+str(before['generation'])+'-'+before['current']['snapshot_id'][:16],'pin_sha256':before['pin_sha256'],'phase':'admitted','produced':None,'retire':retire,'cleanup_success':[]}
        state['partial']=pending;atomic(root,'mirror-state.json',state,STATE_LIMIT)
        process=None
        try:
            stage=root/'.partial';need(not stage.exists() and not stage.is_symlink(),'PARTIAL_UNKNOWN');stage.mkdir(mode=0o700);identity=assert_directory(stage);pending['identity']=identity;atomic(root,'mirror-state.json',state,STATE_LIMIT)
            opts=['/usr/bin/rsync','-a','--delete','--rsync-path=rsync --bili-index-sha='+before['pin_sha256']]
            previous=state['current']['directory'] if state['current'] else c.get('bootstrap_link_directory')
            if previous:opts+=['--link-dest='+str(root/name(previous))]
            import shlex
            opts+=['-e',shlex.join(ssh_argv(c)),c['user']+'@'+c['host']+':'+c['remote_repository']+'/',str(stage)+'/']
            process=subprocess.Popen(opts,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,start_new_session=True)
            copy_deadline=time.monotonic()+600
            while process.poll() is None:
                need(time.monotonic()<copy_deadline,'COPY_TIMEOUT')
                actual=usage(root);need(actual<=c['baseline_bytes']+ADDED_LIMIT,'ADDED_MONITOR_LIMIT')
                fs=os.statvfs(root);free_capacity(fs.f_bavail*fs.f_frsize,max(0,actual-c['baseline_bytes']),c,True)
                assert_directory(stage,identity);time.sleep(.25)
            need(process.returncode==0,'RSYNC_FAILED')
            stopped=stop_process(process)
            process=None  # 已完成本次有界收尾；不得在后续长校验错误后重发旧PID/PGID。
            if not stopped:
                unknown=ValueError('RSYNC_CLEANUP_UNKNOWN');unknown.cleanup_unknown=True;raise unknown
            need(usage(root)<=c['baseline_bytes']+ADDED_LIMIT,'ADDED_MONITOR_LIMIT')
            after=index(c);need(after['pin_sha256']==before['pin_sha256'] and after==before,'SOURCE_DRIFT')
            need(collection(stage,identity)==before['collection'],'COPIED_COLLECTION_MISMATCH')
            external_writer_check(root)
            snapshots=json.loads(restic(c,stage,['snapshots','--json'],copy_lock=lock))
            need(type(snapshots) is list and sorted(x['id'] for x in snapshots)==before['snapshot_ids'],'COPIED_SNAPSHOT_SET')
            for point in [before['current']]:
                probes=[point]+[point[k] for k in ('code','runtime')]+[p for p in c['protections'] if p['role']=='pinned']
                for probe in probes:
                    raw=restic(c,stage,['dump',probe['snapshot_id'],'payload/manifest.json'],MIB,copy_lock=lock)
                    need(hashlib.sha256(raw).hexdigest()==probe['manifest_sha256'],'EXACT_MANIFEST')
            restic(c,stage,['check','--read-data'],copy_lock=lock);assert_directory(stage,identity)
            need(collection(stage,identity)==before['collection'],'POSTCHECK_COLLECTION_MISMATCH')
            external_writer_check(root)
            age=source_age(before['current']['source_window']['ended_at'])
            need(not source_stale(age,c['source_max_age_seconds']),'SOURCE_STALE_DURING_VERIFICATION')
            directory='generation-'+str(before['generation'])+'-'+before['current']['snapshot_id'][:16]
            target=root/directory;need(not target.exists() and not target.is_symlink(),'DESTINATION_EXISTS')
            stage.rename(target);sync_dir(root)
            item={'directory':directory,'identity':identity,'point':before['current'],'pin_sha256':before['pin_sha256'],'collection':before['collection'],'snapshot_set_sha256':digest(before['snapshot_ids']),'verification':'integrity','verified_at':now(),'source_ack':False}
            pending['produced']=item;pending['phase']='verified';atomic(root,'mirror-state.json',state,STATE_LIMIT)
            for old in retire:
                need(old['directory'] not in protected_names(c),'PROTECTED_FULL');assert_directory(root/old['directory'],old['identity'])
                shutil.rmtree(root/old['directory']);sync_dir(root);pending['cleanup_success'].append(old['directory']);atomic(root,'mirror-state.json',state,STATE_LIMIT)
            budget=capacity(usage(root),c['baseline_bytes'],0)
            fs=os.statvfs(root);budget['ssd_reservations']=free_capacity(fs.f_bavail*fs.f_frsize,budget['added_bytes'],c,True)
            event(root,'LOCAL_VERIFIED',{'source_generation':before['current']['generation'],'source_index_generation':before['generation'],'source_age_seconds':age,'source_stale':source_stale(age,c['source_max_age_seconds']),'source_ack':False,'usage':budget})
            atomic(root,'mirror-status.json',{'time':now(),'result':'local-integrity-only','source_generation':before['current']['generation'],'source_index_generation':before['generation'],'source_age_seconds':age,'source_stale':source_stale(age,c['source_max_age_seconds']),'source_ack':False,'usage':budget},8192)
            final={**state,'previous':state['current'],'current':item,'partial':None};atomic(root,'mirror-state.json',final,STATE_LIMIT)
        except BaseException as error:
            cleanup_unknown=bool(getattr(error,'cleanup_unknown',False))
            if process is not None:cleanup_unknown=not stop_process(process) or cleanup_unknown
            pending['cleanup_unknown']=cleanup_unknown
            pending['phase']='unknown';pending['error']=type(error).__name__;state['partial']=pending
            try:atomic(root,'mirror-state.json',state,STATE_LIMIT)
            except BaseException:error.persistence_unknown=True
            try:event(root,'HELD',failure_detail(error))
            except BaseException:pass
            raise
    except BaseException as error:
        if acquired:
            try:refused_status(c,root,state,before,error)
            except BaseException:error.status_persistence_unknown=True
        raise
    finally:os.close(lock)

def main():
    def terminate(signum,frame):raise InterruptedError('MIRROR_INTERRUPTED')
    signal.signal(signal.SIGTERM,terminate)
    root=None
    try:
        c,root=config(sys.argv[1]);run(c,root,sys.argv[1])
    except BaseException as error:
        if root is not None:
            try:event(root,'REFUSED',failure_detail(error))
            except BaseException:pass
        else:sys.stderr.write('[longterm mirror] configuration refused\n')
        raise SystemExit(1)
if __name__=='__main__':main()
PYMIRROR
