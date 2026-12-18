"""手机号标识、短信预算及阿里云号码认证投递。验证码只由身份服务生成和校验。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time

from fastapi import HTTPException, Request

from app.core.database import get_db
from .account_mail import _secret_file
from .public_account_mode import enabled as accounts_enabled

UNAVAILABLE = "短信登录暂不可用，请稍后再试。"


def _national(phone: str) -> str:
    match = re.fullmatch(r"(?:\+86)?(1[3-9][0-9]{9})", phone)
    if not match:
        raise HTTPException(400, "请输入中国大陆手机号。")
    return match[1]


def _digest(kind: str, value: str) -> str:
    key = _secret_file("BLIH_PHONE_HMAC_KEY_FILE")
    if len(key) < 32:
        raise HTTPException(503, UNAVAILABLE)
    return hmac.new(key.encode(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def phone_digest(phone: str) -> str:
    # 不依赖短信供应商密钥，换发信凭据不会改变账号归属。
    return _digest("phone-v1", _national(phone))


def _budget() -> int:
    value = os.getenv("BLIH_PHONE_SMS_DAILY_LIMIT", "100").strip()
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,5}", value) else 0


def _settings():
    if not accounts_enabled() or os.getenv("BLIH_PHONE_AUTH_ENABLED", "").strip().lower() != "true":
        return None
    sign = os.getenv("BLIH_PNVS_SIGN_NAME", "").strip()
    template = os.getenv("BLIH_PNVS_TEMPLATE_CODE", "").strip()
    access_id = _secret_file("BLIH_PNVS_ACCESS_KEY_ID_FILE")
    secret = _secret_file("BLIH_PNVS_ACCESS_KEY_SECRET_FILE")
    if (not all((sign, template, access_id, secret, _budget()))
            or len(_secret_file("BLIH_PHONE_HMAC_KEY_FILE")) < 32
            or any(c in sign + template + access_id + secret for c in "\r\n")):
        return None
    return access_id, secret, sign, template


def enabled() -> bool:
    if not _settings():
        return False
    try:
        from alibabacloud_dypnsapi20170525.client import Client
    except ImportError:
        return False
    return bool(Client)


def _source(request: Request) -> str:
    # 由已配置的可信反代提供 ASGI client，不读取用户可填的转发头。
    try:
        addr = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return "unknown"
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def limit_attempt(request: Request, phone: str, action: str) -> None:
    """跨进程抢占一次机会后才发请求。超时不退名额，避免重发和额外费用。"""
    number, source = phone_digest(phone), _digest("source-v1", _source(request))
    day = 86400
    if action == "send":
        rules = [("phone_key", number, 60, 1), ("phone_key", number, day, 8),
                 ("source_key", source, 600, 10), ("source_key", source, day, 40),
                 (None, None, day, _budget())]
    elif action == "verify":
        rules = [("phone_key", number, 600, 10), ("source_key", source, 600, 50)]
    else:
        raise ValueError("未知短信操作")
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM phone_auth_attempts WHERE tried_at<=?", (now - day,))
        for column, key, span, cap in rules:
            if cap < 1:
                raise HTTPException(503, UNAVAILABLE)
            sql = "SELECT count(*) n, min(tried_at) oldest FROM phone_auth_attempts WHERE action=? AND tried_at>?"
            args = [action, now - span]
            if column:
                sql += f" AND {column}=?"
                args.append(key)
            row = db.execute(sql, args).fetchone()
            if row["n"] >= cap:
                wait = max(1, row["oldest"] + span - now)
                message = "请求过于频繁，请稍后再试。" if column else "今日短信额度已用完，请稍后再试。"
                raise HTTPException(429, message, headers={"Retry-After": str(wait)})
        db.execute("INSERT INTO phone_auth_attempts VALUES(?,?,?,?)", (action, number, source, now))


async def send_code(phone: str, code: str, expires_in: int) -> None:
    """只用平台赠送的 code/min 模板。服务受理不代表运营商送达。"""
    national = _national(phone)
    settings = _settings()
    if not settings or not re.fullmatch(r"[0-9]{6}", code) or expires_in < 60:
        raise HTTPException(503, UNAVAILABLE)
    access_id, secret, sign, template = settings
    try:
        from alibabacloud_dypnsapi20170525.client import Client
        from alibabacloud_dypnsapi20170525.models import SendSmsVerifyCodeRequest
        from alibabacloud_tea_openapi.utils_models import Config
        from darabonba.exceptions import RetryError, UnretryableException
        from darabonba.runtime import RuntimeOptions
        client = Client(Config(access_key_id=access_id, access_key_secret=secret,
                               endpoint="dypnsapi.aliyuncs.com", region_id="cn-hangzhou"))
        payload = SendSmsVerifyCodeRequest(
            country_code="86", phone_number=national, sign_name=sign, template_code=template,
            template_param=json.dumps({"code": code, "min": str(expires_in // 60)}),
            code_length=6, valid_time=expires_in, interval=60, duplicate_policy=1,
            return_verify_code=False, auto_retry=0,
        )
        runtime = RuntimeOptions(autoretry=False, max_attempts=1, connect_timeout=2500, read_timeout=5000)
        try:
            result = await asyncio.wait_for(client.send_sms_verify_code_with_options_async(payload, runtime), 8)
        except UnretryableException as exc:
            # SDK 会把已发出请求后的读超时/断线包成网络异常。不能按明确拒发处理。
            if isinstance(exc.inner_exception, (RetryError, TimeoutError, ConnectionError)):
                raise TimeoutError from None
            raise
        accepted = result.status_code == 200 and result.body.success is True and result.body.code == "OK"
    except (TimeoutError, asyncio.TimeoutError):
        raise HTTPException(504, "短信发送结果尚未确认，如未收到请稍后重试。") from None
    except Exception:
        # SDK 异常可带请求参数，不记录异常详情或原始 URL。
        raise HTTPException(503, UNAVAILABLE) from None
    if not accepted:
        raise HTTPException(503, UNAVAILABLE)
