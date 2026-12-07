"""敏感接口的身份、哈希持久化及Core/业务两阶段恢复边界。"""
from __future__ import annotations
import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'server'))
from app.services import extension_authorizations as grants
from app.core import database
from app.services import account_security as security
from fastapi import HTTPException
from supertokens_python.types import RecipeUserId
from supertokens_python.recipe.emailpassword.interfaces import SignInOkResult, WrongCredentialsError, UpdateEmailOrPasswordOkResult
from supertokens_python.recipe.emailverification.interfaces import CreateEmailVerificationTokenEmailAlreadyVerifiedError
REPORT=Path(sys.argv[1]).resolve();REPORT.mkdir(parents=True,exist_ok=True)
DB=REPORT/'security-unit.sqlite'
if DB.exists():raise RuntimeError('拒绝覆盖既有测试库')
database.DB_PATH=DB
conn=sqlite3.connect(DB)
conn.executescript("CREATE TABLE users(id INTEGER PRIMARY KEY,auth_user_id TEXT UNIQUE,email TEXT UNIQUE,email_verified INTEGER DEFAULT 0,credits INTEGER,banned INTEGER DEFAULT 0); INSERT INTO users(id,auth_user_id,email,email_verified,credits) VALUES(1,'core-one','old@preview.example',1,381); CREATE TABLE account_audit(action TEXT,actor_user_id INTEGER,subject_user_id INTEGER,detail_json TEXT);")
grants.ensure_schema(conn)
database._migrate_account_identity(conn);conn.commit();conn.close()
user={'id':1,'auth_user_id':'core-one','email':'old@preview.example','credits':381}
class Session:
    def __init__(self,auth_id='core-one'):
        self.auth_id=auth_id;self.revoke_session=AsyncMock()
    def get_user_id(self):return self.auth_id
    def get_recipe_user_id(self):return RecipeUserId(self.auth_id)
request=SimpleNamespace(state=SimpleNamespace(account_session=Session()))
results=[]
async def raises(code, coro):
    try:await coro
    except HTTPException as exc:assert exc.status_code==code,(exc.status_code,exc.detail);return
    raise AssertionError('missing HTTPException')
def getrow():
    with database.get_db() as db:return db.execute('SELECT * FROM account_email_changes WHERE user_id=1').fetchone()
async def invalid_session_marker_contract():
    from app.services import mature_auth
    from supertokens_python.recipe.session.exceptions import UnauthorisedError, TryRefreshTokenError
    target='supertokens_python.recipe.session.framework.fastapi.verify_session'
    for error in (UnauthorisedError('synthetic revoked'),TryRefreshTokenError('synthetic expired')):
        probe=SimpleNamespace(state=SimpleNamespace())
        with patch.object(mature_auth,'configured',return_value=True),patch(target,return_value=AsyncMock(side_effect=error)):
            assert await mature_auth.resolve_user(probe) is None
        if isinstance(error,TryRefreshTokenError):
            assert probe.state.account_session_needs_refresh is True and probe.state.account_session_refresh_error is error
            assert not hasattr(probe.state,'account_session_invalid')
        else:
            assert probe.state.account_session_invalid is True and not hasattr(probe.state,'account_session_needs_refresh')
    results.append('SDK TryRefresh保留原异常走刷新/真正Unauthorised才标记失效')
    probe=SimpleNamespace(state=SimpleNamespace())
    with patch.object(mature_auth,'configured',return_value=True),patch(target,return_value=AsyncMock(return_value=None)):
        assert await mature_auth.resolve_user(probe) is None
    assert not hasattr(probe.state,'account_session_invalid')
    probe=SimpleNamespace(state=SimpleNamespace())
    with patch.object(mature_auth,'configured',return_value=False):
        assert await mature_auth.resolve_user(probe) is None
    assert not hasattr(probe.state,'account_session_invalid')
    results.append('无凭据匿名及认证未配置不设置invalid标记')
    for error,expected in ((RuntimeError('SuperTokens core unavailable'),mature_auth.AuthCoreUnavailable),(RuntimeError('synthetic other error'),RuntimeError)):
        probe=SimpleNamespace(state=SimpleNamespace())
        with patch.object(mature_auth,'configured',return_value=True),patch(target,return_value=AsyncMock(side_effect=error)):
            try:await mature_auth.resolve_user(probe)
            except expected:pass
            else:raise AssertionError('other errors must retain original semantics')
        assert not hasattr(probe.state,'account_session_invalid')
    results.append('Core不可用或其它异常不误标无效会话并保留原异常语义')

