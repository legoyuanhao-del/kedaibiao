"""Assignment-scoped motion lifecycle. No model, generic job or billing integration."""
from __future__ import annotations
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import shutil
import time
import uuid
from fastapi import HTTPException
from app.core.database import get_db
from app.core.video_key import motion_identity
from app.services.motion_agent_auth import assert_active
from app.services import motion_packages as packages

LEASE_SECONDS=120
MAX_ATTEMPTS=3
ACTIVE=('leased','producing','produced','uploaded','validating')
MAX_PRODUCING=4

def encoded(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'),sort_keys=True)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

@lru_cache(maxsize=1)
def exporter():
    path=Path(__file__).resolve().parents[3]/'scripts/export_component_motion_input.py'
    spec=importlib.util.spec_from_file_location('motion_input_exporter',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

def freeze(db,video_id):
    from app.services.version_chain import official_line_sql, public_analysis_visibility_sql
    from app.api.shared import _visible_video_condition, _non_knowledge_condition
    video=db.execute('SELECT v.*,c.name AS creator_name,c.mid AS creator_mid FROM videos v LEFT JOIN creators c ON c.id=v.creator_id WHERE v.id=?',(video_id,)).fetchone()
    if not video: raise HTTPException(404,'video unavailable')
    public=db.execute(f'SELECT a.id FROM analyses a JOIN videos v ON v.id=a.video_id WHERE v.id=? AND {public_analysis_visibility_sql("a", "v")}',(video_id,)).fetchall()
    if not public: raise HTTPException(409,'current public official source unavailable')
    rows=db.execute(f'SELECT * FROM analyses a WHERE video_id=? AND {official_line_sql("a")}',(video_id,)).fetchall()
    return freeze_rows(video, rows, {row['id'] for row in public})

def freeze_rows(video, rows, qualified_ids, *, fingerprint=None):
    """Shared source projection; batch readers supply the same public-qualified rows."""
    if not video or not qualified_ids: raise HTTPException(409,'current public official source unavailable')
    # The fixed CLI requires explicit published; only already-qualified legacy NULL
    # rows get that effective value in an isolated input copy. The database is untouched.
    rows = [dict(row) for row in rows]
    legacy_null_ids = []
    for row in rows:
        if row['id'] in qualified_ids and row.get('publication_status') is None:
            legacy_null_ids.append(row['id'])
            row['publication_status'] = 'published'
    try:
        return exporter().prepare_package({'video':video,'analyses':rows},{'kind':'server-sqlite-transaction','captured_at':exporter().utc_now(),'limitation':'current official public source at capture; qualified legacy SQL NULL is effective-published in this input copy only','legacy_null_effective_published_analysis_ids':legacy_null_ids,'legacy_null_database_value':None},video['bvid'],video['page_number'],fingerprint=fingerprint)
    except (ValueError,OSError) as exc:
        raise HTTPException(409,'source is not ready for motion input') from None

def source_current(db,task):
    try: return freeze(db,task['video_id'])['binding']==json.loads(task['binding_json'])
    except (HTTPException,ValueError): return False

def latest_release(db, task):
    """Creation order is the release order; arrival time never promotes old work."""
    return db.execute("""SELECT t.id,t.created_at,t.artifact_id FROM motion_tasks t
        JOIN motion_artifacts a ON a.id=t.artifact_id AND a.task_id=t.id
        WHERE t.video_id=? AND t.binding_json=? AND t.mode='manual'
          AND t.status='integrated' AND a.status='integrated'
        ORDER BY t.created_at DESC,t.id DESC LIMIT 1""",
        (task['video_id'],task['binding_json'])).fetchone()


def newer_release(db, task):
    latest=latest_release(db,task)
    return latest and (latest['created_at'],latest['id'])>(task['created_at'],task['id'])


def receipt_row(task, db=None):
    if db is None:
        with get_db() as connection:return receipt_row(task,connection)
    from urllib.parse import quote, urlencode
    artifact=db.execute('SELECT package_sha256 FROM motion_artifacts WHERE id=?',(task['artifact_id'],)).fetchone() if task['artifact_id'] else None
    sealed=db.execute('SELECT package_sha256 FROM motion_attempts WHERE task_id=? AND attempt=?',(task['id'],task['attempt'])).fetchone()
    latest=latest_release(db,task) if task['status']=='integrated' and task['mode']=='manual' else None
    from .motion_content_form import framework_support, framework_supports
    return {'contentFormSupport':framework_support(),'contentFormCompatibility':framework_supports(),'taskId':task['id'],'status':task['status'],'attempt':task['attempt'],'artifactId':task['artifact_id'],'errorCode':task['error_code'],
            'leaseExpired':bool(task['lease_expires_at'] and task['lease_expires_at']<=time.time() and task['status'] in ACTIVE),
            'videoId':task['video_id'],**motion_identity(task),'inputSha256':task['input_sha256'],
            'packageSha256':artifact['package_sha256'] if artifact else (sealed['package_sha256'] if sealed else None),
            'articlePath':'/video/'+quote(task['bvid'],safe='')+'?'+urlencode({'p':task['page_number'],'tab':'motion'}),
            'revision':{'createdAt':task['created_at'],'taskId':task['id']},
            'selected':bool(latest and latest['id']==task['id'] and source_current(db,task))}

def assigned(db,agent_id,task_id):
    assert_active(db,agent_id)
    task=db.execute('SELECT * FROM motion_tasks WHERE id=? AND agent_id=?',(task_id,agent_id)).fetchone()
    if not task: raise HTTPException(404,'motion task not found')
    return task

def require_lease(task,lease_id,attempt):
    if task['lease_id']!=lease_id or task['attempt']!=attempt or task['status'] not in ACTIVE or (task['lease_expires_at'] or 0)<=time.time():
        raise HTTPException(409,'motion lease is no longer active')

def mark(db,task,status,code=None):
    from app.services.motion_requests import apply_terminal
    apply_terminal(db,task,status,code)
    now=time.time()
    db.execute('UPDATE motion_tasks SET status=?,error_code=?,updated_at=? WHERE id=?',(status,code,now,task['id']))
    if task['attempt']:
        db.execute('UPDATE motion_attempts SET status=?,error_code=?,updated_at=? WHERE task_id=? AND attempt=?',(status,code,now,task['id'],task['attempt']))

def retry_or_stop(db,task,code):
    if task['status'] in ('produced','uploaded','validating') and completed_package(db,task):
        mark(db,task,'produced',code)  # Transport retry only; never put finished work in the production queue.
    elif task['status'] in ('producing','uploaded','validating') and task['mode']=='manual':
        mark(db,task,'execution_unknown',code)
    elif task['attempt']>=MAX_ATTEMPTS:
        mark(db,task,'failed',code)
    else:
        mark(db,task,'retry_wait',code)
        delay=min(60,2**task['attempt'])+random.uniform(0,1)
        db.execute('UPDATE motion_tasks SET available_at=? WHERE id=?',(time.time()+delay,task['id']))

def expire(db,agent_id):
    # claim holds BEGIN IMMEDIATE: abandoned, never-started leases must not
    # reserve the global capacity until their original agent returns. Require
    # matching attempt evidence; a task relabelled leased after starting is not
    # proof that the remote execution stopped and must remain reserved.
    now=time.time()
    unstarted=db.execute("""SELECT t.* FROM motion_tasks t JOIN motion_attempts a
      ON a.task_id=t.id AND a.attempt=t.attempt AND a.lease_id=t.lease_id
      WHERE t.status='leased' AND a.status='leased' AND t.lease_expires_at<=?
      AND a.package_sha256 IS NULL AND a.upload_key IS NULL""",(now,)).fetchall()
    for task in unstarted:retry_or_stop(db,task,'lease_expired')
    # Preserve the existing owner-specific handling of started work/transport.
    # In particular manual producing becomes unknown, never a free global slot.
    rows=db.execute("SELECT * FROM motion_tasks WHERE agent_id=? AND status IN ('producing','uploaded','validating') AND lease_expires_at<=?",(agent_id,now)).fetchall()
    for task in rows: retry_or_stop(db,task,'lease_expired')

def completed_package(db,task):
    row=db.execute('SELECT package_sha256,upload_key FROM motion_attempts WHERE task_id=? AND attempt=?',(task['id'],task['attempt'])).fetchone()
    return row if row and row['package_sha256'] and row['upload_key'] else None

def invalidate_source(db,task):
    # A source becoming private is not proof a remote producer has stopped.
    unknown=task['status'] in ('producing','execution_unknown') and task['mode']=='manual' and not completed_package(db,task)
    mark(db,task,'execution_unknown' if unknown else 'superseded','source_changed')

def create_task(data,user_id):
    request_hash=digest(encoded(data));now=time.time()
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        local_intake = user_id is None
        if local_intake:
            # Recheck revocation under the same lock, including idempotent retries.
            user_id = assert_active(db, data['agentId'])['created_by']
        old=db.execute('SELECT * FROM motion_tasks WHERE create_key=?',(data['createKey'],)).fetchone()
        if old:
            if old['request_hash']!=request_hash: raise HTTPException(409,'create key reused with different request')
            return receipt_row(old,db)
        if not local_intake:
            assert_active(db,data['agentId'])
        if data.get('videoKey') is not None:
            from app.api.shared import _resolve_video_id
            video_id = _resolve_video_id(data['videoKey'])
        elif data.get('videoId') is not None:
            video_id=data['videoId']
        else:
            query='SELECT id FROM videos WHERE bvid=?';params=[data['bvid']]
            if data.get('page') is not None:query+=' AND page_number=?';params.append(data['page'])
            videos=db.execute(query,params).fetchall()
            if len(videos)!=1:raise HTTPException(409,'BV/page must identify exactly one video')
            video_id=videos[0]['id']
        package=freeze(db,video_id)
        if local_intake and data.get('machineAuditSha256'):
            package['machineAuditSha256'] = data['machineAuditSha256']
        raw=encoded(package);ident=str(uuid.uuid4())
        if local_intake:
            if digest(encoded(package['binding'])) != data['bindingSha256']:
                raise HTTPException(409, {'code': 'MOTION_LOCAL_SOURCE_CHANGED'})
            pending = db.execute("""SELECT id FROM motion_tasks WHERE agent_id=? AND video_id=?
                AND mode='manual' AND status IN ('queued','retry_wait','leased','producing',
                'produced','uploaded','validating','execution_unknown') LIMIT 1""",
                (data['agentId'], video_id)).fetchone()
            if pending:
                raise HTTPException(409, {'code': 'MOTION_LOCAL_TASK_EXISTS', 'taskId': pending['id']})
        reserved=db.execute("SELECT count(*) AS n FROM motion_tasks WHERE video_id=? AND binding_json=? AND status IN ('queued','retry_wait','leased','producing','produced','uploaded','validating','execution_unknown','integrated')",(video_id,encoded(package['binding']))).fetchone()['n']
        if reserved>=100:raise HTTPException(409,'current source already has 100 motion tasks/artifacts; no new production scheduled')
        db.execute('INSERT INTO motion_tasks(id,video_id,bvid,page_number,agent_id,mode,input_json,input_sha256,binding_json,status,available_at,create_key,request_hash,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (ident,video_id,package['video']['bvid'],package['video']['page_number'],data['agentId'],data['mode'],raw,digest(raw),encoded(package['binding']),'queued',now,data['createKey'],request_hash,user_id,now,now))
        return receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(ident,)).fetchone(),db)

def claim(agent_id,claim_key,mode):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');assert_active(db,agent_id);expire(db,agent_id)
        prior=db.execute('SELECT * FROM motion_attempts WHERE agent_id=? AND claim_key=?',(agent_id,claim_key)).fetchone()
        if prior:
            task=db.execute('SELECT * FROM motion_tasks WHERE id=?',(prior['task_id'],)).fetchone()
            if task['mode']!=mode:raise HTTPException(409,'claim key mode conflict')
            require_lease(task,prior['lease_id'],prior['attempt'])
            return claim_payload(task)
        # One producing job per identity, four globally. Completed transfers do not
        # consume a production slot. BEGIN IMMEDIATE fences competing processes.
        occupancy="""status IN ('leased','producing','execution_unknown') OR
          (status IN ('uploaded','validating') AND NOT EXISTS
           (SELECT 1 FROM motion_attempts m WHERE m.task_id=motion_tasks.id AND m.attempt=motion_tasks.attempt
            AND m.package_sha256 IS NOT NULL AND m.upload_key IS NOT NULL))"""
        busy=db.execute(f'SELECT id FROM motion_tasks WHERE agent_id=? AND ({occupancy}) LIMIT 1',(agent_id,)).fetchone()
        if busy:return None
        if db.execute(f'SELECT count(*) AS n FROM motion_tasks WHERE {occupancy}').fetchone()['n']>=MAX_PRODUCING:return None
        candidates=db.execute("SELECT * FROM motion_tasks WHERE agent_id=? AND mode=? AND status IN ('queued','retry_wait') AND available_at<=? ORDER BY created_at,id",(agent_id,mode,time.time())).fetchall()
        for task in candidates:
            if not source_current(db,task):mark(db,task,'superseded','source_changed');continue
            attempt=task['attempt']+1;lease=str(uuid.uuid4());now=time.time();expires=now+LEASE_SECONDS
            db.execute("UPDATE motion_tasks SET status='leased',attempt=?,lease_id=?,lease_expires_at=?,error_code=NULL,updated_at=? WHERE id=?",(attempt,lease,expires,now,task['id']))
            db.execute("INSERT INTO motion_attempts(task_id,attempt,agent_id,lease_id,claim_key,status,expires_at,created_at,updated_at) VALUES(?,?,?,?,?,'leased',?,?,?)",(task['id'],attempt,agent_id,lease,claim_key,expires,now,now))
            return claim_payload(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task['id'],)).fetchone())
        return None

