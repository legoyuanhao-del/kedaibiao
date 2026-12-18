"""正式邮箱和短信账号接入。

会话、邮箱身份和短信验证码由 SuperTokens Core 管理；旧手机号密码入口继续关闭。
"""
from __future__ import annotations

import os
import asyncio
import json
import secrets
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, Response


class AuthCoreUnavailable(RuntimeError):
    pass


class _LocalMailboxDelivery:
    """只为本机隔离验收启用的确定性邮件投递替身。

    未设置 BLIH_LOCAL_MAILBOX_DIR 时绝不实例化，生产仍由部署方配置 SMTP/邮件服务。
    邮件链接含一次性令牌，因此目录必须是临时、权限受控的本机目录，不能提交进仓库。
    """
    def __init__(self, directory: str):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.is_symlink() or self.directory.stat().st_uid != os.geteuid():
            raise RuntimeError("隔离邮箱目录必须由当前用户持有且不能是软链接")
        self.directory.chmod(0o700)

    async def send_email(self, template_vars: Any, user_context: dict[str, Any]) -> None:
        payload = template_vars.to_json() if hasattr(template_vars, "to_json") else {}
        if not payload:
            payload = {
                "user": getattr(getattr(template_vars, "user", None), "email", ""),
                "emailVerifyLink": getattr(template_vars, "email_verify_link", None),
                "passwordResetLink": getattr(template_vars, "password_reset_link", None),
            }
        recipient = payload.get("user")
        if isinstance(recipient, dict):
            recipient = recipient.get("email")
        if not isinstance(recipient, str) or not recipient.lower().endswith("@preview.example"):
            raise HTTPException(status_code=503, detail="当前为本地邮件测试环境，无法投递到真实邮箱。请联系管理员配置邮件服务。")
        filename = f"{secrets.token_hex(12)}.json"
        fd = os.open(self.directory / filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(payload, out, ensure_ascii=False)


class _UnavailableEmailDelivery:
    async def send_email(self, template_vars: Any, user_context: dict[str, Any]) -> None:
        raise HTTPException(status_code=503, detail="邮件服务尚未配置，验证邮件未发送，请联系管理员后重试。")


class SmtpConfigIncomplete(RuntimeError):
    """SMTP 配置不齐全时明确失败，禁止静默丢信。"""


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _smtp_settings_from_env() -> dict[str, Any] | None:
    """读取应用级 SMTP 配置；缺 host 或 from 则视为未配置（不部分启用）。"""
    host = os.getenv("BLIH_SMTP_HOST", "").strip()
    from_addr = os.getenv("BLIH_SMTP_FROM", "").strip()
    if not host or not from_addr:
        return None
    port_raw = os.getenv("BLIH_SMTP_PORT", "").strip()
    try:
        port = int(port_raw) if port_raw else (465 if _truthy_env("BLIH_SMTP_USE_TLS") else 587)
    except ValueError as exc:
        raise SmtpConfigIncomplete(f"BLIH_SMTP_PORT 不是整数: {port_raw}") from exc
    return {
        "host": host,
        "port": port,
        "username": os.getenv("BLIH_SMTP_USERNAME", "").strip(),
        "password": os.getenv("BLIH_SMTP_PASSWORD", ""),
        "from_addr": from_addr,
        "from_name": os.getenv("BLIH_SMTP_FROM_NAME", "B站课代表").strip() or "B站课代表",
        "use_tls": _truthy_env("BLIH_SMTP_USE_TLS"),
    }


def _extract_template_payload(template_vars: Any) -> dict[str, Any]:
    """把 SuperTokens 模板对象收成稳定 dict（兼容 to_json 与属性两种形态）。"""
    if hasattr(template_vars, "to_json"):
        try:
            data = template_vars.to_json()
            if isinstance(data, dict) and data:
                # SuperTokens验证邮件的user是邮箱字符串，找回邮件则是对象。
                # 统一给SMTP消费，避免本地mailbox成功但正式投递缺收件人。
                user = data.get("user")
                if isinstance(user, str):
                    data = {**data, "user": {"email": user}}
                return data
        except Exception:
            pass
    user = getattr(template_vars, "user", None)
    email = ""
    if user is not None:
        email = str(getattr(user, "email", "") or "")
        if not email and isinstance(user, dict):
            email = str(user.get("email") or "")
    return {
        "user": {"email": email},
        "emailVerifyLink": getattr(template_vars, "email_verify_link", None),
        "passwordResetLink": getattr(template_vars, "password_reset_link", None),
    }


class _SmtpDelivery:
    """应用级 SMTP 投递适配。

    生产密钥与发件域名由部署方注入环境变量；本实现只保证“配置齐全才发、
    发送失败抛错”，不把占位写成生产邮件已可用。
    """
    def __init__(self, settings: dict[str, Any]):
        self.settings = settings

    async def send_email(self, template_vars: Any, user_context: dict[str, Any]) -> None:
        import ssl
        from email.mime.text import MIMEText
        from email.utils import formataddr, parseaddr

        import aiosmtplib

        payload = _extract_template_payload(template_vars)
        user_field = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        to_email = str(user_field.get("email") or "").strip()
        if not to_email:
            raise RuntimeError("SMTP 投递缺少收件人邮箱，拒绝发送")
        verify_link = payload.get("emailVerifyLink") or payload.get("email_verify_link")
        reset_link = payload.get("passwordResetLink") or payload.get("password_reset_link")
        link = str(verify_link or reset_link or "").strip()
        if verify_link:
            subject = "请验证你的 B站课代表 邮箱"
            body_line = "请点击下面的链接完成邮箱验证："
        elif reset_link:
            subject = "B站课代表 密码重置"
            body_line = "请点击下面的链接重置密码："
        else:
            subject = "B站课代表 账号通知"
            body_line = "请打开以下链接继续："
        html = (
            f"<p>{body_line}</p>"
            f'<p><a href="{link}">{link}</a></p>'
            "<p>如果这不是你本人操作，请忽略本邮件。</p>"
        )
        message = MIMEText(html, "html", "utf-8")
        message["Subject"] = subject
        message["From"] = formataddr((self.settings["from_name"], self.settings["from_addr"]))
        message["To"] = to_email
        # parseaddr 仅用于防御非法 From；配置已在初始化时校验非空。
        _, from_email = parseaddr(self.settings["from_addr"])
        try:
            await asyncio.wait_for(aiosmtplib.send(
                message,
                sender=from_email or self.settings["from_addr"],
                recipients=[to_email],
                hostname=self.settings["host"],
                port=self.settings["port"],
                username=self.settings["username"] or None,
                password=self.settings["password"] or None,
                use_tls=self.settings["use_tls"] and self.settings["port"] == 465,
                start_tls=self.settings["use_tls"] and self.settings["port"] != 465,
                validate_certs=self.settings["use_tls"],
                tls_context=ssl.create_default_context() if self.settings["use_tls"] else None,
            ), timeout=8)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise HTTPException(status_code=504, detail="邮件服务响应超时，发送结果尚未确认。请稍后查看邮箱，再尝试重发。") from exc
        except Exception as exc:
            raise HTTPException(status_code=503, detail="邮件服务暂时无法接受验证邮件，请稍后重试或联系管理员。") from exc



def configured() -> bool:
    from .public_account_mode import enabled
    return enabled() and bool(os.getenv("BLIH_SUPERTOKENS_CONNECTION_URI", "").strip())


def _configured_external_delivery():
    provider = os.getenv("BLIH_EMAIL_PROVIDER", "smtp").strip().lower()
    if provider == "tencent_ses":
        from .account_mail import ses_settings_from_env, TencentSesDelivery
        settings = ses_settings_from_env()
        return TencentSesDelivery(settings) if settings else None
    if provider == "smtp":
        settings = _smtp_settings_from_env()
        return _SmtpDelivery(settings) if settings else None
    return None


def _email_signup_enabled() -> bool:
    """只限制创建邮箱账号，保留已有账号的登录、验证和找回。"""
    return os.getenv("BLIH_EMAIL_SIGNUP_ENABLED", "true").strip().lower() == "true"


async def account_service_status() -> dict[str, Any]:
    """匿名界面使用的只读状态；不返回地址、密钥、底层异常或用户信息。"""
    from .public_account_mode import enabled, phone_trial, status
    if not enabled():
        return status()
    try:
        email_available = not bool(os.getenv("BLIH_LOCAL_MAILBOX_DIR", "").strip()) and _configured_external_delivery() is not None
    except SmtpConfigIncomplete:
        email_available = False
    available = False
    if configured():
        import httpx
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                response = await client.get(os.environ["BLIH_SUPERTOKENS_CONNECTION_URI"].rstrip("/") + "/hello")
            available = response.status_code == 200 and response.text.strip() == "Hello"
        except Exception:
            pass
    from .phone_sms import enabled as sms_available
    phone_available = available and sms_available()
    if phone_trial():
        if not phone_available:
            return {**status(), "message": "手机试用服务暂不可用，已有内容仍可阅读。"}
        return {**status(), "public_accounts_enabled": True, "phone_available": True, "phone_trial": True,
                "message": "当前仅对指定手机号开放试用。"}
    if not available:
        message = "账号服务暂不可用，请稍后重试；文章和动画仍可阅读。"
    elif phone_available:
        message = "可用手机号接收验证码登录；已有邮箱账号仍可登录。"
    elif not email_available:
        message = "验证邮件服务尚未接通真实邮箱，暂不能注册或重发邮件；已有账号仍可登录。"
    else:
        message = "账号服务可用。验证邮件交给邮件服务后，请到邮箱完成验证。"
    return {"public_accounts_enabled": True, "login_available": available,
            "registration_available": available and email_available and _email_signup_enabled(),
            "email_available": email_available, "phone_available": phone_available, "message": message}


def revoke_extension_authorizations_for_business_user(user_id: int, *, action: str) -> int:
    """让插件有限授权码随账号安全事件立即失效。

    插件码不是 SuperTokens 的 refresh token，Core 不会替我们管理它；因此登出、
    改密和封禁都必须显式撤销。这个函数只改本项目账库，并留下审计记录。
    """
    from app.core.database import get_db
    with get_db() as db:
        result = db.execute(
            "UPDATE extension_authorizations SET revoked_at=CURRENT_TIMESTAMP "
            "WHERE user_id=? AND revoked_at IS NULL",
            (user_id,),
        )
        revoked = int(result.rowcount or 0)
        db.execute(
            "INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) "
            "VALUES (?, ?, ?, ?)",
            (action, user_id, user_id, '{"revoked_extension_authorizations": true}'),
        )
    return revoked


def revoke_extension_authorizations_for_auth_user(auth_user_id: str, *, action: str) -> int:
    """按 Core 身份查业务用户，供 SuperTokens API 回调使用。"""
    from app.core.database import get_db
    with get_db() as db:
        row = db.execute("SELECT id FROM users WHERE auth_user_id=?", (auth_user_id,)).fetchone()
    return revoke_extension_authorizations_for_business_user(int(row["id"]), action=action) if row else 0


def grant_signup_bonus_for_verified_user(
    *,
    business_user_id: int | None = None,
    email: str | None = None,
    auth_user_id: str | None = None,
) -> dict[str, Any] | None:
    """验证通过后挂钩赠送：按业务用户 / 邮箱 / Core 身份定位，账本幂等发放。

    返回 None 表示定位不到用户；返回 dict 含 reused 标记，绝不二次加余额。
    只在 Core 已判定邮箱已验证（或调用方已写入 email_verified=1）时调用。
    """
    from app.core.database import get_db
    from app.services.credit_ledger import grant_signup_bonus

    # 邮箱是联系信息，不是旧余额的所有权证明。仅已绑定Core身份可领取。
    if not auth_user_id:
        return None
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        user = db.execute("SELECT * FROM users WHERE auth_user_id=?", (auth_user_id,)).fetchone()
        if not user or user.get("phone_masked") or (business_user_id is not None and int(user["id"]) != int(business_user_id)):
            return None
        db.execute("UPDATE users SET email_verified=1 WHERE id=?", (user["id"],))
        return grant_signup_bonus(db, user_id=int(user["id"]))


def _emailverification_api_override(original_implementation):
    """验证链接消费成功后立刻挂钩注册赠送（双保险之一）。

    SuperTokens 0.31.3 的 email_verify_post 在令牌有效时返回 EmailVerifyPostOkResult；
    失败/过期/已验证不会走到赠送。赠送本身幂等，与 resolve_user 补发互不冲突。
    """
    original_email_verify_post = original_implementation.email_verify_post

    async def email_verify_post(*args, **kwargs):
        result = await original_email_verify_post(*args, **kwargs)
        try:
            from supertokens_python.recipe.emailverification.interfaces import EmailVerifyPostOkResult
            if isinstance(result, EmailVerifyPostOkResult):
                user = getattr(result, "user", None)
                email = str(getattr(user, "email", "") or "") or None
                recipe_user_id = getattr(user, "recipe_user_id", None)
                auth_user_id = None
                if recipe_user_id is not None:
                    auth_user_id = recipe_user_id.get_as_string() if hasattr(recipe_user_id, "get_as_string") else str(recipe_user_id)
                grant_signup_bonus_for_verified_user(email=email, auth_user_id=auth_user_id)
        except Exception:
            # 赠送失败不得吞掉验证结果；resolve_user 会按已验证状态补发。
            pass
        return result

    original_implementation.email_verify_post = email_verify_post
    return original_implementation


def _emailpassword_api_override(original_implementation):
    """密码重置成功后撤销所有网页会话与插件有限授权。"""
    original_password_reset = original_implementation.password_reset_post
    original_signup = original_implementation.sign_up_post
    original_signin = original_implementation.sign_in_post

    async def sign_up_post(form_fields, tenant_id, session, should_try_linking_with_session_user, api_options, user_context):
        from supertokens_python.recipe.emailpassword.utils import default_email_validator
        from supertokens_python.types import GeneralErrorResponse
        if not _email_signup_enabled():
            return GeneralErrorResponse("邮箱新注册暂未开放，请使用手机号注册。")
        values = {field.id: field.value for field in form_fields}
        error = await default_email_validator(values.get('email'), tenant_id)
        if error:
            return GeneralErrorResponse('请输入有效邮箱')
        if session is not None:
            return GeneralErrorResponse('请先退出当前账号再注册')
        # SDK pre_auth_checks会在已存在邮箱时提前返回，恢复必须放在此检查之前。
        from app.core.database import get_db
        from .account_identity import normalize_username, bind_signup, UsernameAlreadyTaken
        name = normalize_username(values.get('username'))
        with get_db() as db:
            claim = db.execute('SELECT * FROM account_username_claims WHERE username=? COLLATE NOCASE AND email=?', (name, str(values['email']).strip().lower())).fetchone()
        if claim:
            from supertokens_python.recipe.emailpassword.interfaces import SignInOkResult, SignInPostOkResult, SignUpPostOkResult
            proof = await api_options.recipe_implementation.sign_in(email=values['email'], password=values.get('password'), tenant_id=tenant_id, session=None, should_try_linking_with_session_user=False, user_context=user_context)
            if isinstance(proof, SignInOkResult):
                bind_signup(name, claim['owner'], proof.user.id, values['email'])
                login = await original_signin(form_fields, tenant_id, None, False, api_options, user_context)
                if isinstance(login, SignInPostOkResult):
                    return SignUpPostOkResult(login.user, login.session)
                return login
        context = {**user_context, 'account_username': name}
        try:
            return await original_signup(form_fields, tenant_id, None, False, api_options, context)
        except UsernameAlreadyTaken as exc:
            # 使用SDK自身错误通道，最终是HTTP200/FIELD_ERROR而非HTTP409服务故障。
            from supertokens_python.recipe.emailpassword.exceptions import FieldError
            from supertokens_python.recipe.emailpassword.types import ErrorFormField
            raise FieldError('USERNAME_ALREADY_TAKEN', [ErrorFormField('username', str(exc.detail))]) from exc

    async def sign_in_post(form_fields, tenant_id, session, should_try_linking_with_session_user, api_options, user_context):
        from .account_identity import resolve_login_email
        from supertokens_python.recipe.emailpassword.interfaces import WrongCredentialsError
        for field in form_fields:
            if field.id == 'email':
                email = await resolve_login_email(field.value)
                if not email:
                    return WrongCredentialsError()
                field.value = email
        return await original_signin(form_fields, tenant_id, None, False, api_options, user_context)

    original_implementation.sign_up_post = sign_up_post
    original_implementation.sign_in_post = sign_in_post

    async def password_reset_post(*args, **kwargs):
        result = await original_password_reset(*args, **kwargs)
        from supertokens_python.recipe.emailpassword.interfaces import PasswordResetPostOkResult
        if isinstance(result, PasswordResetPostOkResult):
            auth_user_id = str(result.user.id)
            from supertokens_python.recipe.session.asyncio import revoke_all_sessions_for_user
            await revoke_all_sessions_for_user(auth_user_id)
            revoke_extension_authorizations_for_auth_user(auth_user_id, action="password_reset_revoke_extension")
        return result

    original_implementation.password_reset_post = password_reset_post
    return original_implementation



def _emailpassword_function_override(original_implementation):
    original_signup = original_implementation.sign_up

    async def sign_up(email, password, tenant_id, session, should_try_linking_with_session_user, user_context):
        from .account_identity import reserve_username, release_claim, bind_signup
        from supertokens_python.recipe.emailpassword.interfaces import SignUpOkResult
        name, owner, recovering = reserve_username(user_context.get('account_username'), email, signup=True)
        # 抛异常代表Core结果未知：保留占名，不盲删任何身份。
        result = await original_signup(email, password, tenant_id, None, False, user_context)
        if not isinstance(result, SignUpOkResult):
            if recovering:
                from supertokens_python.recipe.emailpassword.interfaces import EmailAlreadyExistsError, SignInOkResult
                if isinstance(result, EmailAlreadyExistsError):
                    proof = await original_implementation.sign_in(email, password, tenant_id, None, False, user_context)
                    if isinstance(proof, SignInOkResult):
                        bind_signup(name, owner, proof.user.id, email)
                        return SignUpOkResult(proof.user, proof.recipe_user_id)
                # 原请求结果未知时，错误密码不能释放占名。
                return result
            release_claim(name, owner)
            return result
        try:
            bind_signup(name, owner, result.user.id, email)
        except Exception:
            # 此调用已明确返回新建身份，才允许删除这一身份。删除失败仍保留占名。
            from supertokens_python.asyncio import delete_user
            if not recovering:
                await delete_user(result.user.id)
                release_claim(name, owner)
            raise HTTPException(409, '邮箱或用户名已有账号，未建立新账户') from None
        return result

    original_implementation.sign_up = sign_up
    return original_implementation

def _session_api_override(original_implementation):
    """网页主动登出时，插件码也不能继续使用。"""
    original_signout = original_implementation.signout_post

    async def signout_post(session, *args, **kwargs):
        result = await original_signout(session, *args, **kwargs)
        revoke_extension_authorizations_for_auth_user(session.get_user_id(), action="signout_revoke_extension")
        return result

    original_implementation.signout_post = signout_post
    return original_implementation


def initialise() -> None:
    if not configured():
        return
    from supertokens_python import InputAppInfo, SupertokensConfig, init
    from supertokens_python.ingredients.emaildelivery.types import EmailDeliveryConfig
    from supertokens_python.recipe import emailpassword, emailverification, session
    from .account_identity import validate_username, validate_login_identifier
    from .phone_identity import browser_session_transfer, core_recipe, sessions_enabled
    local_mailbox = os.getenv("BLIH_LOCAL_MAILBOX_DIR", "").strip()
    external_delivery = _configured_external_delivery()
    # 优先级：本机 mailbox（仅隔离验收）→ 应用级 SMTP（配置齐全才启用）→ 不配置
    # 明确失败；不回退到不明投递通道，也不声称配置缺失时已发送。
    if local_mailbox:
        delivery = EmailDeliveryConfig(service=_LocalMailboxDelivery(local_mailbox))
    elif external_delivery:
        delivery = EmailDeliveryConfig(service=external_delivery)
    else:
        delivery = EmailDeliveryConfig(service=_UnavailableEmailDelivery())
    init(
        app_info=InputAppInfo(
            app_name="biliup", api_domain=os.environ.get("BLIH_API_DOMAIN", "http://localhost:8000"),
            website_domain=os.environ.get("BLIH_WEBSITE_DOMAIN", "http://localhost:8000"),
            api_base_path="/api/auth", website_base_path="/auth",
        ),
        supertokens_config=SupertokensConfig(connection_uri=os.environ["BLIH_SUPERTOKENS_CONNECTION_URI"]),
        framework="fastapi",
        recipe_list=[
            emailpassword.init(
                sign_up_feature=emailpassword.InputSignUpFeature(form_fields=[
                    emailpassword.InputFormField(id='username', validate=validate_username),
                    emailpassword.InputFormField(id='email', validate=validate_login_identifier),
                ]),
                override=emailpassword.InputOverrideConfig(apis=_emailpassword_api_override, functions=_emailpassword_function_override), email_delivery=delivery),
            emailverification.init(
                mode="REQUIRED",
                override=emailverification.InputOverrideConfig(apis=_emailverification_api_override),
                email_delivery=delivery,
            ),
            session.init(
                override=session.InputOverrideConfig(apis=_session_api_override),
                get_token_transfer_method=browser_session_transfer,
            ),
        ] + ([core_recipe()] if sessions_enabled() else []),
    )


async def resolve_user(request: Request) -> dict[str, Any] | None:
    if not configured():
        return None
    # 站点开关先于浏览器的续期 SDK 启动，不读取个人 Cookie。
    public_get = getattr(request, "method", None) == "GET" and not request.headers.get("authorization")
    if public_get and request.url.path == "/api/auth-status":
        return None
    try:
        from supertokens_python.recipe.session.framework.fastapi import verify_session
        # EmailVerification 的全局 claim 会让“刚注册、尚未点邮件”的有效 Core
        # 会话直接抛 InvalidClaimsError。这里仅移除该 claim 的通用拦截，仍由
        # Core 校验会话签名和数据库；随后立即从 Core 查询验证状态，并在下面把
        # 未验证用户限制到账号状态与完成验证所必需的几个端点。
        container = await verify_session(
            session_required=False,
            check_database=True,
            override_global_claim_validators=lambda _validators, _session, _context: [],
        )(request)
    except Exception as exc:
        from supertokens_python.recipe.session.exceptions import TryRefreshTokenError, UnauthorisedError
        if isinstance(exc, TryRefreshTokenError):
            # 续期期间只有公开列表可按匿名身份读取；个人资料、报价、写入和显式凭据不降级。
            if public_get and request.url.path == "/api/videos":
                return None
            # 刷新指令不是匿名身份，也不是彻底失效；由外层返回SDK标准刷新响应。
            request.state.account_session_needs_refresh = True
            request.state.account_session_refresh_error = exc
            return None
        if isinstance(exc, UnauthorisedError):
            request.state.account_session_invalid = True
            return None
        if "SuperTokens core" in str(exc) or "connection" in str(exc).lower():
            raise AuthCoreUnavailable(str(exc)) from exc
        raise
    if container is None:
        return None
    request.state.account_session = container
    auth_user_id = container.get_user_id()
    # 邮箱来自 Core 的身份事实，不接受浏览器提交字段；验证状态同样由 Core 查询。
    from supertokens_python.asyncio import get_user
    from supertokens_python.recipe.emailverification.asyncio import is_email_verified
    core_user = await get_user(auth_user_id)
    if not core_user:
        return None
    from .phone_identity import resolve_session_identity
    recipe_user_id = container.get_recipe_user_id()
    login_method = next((item for item in core_user.login_methods if item.recipe_user_id == recipe_user_id), None)
    if login_method is None:
        return None
    if login_method.recipe_id == "passwordless":
        try:
            user = resolve_session_identity(core_user, recipe_user_id)
        except HTTPException as exc:
            if exc.status_code == 503:
                raise AuthCoreUnavailable("手机号身份服务暂不可用") from None
            raise
        if user:
            request.state.account_identified_user_id = int(user["id"])
        return user
    from .public_account_mode import phone_trial
    if phone_trial():
        return None
    email = (login_method.email or "").strip().lower()
    from app.core.database import get_db
    lookup = "SELECT * FROM users WHERE auth_user_id=?"
    if login_method.recipe_id != "emailpassword" or not email:
        # SDK 将无邮箱判为 email verified。邮箱账号必须实际有 Core 邮箱，
        # 不能用历史业务库缓存或 SDK 的无邮箱结果代替当前邮箱身份。
        return None
    # emailverification SDK 0.31.3 要求 RecipeUserId，而业务表和 Core 用户查询
    # 仍使用稳定的字符串 user id；两者不能混传。
    verified = bool(await is_email_verified(recipe_user_id, email=email))
    from app.services.credit_ledger import grant_signup_bonus, has_signup_bonus

    def identity_changed(row: dict[str, Any]) -> bool:
        return (email or row["email"]) != row["email"] or int(row["email_verified"]) != int(verified)

    with get_db() as db:
        user = db.execute(lookup, (auth_user_id,)).fetchone()
        if user and user.get("phone_masked"):
            return None
        if user is None or identity_changed(user) or (verified and not has_signup_bonus(db, int(user["id"]))):
            db.execute("BEGIN IMMEDIATE")
            user = db.execute(lookup, (auth_user_id,)).fetchone()
            if user and user.get("phone_masked"):
                return None
            if user is None:
                if email and db.execute("SELECT 1 FROM users WHERE lower(email)=? AND auth_user_id IS NULL", (email,)).fetchone():
                    raise HTTPException(409, "旧账号需管理员受控绑定；原积分与历史已保留")
                db.execute("INSERT INTO users (auth_user_id, email, email_verified, role, credits) VALUES (?, ?, ?, 'user', 0)", (auth_user_id, email, int(verified)))
                user = db.execute(lookup, (auth_user_id,)).fetchone()
            elif identity_changed(user):
                db.execute("UPDATE users SET email=?, email_verified=? WHERE id=?", (email or user["email"], int(verified), int(user["id"])))
            if verified and not has_signup_bonus(db, int(user["id"])):
                # 邮箱验证回调缺失时补发，沿用每位用户唯一的赠送账本键。
                grant_signup_bonus(db, user_id=int(user["id"]))
            user = db.execute(lookup, (auth_user_id,)).fetchone()
    # 仅保留可信Core会话对应的业务编号供pending安全门禁兜底，不授予业务权限。
    request.state.account_identified_user_id = int(user["id"])
    if not verified:
        # `/api/me` 是注册页显示“待验证”状态的唯一业务读取例外。其它业务端点
        # 一律以匿名身份继续，让既有 _require_auth() 正常给 401；不要在中间件里
        # 抛 HTTPException（Starlette 会把它误记为 500），更不能把未验证身份放入
        # 请求上下文后让积分、任务或管理员接口误认为已经登录。
        if request.url.path not in {"/api/me", "/api/me/ledger", "/api/me/account", "/api/me/username", "/api/me/security/password", "/api/me/security/password/recover", "/api/me/security/email-change", "/api/me/security/email-change/confirm"}:
            return None
    return user


async def session_refresh_response(request: Request) -> Response | None:
    """C外层门禁使用：保留原SDK异常及mutator，返回原生刷新响应，不猜协议。"""
    if not getattr(request.state, 'account_session_needs_refresh', False):
        return None
    from supertokens_python import Supertokens
    from supertokens_python.framework.fastapi.fastapi_request import FastApiRequest
    from supertokens_python.framework.fastapi.fastapi_response import FastApiResponse
    from supertokens_python.recipe.session.exceptions import TryRefreshTokenError
    from supertokens_python.utils import default_user_context
    error = getattr(request.state, 'account_session_refresh_error', None)
    if not isinstance(error, TryRefreshTokenError):
        raise RuntimeError('缺少SDK会话刷新异常，不能降为匿名')
    wrapped = FastApiRequest(request)
    response = await Supertokens.get_instance().handle_supertokens_error(
        wrapped, error, FastApiResponse(Response()), default_user_context(wrapped)
    )
    if not isinstance(response, FastApiResponse):
        raise RuntimeError('SDK未返回可用刷新响应，不能降为匿名')
    return response.response


def require_private_proxy_owner(request: Request, user: dict[str, Any]) -> None:
    """管理页只能由会剥离外部伪造头的私有反代注入证明，不信任浏览器自报 IP。"""
    proof = os.environ.get("BLIH_TRUSTED_PROXY_PROOF", "")
    source = request.headers.get("X-BLIH-Verified-Source", "").strip()
    if not proof or request.headers.get("X-BLIH-Proxy-Proof", "") != proof or not source:
        raise HTTPException(status_code=403, detail="管理员操作必须经受信任私有反代")
    from app.core.database import get_db
    with get_db() as db:
        row = db.execute("SELECT 1 FROM admin_trusted_sources WHERE source=? AND owner_user_id=? AND active=1", (source, int(user["id"]))).fetchone()
    if not row:
        raise HTTPException(status_code=403, detail="当前设备不是已登记的管理员设备")


async def send_account_change_email(email: str, link: str) -> None:
    """复用相同投递通道，测试邮箱仍只接收preview.example。"""
    class Template:
        def to_json(self):
            return {"user": {"email": email}, "emailVerifyLink": link}
    local = os.getenv("BLIH_LOCAL_MAILBOX_DIR", "").strip()
    delivery = _LocalMailboxDelivery(local) if local else (_configured_external_delivery() or _UnavailableEmailDelivery())
    await delivery.send_email(Template(), {})
