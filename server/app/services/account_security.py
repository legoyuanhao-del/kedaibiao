"""网站会话的敏感操作；Core负责密码，业务身份与钱包不更换。"""
from __future__ import annotations
import hashlib
import secrets
import time
from urllib.parse import urlencode
from fastapi import HTTPException
from app.core.database import get_db


def website_session(request, user, *, email_credentials_required=False):
    session = getattr(request.state, 'account_session', None)
    if session is None or session.get_user_id() != user.get('auth_user_id'):
        raise HTTPException(403, '请在网站登录后操作，插件连接码不能修改账号安全设置')
    if email_credentials_required and user.get('phone_masked'):
        raise HTTPException(403, {'code': 'EMAIL_SIGNIN_REQUIRED', 'message': '当前账号使用手机号验证码登录，没有可以修改的邮箱或密码。'})
    return session

async def password_proof(request, user, password):
    session = website_session(request, user, email_credentials_required=True)
    from supertokens_python.asyncio import get_user
    from supertokens_python.recipe.emailpassword.asyncio import sign_in
    from supertokens_python.recipe.emailpassword.interfaces import SignInOkResult
    core = await get_user(session.get_user_id())
    emails = list(core.emails or []) if core else []
    if len(emails) != 1 or not isinstance(password, str) or not password:
        raise HTTPException(400, '当前密码不正确')
    proof = await sign_in('public', emails[0], password)
    if not isinstance(proof, SignInOkResult) or proof.user.id != session.get_user_id():
        raise HTTPException(400, '当前密码不正确')
    return session, str(emails[0]).lower()

async def revoke_security_sessions(user, action):
    from supertokens_python.recipe.session.asyncio import revoke_all_sessions_for_user
    from .mature_auth import revoke_extension_authorizations_for_business_user
    # 先撤销有限授权，Core失败会明确报错，重试仍可收敛。
    revoke_extension_authorizations_for_business_user(int(user['id']), action=action)
    await revoke_all_sessions_for_user(user['auth_user_id'])

def _security_operation_view(row):
    changed = None if row['password_changed'] is None else bool(row['password_changed'])
    pending = row['status'] not in {'completed', 'failed'}
    if changed is True:
        message = '密码已改，会话处理未完成。请用新密码重新登录后继续处理。' if pending else '密码已改，会话处理完成，请重新登录。'
    else:
        message = '上次改密结果未知。请使用当前有效密码登录并完成会话处理；不要把未知结果当作改密成功。' if pending else '当前密码已验证，会话处理完成；上次改密结果仍未知。'
    return {'op_id': row['op_id'], 'action': row['action'], 'status': row['status'],
            'password_changed': changed, 'cleanup_pending': pending,
            'needs_reauthentication': True, 'message': message, 'retryable': pending,
            'recover_path': '/api/me/security/password/recover', 'failed_stage': row['last_error_stage']}


def pending_security_operation(user_id):
    """C门禁只读入口；返回非空须拦业务写入和插件业务，账户及恢复可达。"""
    with get_db() as db:
        row = db.execute("SELECT * FROM account_security_operations WHERE user_id=? AND status NOT IN ('completed','failed') ORDER BY created_at DESC LIMIT 1", (user_id,)).fetchone()
    return _security_operation_view(row) if row else None


def _load_security_operation(op_id, user):
    with get_db() as db:
        row = db.execute('SELECT * FROM account_security_operations WHERE op_id=? AND user_id=? AND auth_user_id=?', (op_id, user['id'], user['auth_user_id'])).fetchone()
    if not row:
        raise HTTPException(404, '找不到当前账号的安全操作')
    return row


def _mark_security_operation(op_id, **values):
    allowed = {'status','password_changed','extension_revoked','all_sessions_revoked','current_session_cleared','last_error_stage'}
    if not values or set(values) - allowed:
        raise ValueError('不支持的安全操作状态')
    assignments = ','.join(key + '=?' for key in values)
    with get_db() as db:
        changed = db.execute('UPDATE account_security_operations SET ' + assignments + ',updated_at=? WHERE op_id=?', (*values.values(), time.time(), op_id))
        if changed.rowcount != 1:
            raise RuntimeError('安全操作状态未写入')