def claim_for_task(agent_id,task_id,claim_key,mode):
    """Claim exactly this assigned task; never expire or select other tasks."""
    changed=False;result=None
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        task=assigned(db,agent_id,task_id)
        if task['mode']!=mode:raise HTTPException(409,'claim key mode conflict')
        prior=db.execute('SELECT * FROM motion_attempts WHERE agent_id=? AND claim_key=?',(agent_id,claim_key)).fetchone()
        if prior:
            if prior['task_id']!=task_id:raise HTTPException(409,'claim key task conflict')
            require_lease(task,prior['lease_id'],prior['attempt'])
            if not source_current(db,task):
                invalidate_source(db,task);changed=True
            else:result=claim_payload(task)
        else:
            if task['status'] not in ('queued','retry_wait'):
                raise HTTPException(409,'target task is not claimable')
            if task['attempt']>=MAX_ATTEMPTS:raise HTTPException(409,'attempt limit reached')
            now=time.time()
            if task['available_at']>now:return None
            if not source_current(db,task):
                invalidate_source(db,task);changed=True
            else:
                # Keep unknown/expired occupancy reserved. The ordinary claims
                # endpoint retains its own expiry policy; this path touches only target.
                occupancy="""status IN ('leased','producing','execution_unknown') OR
                  (status IN ('uploaded','validating') AND NOT EXISTS
                   (SELECT 1 FROM motion_attempts m WHERE m.task_id=motion_tasks.id AND m.attempt=motion_tasks.attempt
                    AND m.package_sha256 IS NOT NULL AND m.upload_key IS NOT NULL))"""
                if db.execute(f'SELECT id FROM motion_tasks WHERE agent_id=? AND ({occupancy}) LIMIT 1',(agent_id,)).fetchone():return None
                if db.execute(f'SELECT count(*) AS n FROM motion_tasks WHERE {occupancy}').fetchone()['n']>=MAX_PRODUCING:return None
                attempt=task['attempt']+1;lease=str(uuid.uuid4());now=time.time();expires=now+LEASE_SECONDS
                updated=db.execute("""UPDATE motion_tasks SET status='leased',attempt=?,lease_id=?,lease_expires_at=?,error_code=NULL,updated_at=?
                  WHERE id=? AND agent_id=? AND mode=? AND status IN ('queued','retry_wait') AND attempt=? AND available_at<=?""",
                  (attempt,lease,expires,now,task_id,agent_id,mode,task['attempt'],now))
                if updated.rowcount!=1:raise HTTPException(409,'target task changed during claim')
                db.execute("INSERT INTO motion_attempts(task_id,attempt,agent_id,lease_id,claim_key,status,expires_at,created_at,updated_at) VALUES(?,?,?,?,?,'leased',?,?,?)",(task_id,attempt,agent_id,lease,claim_key,expires,now,now))
                result=claim_payload(db.execute('SELECT * FROM motion_tasks WHERE id=? AND agent_id=?',(task_id,agent_id)).fetchone())
    # Source invalidation must commit before returning an error to the caller.
    if changed:raise HTTPException(409,'source is no longer public/current; target superseded or held')
    return result

