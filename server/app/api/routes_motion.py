"""Dedicated motion routes. Never accepts a production-model execution command."""
from __future__ import annotations
import hashlib
import asyncio
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Literal
from uuid import UUID,uuid4
from fastapi import APIRouter,HTTPException,Request,Header,Response
from fastapi.responses import FileResponse,HTMLResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel,ConfigDict,Field,model_validator
from app.api.shared import _require_admin, _require_auth, _current_user, _resolve_video_id, _visible_video_condition
from app.core.video_key import make_video_key, motion_identity, parse_video_key
from app.services import motion_tasks as tasks,motion_packages as packages,motion_agent_auth as agent_auth,admin_auth
from app.core.database import get_db
from app.services.mature_auth import require_private_proxy_owner

class MotionRoute(APIRoute):
    def get_route_handler(self):
        handler=super().get_route_handler()
        async def no_store(request):
            try:
                response=await handler(request)
            except HTTPException as exc:
                exc.headers={**(exc.headers or {}),'Cache-Control':'no-store'}
                raise
            response.headers['Cache-Control']='no-store'
            return response
        return no_store

router=APIRouter(route_class=MotionRoute)

class AdminLogin(BaseModel):
    identifier: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)

@router.post('/admin/session/login')
def login_admin_session(payload: AdminLogin, request: Request):
    user = admin_auth.login(payload.identifier.strip(), payload.password)
    require_private_proxy_owner(request, user)
    token, expires_at = admin_auth.issue(user['id'])
    return {'token': token, 'expiresAt': expires_at, 'sessionType': 'independent-admin'}

@router.post('/admin/session/exchange')
def exchange_admin_session():
    raise HTTPException(410, {'code': 'ADMIN_LEGACY_EXCHANGE_CLOSED', 'message': '旧后台会话已退役，请重新登录后台'})