def _operation_failure(op_id, *, password_changed, failed_stage=None):
    known = password_changed is True
    return HTTPException(503, {'code': 'PASSWORD_CHANGED_CLEANUP_PENDING' if known else ('PASSWORD_NOT_CHANGED_STATE_PENDING' if password_changed is False else 'PASSWORD_UPDATE_UNKNOWN'),
        'op_id': op_id, 'action': 'password_change',
        'status': 'cleanup_pending' if known else ('state_pending' if password_changed is False else 'core_unknown'),
        'password_changed': password_changed, 'cleanup_pending': True,
        'needs_reauthentication': True, 'retryable': True, 'failed_stage': failed_stage,
        'recover_path': '/api/me/security/password/recover',
        'message': '密码已改，会话处理未完成。请用新密码重新登录后继续处理。' if known else ('密码未修改，但账号状态处理未完成，请稍后使用当前有效密码恢复。' if password_changed is False else '改密结果未知，会话处理未完成。请用当前有效密码登录后恢复，不要把未知结果当作改密成功。')})


def _begin_password_operation(user):
    op_id = secrets.token_urlsafe(18)
    now = time.time()
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute("SELECT * FROM account_security_operations WHERE user_id=? AND status NOT IN ('completed','failed')", (user['id'],)).fetchone()
        if existing:
            detail = _security_operation_view(existing)
            detail['code'] = 'SECURITY_OPERATION_PENDING'
            raise HTTPException(409, detail)
        db.execute("INSERT INTO account_security_operations(op_id,user_id,auth_user_id,action,status,created_at,updated_at) VALUES (?,?,?,'password_change','core_pending',?,?)", (op_id, user['id'], user['auth_user_id'], now, now))
    return op_id


class PasswordCleanupIncomplete(RuntimeError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__('账号会话处理尚未完成')


async def _finish_password_cleanup(user, session, op_id, *, force_current_session_clear=False):
    """只补持久状态中未完成步骤；每步副作用与标记间失败也可幂等重试。"""
    row = _load_security_operation(op_id, user)
    if row['status'] == 'completed' and not force_current_session_clear:
        return row
    if row['status'] == 'failed':
        raise HTTPException(409, '该次改密已明确失败，请重新开始')
    stage = 'prepare_cleanup'
    try:
        _mark_security_operation(op_id, status='cleanup_pending')
        if not row['extension_revoked']:
            stage = 'extension_revoke'
            _mark_security_operation(op_id, last_error_stage=stage)
            from .mature_auth import revoke_extension_authorizations_for_business_user
            revoke_extension_authorizations_for_business_user(int(user['id']), action='password_change_revoke_extension')
            stage = 'extension_record'
            _mark_security_operation(op_id, extension_revoked=1)
        if not row['all_sessions_revoked']:
            stage = 'all_sessions_revoke'
            _mark_security_operation(op_id, last_error_stage=stage)
            from supertokens_python.recipe.session.asyncio import revoke_all_sessions_for_user
            await revoke_all_sessions_for_user(user['auth_user_id'])
            stage = 'all_sessions_record'
            _mark_security_operation(op_id, all_sessions_revoked=1)
        if force_current_session_clear or not row['current_session_cleared']:
            if force_current_session_clear:
                stage = 'prepare_current_session_clear'
                # 当前标志只属于原请求；恢复用新登录会话时必须重新标准清理。
                _mark_security_operation(op_id, current_session_cleared=0)
            stage = 'current_session_clear'
            _mark_security_operation(op_id, last_error_stage=stage)
            await session.revoke_session()
            stage = 'current_session_record'
            _mark_security_operation(op_id, current_session_cleared=1)
        stage = 'completion_record'
        _mark_security_operation(op_id, status='completed', last_error_stage=None)
        return _load_security_operation(op_id, user)
    except Exception as exc:
        try:
            _mark_security_operation(op_id, last_error_stage=stage)
        except Exception:
            pass  # 原预登记/未完成标记仍保留，C门禁必须继续拦截。
        raise PasswordCleanupIncomplete(stage) from exc


async def change_password(request, user, payload):
    website_session(request, user, email_credentials_required=True)
    pending = pending_security_operation(user['id'])
    if pending:
        raise HTTPException(409, {**pending, 'code': 'SECURITY_OPERATION_PENDING'})
    session, _ = await password_proof(request, user, payload.get('current_password'))
    password = payload.get('new_password')
    if not isinstance(password, str) or not password:
        raise HTTPException(400, '请输入新密码')
    from supertokens_python.recipe.emailpassword.asyncio import update_email_or_password
    from supertokens_python.recipe.emailpassword.interfaces import UpdateEmailOrPasswordOkResult
    # 先持久预登记。失败则不调用Core；崩溃/丢回包时留下可阻断业务的未知记录。
    try:
        op_id = _begin_password_operation(user)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, {'code': 'PASSWORD_NOT_CHANGED', 'password_changed': False, 'cleanup_pending': False, 'message': '账号状态暂时无法写入，密码尚未修改，请稍后重试。'}) from exc
    try:
        result = await update_email_or_password(session.get_recipe_user_id(), password=password, apply_password_policy=True, tenant_id_for_password_policy='public')
    except Exception as exc:
        try:
            _mark_security_operation(op_id, status='core_unknown', last_error_stage='core_update_unknown', extension_revoked=0, all_sessions_revoked=0, current_session_cleared=0)
        except Exception:
            pass  # 预登记仍在；不能因标记失败而谎称没有发生Core调用。
        raise _operation_failure(op_id, password_changed=None, failed_stage='core_update_unknown') from exc
    if not isinstance(result, UpdateEmailOrPasswordOkResult):
        try:
            _mark_security_operation(op_id, status='failed', password_changed=0)
        except Exception as exc:
            raise _operation_failure(op_id, password_changed=False, failed_stage='record_core_rejection') from exc
        raise HTTPException(400, getattr(result, 'failure_reason', '新密码不符合要求，请检查后重试'))
    try:
        _mark_security_operation(op_id, status='cleanup_pending', password_changed=1, extension_revoked=0, all_sessions_revoked=0, current_session_cleared=0)
        await _finish_password_cleanup(user, session, op_id)
    except Exception as exc:
        stage = getattr(exc, 'stage', 'record_core_success')
        try:
            _mark_security_operation(op_id, status='cleanup_pending', password_changed=1, last_error_stage=stage)
        except Exception:
            pass
        raise _operation_failure(op_id, password_changed=True, failed_stage=stage) from exc
    return {'status': 'OK', 'reauthenticate': True, 'password_changed': True, 'cleanup_pending': False, 'op_id': op_id}