def claim_payload(task):
    return {**motion_identity(task),'taskId':task['id'],'leaseId':task['lease_id'],'attempt':task['attempt'],'expiresAt':task['lease_expires_at'],'inputSha256':task['input_sha256'],'mode':task['mode']}

def input_bytes(agent_id,task_id,lease_id,attempt):
    changed=False;result=None
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');task=assigned(db,agent_id,task_id);require_lease(task,lease_id,attempt)
        if not source_current(db,task):invalidate_source(db,task);changed=True
        else:
            assert_active(db,agent_id);require_lease(task,lease_id,attempt)
            result=(task['input_json'],task['input_sha256'])
    if changed:raise HTTPException(409,'source is no longer public/current; task superseded')
    return result

def heartbeat(agent_id,task_id,lease_id,attempt,phase,package_sha=None,upload_key=None,production_stopped=False):
    changed=False;result=None
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');task=assigned(db,agent_id,task_id)
        recorded=completed_package(db,task)
        if phase not in ('leased','producing','produced'):raise HTTPException(422,'invalid heartbeat phase')
        if phase=='produced':
            import re
            if not production_stopped or not re.fullmatch('[0-9a-f]{64}',package_sha or '') or not isinstance(upload_key,str) or not 8<=len(upload_key)<=120:
                raise HTTPException(422,'completed immutable package required')
            if task['lease_id']!=lease_id or task['attempt']!=attempt or task['status'] not in ('leased','producing','produced','uploaded','validating'):
                raise HTTPException(409,'stale or unknown production cannot be resumed')
            if recorded and (recorded['package_sha256']!=package_sha or recorded['upload_key']!=upload_key):
                raise HTTPException(409,'completed package binding cannot change')
            # Only a previously completed, sealed package may renew an expired
            # transport lease. First completion after expiry remains unknown.
            if not recorded:require_lease(task,lease_id,attempt)
        else:require_lease(task,lease_id,attempt)
        if not source_current(db,task):invalidate_source(db,task);changed=True
        else:
            assert_active(db,agent_id)
            if phase=='produced':
                db.execute('UPDATE motion_attempts SET package_sha256=?,upload_key=? WHERE task_id=? AND attempt=?',(package_sha,upload_key,task_id,attempt))
            now=time.time();expires=now+LEASE_SECONDS
            state=task['status'] if task['status'] in ('produced','uploaded','validating') else ('produced' if phase=='produced' else ('producing' if phase=='producing' or task['status']=='producing' else 'leased'))
            db.execute('UPDATE motion_tasks SET status=?,lease_expires_at=?,updated_at=? WHERE id=?',(state,expires,now,task_id))
            db.execute('UPDATE motion_attempts SET status=?,expires_at=?,updated_at=? WHERE task_id=? AND attempt=?',(state,expires,now,task_id,attempt))
            result={'taskId':task_id,'status':state,'expiresAt':expires}
    if changed:raise HTTPException(409,'source changed; task superseded')
    return result