async def sdk_refresh_response_contract():
    from app.services import mature_auth
    from supertokens_python import init,InputAppInfo,SupertokensConfig
    from supertokens_python.recipe import session
    from supertokens_python.recipe.session.exceptions import TryRefreshTokenError
    from supertokens_python.querier import Querier
    from starlette.requests import Request
    init(app_info=InputAppInfo(app_name='session-refresh-contract',api_domain='http://localhost',website_domain='http://localhost'),supertokens_config=SupertokensConfig(connection_uri='http://127.0.0.1:8816'),framework='fastapi',recipe_list=[session.init()])
    probe=Request({'type':'http','method':'GET','path':'/api/me','root_path':'','scheme':'http','server':('localhost',80),'headers':[],'query_string':b''})
    assert await mature_auth.session_refresh_response(probe) is None
    error=TryRefreshTokenError('synthetic needs refresh')
    error.response_mutators.append(lambda response,context:response.set_header('x-sdk-refresh-probe','preserved'))
    probe.state.account_session_needs_refresh=True;probe.state.account_session_refresh_error=error
    with patch.object(Querier,'send_post_request',AsyncMock(side_effect=AssertionError('unexpected Core POST'))),patch.object(Querier,'send_get_request',AsyncMock(side_effect=AssertionError('unexpected Core GET'))):
        response=await mature_auth.session_refresh_response(probe)
    assert response.status_code==401 and json.loads(response.body)=={'message':'try refresh token'}
    assert response.headers['x-sdk-refresh-probe']=='preserved'
    assert 'set-cookie' not in response.headers and response.headers.get('front-token')!='remove'
    results.append('真实SDK标准刷新响应401及原错误mutator保留/不手写清cookie或body')
    probe.state.account_session_refresh_error=None
    try:await mature_auth.session_refresh_response(probe)
    except RuntimeError:pass
    else:raise AssertionError('missing original SDK error must not become anonymous')
    results.append('缺少SDK原刷新异常时明确失败而非匿名成功')