@router.get('/admin/session/current')
def current_admin_session(request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    return {'id': user['id'], 'role': 'admin', 'is_admin': True, 'expiresAt': user['expires_at'], 'sessionType': 'independent-admin'}

@router.post('/admin/session/renew')
def renew_admin_session(request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    return {'status': 'renewed', 'expiresAt': admin_auth.renew(admin_auth.bearer(request))}

@router.post('/admin/session/revoke')
def revoke_admin_session(request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    admin_auth.revoke(admin_auth.bearer(request))
    return {'status': 'revoked'}

class LegacyAdminRevoke(BaseModel):
    legacyToken: str = Field(pattern=r'^[0-9a-f]{64}$')

@router.post('/admin/session/revoke-legacy')
def revoke_legacy_admin_session(payload: LegacyAdminRevoke, request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    admin_auth.revoke_legacy(payload.legacyToken, user['id'])
    return {'legacyRevoked': True}

class AgentCreate(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    lifetimeSeconds:int=Field(default=86400,ge=60,le=2592000)
class AgentRotate(BaseModel):
    lifetimeSeconds:int=Field(ge=60,le=2592000,strict=True)
    expectedCredentialFingerprint:str=Field(pattern=r'^[0-9a-f]{64}$')
class TaskCreate(BaseModel):
    agentId:UUID
    videoId:int|None=Field(default=None,gt=0)
    videoKey:str|None=None
    bvid:str|None=Field(default=None,pattern=r'^BV[0-9A-Za-z]{10}(::[0-9A-Za-z_-]+)?$')
    page:int|None=Field(default=None,gt=0)
    createKey:str=Field(min_length=8,max_length=120)
    mode:Literal['manual','simulation']='manual'
    @model_validator(mode='after')
    def one_source(self):
        if sum(x is not None for x in (self.videoId,self.bvid,self.videoKey)) != 1:raise ValueError('provide videoKey OR videoId OR bvid/page')
        if self.videoKey is not None:
            if parse_video_key(self.videoKey)[1] is None or self.page is not None:raise ValueError('videoKey requires exact part')
        if self.videoId is not None and self.page is not None:raise ValueError('page requires bvid')
        return self
class LocalTaskRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    videoKey: str = Field(max_length=240)
    bindingSha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    machineAuditSha256: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    requestId: UUID

    @model_validator(mode='after')
    def exact_video(self):
        bv, page = parse_video_key(self.videoKey)
        if page is None or make_video_key(bv, page) != self.videoKey:
            raise ValueError('use the exact BV_pN')
        return self

class Claim(BaseModel):
    claimKey:str=Field(min_length=8,max_length=120)
    mode:Literal['manual','simulation']='manual'
class Lease(BaseModel):
    leaseId:UUID
    attempt:int=Field(gt=0)
class Heartbeat(Lease):
    phase:Literal['leased','producing','produced']='leased'
    packageSha256:str|None=Field(default=None,pattern=r'^[0-9a-f]{64}$')
    uploadKey:str|None=Field(default=None,min_length=8,max_length=120)
    productionStopped:bool=False
    @model_validator(mode='after')
    def completed_package(self):
        if self.phase=='produced':
            if not self.packageSha256 or not self.uploadKey or not self.productionStopped:
                raise ValueError('produced requires stopped production and immutable package binding')
        elif self.packageSha256 is not None or self.uploadKey is not None or self.productionStopped:
            raise ValueError('package completion fields require produced phase')
        return self
class Failure(Lease):
    productionStopped:bool=False
    retryable:bool=False
    code:str=Field(pattern=r'^[a-z0-9_]{1,64}$')
class Resolve(BaseModel):
    confirmedStopped:bool
    action:Literal['retry','cancel']

def identity(request):
    agent=getattr(request.state,'motion_agent',None)
    if not agent:raise HTTPException(401,'motion credential required')
    return agent['id']

def lease_headers(lease_id,attempt):
    try:
        if str(UUID(lease_id))!=lease_id or attempt<1:raise ValueError()
    except (ValueError,TypeError):raise HTTPException(422,'invalid motion lease headers')

logger=logging.getLogger(__name__)
def upload_logger(request,task_id,attempt):
    supplied=request.headers.get('x-request-id','')
    request_id=supplied if re.fullmatch(r'[A-Za-z0-9_-]{1,128}',supplied) else uuid4().hex
    started=time.monotonic()
    def log(stage,size=0):
        fields={'requestId':request_id,'pid':os.getpid(),'taskId':str(task_id),'attempt':attempt,'stage':stage,'bytes':size,'elapsedMs':round((time.monotonic()-started)*1000)}
        logger.info('motion_upload %s',json.dumps(fields,separators=(',',':')))
    return log

@router.post('/admin/motion/agents')
def create_agent(data:AgentCreate,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    return agent_auth.create_agent(data.name,data.lifetimeSeconds,user['id'])
@router.get('/admin/motion/agents/{agent_id}')
def credential_status(agent_id:UUID,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    return agent_auth.credential_status(str(agent_id))
@router.post('/admin/motion/agents/{agent_id}/rotate')
def rotate_agent(agent_id:UUID,data:AgentRotate,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    return agent_auth.rotate_agent(str(agent_id),data.lifetimeSeconds,data.expectedCredentialFingerprint)
@router.post('/admin/motion/agents/{agent_id}/revoke')
def revoke_agent(agent_id:UUID,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    return agent_auth.revoke_agent(str(agent_id))
@router.post('/admin/motion/tasks')
def create_task(data:TaskCreate,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    payload=data.model_dump(mode='json')
    if payload.get('videoKey') is None: payload.pop('videoKey')  # 保留旧createKey请求摘要
    return tasks.create_task(payload,user['id'])
@router.post('/motion-agent/v1/local-tasks')
def open_local_task(data: LocalTaskRequest, request: Request):
    agent_id = identity(request)
    if agent_id != os.environ.get('BLIH_MOTION_LOCAL_AGENT_ID'):
        raise HTTPException(403, {'code': 'MOTION_LOCAL_AGENT_NOT_ENABLED'})
    bvid, page = parse_video_key(data.videoKey)
    return tasks.create_task({
        'agentId': agent_id, 'mode': 'manual', 'bvid': bvid, 'page': page,
        'createKey': f'local:{agent_id}:{data.requestId}',
        'bindingSha256': data.bindingSha256,
        **({'machineAuditSha256': data.machineAuditSha256} if data.machineAuditSha256 else {}),
    }, user_id=None)

@router.post('/admin/motion/tasks/{task_id}/resolve-execution')
def resolve_execution(task_id:UUID,data:Resolve,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    return tasks.resolve_execution(str(task_id),data.action,data.confirmedStopped)
@router.get('/admin/motion/tasks/{task_id}')
def admin_receipt(task_id:UUID,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    with get_db() as db:
        task=db.execute('SELECT * FROM motion_tasks WHERE id=?',(str(task_id),)).fetchone()
        if not task:raise HTTPException(404,'motion task not found')
        return tasks.receipt_row(task)
@router.post('/motion-agent/v1/claims')
def claim(request:Request,data:Claim):
    result=tasks.claim(identity(request),data.claimKey,data.mode)
    return result if result else Response(status_code=204)
@router.post('/motion-agent/v1/tasks/{task_id}/claim')
def claim_for_task(task_id:UUID,request:Request,data:Claim):
    result=tasks.claim_for_task(identity(request),str(task_id),data.claimKey,data.mode)
    return result if result else Response(status_code=204)
@router.get('/motion-agent/v1/tasks/{task_id}/input')
def input_package(task_id:UUID,request:Request,x_motion_lease_id:str=Header(),x_motion_attempt:int=Header()):
    lease_headers(x_motion_lease_id,x_motion_attempt)
    raw,sha=tasks.input_bytes(identity(request),str(task_id),x_motion_lease_id,x_motion_attempt)
    return Response(raw,media_type='application/json',headers={'X-Motion-Input-Sha256':sha,'Cache-Control':'no-store'})
@router.post('/motion-agent/v1/tasks/{task_id}/heartbeat')
def heartbeat(task_id:UUID,data:Heartbeat,request:Request):
    return tasks.heartbeat(identity(request),str(task_id),str(data.leaseId),data.attempt,data.phase,
                           data.packageSha256,data.uploadKey,data.productionStopped)
@router.post('/motion-agent/v1/tasks/{task_id}/failure')
def failure(task_id:UUID,data:Failure,request:Request):
    return tasks.failure(identity(request),str(task_id),str(data.leaseId),data.attempt,data.retryable,data.code,data.productionStopped)
@router.get('/motion-agent/v1/tasks/{task_id}/receipt')
def receipt(task_id:UUID,request:Request):
    return tasks.receipt(identity(request),str(task_id))
@router.put('/motion-agent/v1/tasks/{task_id}/artifact')
async def artifact(task_id:UUID,request:Request,x_motion_lease_id:str=Header(),x_motion_attempt:int=Header(),x_motion_package_sha256:str=Header(),x_motion_upload_key:str=Header()):
    lease_headers(x_motion_lease_id,x_motion_attempt)
    if not re.fullmatch('[0-9a-f]{64}',x_motion_package_sha256) or not 8<=len(x_motion_upload_key)<=120:raise HTTPException(422,'invalid package digest/upload key')
    agent_id=identity(request);log=upload_logger(request,task_id,x_motion_attempt)
    with get_db() as db:
        task=tasks.assigned(db,agent_id,str(task_id))
        if task['status']!='integrated':tasks.require_lease(task,x_motion_lease_id,x_motion_attempt)
        elif task['lease_id']!=x_motion_lease_id or task['attempt']!=x_motion_attempt:raise HTTPException(409,'stale upload attempt')
    log('accepted')
    # Replay consumes and verifies the complete body, without another disk/rate reservation.
    if task['status']=='integrated':
        policy=packages.channel_policy()
        length=request.headers.get('content-length')
        if length is not None and (not length.isdecimal() or int(length)>policy['compressed_bytes']):
            raise HTTPException(413,'motion package too large')
        digest=hashlib.sha256();size=0;next_log=262144
        try:
            async with asyncio.timeout(policy['receive_seconds']):
                async for chunk in request.stream():
                    size+=len(chunk)
                    if size>policy['compressed_bytes']:raise HTTPException(413,'motion package too large')
                    digest.update(chunk)
                    if size>=next_log:log('replay_receiving',size);next_log+=262144
        except TimeoutError:
            raise HTTPException(408,'motion_upload_receive_timeout') from None
        if size==0 or (length is not None and size!=int(length)):
            raise HTTPException(422,'uploaded bytes do not match content length')
        if digest.hexdigest()!=x_motion_package_sha256:raise HTTPException(422,'uploaded bytes do not match package digest')
        log('replay_received',size)
        # Re-enter the original verdict after draining: source/task may have changed meanwhile.
        result=tasks.upload(agent_id,str(task_id),x_motion_lease_id,x_motion_attempt,x_motion_upload_key,x_motion_package_sha256,None)
        log('integrated',size)
        return result
    with packages.UploadReservation(agent_id,str(task_id),x_motion_attempt,x_motion_upload_key,x_motion_package_sha256) as reservation:
        log('admitted')
        length=request.headers.get('content-length')
        if length is not None and (not length.isdecimal() or int(length)>reservation.policy['compressed_bytes']):
            raise HTTPException(413,'motion package too large')
        archive=reservation.directory/'archive.zip'
        try:
            async with asyncio.timeout(reservation.policy['receive_seconds']):
                with archive.open('xb') as out:
                    reservation.register(archive);digest=hashlib.sha256();size=0;next_log=262144
                    log('receiving')
                    async for chunk in request.stream():
                        size+=len(chunk)
                        if size>reservation.policy['compressed_bytes']:raise HTTPException(413,'motion package too large')
                        digest.update(chunk);out.write(chunk)
                        if size>=next_log:log('receiving',size);next_log+=262144
            if digest.hexdigest()!=x_motion_package_sha256:raise HTTPException(422,'uploaded bytes do not match package digest')
            log('received',size);log('validating',size)
            result=tasks.upload(agent_id,str(task_id),x_motion_lease_id,x_motion_attempt,x_motion_upload_key,x_motion_package_sha256,archive)
            log('integrated',size)
            return result
        except TimeoutError:
            raise HTTPException(408,'motion_upload_receive_timeout') from None

@router.post('/admin/motion/artifacts/{artifact_id}/withdraw')
def withdraw_artifact(artifact_id:UUID,request:Request):
    user=_require_admin();require_private_proxy_owner(request,user)
    packages.channel_policy()  # This new management write also requires the explicit contract.
    return tasks.withdraw_artifact(str(artifact_id),user['id'])

def _motion_video(video_key):
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        video = db.execute(f"SELECT id,bvid,page_number FROM videos v WHERE id=? AND {_visible_video_condition('v')}", (video_id,)).fetchone()
        if not video: raise HTTPException(404, 'video not found')
    return video_id, motion_identity(video)


def _motion_result(result, identity):
    return {**result, **identity, **({'items': [{**item, **identity} for item in result['items']]} if 'items' in result else {})}


@router.get('/videos/{video_key}/static-motions')
def static_motions(video_key: str):
    from app.services.static_motion_registry import inspect_static_motions
    video_id, identity = _motion_video(video_key)
    with get_db() as db:
        db.execute('BEGIN')
        try: binding=tasks.freeze(db,video_id)['binding']
        except HTTPException: return _motion_result({'items':[], 'availability':'none'}, identity)
        result = inspect_static_motions(video_id, binding)
    if result['availability'] != 'none':
        from app.services.library_index import observe_motion
        observe_motion(video_id, ready=bool(result['items']))
    return _motion_result(result, identity)

@router.get('/videos/{video_key}/motions')
def motions(video_key: str):
    video_id, identity = _motion_video(video_key)
    try:
        return _motion_result(tasks.visible_motions(video_id), identity)
    except HTTPException as exc:
        if exc.status_code == 409:
            from app.services.library_index import observe_motion
            observe_motion(video_id, ready=False)
        raise

@router.get('/motion-player/{artifact_id}')
def motion_player(artifact_id:UUID,request:Request):
    tasks.asset_record(str(artifact_id),'index.html')
    html,headers=packages.render_player(str(request.base_url).rstrip('/'),str(artifact_id))
    return HTMLResponse(html,headers=headers)
@router.get('/motion-assets/{artifact_id}/{asset_path:path}')
def asset(artifact_id:UUID,asset_path:str,request:Request):
    # Browser presentation gate, not an authentication mechanism. Public bytes stay public.
    if request.headers.get('sec-fetch-dest')=='document':raise HTTPException(403,'open motion through its isolated player')
    path,mime=tasks.asset_record(str(artifact_id),asset_path)
    headers=packages.security_headers(str(request.base_url).rstrip('/'),str(artifact_id))
    return FileResponse(path,media_type=mime,headers=headers)


class TerminateMotion(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    confirmedStopped: bool

@router.get('/videos/{video_key}/motion-request')
def motion_request_status(video_key: str):
    video_id, identity = _motion_video(video_key)
    from app.services.motion_requests import state
    return _motion_result(state(video_id, _current_user().get('id')), identity)

@router.post('/videos/{video_key}/motion-request')
def request_motion(video_key: str, payload: dict | None = None):
    video_id, identity = _motion_video(video_key)
    from app.services.motion_requests import request
    return _motion_result(request(video_id, _require_auth(), (payload or {}).get("quote_key")), identity)

@router.get('/admin/motion/tasks')
def motion_task_list(request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    from app.services.motion_requests import admin_list
    return admin_list()

@router.post('/admin/motion/tasks/{task_id}/terminate')
def terminate_motion(task_id: UUID, data: TerminateMotion, request: Request):
    user = _require_admin(); require_private_proxy_owner(request, user)
    from app.services.motion_requests import terminate
    return terminate(str(task_id), user['id'], data.reason, data.confirmedStopped)
