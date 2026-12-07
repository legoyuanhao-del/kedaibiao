"""Fixed root dispatcher for one Bili channel. No arbitrary paths or commands."""
import re,fcntl,hashlib,importlib.util,json,os,stat,subprocess,sys,time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

ROOT=Path('/var/lib/bili-release-channel')
INSTALL=Path('/usr/local/libexec/bili-release-channel')
WORKER=INSTALL/'release_channel.py'
POLICY=Path('/var/lib/bili-release-channel/policy.json')
RESERVATION=ROOT/'reservation.json'
M=1024**2
ENGINE_SHA='d370971e002a6787cd09c885b2a2e1a010774b10cd2b5f45ca2c900c214182d9'
WORKER_SHA='8efd224aae897496ed61de0f31fbdaa309f9e34c969e6abb58c951f604fa240a'

def need(ok,code):
    if not ok:raise RuntimeError(code)
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def digest(v):return hashlib.sha256(canonical(v)).hexdigest()
def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)
def atomic(path,value,once=False):
    raw=canonical(value);need(len(raw)<=24*M,'ROOT_RECORD_SIZE')
    tmp=path.with_name('.'+path.name+'.next')
    need(not once or not os.path.lexists(path),'INTENT_ALREADY_EXISTS')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
    try:
        os.fchown(fd,0,1001);pos=0
        while pos<len(raw):
            n=os.write(fd,raw[pos:]);need(n>0,'ROOT_WRITE_ZERO');pos+=n
        os.fsync(fd)
    finally:os.close(fd)
    os.replace(tmp,path);sync_dir(path.parent)
def load_worker():
    s=WORKER.lstat();need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022 and s.st_nlink==1,'WORKER_BOUNDARY')
    raw=WORKER.read_bytes();need(hashlib.sha256(raw).hexdigest()==WORKER_SHA,'WORKER_PIN')
    spec=importlib.util.spec_from_file_location('fixed_release_channel',WORKER)
    w=importlib.util.module_from_spec(spec);sys.modules[spec.name]=w;spec.loader.exec_module(w)
    need(hashlib.sha256(WORKER.read_bytes()).hexdigest()==WORKER_SHA,'WORKER_CHANGED');return w
def engine_module(w,q):
    if q['schema']==w.V2_SCHEMA:return w.protection_v2()
    e=w.load_module('restic_backup',w.ENGINE,ENGINE_SHA);e.LONGTERM_CONFIG_UID=1000;return e
@contextmanager
def repository(e):
    if getattr(e,'MODE_V2',False):
        with e.repository_lock(None):yield
        return
    # Same original lock, not an inherited/reentrant lock or a second backup lock.
    owner=SimpleNamespace(command=['/home/ubuntu/bili-learning-hub/tools/restic','-r','/var/backups/bili-learning-hub-restic'],
                          lock_file=Path('/var/backups/.bili-learning-hub-restic.biliup.lock'),longterm_profile=True,binding_action=True)
    with e.repository_lock(owner):
        # The original guard reads a UID1000 journal using os.getuid(). Root has
        # its own fixed, read-only guard; the business engine still runs its full guard.
        journal=e.LONGTERM_RUN/e.BINDING_JOURNAL
        need(not os.path.lexists(e.LONGTERM_RUN/'.next'),'BINDING_PENDING')
        if os.path.lexists(journal):
            r=json.loads(e.lt_read(journal,131072,owner=1000))
            need(r.get('schema')=='bili-release-binding-v1' and r.get('phase') in e.BINDING_SAFE,'BINDING_PENDING')
        yield
def meter(e,remaining_verify=0):
    owner=SimpleNamespace(command=['/home/ubuntu/bili-learning-hub/tools/restic','-r','/var/backups/bili-learning-hub-restic'])
    fn=e.lt_joint_budget(owner,e.lt_config('/etc/bili-learning-hub/longterm-backup.json'))
    fn(additional=remaining_verify)
    r=owner.longterm_joint_report
    need(r['ordinary_free_bytes']-remaining_verify>=1024*M,'REAL_DISK_FREE_FLOOR')
    return r
def used(w):
    # Exactly the worker's control accounting; root backups/ledger live inside ROOT.
    value=w.allocated(ROOT)+w.allocated(w.STATE)
    return value
def read(w,path,cap=16384):return w.strict(w.read_regular(path,cap,owner=0))
def boot_id():return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
def show(unit):
    props=('LoadState','ActiveState','SubState','Result','ExecMainStatus','ExecMainCode','MainPID','InvocationID','ControlGroup','Type','User','Group','KillMode','MemoryMax','TasksMax','RuntimeMaxUSec','WorkingDirectory','UMask','RemainAfterExit')
    p=subprocess.run(['/usr/bin/systemctl','show',unit,'--no-pager',*['--property='+k for k in props]],capture_output=True,text=True,timeout=10)
    need(len(p.stdout)<=16384 and len(p.stderr)<=4096,'UNIT_SHOW_LIMIT')
    return dict(line.split('=',1) for line in p.stdout.splitlines() if '=' in line)
def empty_group(unit,info):
    cg=info.get('ControlGroup') or '/system.slice/'+unit
    need(cg=='/system.slice/'+unit,'UNIT_CGROUP')
    root=Path('/sys/fs/cgroup'+cg)
    if not root.exists():return True
    for p in root.rglob('cgroup.procs'):
        if p.read_text().strip():return False
    return True
def terminal(unit,info):
    return info.get('LoadState')=='loaded' and info.get('MainPID')=='0' and (
        info.get('SubState') in ('exited','failed','dead') or info.get('ActiveState') in ('failed','inactive')) and empty_group(unit,info)
def observed(w,policy):
    w.release_inventory(policy)
    retained=0;records=list(w.STATE.glob('*/release.json'));need(len(records)<=32,'RETAINED_RECORD_LIMIT')
    for p in records:
        r=w.strict(w.read_regular(p,16384));name=w.release_id(r['releaseId']);target=w.RR/'releases'/name
        if os.path.lexists(target):
            st=target.lstat();need(stat.S_ISDIR(st.st_mode) and st.st_ino==r['ino'],'RETAINED_IDENTITY');retained+=w.allocated(target)
    base=w.strict(w.read_regular(w.STATE/'cache-baseline.json',16384))['bytes']
    cache=max(0,w.allocated(w.ASSETS/'.npm-cache')+w.allocated(w.ASSETS/'.tmp')-base)
    controls=used(w);need(controls<=policy['controlBytes'],'CONTROL_LIMIT')
    # Keep a bounded control/journal envelope, rather than releasing space we may write next.
    return max(policy['controlBytes'],retained+cache+controls+w.allocated(INSTALL))