async def main():
    await invalid_session_marker_contract()
    await sdk_refresh_response_contract()
    await raises(403,security.change_password(SimpleNamespace(state=SimpleNamespace()),user,{}))
    results.append('插件/无网页会话不能改密')
    core=SimpleNamespace(id='core-one',emails=['old@preview.example'])
    proof=SignInOkResult(core,RecipeUserId('core-one'))
    session=request.state.account_session
    events=[]
    async def global_revoke(auth_user_id):events.append('global')
    async def current_revoke():events.append('current')
    session.revoke_session.side_effect=current_revoke
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=proof)),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(return_value=UpdateEmailOrPasswordOkResult())),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock(side_effect=global_revoke)) as revoke:
        permanent = grants.create_authorization(1, '改密回归', 'permanent')['token']
        assert grants.resolve_authorization(permanent)
        result=await security.change_password(request,user,{'current_password':'synthetic','new_password':'synthetic-new'})
        assert grants.resolve_authorization(permanent) is None
        assert result['status']=='OK' and result['reauthenticate'] is True and result['password_changed'] is True and result['cleanup_pending'] is False
        revoke.assert_awaited_once_with('core-one');session.revoke_session.assert_awaited_once_with()
        assert events==['global','current']
    results.append('改密成功保留全局撤销并在最后调用当前SDK会话清理')
    session.revoke_session.reset_mock();events.clear()
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=proof)),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(return_value=SimpleNamespace(failure_reason='synthetic rejection'))),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()) as revoke:
        await raises(400,security.change_password(request,user,{'current_password':'synthetic','new_password':'rejected'}))
        revoke.assert_not_awaited();session.revoke_session.assert_not_awaited()
    results.append('改密已知失败不撤销或假报成功')
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=proof)),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(side_effect=TimeoutError('synthetic unknown'))),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()) as revoke:
        try:await security.change_password(request,user,{'current_password':'synthetic','new_password':'synthetic-new'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['code']=='PASSWORD_UPDATE_UNKNOWN' and exc.detail['password_changed'] is None
        else:raise AssertionError('unknown password update must not report OK')
        revoke.assert_not_awaited();session.revoke_session.assert_not_awaited()
    results.append('改密结果未知不返回OK或假清理')
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=WrongCredentialsError())):
        await raises(400,security.request_email_change(request,user,{'current_password':'synthetic','new_email':'new@preview.example'}))
    assert getrow() is None
    results.append('当前密码错误不建待验证状态')
    sent=[]
    async def delivery(email,link):sent.append((email,link))
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=proof)),patch('app.services.mature_auth.send_account_change_email',delivery):
        response=await security.request_email_change(request,user,{'current_password':'synthetic','new_email':'new@preview.example'})
        assert response['status']=='PENDING_VERIFICATION'
        row=getrow();assert row['old_email']=='old@preview.example' and row['status']=='pending'
        from urllib.parse import urlsplit,parse_qs
        token=parse_qs(urlsplit(sent[0][1]).query)['token'][0]
        assert row['token_hash']==hashlib.sha256(token.encode()).hexdigest() and token not in str(row)
        with database.get_db() as db:
            account=db.execute('SELECT * FROM users WHERE id=1').fetchone()
            assert account['email']=='old@preview.example' and account['credits']==381
        await raises(429,security.request_email_change(request,user,{'current_password':'synthetic','new_email':'new@preview.example'}))
    results.append('待确认前旧邮箱/余额不变/只存令牌哈希/60秒重发节流')
    await raises(400,security.confirm_email_change(request,user,{'token':'wrong'}))
    other_request=SimpleNamespace(state=SimpleNamespace(account_session=SimpleNamespace(get_user_id=lambda:'other')))
    await raises(403,security.confirm_email_change(other_request,user,{'token':token}))
    results.append('无效令牌及其他身份不能确认')
    # 模拟Core邮箱已经更新而SQLite未写回，再消费同一链接，不能再更新Core或新建用户。
    with database.get_db() as db:db.execute("UPDATE account_email_changes SET status='applying',expires_at=? WHERE user_id=1",(time.time()-10,))
    core.emails=['new@preview.example']
    update=AsyncMock(return_value=UpdateEmailOrPasswordOkResult())
    # 当前SDK清理自身也可能失败，此时不得标记链接consumed或返回OK。
    session.revoke_session.side_effect=TimeoutError('synthetic current session cleanup unknown')
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailverification.asyncio.create_email_verification_token',AsyncMock(return_value=CreateEmailVerificationTokenEmailAlreadyVerifiedError())),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()):
        try:await security.confirm_email_change(request,user,{'token':token})
        except TimeoutError:pass
        else:raise AssertionError('current session cleanup unknown must not report OK')
    assert getrow()['status']=='applying'
    session.revoke_session.assert_awaited_once_with()
    results.append('换邮箱当前会话清理未知不假成功且保持applying可恢复')
    session.revoke_session.reset_mock();session.revoke_session.side_effect=current_revoke;events.clear()
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',update),patch('supertokens_python.recipe.emailverification.asyncio.create_email_verification_token',AsyncMock(return_value=CreateEmailVerificationTokenEmailAlreadyVerifiedError())),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock(side_effect=global_revoke)) as revoke:
        permanent = grants.create_authorization(1, '换邮箱回归', 'permanent')['token']
        result=await security.confirm_email_change(request,user,{'token':token})
        assert grants.resolve_authorization(permanent) is None
        assert result=={'status':'OK','reauthenticate':True}
        update.assert_not_called();revoke.assert_awaited_once_with('core-one')
        session.revoke_session.assert_awaited_once_with();assert events==['global','current']
        with database.get_db() as db:
            account=db.execute('SELECT * FROM users WHERE id=1').fetchone()
            assert account['email']=='new@preview.example' and account['credits']==381 and account['auth_user_id']=='core-one'
            assert db.execute('SELECT COUNT(*) AS n FROM users').fetchone()['n']==1
        await raises(400,security.confirm_email_change(request,user,{'token':token}))
    results.append('Core已改业务未改跨期限恢复/稳定钱包/先全局后当前会话清理/重复链接拒绝')
    with database.get_db() as db:db.execute("UPDATE account_email_changes SET status='pending' WHERE user_id=1")
    await raises(400,security.confirm_email_change(request,user,{'token':token}))
    results.append('未开始变更的过期链接拒绝')
    from app.api import routes_user
    with database.get_db() as db:
        db.executescript("CREATE TABLE ledger_entries(user_id INTEGER,entry_type TEXT,amount INTEGER,balance_after INTEGER,segment TEXT,note TEXT,created_at TEXT,id INTEGER,billing_key TEXT); CREATE TABLE ledger_holds(user_id INTEGER,billing_key TEXT,amount INTEGER,settled_amount INTEGER,released_amount INTEGER,status TEXT); CREATE TABLE videos(id INTEGER,bvid TEXT,page_number INTEGER,title TEXT); INSERT INTO videos VALUES(1,'BV1234567890',2,'账户所属视频'); CREATE TABLE jobs(id TEXT,video_id INTEGER,kind TEXT,status TEXT,created_at TEXT,user_id INTEGER); CREATE TABLE motion_tasks(id TEXT,video_id INTEGER,status TEXT,created_at REAL);")
        db.execute("INSERT INTO ledger_entries VALUES(1,'reserve',-20,381,'A','own','2026-11-19',1,'own-key')")
        db.execute("INSERT INTO ledger_entries VALUES(2,'reserve',-90,90,'B','other','2026-11-19',2,'other-key')")
        db.execute("INSERT INTO ledger_holds VALUES(1,'motion:own-motion',20,0,0,'reserved')")
        db.execute("INSERT INTO ledger_holds VALUES(2,'motion:other-motion',90,0,0,'reserved')")
        db.execute("INSERT INTO jobs VALUES('own-job',1,'full','queued','2026-11-19',1)")
        db.execute("INSERT INTO jobs VALUES('other-job',1,'topic','queued','2026-11-19',2)")
        db.execute("INSERT INTO motion_tasks VALUES('own-motion',1,'queued',1)")
        db.execute("INSERT INTO motion_tasks VALUES('other-motion',1,'queued',1)")
    with patch.object(routes_user,'_require_auth',return_value=user):
        summary=routes_user.account_summary(request)
    assert summary['wallet']['available']==381 and summary['wallet']['held']==20
    assert len(summary['wallet']['entries'])==1
    assert [r['id'] for r in summary['requests']['analysis']]==['own-job']
    assert [r['id'] for r in summary['requests']['motion']]==['own-motion']
    results.append('账户汇总自己的余额/预占/流水/分析和动画申请不串账')
    assert summary['wallet']['entries'][0]['billing_key']=='own-key'
    assert summary['pending_security_operation']['password_changed'] is None
    await cleanup_failure_matrix()