def failure(agent_id,task_id,lease_id,attempt,retryable,code,production_stopped=False):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');task=assigned(db,agent_id,task_id);require_lease(task,lease_id,attempt)
        if task['status'] in ('produced','uploaded','validating') and completed_package(db,task):mark(db,task,'produced',code)
        elif task['status'] in ('producing','uploaded','validating') and task['mode']=='manual' and not production_stopped:mark(db,task,'execution_unknown',code)
        elif retryable:retry_or_stop(db,task,code)
        else:mark(db,task,'failed',code)
        return receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone(),db)

def resolve_execution(task_id,action,confirmed_stopped):
    if not confirmed_stopped:raise HTTPException(409,'explicit stopped-process confirmation required')
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');task=db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone()
        if not task:raise HTTPException(404,'motion task not found')
        if task['status']!='execution_unknown':raise HTTPException(409,'task is not execution_unknown')
        if action=='retry':
            if completed_package(db,task):raise HTTPException(409,'completed package cannot be scheduled for production again')
            assert_active(db,task['agent_id'])
            if task['attempt']>=MAX_ATTEMPTS:raise HTTPException(409,'attempt limit reached')
            mark(db,task,'retry_wait','operator_confirmed_stopped')
            db.execute('UPDATE motion_tasks SET available_at=? WHERE id=?',(time.time(),task_id))
        else:mark(db,task,'cancelled','operator_confirmed_stopped')
        return receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone(),db)

