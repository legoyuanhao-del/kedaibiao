"""短信验证和正式账号的接点。Core 持有完整手机号、挑战和会话。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from app.core.database import get_db
from app.services import phone_sms


SEND_PATH = "/api/auth/phone/send"
VERIFY_PATH = "/api/auth/phone/verify"
_TENANT = "public"
_PHONE = re.compile(r"\+861[3-9][0-9]{9}")
_CODE = re.compile(r"[0-9]{6}")
_CHALLENGE = re.compile(r"([A-Za-z0-9_+/=-]{1,256})\.([A-Za-z0-9_+/=-]{1,256})")
_ATTEMPT = re.compile(r"[0-9a-f]{32}")
_ATTEMPT_FILE = re.compile(r"[0-9a-f]{64}")

# 回执可能丢失，且发码与校验可落在不同进程。私有临时目录只放加密的
# Core 挑战 ID。原始手机号、验证码和浏览器随机数均不写入。
def _receipt(phone: str, attempt: str):
    from cryptography.fernet import Fernet

    directory = Path(os.getenv("BLIH_PHONE_RECEIPT_DIR") or
                     (Path(tempfile.gettempdir()) / f"blih-phone-{os.getuid()}"))
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        meta = directory.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise _core_unavailable()
    except OSError:
        raise _core_unavailable() from None
    key = hmac.digest(bytes.fromhex(phone_sms.phone_digest(phone)), b"receipt-v1:" + attempt.encode(), "sha256")
    return directory / hashlib.sha256(key).hexdigest(), Fernet(base64.urlsafe_b64encode(key))


def _forget(path):
    if path:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # 加密票据自身也有有效期。


def _remember(phone, attempt, challenge_id, lifetime):
    import fcntl

    path, cipher = _receipt(phone, attempt)
    token = cipher.encrypt(challenge_id.encode())
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            count = 0
            for item in path.parent.iterdir():
                try:
                    if _ATTEMPT_FILE.fullmatch(item.name) and item.lstat().st_mtime < time.time() - 300:
                        item.unlink()
                    else:
                        count += 1
                except FileNotFoundError:
                    continue
            if count >= 128 or len(token) > 4096:
                raise _core_unavailable()
            with path.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(token)
        finally:
            os.close(directory)
    except OSError:
        raise _core_unavailable() from None
    asyncio.get_running_loop().call_later(min(300, lifetime), _expire_receipt, path, token)
    return path


def _expire_receipt(path, token):
    try:
        if path.read_bytes() == token:
            _forget(path)
    except OSError:
        pass


def _recover(phone, attempt):
    from cryptography.fernet import InvalidToken

    path, cipher = _receipt(phone, attempt)
    try:
        return path, cipher.decrypt(path.read_bytes(), ttl=300).decode("ascii")
    except (OSError, InvalidToken, UnicodeError):
        raise _invalid_challenge() from None


def sessions_enabled() -> bool:
    from .public_account_mode import enabled

    return enabled() and os.getenv("BLIH_PHONE_AUTH_ENABLED", "").strip().lower() == "true"


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message}, headers={"Cache-Control": "no-store"})


def _core_unavailable() -> HTTPException:
    return _error(503, "PHONE_AUTH_UNAVAILABLE", "手机号登录服务暂不可用，请稍后重试。")


def _invalid_challenge() -> HTTPException:
    return _error(400, "PHONE_CHALLENGE_INVALID", "验证码已过期、已使用或尝试次数过多，请重新发送。")


def _unavailable_account() -> HTTPException:
    return _error(403, "ACCOUNT_UNAVAILABLE", "该账号暂不可用，请联系管理员。")


async def _core_call(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except Exception:
        # Core 异常可能包含请求参数或连接地址，错误按统一文案返回。
        raise _core_unavailable() from None


def _normalise_phone(value: Any) -> str:
    phone = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"1[3-9][0-9]{9}", phone):
        phone = "+86" + phone
    if not _PHONE.fullmatch(phone):
        raise _error(400, "PHONE_INVALID", "请输入有效的中国大陆手机号。")
    return phone


def _validate_request(request: Request, payload: Any) -> tuple[dict, str]:
    from .mature_auth import configured

    if not phone_sms.enabled():
        raise _error(403, "PHONE_AUTH_DISABLED", "手机号登录暂未开放。")
    if not configured():
        raise _core_unavailable()
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise _error(415, "PHONE_JSON_REQUIRED", "请使用 JSON 请求账号服务。")
    if getattr(request.state, "account_session", None) is not None:
        raise _error(409, "ACCOUNT_ALREADY_SIGNED_IN", "请先退出当前账号，再用手机号登录。")
    data = payload if isinstance(payload, dict) else {}
    from .public_account_mode import permits_identity, phone_trial
    phone = _normalise_phone(data.get("phone"))
    if phone_trial() and not permits_identity(phone_sms.phone_digest(phone)):
        raise _error(403, "PHONE_TRIAL_ONLY", "当前仅对指定手机号开放试用。")
    return data, phone


def _disable_native_apis(api):
    api.disable_create_code_post = True
    api.disable_resend_code_post = True
    api.disable_consume_code_post = True
    api.disable_email_exists_get = True
    api.disable_phone_number_exists_get = True
    return api


class _UnavailableCoreSms:
    async def send_sms(self, template_vars, user_context):
        raise _core_unavailable()


def core_recipe():
    from supertokens_python.ingredients.smsdelivery.types import SMSDeliveryConfig
    from supertokens_python.recipe import passwordless

    return passwordless.init(
        contact_config=passwordless.ContactPhoneOnlyConfig(),
        flow_type="USER_INPUT_CODE",
        override=passwordless.PasswordlessOverrideConfig(apis=_disable_native_apis),
        sms_delivery=SMSDeliveryConfig(service=_UnavailableCoreSms()),
    )


def browser_session_transfer(request, for_create_new_session, user_context):
    from supertokens_python.recipe.session.utils import get_token_transfer_method_default

    if for_create_new_session and request.get_path() == VERIFY_PATH:
        return "cookie"
    return get_token_transfer_method_default(request, for_create_new_session, user_context)


def _standalone_phone(core_user, recipe_user_id) -> str | None:
    """历史或其他类型的账号不能因手机号相同、Core 链接或旧会话而被接管。"""
    if not core_user or core_user.id != recipe_user_id.get_as_string() or core_user.emails:
        return None
    methods = core_user.login_methods
    if len(methods) != 1:
        return None
    method = methods[0]
    phone = method.phone_number
    if method.recipe_id != "passwordless" or method.recipe_user_id != recipe_user_id or method.email:
        return None
    if _TENANT not in method.tenant_ids or not isinstance(phone, str) or not _PHONE.fullmatch(phone):
        return None
    return phone if core_user.phone_numbers == [phone] else None


def _lookup_identity(db, auth_user_id):
    return db.execute("SELECT * FROM users WHERE auth_user_id=?", (auth_user_id,)).fetchone()


def resolve_session_identity(core_user, recipe_user_id):
    """即使持有 Core 会话也必须已有本地映射，只有成功消费验证码才能创建映射。"""
    if not sessions_enabled():
        return None
    phone = _standalone_phone(core_user, recipe_user_id)
    if not phone:
        return None
    with get_db() as db:
        user = _lookup_identity(db, core_user.id)
    if not user or user['banned'] or not user['phone_masked'] or not user['phone_identity_hash'] or user['email']:
        return None
    digest = phone_sms.phone_digest(phone)
    from .public_account_mode import permits_identity
    return user if permits_identity(digest) and hmac.compare_digest(user['phone_identity_hash'], digest) else None


def _automatic_username(db):
    while True:
        name = "user_" + secrets.token_hex(8)
        occupied = db.execute(
            "SELECT 1 FROM users WHERE username=? COLLATE NOCASE "
            "UNION ALL SELECT 1 FROM account_username_claims WHERE username=? COLLATE NOCASE LIMIT 1",
            (name, name),
        ).fetchone()
        if not occupied:
            return name


def _activate_verified_identity(auth_user_id: str, phone: str) -> None:
    from .credit_ledger import grant_signup_bonus, has_signup_bonus
    from .runtime_ops import admit

    digest = phone_sms.phone_digest(phone)
    masked = f"{phone[3:6]}****{phone[-4:]}"
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        user = _lookup_identity(db, auth_user_id)
        if user:
            if user['banned'] or user['phone_identity_hash'] != digest or user['phone_masked'] != masked or user['email']:
                raise _unavailable_account()
            user_id = int(user['id'])
        else:
            if db.execute("SELECT 1 FROM users WHERE phone_identity_hash=?", (digest,)).fetchone():
                raise _unavailable_account()
            admit(db, "register", f"phone:{auth_user_id}")
            user_id = db.execute(
                "INSERT INTO users(auth_user_id,username,phone_identity_hash,phone_masked) VALUES(?,?,?,?) RETURNING id",
                (auth_user_id, _automatic_username(db), digest, masked),
            ).fetchone()['id']
        if not has_signup_bonus(db, user_id):
            grant_signup_bonus(db, user_id=user_id, verification_method="phone")


async def send(request: Request, payload: Any) -> dict:
    from supertokens_python.recipe.passwordless.asyncio import create_code, revoke_code

    data, phone = _validate_request(request, payload)
    attempt = data.get("attempt_id")
    if attempt is not None and (not isinstance(attempt, str) or not _ATTEMPT.fullmatch(attempt)):
        raise _invalid_challenge()
    receipt = None
    phone_sms.limit_attempt(request, phone, "send")
    challenge = await _core_call(create_code(_TENANT, phone_number=phone))
    challenge_id = f"{challenge.pre_auth_session_id}.{challenge.device_id}"
    seconds_remaining = challenge.code_life_time // 1000
    delivery_pending = False
    try:
        if not _CODE.fullmatch(challenge.user_input_code) or not _CHALLENGE.fullmatch(challenge_id) or seconds_remaining < 1:
            raise _core_unavailable()
        if attempt:
            receipt = _remember(phone, attempt, challenge_id, seconds_remaining)
        try:
            await phone_sms.send_code(phone, challenge.user_input_code, seconds_remaining)
        except HTTPException as exc:
            if exc.status_code != 504:
                raise
            # 供应商未及时回执时，短信可能已经送达。保留原挑战，不再发一次。
            delivery_pending = True
    except Exception:
        _forget(receipt)
        try:
            await revoke_code(_TENANT, challenge.code_id)
        except Exception:
            pass
        raise
    expires_at = challenge.time_created + challenge.code_life_time
    seconds_remaining = max(0, min(seconds_remaining, (expires_at - int(time.time() * 1000) + 999) // 1000))
    return {"status": "OK", "challenge_id": challenge_id, "expires_in": seconds_remaining,
            "resend_after": 60, "delivery_pending": delivery_pending}


async def verify(request: Request, payload: Any) -> dict:
    from supertokens_python.recipe.passwordless.asyncio import consume_code, list_codes_by_device_id
    from supertokens_python.recipe.passwordless.interfaces import ConsumeCodeIncorrectUserInputCodeError, ConsumeCodeOkResult
    from supertokens_python.recipe.session.asyncio import create_new_session

    data, phone = _validate_request(request, payload)
    phone_sms.limit_attempt(request, phone, "verify")
    challenge = data.get("challenge_id")
    receipt = None
    if isinstance(challenge, str) and challenge.startswith("retry:") and _ATTEMPT.fullmatch(challenge[6:]):
        receipt, challenge = _recover(phone, challenge[6:])
    pair = _CHALLENGE.fullmatch(challenge) if isinstance(challenge, str) else None
    if not pair:
        raise _invalid_challenge()
    code = data.get("code")
    if not isinstance(code, str) or not _CODE.fullmatch(code):
        raise _error(400, "PHONE_CODE_INVALID", "请输入短信里的 6 位验证码。")

    pre_auth_session_id, device_id = pair.groups()
    # 核对真正的挑战号码，使换一个号码不能绕过该挑战原来的尝试限制。
    device = await _core_call(list_codes_by_device_id(_TENANT, device_id))
    if not device or device.pre_auth_session_id != pre_auth_session_id or device.phone_number != phone or device.email:
        raise _invalid_challenge()

    proof = await _core_call(consume_code(_TENANT, pre_auth_session_id, user_input_code=code, device_id=device_id))
    if isinstance(proof, ConsumeCodeIncorrectUserInputCodeError) and proof.failed_code_input_attempt_count < proof.maximum_code_input_attempts:
        raise _error(400, "PHONE_CODE_INVALID", "验证码不正确，请检查后重试。")
    _forget(receipt)
    if not isinstance(proof, ConsumeCodeOkResult):
        raise _invalid_challenge()
    if proof.consumed_device.phone_number != phone or _standalone_phone(proof.user, proof.recipe_user_id) != phone:
        raise _unavailable_account()

    _activate_verified_identity(proof.user.id, phone)
    await _core_call(create_new_session(request, _TENANT, proof.recipe_user_id))
    return {"status": "OK"}