def plan_digest(q):return digest({k:v for k,v in q.items() if k!='action'})
def grant(w,e,policy,q,phase='admitted',held=None):
    old=e.lt_publication_reservation()
    active=None if q is None else {'requestId':q['requestId'],'planSha256':plan_digest(q),'action':q['action'],
        'unit':'bili-release-'+q['requestId']+'-'+q['action']+'.service','bootId':boot_id(),'phase':phase}
    n={'schema':'bili-release-reservation/v1','revision':old['revision']+1,'heldBytes':observed(w,policy) if held is None else held,
       'controlHeldBytes':policy['controlBytes'],'active':active}
    need(0<=n['controlHeldBytes']<=n['heldBytes'],'GRANT_OBSERVATION');atomic(RESERVATION,n);return n
def paths(q):
    folder=ROOT/'transactions'/q['requestId'];return folder,folder/(q['action']+'.intent.json'),folder/(q['action']+'.result.json')
def same_plan(w,q,folder):
    p=folder/'plan.json';value={'planSha256':plan_digest(q),'requestId':q['requestId'],'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],'manifestSha256':q['manifestSha256']}
    if q['schema']==w.V2_SCHEMA:value.update(schema=q['schema'],protection=q['protection'])
    if p.exists():need(read(w,p)==value,'REQUEST_PLAN_CHANGED')
    else:atomic(p,value,once=True)
def summarize(w,q,folder):
    _,intent,result=paths(q)
    if result.exists():return read(w,result)
    r={'schema':w.RECEIPT,'requestId':q['requestId'],'action':q['action'],'manifestSha256':q['manifestSha256'],
       'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],'status':'running_or_unknown' if intent.exists() else 'not_started',
       'supervisorVerified':False}
    return r
def early_failure_authorization(w,q):
    folder=paths(q)[0];path=folder/'early-initialization-authorization.json'
    auth=read(w,path)
    need(auth.get('schema')=='bili-early-initialization-authorization/v1','EARLY_AUTH_SCHEMA')
    for k,v in (('requestId',q['requestId']),('planSha256',plan_digest(q)),('manifestSha256',q['manifestSha256']),('releaseId',q['releaseId']),('expectedCurrent',q['expectedCurrent']),('action','prepare-build')):
        need(auth.get(k)==v,'EARLY_AUTH_BINDING')
    return auth

def verify_early_failure(w,e,q,auth):
    need(q['action']=='prepare-build','EARLY_ACTION')
    need(auth.get('workerSha256')==WORKER_SHA,'EARLY_WORKER_CHANGED')
    folder,intent_path,result_path=paths(q)
    need((folder/'plan.json').is_file(),'EARLY_PLAN_MISSING');same_plan(w,q,folder)
    intent=read(w,intent_path);unit=w.unit_name(q['requestId'],'prepare-build')
    need(intent.get('requestId')==q['requestId'] and intent.get('planSha256')==plan_digest(q) and intent.get('unit')==unit,'EARLY_INTENT_BINDING')
    info=show(unit)
    need(auth.get('unit')==unit and intent.get('bootId')==auth.get('bootId')==boot_id(),'EARLY_BOOT_UNIT')
    need(info.get('InvocationID')==auth.get('invocationId') and re.fullmatch('[0-9a-f]{32}',str(auth.get('invocationId',''))),'EARLY_INVOCATION')
    need(terminal(unit,info),'EARLY_NOT_TERMINAL')
    need(all(info.get(k)==v for k,v in {'User':'ubuntu','Group':'1001','Type':'exec','RemainAfterExit':'yes','KillMode':'control-group','MemoryMax':'805306368','TasksMax':'96','RuntimeMaxUSec':'40min','WorkingDirectory':'/','UMask':'0077','Result':'exit-code','ExecMainStatus':'1','ExecMainCode':'1'}.items()),'EARLY_UNIT_BOUNDARY')
    raw=w.read_regular(folder/'prepare-build.stdout',131072,owner=0)
    need(w.sha(raw)==auth.get('stdoutSha256'),'EARLY_STDOUT_CHANGED')
    lines=raw.splitlines();need(len(lines)==1,'EARLY_STDOUT_LINES')
    need(w.strict(lines[0])=={'schema':w.RECEIPT,'requestId':q['requestId'],'action':'prepare-build','status':'rejected_or_unknown','code':'PermissionError'},'EARLY_OUTPUT_SHAPE')
    need(not os.path.lexists(w.STATE/q['requestId']),'EARLY_WORKER_STATE_PRESENT')
    slot=w.STATE/'slot.json'
    if slot.exists():need(w.strict(w.read_regular(slot,16384)).get('requestId')!=q['requestId'],'EARLY_WORKER_SLOT_PRESENT')
    need(w.target_and_stages_absent(q),'EARLY_CANDIDATE_OR_STAGE')
    need(not any((w.ASSETS/'.staging').iterdir()) and not any((w.ASSETS/'.tmp').iterdir()),'EARLY_BUILD_RESIDUE')
    need(not any((folder/name).exists() for name in ('activate.intent.json','rollback.intent.json')),'EARLY_SWITCH_INTENT')
    # The original root inbox is still authoritative; no substituted source or plan.
    inbox=w.validate_envelope(w.strict(w.read_regular(w.INBOX/(q['requestId']+'.json'),w.MAX_WIRE,owner=0)))
    need(inbox==q,'EARLY_INBOX_CHANGED')
    failed_closeout_health(w,q)
    need(w.sha(e_safe_read_gate(w))==auth.get('gateSha256'),'EARLY_GATE_CHANGED')
    ownership=backup_partial_owner(w,e)
    need(ownership==auth.get('backupOwnership') and ownership['partial'] is None,'EARLY_PROTECTION_CHANGED')
    journal=e.lt_read(e.LONGTERM_RUN/e.BINDING_JOURNAL,131072,owner=1000)
    need(w.sha(journal)==auth.get('bindingSha256'),'EARLY_RECOVERY_BINDING_CHANGED')
    policy=w.load_policy();need(policy['directRollback']==auth.get('directRollback'),'EARLY_ROLLBACK_CHANGED')
    return intent,info

def close_early_initialization(w,e,q):
    auth=early_failure_authorization(w,q);folder,intent_path,result_path=paths(q)
    policy=w.load_policy()
    with repository(e):
        intent,info=verify_early_failure(w,e,q,auth)
        before=e.lt_publication_reservation();a=before.get('active')
        need(before['revision']==intent['admittedRevision'] and a=={'requestId':q['requestId'],'planSha256':plan_digest(q),'action':'prepare-build','unit':auth['unit'],'bootId':auth['bootId'],'phase':'admitted'},'EARLY_RESERVATION_CHANGED')
        held=observed(w,policy);after={'schema':'bili-release-reservation/v1','revision':before['revision']+1,'heldBytes':held,'controlHeldBytes':policy['controlBytes'],'active':None}
        # Root attests a failed initialization. The original worker stdout is untouched.
        result={'schema':w.RECEIPT,'requestId':q['requestId'],'action':'prepare-build','manifestSha256':q['manifestSha256'],'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],'status':'failed','code':'WORKER_POLICY_READ_FAILED','resultOrigin':'root-early-initialization-closeout','unit':auth['unit'],'invocationId':auth['invocationId'],'bootId':auth['bootId'],'originalStdoutSha256':auth['stdoutSha256'],'authorizationSha256':digest(auth),'supervisorVerified':True,'reservationSettled':True,'heldBytes':held,'noObjectsCreated':True,'rootSettlement':{'priorRevision':before['revision'],'ledgerAfter':after}}
        atomic(result_path,result,once=True)
    return finish_saved(w,e,q,result)

def verify_saved_early_closeout(w,e,q,value):
    auth=early_failure_authorization(w,q)
    need(value.get('authorizationSha256')==digest(auth) and value.get('originalStdoutSha256')==auth['stdoutSha256'],'EARLY_SAVED_PROOF_CHANGED')
    raw=w.read_regular(paths(q)[0]/'prepare-build.stdout',131072,owner=0)
    need(w.sha(raw)==auth['stdoutSha256'],'EARLY_SAVED_STDOUT_CHANGED')
    ledger=e.lt_publication_reservation()
    if ledger['revision']==value['rootSettlement']['priorRevision']:
        verify_early_failure(w,e,q,auth)

def finish_saved(w,e,q,value):
    if value.get("resultOrigin")=="root-early-initialization-closeout":verify_saved_early_closeout(w,e,q,value)
    settlement=value.get('rootSettlement');new_settlement=False
    if settlement:
        with repository(e):
            current=e.lt_publication_reservation();wanted=settlement['ledgerAfter']
            if getattr(e,'MODE_V2',False) and current['revision']==settlement['priorRevision'] and value['status'] in ('activated','rolled_back'):
                e.register(q,q['action'])
            if current['revision']==wanted['revision']:need(current==wanted,'SETTLEMENT_LEDGER_CHANGED')
            if current['revision']<wanted['revision']:
                new_settlement=True
                need(current['revision']==settlement['priorRevision'] and current['active'] and current['active']['requestId']==q['requestId'],'SETTLEMENT_RECOVERY_BINDING')
                atomic(RESERVATION,wanted)
        inbox=w.INBOX/(q['requestId']+'.json')
        if inbox.exists():inbox.unlink();sync_dir(inbox.parent)
        unit=value['unit'];info=show(unit)
        if info.get('LoadState')=='loaded':
            need(value['bootId']==boot_id() and info.get('InvocationID')==value['invocationId'] and terminal(unit,info),'SETTLED_UNIT_CHANGED')
            subprocess.run(['/usr/bin/systemctl','stop',unit],capture_output=True,timeout=10)
            subprocess.run(['/usr/bin/systemctl','reset-failed',unit],capture_output=True,timeout=10)
        if new_settlement and getattr(e,'MODE_V2',False) and value['status'] in ('activated','rolled_back'):
            try:
                with repository(e):e.finalize_retention()
            except Exception as exc:
                # Successful code switch stays successful; block future allocation
                # rather than silently deleting an unverified recovery point.
                value={**value,'retentionPending':True,'retentionCode':safe_code(exc)}
    return value
def settle(w,e,q):
    folder,intent_file,result_file=paths(q)
    if result_file.exists():return finish_saved(w,e,q,read(w,result_file))
    if not intent_file.exists():return summarize(w,q,folder)
    intent=read(w,intent_file);unit=intent['unit'];info=show(unit)
    # Unknown start/boot/unit identity cannot be converted into success or freed quota.
    need(intent['bootId']==boot_id(),'BOOT_CHANGED_UNKNOWN')
    if not terminal(unit,info):return summarize(w,q,folder)
    invocation=info.get('InvocationID','')
    need(len(invocation)==32 and info.get('User')=='ubuntu' and info.get('Group')=='1001' and info.get('Type')=='exec' and info.get('RemainAfterExit')=='yes','UNIT_IDENTITY')
    need(info.get('KillMode')=='control-group' and info.get('MemoryMax')=='805306368' and info.get('TasksMax')=='96' and info.get('RuntimeMaxUSec')=='40min','UNIT_LIMITS')
    need(info.get('WorkingDirectory')=='/' and info.get('UMask')=='0077','UNIT_ENV')
    log=folder/(q['action']+'.stdout');raw=w.read_regular(log,131072,owner=0)
    lines=raw.splitlines();need(len(lines)==1,'WORKER_OUTPUT')
    early=w.strict(lines[0])
    if q['action']=='prepare-build' and early=={'schema':w.RECEIPT,'requestId':q['requestId'],'action':'prepare-build','status':'rejected_or_unknown','code':'PermissionError'}:
        return close_early_initialization(w,e,q)
    r=w.strict(lines[0]);need(r.get('schema')==w.RECEIPT and r.get('requestId')==q['requestId'] and r.get('action')==q['action'] and r.get('manifestSha256')==q['manifestSha256'] and r.get('releaseId')==q['releaseId'] and r.get('expectedCurrent')==q['expectedCurrent'],'WORKER_RESULT_BINDING')
    need(r.get('unit')==unit and r.get('invocationId')==invocation and r.get('bootId')==boot_id(),'WORKER_UNIT_BINDING')
    success=r['status'] in ('ready','activated','rolled_back')
    if success:need(info.get('Result')=='success' and info.get('ExecMainStatus')=='0' and info.get('ExecMainCode')=='1','UNIT_EXIT')
    policy=w.load_policy()
    with repository(e):
        current=e.lt_publication_reservation();a=current['active'];need(a and a['requestId']==q['requestId'] and a['action']==q['action'],'SETTLE_ACTIVE_BINDING')
        can_release=success
        if not success and q['action']=='prepare-build':
            c=r.get('cleanup',{});can_release=c.get('settled') is True and c.get('childrenTerminal') is True and w.target_and_stages_absent(q) and not (w.STATE/q['requestId']/'activate.intent.json').exists()
        if can_release:
            if r['status']=='ready':
                target=w.RR/'releases'/q['releaseId'];need(target.is_dir() and not target.is_symlink(),'READY_TARGET_MISSING')
            if r['status'] in ('activated','rolled_back'):
                if getattr(e,'MODE_V2',False):r['protectionProof']=e.verify_result(q,q['action'],True)
                dest=q['releaseId'] if r['status']=='activated' else q['expectedCurrent'];need((w.RR/'current').resolve().name==dest,'CURRENT_POSTCONDITION')
                policy['directRollback']=q['expectedCurrent'] if r['status']=='activated' else q['releaseId'];atomic(POLICY,policy)
            held=observed(w,policy)
            # Write receipt before retiring the only input; intent always remains.
            r.update(supervisorVerified=True,reservationSettled=True,heldBytes=held)
            after={'schema':'bili-release-reservation/v1','revision':current['revision']+1,'heldBytes':held,'controlHeldBytes':policy['controlBytes'],'active':None}
            r['rootSettlement']={'priorRevision':current['revision'],'ledgerAfter':after}
        else:
            grant(w,e,policy,q,phase='unknown',held=current['heldBytes']);r.update(supervisorVerified=True,reservationSettled=False)
        # A bounded durable redo record precedes the ledger replacement.
        atomic(result_file,r,once=True)
    return finish_saved(w,e,q,r)
def failed_closeout_path(q):
    return paths(q)[0]/(q['action']+'.failed-closeout.json')

def resumable_root_write(w,path,value,once=False):
    """Complete only the exact durable redo prefix, including owner/mode setup."""
    raw=canonical(value);need(len(raw)<=16384,'FAILED_CLOSEOUT_SIZE')
    if once and path.exists():
        need(w.read_regular(path,16384,owner=0)==raw,'FAILED_CLOSEOUT_RESULT_CHANGED');return
    pending=path.with_name('.'+path.name+'.next')
    if os.path.lexists(pending):
        old=w.read_regular(pending,16384,owner=0);need(raw.startswith(old),'FAILED_CLOSEOUT_PENDING_CHANGED')
        fd=os.open(pending,os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_NONBLOCK)
    else:
        old=b'';fd=os.open(pending,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
    try:
        s=os.fstat(fd);p=pending.lstat()
        need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and (s.st_dev,s.st_ino)==(p.st_dev,p.st_ino) and s.st_size==len(old),'FAILED_CLOSEOUT_WRITE_IDENTITY')
        # Also runs after a crash between open and the original fchown.
        os.fchown(fd,0,1001);os.fchmod(fd,0o640)
        left=raw[len(old):]
        while left:
            n=os.write(fd,left);need(n>0,'FAILED_CLOSEOUT_WRITE');left=left[n:]
        os.fsync(fd)
    finally:os.close(fd)
    os.replace(pending,path);sync_dir(path.parent)

def closeout_atomic(w,path,value):
    return resumable_root_write(w,path,value,once=True)

def backup_partial_owner(w,e):
    cfg=e.lt_config('/etc/bili-learning-hub/longterm-backup.json');control=Path(cfg['control_root'])
    raw=e.lt_read(control/'index.json',65536,owner=1000);idx=e.lt_validate(json.loads(raw));part=idx['partial']
    mirror=json.loads(e.lt_read(control/'partial.json',16384,owner=1000));need(part==mirror,'FAILED_PARTIAL_PROJECTION')
    need(idx['source_id']==cfg['source_id'] and idx['protected']==sorted(cfg['protected']),'FAILED_PARTIAL_OWNER')
    if part is not None:
        need(part['phase'] in ('admitted','produced','published') and part['reserved_bytes']==1536*M,'FAILED_PARTIAL_RESERVATION')
        stage=w.BK/'.staging/longterm';st=stage.lstat()
        need(stat.S_ISDIR(st.st_mode) and st.st_uid==1000 and not st.st_mode&0o022 and not any(p.is_symlink() for p in (stage,*stage.parents)),'FAILED_PARTIAL_STAGE')
        if part['manifest_sha256'] is not None:
            manifest=e.lt_read(stage/'payload/manifest.json',1024*M,owner=1000)
            need(hashlib.sha256(manifest).hexdigest()==part['manifest_sha256'],'FAILED_PARTIAL_MANIFEST_CHANGED')
    usage=e.lt_backup_usage(w.BK)
    return {'sourceId':idx['source_id'],'indexSha256':digest(idx),'partial':part,'backupStageBytes':usage['payload']+usage['verify']+usage['tmp'],
            'snapshotIdsSha256':digest(sorted(set(idx['snapshot_ids'])|({part['snapshot_id']} if part and part['snapshot_id'] else set()))),
            'backupOwnReservationBytes':part['reserved_bytes'] if part else 0,'publicationOwnsPartial':False}

def failed_closeout_health(w,q):
    need((w.RR/'current').resolve(strict=True).name==q['expectedCurrent'],'FAILED_CURRENT_CHANGED')
    for unit in ('bili-learning-hub.service','bili-worker.service'):
        info=show(unit);need(info.get('ActiveState')=='active' and info.get('SubState')=='running' and info.get('MainPID','0')!='0','FAILED_SERVICE_HEALTH')
    import urllib.request
    with urllib.request.urlopen('http://127.0.0.1:18765/api/health',timeout=5) as response:need(response.status==200,'FAILED_HTTP_HEALTH')
    need(json.loads(e_safe_read_gate(w)).get('enabled') is False,'FAILED_MAINTENANCE_STILL_ENABLED')

def e_safe_read_gate(w):
    expected=Path('/home/ubuntu/bili-learning-hub/data')
    need((w.RR/'shared/data').resolve(strict=True)==expected,'FAILED_DATA_BINDING')
    return w.read_regular(expected/'runtime/maintenance.json',16384,owner=1000)

def verify_unproduced_exit(w,e,q,proof):
    path=paths(q)[0]/'activate.unproduced-exit.json'
    raw=w.read_regular(path,2*M,owner=0);audit=w.strict(raw)
    need(proof.get('unproducedExitSha256')==w.sha(raw),'FAILED_UNPRODUCED_AUDIT_CHANGED')
    need(audit.get('schema')=='bili-unproduced-code-exit/v1' and audit.get('phase')=='completed','FAILED_UNPRODUCED_INCOMPLETE')
    need(audit.get('requestId')==q['requestId'] and audit.get('planSha256')==plan_digest(q) and audit.get('originalFailedSha256')==proof['originalFailedSha256'],'FAILED_UNPRODUCED_BINDING')
    need(audit.get('codeSnapshotProduced') is False and audit.get('dataSnapshotProduced') is False and audit.get('qualifiedRecoveryPointCreated') is False,'FAILED_UNPRODUCED_FLAGS')
    plan=audit['plan'];roots=plan['roots']
    need(roots.get('capture')==str(w.BK/'.staging/longterm') and roots.get('candidate')==str(w.RR/'releases'/q['releaseId']),'FAILED_UNPRODUCED_ROOTS')
    archive=Path(roots.get('archive',''))
    need(archive.parent==w.CODE and re.fullmatch(r'\.archive-[A-Za-z0-9_-]{1,80}',archive.name),'FAILED_UNPRODUCED_ARCHIVE')
    need(all(not os.path.lexists(p) for p in roots.values()),'FAILED_UNPRODUCED_STAGE_REMAINS')
    cfg=e.lt_config('/etc/bili-learning-hub/longterm-backup.json');idx=e.lt_validate(w.strict(e.lt_read(Path(cfg['control_root'])/'index.json',65536,owner=1000)))
    need(idx['partial'] is None and digest(idx)==audit['indexAfterSha256'] and digest(idx['snapshot_ids'])==audit['snapshotIdsSha256'],'FAILED_UNPRODUCED_INDEX')
    need(w.sha(e.lt_read(Path('/etc/bili-learning-hub/longterm-backup.json'),16384,owner=1000))==plan['configSha256'],'FAILED_UNPRODUCED_CONFIG')
    journal=w.strict(e.lt_read(e.LONGTERM_RUN/e.BINDING_JOURNAL,131072,owner=1000))
    need(journal.get('phase') in e.BINDING_SAFE and journal.get('new_current')!=roots['candidate'] and digest(journal)==plan['priorBindingSha256'],'FAILED_UNPRODUCED_PRIOR_BINDING')
    need(w.sha(w.read_regular(paths(q)[2],16384,owner=0))==proof['originalFailedSha256'],'FAILED_UNPRODUCED_FAILED_CHANGED')
    return audit

def finish_failed_closeout(w,e,q,original,proof):
    raw=w.read_regular(paths(q)[2],16384,owner=0)
    need(proof.get('schema')=='bili-failed-publication-closeout/v1' and proof.get('originalFailedSha256')==w.sha(raw),'FAILED_CLOSEOUT_ORIGINAL_CHANGED')
    for key,value in (('requestId',q['requestId']),('planSha256',plan_digest(q)),('manifestSha256',q['manifestSha256']),('releaseId',q['releaseId']),('expectedCurrent',q['expectedCurrent'])):
        need(proof.get(key)==value,'FAILED_CLOSEOUT_BINDING')
    need(proof.get('status')=='failed' and proof.get('publicationClosed') is True and proof.get('supervisorVerified') is True,'FAILED_CLOSEOUT_FLAGS')
    settlement=proof['rootSettlement'];wanted=settlement['ledgerAfter']
    need(wanted['active'] is None and wanted['heldBytes']>=wanted['controlHeldBytes']>0 and wanted['revision']==settlement['priorRevision']+1,'FAILED_CLOSEOUT_REDO')
    with repository(e):
        pending=RESERVATION.with_name('.'+RESERVATION.name+'.next')
        current=w.strict(w.read_regular(RESERVATION,16384,owner=0)) if os.path.lexists(pending) else e.lt_publication_reservation()
        if current['revision']==settlement['priorRevision']:
            need(current['active'] and current['active']['requestId']==q['requestId'] and current['active']['planSha256']==plan_digest(q) and current['active']['action']==q['action'],'FAILED_CLOSEOUT_LEDGER_CHANGED')
            failed_closeout_health(w,q);info=show(proof['unit'])
            need(proof['bootId']==boot_id() and info.get('InvocationID')==proof['invocationId'] and terminal(proof['unit'],info),'FAILED_CHILDREN_UNKNOWN')
            journal=json.loads(e.lt_read(e.LONGTERM_RUN/e.BINDING_JOURNAL,131072,owner=1000))
            if proof.get('backupExitKind')=='unproduced-code-before-binding':
                verify_unproduced_exit(w,e,q,proof)
            elif proof.get('backupExitKind')=='completed-code-before-binding':
                need(digest(journal)==proof['priorBindingSha256'],'FAILED_CLOSEOUT_PRIOR_BINDING_CHANGED')
                archive_exit_verified(w,e,q,proof['archiveCloseout'])
            else:
                need(digest(journal)==proof['cancelledBindingSha256'],'FAILED_CLOSEOUT_BINDING_CHANGED')
                if proof.get('backupExitKind')=='rolled-back-after-switch':verify_rolled_back_binding(w,e,q,journal)
            need(backup_partial_owner(w,e)==proof['backupOwnership'],'FAILED_CLOSEOUT_OWNER_CHANGED')
            need(current==settlement['ledgerBefore'],'FAILED_CLOSEOUT_LEDGER_BEFORE_CHANGED')
            resumable_root_write(w,RESERVATION,wanted)
        elif current['revision']==wanted['revision']:need(current==wanted,'FAILED_CLOSEOUT_LEDGER_CHANGED')
        else:need(current['revision']>wanted['revision'] and not (current['active'] and current['active']['requestId']==q['requestId']),'FAILED_CLOSEOUT_LEDGER_CHANGED')
    inbox=w.INBOX/(q['requestId']+'.json')
    if inbox.exists():inbox.unlink();sync_dir(inbox.parent)
    info=show(proof['unit'])
    if info.get('LoadState')=='loaded':
        need(proof['bootId']==boot_id() and info.get('InvocationID')==proof['invocationId'] and terminal(proof['unit'],info),'FAILED_CLOSEOUT_UNIT_CHANGED')
        subprocess.run(['/usr/bin/systemctl','stop',proof['unit']],capture_output=True,timeout=10)
        subprocess.run(['/usr/bin/systemctl','reset-failed',proof['unit']],capture_output=True,timeout=10)
    return {**original,'reservationSettled':True,'heldBytes':wanted['heldBytes'],'failedCloseoutSha256':digest(proof)}

def archive_exit_verified(w,e,q,result):
    request=paths(q)[0]/'activate.archive-closeout.request.json';raw=w.read_regular(request,16384,owner=0);req=w.strict(raw)
    journal=e.LONGTERM_RUN/('archive-closeout-'+q['requestId']+'.json');data=e.lt_read(journal,M,owner=1000);state=w.strict(data)
    need(state['phase']==11 and state['plan']['requestSha256']==w.sha(raw),'FAILED_ARCHIVE_EXIT_INCOMPLETE')
    need(result.get('schema')=='bili-archive-exit-result/v1' and result.get('status')=='failed_closed' and result.get('requestId')==q['requestId'],'FAILED_ARCHIVE_EXIT_RESULT')
    need(result.get('requestSha256')==w.sha(raw) and result.get('journalSha256')==w.sha(data) and result.get('originalFailedSha256')==req['failedSha256'],'FAILED_ARCHIVE_EXIT_PROOF')
    need(result.get('qualifiedDataRecoveryPointCreated') is False and result.get('partialCleared') is True and result.get('ownStagesAbsent') is True,'FAILED_ARCHIVE_EXIT_FLAGS')
    idx=e.lt_validate(w.strict(e.lt_read(Path('/var/backups/.bili-learning-hub-restic.longterm/index.json'),65536,owner=1000)))
    need(digest(idx)==result['indexAfterSha256'] and idx['partial'] is None and digest(idx['snapshot_ids'])==result['snapshotIdsSha256'],'FAILED_ARCHIVE_EXIT_INDEX')
    need(result['retainedCodeSnapshotId']==req['codeSnapshotId'] and req['codeSnapshotId'] in idx['snapshot_ids'],'FAILED_ARCHIVE_EXIT_CODE_LOST')
    need(all(not os.path.lexists(p) for p in state['plan']['roots'].values()),'FAILED_ARCHIVE_EXIT_STAGE_REMAINS')
    need(w.sha(w.read_regular(paths(q)[2],16384,owner=0))==req['failedSha256'],'FAILED_ARCHIVE_EXIT_FAILED_CHANGED')
    return req

def close_prebinding_archive(w,e,q,original):
    """Normal status invokes a fixed UID1000 CLI; it never holds EX across it."""
    request=paths(q)[0]/'activate.archive-closeout.request.json'
    with repository(e):
        if request.exists():req=read(w,request)
        else:
            cfg=e.lt_config('/etc/bili-learning-hub/longterm-backup.json');idx=e.lt_validate(w.strict(e.lt_read(Path(cfg['control_root'])/'index.json',65536,owner=1000)))
            journal=w.strict(e.lt_read(e.LONGTERM_RUN/e.BINDING_JOURNAL,131072,owner=1000))
            part=idx['partial']
            if q['action']!='activate' or part is None or part['phase']!='admitted' or part['snapshot_id'] is not None or part['manifest_sha256'] is not None or journal.get('new_current')==str(w.RR/'releases'/q['releaseId']):return None
            for f in q['files']:need(w.candidate_file_matches(w.RR/'releases'/q['releaseId'],f),'FAILED_ARCHIVE_EXIT_SOURCE_CHANGED')
            need(used(w)+2*M<=w.load_policy()['controlBytes'],'FAILED_ARCHIVE_EXIT_CONTROL')
            req=e.lt_archive_exit_prepare(q,original,ENGINE_SHA);closeout_atomic(w,request,req)
        need(req['requestId']==q['requestId'] and req['planSha256']==plan_digest(q) and req['failedSha256']==w.sha(w.read_regular(paths(q)[2],16384,owner=0)),'FAILED_ARCHIVE_EXIT_REQUEST')
    wrapper=Path('/home/ubuntu/bili-learning-hub/scripts/manage_backup.sh')
    need(w.sha(w.read_regular(wrapper,65536))=='2d186e0e1f4cf3722684d022a65a3ea079c72c88c2a8feb7d834e7d0d15397e6','FAILED_ARCHIVE_EXIT_WRAPPER')
    try:
        p=subprocess.run(['/bin/bash',str(wrapper),'longterm','--config','/etc/bili-learning-hub/longterm-backup.json','--close-interrupted-archive',str(request)],
            env=w.ENV,stdin=subprocess.DEVNULL,capture_output=True,timeout=55,user=1000,group=1001,extra_groups=[1001],start_new_session=True)
    except subprocess.TimeoutExpired:raise RuntimeError('FAILED_ARCHIVE_EXIT_CHILD_UNKNOWN') from None
    need(len(p.stdout)<=16384 and len(p.stderr)<=4096,'FAILED_ARCHIVE_EXIT_CHILD_OUTPUT')
    if p.returncode!=0:
        text=p.stderr.decode(errors='replace').strip();prefix='archive closeout held: '
        code=text[len(prefix):] if text.startswith(prefix) else ''
        need(False,code if code.startswith('LT_') and code.isascii() and code.replace('_','').isalnum() and len(code)<=96 else 'FAILED_ARCHIVE_EXIT_CHILD_HELD')
    result=w.strict(p.stdout)
    with repository(e):archive_exit_verified(w,e,q,result)
    return result

def verify_rolled_back_binding(w,e,q,journal):
    need(journal.get('phase')=='rolled-back' and journal.get('old_current')==str(w.RR/'releases'/q['expectedCurrent']) and journal.get('new_current')==str(w.RR/'releases'/q['releaseId']),'FAILED_ROLLBACK_BINDING')
    config=Path('/etc/bili-learning-hub/longterm-backup.json')
    cfg=e.lt_config(config);raw=e.lt_read(config,16384,owner=1000)
    saved=journal.get('protected_config',{})
    need(type(saved) is dict and set(saved)=={'hex','sha256'},'FAILED_ROLLBACK_CONFIG_RECORD')
    try:expected=bytes.fromhex(saved['hex'])
    except (ValueError,TypeError):raise RuntimeError('FAILED_ROLLBACK_CONFIG_RECORD') from None
    need(w.sha(expected)==saved['sha256'] and raw==expected and cfg['code_dir']==journal['old_current'],'FAILED_ROLLBACK_CONFIG_CHANGED')
    idx=e.lt_validate(w.strict(e.lt_read(Path(cfg['control_root'])/'index.json',65536,owner=1000)))
    need(idx['partial'] is None and idx['generation']==journal['generation'] and idx['current'] is not None and idx['current']['generation']==journal['generation'],'FAILED_ROLLBACK_RECOVERY_POINT')
    need(idx['protected']==sorted(journal['protected'])==sorted(cfg['protected']),'FAILED_ROLLBACK_PROTECTION_CHANGED')
    need(journal['archive']['snapshot_id'] in idx['snapshot_ids'] and idx['current']['snapshot_id'] in idx['snapshot_ids'],'FAILED_ROLLBACK_SNAPSHOT_MISSING')
    return journal

def close_v2_failure(w,e,q,original):
    if q['action'] not in ('activate','rollback') or original.get('status')!='failed' or original.get('supervisorVerified') is not True:return original
    proof_path=failed_closeout_path(q)
    if proof_path.exists():
        proof=read(w,proof_path);current=e.lt_publication_reservation()
        need(proof['originalFailedSha256']==w.sha(w.read_regular(paths(q)[2],16384,owner=0)) and proof['planSha256']==plan_digest(q),'FAILED_V2_PROOF_CHANGED')
        if current['revision']>=proof['rootSettlement']['ledgerAfter']['revision']:
            return {**original,'reservationSettled':True,'failedCloseoutSha256':digest(proof),'protectionProof':proof['protectionProof']}
    unit=original['unit'];info=show(unit)
    need(original['bootId']==boot_id() and info.get('InvocationID')==original['invocationId'] and terminal(unit,info),'FAILED_CHILDREN_UNKNOWN')
    failed_closeout_health(w,{**q,'expectedCurrent':q['releaseId']} if q['action']=='rollback' else q)
    protection=e.verify_result(q,q['action'],False)
    with repository(e):
        current=e.lt_publication_reservation()
        if proof_path.exists():
            proof=read(w,proof_path)
            need(proof['originalFailedSha256']==w.sha(w.read_regular(paths(q)[2],16384,owner=0)) and proof['planSha256']==plan_digest(q) and proof['protectionProof']==protection,'FAILED_V2_PROOF_CHANGED')
            wanted=proof['rootSettlement']['ledgerAfter']
            if current['revision']==proof['rootSettlement']['priorRevision']:
                need(current==proof['rootSettlement']['ledgerBefore'],'FAILED_V2_LEDGER_CHANGED');atomic(RESERVATION,wanted)
            else:need(current==wanted,'FAILED_V2_LEDGER_CHANGED')
        else:
            a=current['active'];need(a and a['requestId']==q['requestId'] and a['planSha256']==plan_digest(q) and a['action']==q['action'],'FAILED_V2_ACTIVE')
            held=observed(w,w.load_policy());wanted={**current,'revision':current['revision']+1,'heldBytes':held,'active':None}
            proof={'schema':'bili-failed-publication-closeout/v2','status':'failed','supervisorVerified':True,
                   'manifestSha256':q['manifestSha256'],'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],
                   'unit':unit,'invocationId':original['invocationId'],'bootId':original['bootId'],
                   'originalFailedSha256':w.sha(w.read_regular(paths(q)[2],16384,owner=0)),
                   'requestId':q['requestId'],'planSha256':plan_digest(q),'protectionProof':protection,'publicationClosed':True,
                   'rootSettlement':{'priorRevision':current['revision'],'ledgerBefore':current,'ledgerAfter':wanted}}
            atomic(proof_path,proof,once=True);atomic(RESERVATION,wanted)
    inbox=w.INBOX/(q['requestId']+'.json')
    if inbox.exists():inbox.unlink();sync_dir(inbox.parent)
    subprocess.run(['/usr/bin/systemctl','stop',unit],capture_output=True,timeout=10)
    subprocess.run(['/usr/bin/systemctl','reset-failed',unit],capture_output=True,timeout=10)
    return {**original,'reservationSettled':True,'failedCloseoutSha256':digest(proof),'protectionProof':protection}

def close_failed_publication(w,e,q,original):
    if getattr(e,'MODE_V2',False):return close_v2_failure(w,e,q,original)
    if q['action'] not in ('activate','rollback') or original.get('status')!='failed' or original.get('supervisorVerified') is not True:return original
    proof_path=failed_closeout_path(q)
    if proof_path.exists():return finish_failed_closeout(w,e,q,original,read(w,proof_path))
    need(original.get('reservationSettled') is False,'FAILED_CLOSEOUT_STATE')
    unit=original['unit'];info=show(unit)
    need(original['bootId']==boot_id() and info.get('InvocationID')==original['invocationId'] and terminal(unit,info),'FAILED_CHILDREN_UNKNOWN')
    failed_closeout_health(w,q)
    archive_exit=close_prebinding_archive(w,e,q,original)
    with repository(e):
        journal=json.loads(e.lt_read(e.LONGTERM_RUN/e.BINDING_JOURNAL,131072,owner=1000))
        if archive_exit is not None:archive_exit_verified(w,e,q,archive_exit)
        elif journal.get('phase')=='rolled-back':verify_rolled_back_binding(w,e,q,journal)
        else:need(journal.get('phase')=='cancelled' and journal.get('old_current')==str(w.RR/'releases'/q['expectedCurrent']) and journal.get('new_current')==str(w.RR/'releases'/q['releaseId']),'FAILED_BINDING_NOT_CANCELLED')
        owner=backup_partial_owner(w,e)
        if archive_exit is not None:need(owner['partial'] is None,'FAILED_ARCHIVE_EXIT_PARTIAL_HELD')
        else:need(owner['partial'] is None or owner['partial']['generation']==journal['generation'],'FAILED_PARTIAL_GENERATION')
        policy=w.load_policy();current=e.lt_publication_reservation();active=current['active']
        need(active and active['requestId']==q['requestId'] and active['planSha256']==plan_digest(q) and active['action']==q['action'] and active['phase']=='unknown','FAILED_CLOSEOUT_ACTIVE')
        held=observed(w,policy);need(held>=current['controlHeldBytes']>0,'FAILED_CLOSEOUT_OBSERVATION')
        need(used(w)+32768<=policy['controlBytes'],'FAILED_CLOSEOUT_CONTROL')
        after={'schema':current['schema'],'revision':current['revision']+1,'heldBytes':held,'controlHeldBytes':current['controlHeldBytes'],'active':None}
        proof={'schema':'bili-failed-publication-closeout/v1','status':'failed','publicationClosed':True,'supervisorVerified':True,
               'requestId':q['requestId'],'planSha256':plan_digest(q),'manifestSha256':q['manifestSha256'],'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],
               'originalFailedSha256':w.sha(w.read_regular(paths(q)[2],16384,owner=0)),'unit':unit,'invocationId':original['invocationId'],'bootId':original['bootId'],
               'cancelledBindingSha256':digest(journal),'backupOwnership':owner,'rootSettlement':{'priorRevision':current['revision'],'ledgerBefore':current,'ledgerAfter':after}}
        if archive_exit is not None:
            proof.pop('cancelledBindingSha256');proof.update(backupExitKind='completed-code-before-binding',priorBindingSha256=digest(journal),archiveCloseout=archive_exit)
        if archive_exit is None and journal.get('phase')=='rolled-back':proof['backupExitKind']='rolled-back-after-switch'
        closeout_atomic(w,proof_path,proof)
    return finish_failed_closeout(w,e,q,original,proof)

def record_budget_refusal(w,e,q,exc):
    facts=e.lt_budget_facts(exc)
    if not facts:return
    policy=w.load_policy();need(used(w)+8192<=policy['controlBytes'],'BUDGET_DIAGNOSTIC_CONTROL')
    path=paths(q)[0]/(q['action']+'.budget-refusal.json')
    if not path.exists():atomic(path,{'schema':'bili-safe-budget-refusal/v1','requestId':q['requestId'],'phase':q['action'],'facts':facts},once=True)


def start(w,q,folder):
    log=folder/(q['action']+'.stdout');fd=os.open(log,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o640);os.fchown(fd,0,1001);os.close(fd)
    spec=w.launch_spec(q['requestId'],q['action']);end=spec.index('/usr/bin/python3')
    argv=[s for s in spec[:end] if s not in ('--pipe','--wait','--collect')]
    argv+=['--property=RemainAfterExit=yes','--property=StandardOutput=append:'+str(log),'--property=StandardError=append:'+str(log),*spec[end:]]
    p=subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,timeout=20)
    need(p.returncode==0 and len(p.stdout)+len(p.stderr)<=16384,'START_UNKNOWN')
def rollback_precondition(w,policy,q):
    need((w.RR/'current').resolve(strict=True).name==q['releaseId'],'CURRENT_CHANGED')
    previous=w.RR/'releases'/q['expectedCurrent']
    need(policy['directRollback']==q['expectedCurrent'] and previous.is_dir() and not previous.is_symlink(),'ROLLBACK_NOT_RETAINED')

def dispatch(w,e,q):
    rejected=ROOT/'rejections'/(q['requestId']+'.json')
    if rejected.exists():
        saved=read(w,rejected)
        need(saved['planSha256']==plan_digest(q),'REQUEST_PLAN_CHANGED')
        return {**saved,'action':q['action']}
    if q['action']!='status':w.validate_plan(q)
    if q['schema']!=w.V2_SCHEMA and q['action']!='status':
        need(paths(q)[2].exists(),'LEGACY_NEW_ACTION_DISABLED')
    policy=w.load_policy();folder,intent_file,result_file=paths(q)
    if folder.exists():same_plan(w,q,folder)
    if q['action']=='status':
        for action in ('rollback','activate','prepare-build'):
            qq={**q,'action':action};_,i,r=paths(qq)
            if i.exists() or r.exists():
                try:value=settle(w,e,qq)
                except Exception as exc:
                    value=summarize(w,qq,folder);value.update(code=safe_code(exc),unit=w.unit_name(q['requestId'],action),reservation=e.lt_publication_reservation(),supervisorVerified=False)
                if value.get('status')=='failed' and value.get('supervisorVerified') is True:
                    try:value=close_failed_publication(w,e,qq,value)
                    except Exception as exc:
                        value={**value,'failedCloseoutPending':True,'failedCloseoutCode':str(exc) if type(exc) is RuntimeError and str(exc).replace('_','').isalnum() and len(str(exc))<=96 else type(exc).__name__}
                return {**value,'action':'status','operation':action}
        value=summarize(w,q,folder);a=e.lt_publication_reservation()['active']
        if a and a['requestId']==q['requestId']:
            value.update(status='running_or_unknown',unit=a['unit'],operation=a['action'],reservation=e.lt_publication_reservation(),code='ADMISSION_OR_START_UNKNOWN')
        return value
    if result_file.exists():return finish_saved(w,e,q,read(w,result_file))
    if intent_file.exists():return settle(w,e,q)
    need(not any(folder.glob('*.failed-closeout.json')),'PUBLICATION_ALREADY_CLOSED')
    need(read(w,ROOT/'activation.json')=={'enabled':True},'CHANNEL_NOT_ENABLED')
    need(used(w)+len(canonical(q))+256*1024<=policy['controlBytes'],'CONTROL_RECEIVE_LIMIT')
    if not folder.exists():
        need(len(list((ROOT/'transactions').iterdir()))<32,'TRANSACTION_LIMIT');folder.mkdir(mode=0o750);os.chown(folder,0,1001)
    same_plan(w,q,folder)
    with repository(e):
        prior=e.lt_publication_reservation();need(prior['active'] is None,'ACTIVE_OR_UNKNOWN_RESERVATION')
        if q['action']=='prepare-build':
            need((w.RR/'current').resolve().name==q['expectedCurrent'],'CURRENT_CHANGED');w.release_inventory(policy,q['releaseId'])
        else:
            ready=folder/'prepare-build.result.json';need(ready.exists() and read(w,ready).get('status')=='ready','ROOT_READY_REQUIRED')
            if q['action']=='rollback':rollback_precondition(w,policy,q)
        if getattr(e,'MODE_V2',False):e.allocate(q,q['action'])
        full=grant(w,e,policy,q)
        try:budget=meter(e)
        except BaseException as exc:
            try:record_budget_refusal(w,e,q,exc)
            except Exception:pass # diagnostic failure cannot prevent the original grant undo
            # No worker was started. The prior bounded ledger is restored under the same EX.
            restored={**prior,'revision':full['revision']+1};atomic(RESERVATION,restored);raise
        inbox=w.INBOX/(q['requestId']+'.json');need(not inbox.exists(),'INBOX_EXISTS');atomic(inbox,q,once=True)
        intent={'requestId':q['requestId'],'planSha256':plan_digest(q),'unit':w.unit_name(q['requestId'],q['action']),'bootId':boot_id(),'admittedRevision':full['revision']}
        atomic(intent_file,intent,once=True)
    # Never hold the repository EX while the child release/backup acquires it.
    start(w,q,folder)
    deadline=time.monotonic()+2420
    while time.monotonic()<deadline:
        if terminal(w.unit_name(q['requestId'],q['action']),show(w.unit_name(q['requestId'],q['action']))):return settle(w,e,q)
        time.sleep(.5)
    return summarize(w,q,folder)
def main():
    need(os.geteuid()==0 and len(sys.argv)==2 and sys.argv[1] in ('prepare-build','status','activate','rollback'),'ROOT_ARGUMENTS')
    w=load_worker();raw=sys.stdin.buffer.read(w.MAX_WIRE+1);need(0<len(raw)<=w.MAX_WIRE,'WIRE_SIZE')
    q=w.validate_envelope(w.strict(raw));need(q['action']==sys.argv[1],'ACTION_BINDING')
    e=engine_module(w,q)
    fd=os.open(ROOT/'dispatcher.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            need(q['action']=='status','DISPATCH_BUSY')
            # The held EX belongs to another dispatcher. We cannot resolve or
            # settle this query's operation here, especially for another ID.
            return {'schema':w.RECEIPT,'requestId':q['requestId'],'action':'status',
                    'manifestSha256':q['manifestSha256'],'releaseId':q['releaseId'],
                    'expectedCurrent':q['expectedCurrent'],'status':'running_or_unknown',
                    'code':'DISPATCH_BUSY','supervisorVerified':False}
        try:return dispatch(w,e,q)
        except Exception as exc:
            return {'schema':w.RECEIPT,'requestId':q['requestId'],'action':q['action'],
                    'manifestSha256':q['manifestSha256'],'releaseId':q['releaseId'],
                    'expectedCurrent':q['expectedCurrent'],'status':'rejected_or_unknown',
                    'code':safe_code(exc),'supervisorVerified':False}
    finally:os.close(fd)
def safe_code(exc):
    message=str(exc)
    return message if (isinstance(exc,RuntimeError) or type(exc).__name__=='BackupError') and re.fullmatch('[A-Z][A-Z0-9_]{0,95}',message) else type(exc).__name__
if __name__=='__main__':
    try:r=main()
    except Exception as exc:r={'status':'rejected_or_unknown','code':safe_code(exc),'supervisorVerified':False}
    print(json.dumps(r,ensure_ascii=False,separators=(',',':')),flush=True)
    sys.exit(0 if r['status'] in ('ready','activated','rolled_back','not_started') else 1)