def receipt(agent_id,task_id):
    with get_db() as db:return receipt_row(assigned(db,agent_id,task_id),db)

def upload(agent_id,task_id,lease_id,attempt,upload_key,package_sha,archive):
    changed=False
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');task=assigned(db,agent_id,task_id)
        record=db.execute('SELECT * FROM motion_attempts WHERE task_id=? AND attempt=?',(task_id,attempt)).fetchone()
        if record and record['upload_key']==upload_key and record['package_sha256']!=package_sha:raise HTTPException(409,'upload key reused with different package')
        if task['status']!='integrated' and record and record['upload_key'] and record['upload_key']!=upload_key:
            raise HTTPException(409,'attempt upload key is immutable')
        if task['status']=='integrated' and task['lease_id']==lease_id and task['attempt']==attempt:
            if not source_current(db,task):raise HTTPException(409,'source is no longer public/current; old upload cannot be reused')
            artifact=db.execute('SELECT * FROM motion_artifacts WHERE id=?',(task['artifact_id'],)).fetchone()
            if artifact['package_sha256']==package_sha:return receipt_row(task,db)
            raise HTTPException(409,'task already has a different artifact')
        require_lease(task,lease_id,attempt)
        if record and record['package_sha256'] and record['package_sha256']!=package_sha:raise HTTPException(409,'attempt already bound to a different package')
        db.execute('UPDATE motion_attempts SET upload_key=COALESCE(upload_key,?),package_sha256=COALESCE(package_sha256,?) WHERE task_id=? AND attempt=?',(upload_key,package_sha,task_id,attempt))
        if not source_current(db,task):mark(db,task,'superseded','source_changed');changed=True
        elif task['mode']=='manual' and newer_release(db,task):
            mark(db,task,'superseded','newer_version_integrated')
            return receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone(),db)
    if changed:raise HTTPException(409,'source changed; task superseded')
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');fresh=assigned(db,agent_id,task_id);require_lease(fresh,lease_id,attempt)
        mark(db,fresh,'uploaded')
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE');fresh=assigned(db,agent_id,task_id);require_lease(fresh,lease_id,attempt)
        mark(db,fresh,'validating')
    try:manifest,stage=packages.validate_archive(archive,task)
    except HTTPException:
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE');fresh=assigned(db,agent_id,task_id)
            if fresh['lease_id']==lease_id and fresh['attempt']==attempt and fresh['status'] in ACTIVE and fresh['lease_expires_at']>time.time():
                mark(db,fresh,'rejected','invalid_package')
        raise
    artifact_id=str(uuid.uuid4());changed=False
    try:
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE');fresh=assigned(db,agent_id,task_id)
            # Concurrent identical upload may already have committed while validation ran.
            if fresh['status']=='integrated' and fresh['lease_id']==lease_id and fresh['attempt']==attempt:
                if not source_current(db,fresh):raise HTTPException(409,'source is no longer public/current; old upload cannot be reused')
                old=db.execute('SELECT * FROM motion_artifacts WHERE id=?',(fresh['artifact_id'],)).fetchone()
                if old['package_sha256']==package_sha:return receipt_row(fresh,db)
                raise HTTPException(409,'task already has a different artifact')
            require_lease(fresh,lease_id,attempt)
            if not source_current(db,fresh):mark(db,fresh,'superseded','source_changed');changed=True
            elif fresh['mode']=='manual' and newer_release(db,fresh):
                mark(db,fresh,'superseded','newer_version_integrated')
                return receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone(),db)
            else:
                count=db.execute("SELECT count(*) AS n FROM motion_tasks WHERE video_id=? AND binding_json=? AND status='integrated'",(fresh['video_id'],fresh['binding_json'])).fetchone()['n']
                if count>=100:raise HTTPException(409,'current source reached 100 integrated motions')
                storage_key=packages.publish_directory(stage,artifact_id)
                db.execute("INSERT INTO motion_artifacts(id,task_id,package_sha256,manifest_json,binding_json,storage_key,title,status,created_at) VALUES(?,?,?,?,?,?,?,'integrated',?)",(artifact_id,task_id,package_sha,encoded(manifest),encoded(manifest['binding']),storage_key,manifest['title'],time.time()))
                mark(db,fresh,'integrated')
                db.execute('UPDATE motion_tasks SET artifact_id=? WHERE id=?',(artifact_id,task_id))
                db.execute('UPDATE motion_attempts SET upload_key=?,package_sha256=? WHERE task_id=? AND attempt=?',(upload_key,package_sha,task_id,attempt))
                # Source hashing and disk publication may take time: fence again at commit.
                assert_active(db,agent_id);require_lease(fresh,lease_id,attempt)
                result=receipt_row(db.execute('SELECT * FROM motion_tasks WHERE id=?',(task_id,)).fetchone(),db)
    finally:
        pass  # The upload reservation removes only its registered, unchanged paths.
    # A commit failure after rename leaves an unreferenced inert directory, never public.
    if changed:raise HTTPException(409,'source changed; task superseded')
    return result