async def recover_password_change(request, user, payload):
    website_session(request, user, email_credentials_required=True)
    op_id = payload.get('op_id')
    if not isinstance(op_id, str) or not op_id or len(op_id) > 100:
        raise HTTPException(400, '缺少安全操作编号')
    row = _load_security_operation(op_id, user)
    if row['status'] == 'failed':
        raise HTTPException(409, '该次改密已明确失败，请重新开始')
    # 无论已完成/未完成都重新证明当前Core密码；不保存或比较业务侧密码摘要。
    session, _ = await password_proof(request, user, payload.get('current_password'))
    try:
        row = await _finish_password_cleanup(user, session, op_id, force_current_session_clear=True)
    except Exception as exc:
        changed = None if row['password_changed'] is None else bool(row['password_changed'])
        raise _operation_failure(op_id, password_changed=changed, failed_stage=getattr(exc, 'stage', 'load_operation_state')) from exc
    changed = None if row['password_changed'] is None else bool(row['password_changed'])
    return {'status': 'OK', 'reauthenticate': True, 'op_id': op_id,
            'password_changed': changed, 'cleanup_pending': False, 'current_password_confirmed': True,
            'message': _security_operation_view(row)['message']}


def pending_email(user_id):
    with get_db() as db:
        row = db.execute("SELECT new_email,expires_at,status FROM account_email_changes WHERE user_id=? AND status IN ('pending','applying')", (user_id,)).fetchone()
    if not row:
        return None
    return {'email': row['new_email'], 'expires_at': row['expires_at'], 'status': 'PENDING_VERIFICATION' if row['expires_at'] > time.time() else 'EXPIRED'}

async def request_email_change(request, user, payload):
    session, old_email = await password_proof(request, user, payload.get('current_password'))
    from supertokens_python.recipe.emailpassword.utils import default_email_validator
    new_email = str(payload.get('new_email') or '').strip().lower()
    if await default_email_validator(new_email, 'public') or new_email == old_email:
        raise HTTPException(400, '请输入不同于当前地址的有效新邮箱')
    now = time.time()
    token = secrets.token_urlsafe(32)
    hashed = hashlib.sha256(token.encode()).hexdigest()
    with get_db() as db:
        existing = db.execute('SELECT * FROM account_email_changes WHERE user_id=?', (user['id'],)).fetchone()
        if existing and existing['status'] == 'applying':
            raise HTTPException(409, '上次邮箱变更尚未确认，请先重试原验证链接')
        if existing and existing['sent_at'] > now - 60:
            raise HTTPException(429, '请等待60秒后再重发')
        conflict = db.execute('SELECT 1 FROM users WHERE lower(email)=? AND id<>?', (new_email, user['id'])).fetchone()
        if conflict:
            raise HTTPException(409, '这个邮箱不能用于本次变更')
        db.execute('INSERT INTO account_email_changes(user_id,auth_user_id,old_email,new_email,token_hash,expires_at,sent_at,status) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET auth_user_id=excluded.auth_user_id,old_email=excluded.old_email,new_email=excluded.new_email,token_hash=excluded.token_hash,expires_at=excluded.expires_at,sent_at=excluded.sent_at,status=excluded.status', (user['id'], user['auth_user_id'], old_email, new_email, hashed, now+1800, now, 'pending'))
    import os
    from .mature_auth import send_account_change_email
    origin = os.environ.get('BLIH_WEBSITE_DOMAIN', '').rstrip('/')
    await send_account_change_email(new_email, origin + '/auth/change-email?' + urlencode({'token': token}))
    return {'status': 'PENDING_VERIFICATION', 'pending_email': pending_email(user['id']), 'resend_after': 60}

