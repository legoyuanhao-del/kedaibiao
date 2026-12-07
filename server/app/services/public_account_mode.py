"""公众账号开关：默认关闭；与独立制作身份、维护令牌分开。"""
import os
from fastapi import HTTPException
MESSAGE = "测试期间暂未开放注册和登录；已有文章和动画仍可阅读。"
def enabled() -> bool:
    return os.getenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "").strip().lower() == "true"
def status() -> dict:
    return {"public_accounts_enabled": False, "login_available": False, "registration_available": False, "email_available": False, "message": MESSAGE}
def require_enabled() -> None:
    if not enabled():
        raise HTTPException(403, detail={"code": "PUBLIC_ACCOUNTS_CLOSED", "message": MESSAGE})