def visible_motions(video_id):
    with get_db() as db:
        db.execute('BEGIN')
        # This is uniformly public-official content, even if a reader happens to be admin.
        try:current_binding=freeze(db,video_id)['binding']
        except HTTPException:return {'items':[]}
        rows=db.execute("""SELECT a.*,t.input_sha256,t.binding_json AS task_binding,
            t.created_at AS task_created_at FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
            WHERE t.video_id=? AND t.mode='manual' AND a.status='integrated' AND t.status='integrated'
            ORDER BY t.created_at DESC,t.id DESC""",(video_id,)).fetchall()
        return visible_from_rows(rows, current_binding, lambda task_id: db.execute('SELECT input_json FROM motion_tasks WHERE id=?',(task_id,)).fetchone()['input_json'])

def visible_from_rows(rows, current_binding, input_json):
    """One latest-current selection and form validator for API and batch list index."""
    for a in rows:
        if json.loads(a['task_binding'])!=current_binding:continue
        binding=json.loads(a['binding_json'])
        manifest=json.loads(a['manifest_json'])
        presentation=None
        if manifest.get('presentation') is not None:
            from .motion_presentation import validate as validate_presentation
            try:presentation=validate_presentation(manifest['presentation'],binding)
            except (ValueError,TypeError):presentation=None
        content_form = None
        if 'contentForm' in manifest:
            from .motion_content_form import validate as validate_form
            task_input = input_json(a['task_id'])
            try:
                content_form = validate_form(manifest['contentForm'], presentation, lambda name: (packages.root()/'artifacts'/a['storage_key']/name).read_bytes(), json.loads(task_input))
            except (ValueError,TypeError,KeyError,OSError):
                raise HTTPException(409,{'code':'motion_content_form_invalid','message':'动画文字与框架校验未通过，暂不可播放'}) from None
        return {'items':[{'artifactId':a['id'],**binding,'title':a['title'],
            **({'contentForm':content_form} if content_form is not None else {}),
            'presentation':presentation,'adapterVersion':manifest.get('adapterVersion'),
            'playerPath':f"/api/motion-player/{a['id']}",'transport':'isolated',
            'taskId':a['task_id'],'inputSha256':a['input_sha256'],'packageSha256':a['package_sha256'],
            'publishedAt':a['created_at'],'revision':{'createdAt':a['task_created_at'],'taskId':a['task_id']}}]}
    return {'items':[]}