async def cleanup_failure_matrix():
    stages=['record_core_success','extension_revoke','extension_record','all_sessions_revoke','all_sessions_record','current_session_clear','current_session_record','completion_record']
    for index,failed_stage in enumerate(stages, start=10):
        auth_id='fault-core-'+str(index)
        fault_user={'id':index,'auth_user_id':auth_id,'email':'fault'+str(index)+'@preview.example','credits':381}
        with database.get_db() as db:
            db.execute('INSERT INTO users(id,auth_user_id,email,email_verified,credits) VALUES (?,?,?,?,?)',(index,auth_id,fault_user['email'],1,381))
        core=SimpleNamespace(id=auth_id,emails=[fault_user['email']])
        current={'password':'before','injected':False}
        calls={'update':0,'extension':0,'global':0,'current':0}
        fault_session=Session(auth_id)
        fault_request=SimpleNamespace(state=SimpleNamespace(account_session=fault_session))
        def fail_once(stage):
            if stage==failed_stage and not current['injected']:
                current['injected']=True
                raise RuntimeError('injected cleanup failure')
        async def prove(tenant,email,password,*args,**kwargs):
            return SignInOkResult(core,RecipeUserId(auth_id)) if password==current['password'] else WrongCredentialsError()
        async def update(*args,**kwargs):
            calls['update']+=1;current['password']=kwargs['password'];return UpdateEmailOrPasswordOkResult()
        def extension(*args,**kwargs):
            calls['extension']+=1;fail_once('extension_revoke');return 1
        async def global_revoke(*args,**kwargs):
            calls['global']+=1;fail_once('all_sessions_revoke');return []
        async def current_clear():
            calls['current']+=1;fail_once('current_session_clear')
        fault_session.revoke_session.side_effect=current_clear
        real_mark=security._mark_security_operation
        def mark(op_id,**values):
            if values.get('password_changed')==1:fail_once('record_core_success')
            if values.get('extension_revoked')==1:fail_once('extension_record')
            if values.get('all_sessions_revoked')==1:fail_once('all_sessions_record')
            if values.get('current_session_cleared')==1:fail_once('current_session_record')
            if values.get('status')=='completed':fail_once('completion_record')
            return real_mark(op_id,**values)
        with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(side_effect=prove)) as signin,patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(side_effect=update)),patch('app.services.mature_auth.revoke_extension_authorizations_for_business_user',side_effect=extension),patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock(side_effect=global_revoke)),patch.object(security,'_mark_security_operation',side_effect=mark):
            try:await security.change_password(fault_request,fault_user,{'current_password':'before','new_password':'after'})
            except HTTPException as exc:
                assert exc.status_code==503 and exc.detail['code']=='PASSWORD_CHANGED_CLEANUP_PENDING'
                assert exc.detail['password_changed'] is True and exc.detail['cleanup_pending'] is True
                assert exc.detail['failed_stage']==failed_stage
                op_id=exc.detail['op_id']
            else:raise AssertionError('cleanup failure must not report OK')
            assert current['password']=='after' and calls['update']==1
            pending=security.pending_security_operation(index)
            assert pending['op_id']==op_id and pending['password_changed'] is True and pending['failed_stage']==failed_stage
            assert 'auth_user_id' not in pending and 'password' not in pending
            # 即使用户重提旧表单，也必须先返回原pending，不验旧密码、不再次改密。
            signin.reset_mock()
            await raises(409,security.change_password(fault_request,fault_user,{'current_password':'before','new_password':'third'}))
            signin.assert_not_awaited();assert calls['update']==1
            # 只能用当前新密码恢复；错误旧密码既不放行也不改变Core。
            await raises(400,security.recover_password_change(fault_request,fault_user,{'op_id':op_id,'current_password':'before'}))
            recovered=await security.recover_password_change(fault_request,fault_user,{'op_id':op_id,'current_password':'after'})
            assert recovered['status']=='OK' and recovered['password_changed'] is True and recovered['cleanup_pending'] is False
            assert calls['update']==1 and security.pending_security_operation(index) is None
            completed_calls=dict(calls)
            repeated=await security.recover_password_change(fault_request,fault_user,{'op_id':op_id,'current_password':'after'})
            assert repeated['status']=='OK' and calls=={**completed_calls,'current':completed_calls['current']+1}
            with database.get_db() as db:
                row=db.execute('SELECT * FROM users WHERE id=?',(index,)).fetchone()
                assert row['credits']==381 and row['auth_user_id']==auth_id
        results.append('Core改密成功后'+failed_stage+'失败准确pending/新密码恢复/重复幂等不再改密')
    # 原操作全完成后，新密码新session恢复时仍须服务器清理本次session。
    newer_session=Session(auth_id)
    newer_request=SimpleNamespace(state=SimpleNamespace(account_session=newer_session))
    newer_session.revoke_session.side_effect=TimeoutError('synthetic new session cleanup failure')
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(side_effect=prove)),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock()) as update,patch('app.services.mature_auth.revoke_extension_authorizations_for_business_user') as ext,patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()) as all_revoke:
        try:await security.recover_password_change(newer_request,fault_user,{'op_id':op_id,'current_password':'after'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['password_changed'] is True and exc.detail['failed_stage']=='current_session_clear'
        else:raise AssertionError('new session clear failed must not report OK')
        assert security.pending_security_operation(fault_user['id'])['cleanup_pending'] is True
        newer_session.revoke_session.assert_awaited_once_with()
        newer_session.revoke_session.side_effect=None;newer_session.revoke_session.reset_mock()
        result=await security.recover_password_change(newer_request,fault_user,{'op_id':op_id,'current_password':'after'})
        assert result['status']=='OK' and result['reauthenticate'] is True and security.pending_security_operation(fault_user['id']) is None
        newer_session.revoke_session.assert_awaited_once_with()
        update.assert_not_awaited();ext.assert_not_called();all_revoke.assert_not_awaited()
    results.append('原操作全完成后新session恢复仍标准清本次会话/失败重开pending而不重复全局撤销')
    # Core未知记录即使拿当前旧密码证明成功，也不能升级成“上次密码已改”。
    unknown=security.pending_security_operation(1)
    assert unknown['password_changed'] is None
    core=SimpleNamespace(id='core-one',emails=['new@preview.example'])
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=SignInOkResult(core,RecipeUserId('core-one')))),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock()) as update,patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()):
        request.state.account_session.revoke_session.side_effect=TimeoutError('synthetic unknown cleanup')
        try:await security.recover_password_change(request,user,{'op_id':unknown['op_id'],'current_password':'synthetic'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['password_changed'] is None and exc.detail['code']=='PASSWORD_UPDATE_UNKNOWN'
        else:raise AssertionError('unknown recovery failure must preserve null')
        request.state.account_session.revoke_session.side_effect=None
        result=await security.recover_password_change(request,user,{'op_id':unknown['op_id'],'current_password':'synthetic'})
        assert result['password_changed'] is None and result['current_password_confirmed'] is True and result['cleanup_pending'] is False
        update.assert_not_awaited()
    results.append('Core未知恢复仅证明当前密码并清会话/始终保留password_changed null')
    # 预登记持久失败时不能调用Core，明确密码尚未修改。
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=SignInOkResult(core,RecipeUserId('core-one')))),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock()) as update,patch.object(security,'_begin_password_operation',side_effect=RuntimeError('synthetic write outage')):
        try:await security.change_password(request,user,{'current_password':'synthetic','new_password':'synthetic-new'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['code']=='PASSWORD_NOT_CHANGED' and exc.detail['password_changed'] is False
        else:raise AssertionError('pre-registration failure must fail before Core')
        update.assert_not_awaited()
    results.append('预登记失败不调用Core且明确密码未修改')
    # Core成功事实的连续写故障：至少预登记仍在，门禁fail closed，不伪称completed。
    real_mark=security._mark_security_operation
    def cannot_record_success(op_id,**values):
        if values.get('password_changed')==1:raise RuntimeError('synthetic persistent fact write outage')
        return real_mark(op_id,**values)
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=SignInOkResult(core,RecipeUserId('core-one')))),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(return_value=UpdateEmailOrPasswordOkResult())) as update,patch.object(security,'_mark_security_operation',side_effect=cannot_record_success):
        try:await security.change_password(request,user,{'current_password':'synthetic','new_password':'synthetic-new'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['password_changed'] is True and exc.detail['failed_stage']=='record_core_success'
            op_id=exc.detail['op_id']
        else:raise AssertionError('success-fact storage outage must not report complete')
        pending=security.pending_security_operation(1)
        assert pending['op_id']==op_id and pending['status']=='core_pending' and pending['cleanup_pending'] is True and pending['password_changed'] is None
        update.assert_awaited_once()
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=SignInOkResult(core,RecipeUserId('core-one')))),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock()) as update,patch('supertokens_python.recipe.session.asyncio.revoke_all_sessions_for_user',AsyncMock()):
        recovered=await security.recover_password_change(request,user,{'op_id':op_id,'current_password':'synthetic-new'})
        assert recovered['status']=='OK' and recovered['password_changed'] is None and security.pending_security_operation(1) is None
        update.assert_not_awaited()
    results.append('Core成功事实持久连续失败保留预登记阻断/恢复不重改且不猜丢失事实')
    def cannot_record_rejection(op_id,**values):
        if values.get('status')=='failed':raise RuntimeError('synthetic rejected-status write outage')
        return real_mark(op_id,**values)
    with patch('supertokens_python.asyncio.get_user',AsyncMock(return_value=core)),patch('supertokens_python.recipe.emailpassword.asyncio.sign_in',AsyncMock(return_value=SignInOkResult(core,RecipeUserId('core-one')))),patch('supertokens_python.recipe.emailpassword.asyncio.update_email_or_password',AsyncMock(return_value=SimpleNamespace(failure_reason='synthetic rejected'))),patch.object(security,'_mark_security_operation',side_effect=cannot_record_rejection):
        try:await security.change_password(request,user,{'current_password':'synthetic','new_password':'synthetic-new'})
        except HTTPException as exc:
            assert exc.status_code==503 and exc.detail['password_changed'] is False and exc.detail['code']=='PASSWORD_NOT_CHANGED_STATE_PENDING' and exc.detail['status']=='state_pending'
        else:raise AssertionError('known rejected must not become unknown or changed')
    results.append('Core明确拒绝但记录失败仍password_changed false/不混成null未知')
    await raises(403,security.recover_password_change(SimpleNamespace(state=SimpleNamespace()),user,{'op_id':op_id,'current_password':'synthetic'}))
    with database.get_db() as db:
        other_op=db.execute('SELECT op_id FROM account_security_operations WHERE user_id=? LIMIT 1',(fault_user['id'],)).fetchone()['op_id']
    await raises(404,security.recover_password_change(request,user,{'op_id':other_op,'current_password':'synthetic'}))
    results.append('恢复拒绝插件或无网页会话及不属于本账号的操作')
    with database.get_db() as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(account_security_operations)').fetchall()}
        assert not columns.intersection({'password','password_hash','current_password','new_password','password_digest'})
        dumped=''.join(db.iterdump())
        assert 'synthetic-new' not in dumped and "'before'" not in dumped and "'after'" not in dumped
    results.append('安全持久记录无密码明文或密码摘要')
asyncio.run(main())
(REPORT/'security-unit-results.json').write_text(json.dumps({'passed':results,'count':len(results),'database':'security-unit.sqlite','sdk':'0.31.3'},ensure_ascii=False,indent=2))
print(json.dumps({'passed':len(results),'cases':results},ensure_ascii=False))
