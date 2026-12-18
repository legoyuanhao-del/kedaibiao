"""公众账号开关：默认关闭；与独立制作身份、维护令牌分开。"""
import hmac
import os
import re
from fastapi import HTTPException
MESSAGE = "测试期间暂未开放注册和登录；已有文章和动画仍可阅读。"
def phone_trial() -> bool:
    return os.getenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "").strip().lower() == "phone_trial"


def trial_digest() -> str:
    from .account_mail import _secret_file
    value = _secret_file("BLIH_PHONE_TRIAL_HASH_FILE")
    return value if re.fullmatch(r"[0-9a-f]{64}", value) else ""


def permits_identity(digest: str | None) -> bool:
    if not phone_trial():
        return True
    allowed = trial_digest()
    return bool(allowed and digest and hmac.compare_digest(allowed, digest))


def enabled() -> bool:
    if phone_trial():
        return os.getenv("BLIH_PHONE_AUTH_ENABLED", "").strip().lower() == "true" and bool(trial_digest())
    return os.getenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "").strip().lower() == "true"


def status() -> dict:
    return {"public_accounts_enabled": False, "login_available": False, "registration_available": False, "email_available": False, "phone_available": False, "message": MESSAGE}
def require_enabled() -> None:
    if not enabled():
        raise HTTPException(403, detail={"code": "PUBLIC_ACCOUNTS_CLOSED", "message": MESSAGE})