def asset_record(artifact_id, asset_path):
    if not packages.path_ok(asset_path):
        raise HTTPException(404, 'motion resource unavailable')
    with get_db() as db:
        db.execute('BEGIN')
        artifact = db.execute("""SELECT a.*,t.binding_json AS task_binding,t.video_id,t.status AS task_status,t.mode
            FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
            WHERE a.id=? AND a.status='integrated'""", (artifact_id,)).fetchone()
        if not artifact or artifact['task_status'] != 'integrated' or not source_current(db, {'video_id': artifact['video_id'], 'binding_json': artifact['task_binding']}):
            raise HTTPException(404, 'motion resource unavailable')
        manifest = json.loads(artifact['manifest_json'])
        entry = next((file for file in manifest['files'] if file['path'] == asset_path), None)
        if not entry:
            raise HTTPException(404, 'motion resource unavailable')
        path = packages.root() / 'artifacts' / artifact['storage_key'] / asset_path
        try:
            available = path.is_file() and not path.is_symlink() and packages.sha(path.read_bytes()) == entry['sha256']
        except OSError:
            available = False
    if artifact['mode'] == 'manual' and (not available or asset_path == 'index.html'):
        from app.services.library_index import observe_motion
        observe_motion(artifact['video_id'], ready=available)
    if not available:
        raise HTTPException(404, 'motion resource unavailable')
    return path, packages.MIMES[path.suffix.lower()]


def withdraw_artifact(artifact_id, owner_user_id):
    """One dynamic work only. Keep source/manifest/files; old attempts never revive."""
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        a = db.execute("SELECT a.*,t.created_by,t.artifact_id AS pointed,t.status AS task_status FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id WHERE a.id=?", (artifact_id,)).fetchone()
        if not a or a['created_by'] != owner_user_id or a['pointed'] != artifact_id:
            raise HTTPException(404, 'motion artifact not found')
        if a['status'] == 'withdrawn' and a['task_status'] == 'cancelled':
            return {'artifactId':artifact_id,'taskId':a['task_id'],'status':'withdrawn','reused':True}
        if a['status'] != 'integrated' or a['task_status'] != 'integrated':
            raise HTTPException(409, 'motion artifact is not integrated')
        db.execute("UPDATE motion_artifacts SET status='withdrawn' WHERE id=? AND status='integrated'", (artifact_id,))
        task = db.execute('SELECT * FROM motion_tasks WHERE id=?', (a['task_id'],)).fetchone()
        mark(db, task, 'cancelled', 'artifact_withdrawn')
        return {'artifactId':artifact_id,'taskId':a['task_id'],'status':'withdrawn','reused':False}