async def confirm_email_change(request, user, payload):
    session = website_session(request, user, email_credentials_required=True)
    token = payload.get('token')
    if not isinstance(token, str) or not token or len(token) > 256:
        raise HTTPException(400, '验证链接无效或已失效')
    hashed = hashlib.sha256(token.encode()).hexdigest()
    with get_db() as db:
        row = db.execute('SELECT * FROM account_email_changes WHERE user_id=? AND token_hash=? AND auth_user_id=?', (user['id'], hashed, session.get_user_id())).fetchone()
        if not row or row['status'] == 'consumed' or (row['status'] != 'applying' and row['expires_at'] < time.time()):
            raise HTTPException(400, '验证链接无效、已使用或已过期')
        # 持久applying是可恢复的Core/SQLite两阶段；相同token重试收敛到同一身份。
        db.execute("UPDATE account_email_changes SET status='applying' WHERE user_id=?", (user['id'],))
    from supertokens_python.asyncio import get_user
    from supertokens_python.recipe.emailpassword.asyncio import update_email_or_password
    from supertokens_python.recipe.emailpassword.interfaces import UpdateEmailOrPasswordOkResult
    core = await get_user(session.get_user_id())
    emails = [str(e).lower() for e in core.emails] if core else []
    if emails == [row['old_email']]:
        if row['expires_at'] < time.time():
            with get_db() as db:
                db.execute("UPDATE account_email_changes SET status='pending' WHERE user_id=? AND token_hash=?", (user['id'], hashed))
            raise HTTPException(400, '验证链接已过期，请重新申请')
        result = await update_email_or_password(session.get_recipe_user_id(), email=row['new_email'])
        if not isinstance(result, UpdateEmailOrPasswordOkResult):
            with get_db() as db:
                db.execute("UPDATE account_email_changes SET status='pending' WHERE user_id=? AND token_hash=?", (user['id'], hashed))
            raise HTTPException(409, '邮箱变更未完成，请检查新邮箱是否已被使用')
    elif emails != [row['new_email']]:
        raise HTTPException(409, '账号邮箱状态发生变化，需要管理员核查')
    # 邮箱链接已证明新地址，但Core自己的验证记录也必须同步。
    from supertokens_python.recipe.emailverification.asyncio import create_email_verification_token, verify_email_using_token
    from supertokens_python.recipe.emailverification.interfaces import CreateEmailVerificationTokenOkResult, CreateEmailVerificationTokenEmailAlreadyVerifiedError, VerifyEmailUsingTokenOkResult
    verification = await create_email_verification_token('public', session.get_recipe_user_id(), row['new_email'])
    if isinstance(verification, CreateEmailVerificationTokenOkResult):
        verified = await verify_email_using_token('public', verification.token, attempt_account_linking=False)
        if not isinstance(verified, VerifyEmailUsingTokenOkResult):
            raise HTTPException(503, '新邮箱验证同步未完成，请重试此链接')
    elif not isinstance(verification, CreateEmailVerificationTokenEmailAlreadyVerifiedError):
        raise HTTPException(503, '新邮箱验证同步未完成，请重试此链接')
    with get_db() as db:
        db.execute('UPDATE users SET email=?,email_verified=1 WHERE id=? AND auth_user_id=?', (row['new_email'], user['id'], session.get_user_id()))
        # 先保留applying直到撤销完成；撤销异常可使用同一链接再试。
    await revoke_security_sessions(user, 'email_change_revoke_extension')
    await session.revoke_session()
    with get_db() as db:
        db.execute("UPDATE account_email_changes SET status='consumed' WHERE user_id=? AND token_hash=?", (user['id'], hashed))
    return {'status': 'OK', 'reauthenticate': True}
