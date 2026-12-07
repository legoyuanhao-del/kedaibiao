"""腾讯SES触发邮件薄适配。只返回服务接受/失败；不把接受消息当作收件箱送达。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
from html import escape
import json
import os
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException


def _secret_file(name: str) -> str:
    path = os.getenv(name, "").strip()
    if not path:
        return ""
    try:
        fd = os.open(Path(path).expanduser(), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "r") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 16384:
                return ""
            return stream.read().strip()
    except (OSError, UnicodeError):
        return ""


def ses_settings_from_env() -> dict | None:
    """缺少任何一项即不可用；不打印路径或密钥，不退回别的发信通道。"""
    values = {
        "secret_id": _secret_file("BLIH_SES_SECRET_ID_FILE"),
        "secret_key": _secret_file("BLIH_SES_SECRET_KEY_FILE"),
        "region": os.getenv("BLIH_SES_REGION", "").strip(),
        "from_address": os.getenv("BLIH_SES_FROM", "").strip(),
        "verify_template": os.getenv("BLIH_SES_VERIFY_TEMPLATE_ID", "").strip(),
        "reset_template": os.getenv("BLIH_SES_RESET_TEMPLATE_ID", "").strip(),
    }
    if not all(values.values()) or values["region"] not in {"ap-guangzhou", "ap-hongkong"}:
        return None
    if not all(values[key].isdigit() and int(values[key]) > 0 for key in ("verify_template", "reset_template")):
        return None
    if "@" not in values["from_address"] or any(c in values["from_address"] for c in '\r\n'):
        return None
    product_name = os.getenv("BLIH_SES_PRODUCT_NAME", "").strip()
    if any(c in product_name for c in "\r\n"):
        return None
    if product_name:
        values["product_name"] = product_name
    template_origin = os.getenv("BLIH_SES_TEMPLATE_ORIGIN", "").strip().rstrip("/")
    if template_origin:
        website_origin = os.getenv("BLIH_WEBSITE_DOMAIN", "").strip().rstrip("/")
        try:
            parsed = urlsplit(template_origin)
            port = parsed.port
        except ValueError:
            return None
        if (not product_name or template_origin != website_origin or parsed.scheme != "https" or not parsed.hostname
                or template_origin != f"https://{parsed.netloc}" or parsed.username is not None
                or port is not None or parsed.netloc.endswith(":")):
            return None
        values["template_origin"] = template_origin
    return values


def ses_headers(payload: bytes, settings: dict, timestamp: int | None = None) -> dict[str, str]:
    """官方API 3.0 TC3-HMAC-SHA256；签名内容与实际发送字节一致。"""
    timestamp = int(time.time()) if timestamp is None else timestamp
    date = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    content_type = "application/json; charset=utf-8"
    host = "ses.tencentcloudapi.com"
    signed_headers = "content-type;host;x-tc-action"
    canonical = "POST\n/\n\n" + f"content-type:{content_type}\nhost:{host}\nx-tc-action:sendemail\n\n" + signed_headers + "\n" + hashlib.sha256(payload).hexdigest()
    scope = f"{date}/ses/tc3_request"
    to_sign = f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + hashlib.sha256(canonical.encode()).hexdigest()
    def sign(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode(), hashlib.sha256).digest()
    key = sign(sign(sign(("TC3" + settings["secret_key"]).encode(), date), "ses"), "tc3_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {"Authorization": f'TC3-HMAC-SHA256 Credential={settings["secret_id"]}/{scope}, SignedHeaders={signed_headers}, Signature={signature}',
            "Content-Type": content_type, "Host": host, "X-TC-Action": "SendEmail", "X-TC-Version": "2020-10-02",
            "X-TC-Region": settings["region"], "X-TC-Timestamp": str(timestamp)}


class TencentSesDelivery:
    def __init__(self, settings: dict):
        self.settings = settings

    async def send_email(self, template_vars, user_context) -> None:
        from .mature_auth import _extract_template_payload
        payload = _extract_template_payload(template_vars)
        recipient = str((payload.get("user") or {}).get("email") or "").strip()
        verify = payload.get("emailVerifyLink") or payload.get("email_verify_link")
        reset = payload.get("passwordResetLink") or payload.get("password_reset_link")
        link = verify or reset
        origin = os.getenv("BLIH_WEBSITE_DOMAIN", "").strip().rstrip("/")
        invalid_link = "账号邮件信息不完整，未提交发送，请联系管理员。"
        if bool(verify) == bool(reset) or not isinstance(link, str):
            raise HTTPException(503, invalid_link)
        try:
            url = urlsplit(link)
        except ValueError as exc:
            raise HTTPException(503, invalid_link) from exc
        paths = {"/auth/verify-email", "/auth/change-email"} if verify else {"/auth/reset-password"}
        if not recipient or not origin or f"{url.scheme}://{url.netloc}" != origin or url.path not in paths:
            raise HTTPException(503, invalid_link)
        product_name = self.settings.get("product_name") or "B站课代表"
        if not isinstance(product_name, str) or any(c in product_name for c in "\r\n"):
            raise HTTPException(503, "账号邮件署名配置无效，未提交发送。")
        if template_origin := self.settings.get("template_origin"):
            if not self.settings.get("product_name") or template_origin != origin or not url.query or url.fragment:
                raise HTTPException(503, invalid_link)
            query = escape(url.query, quote=True)
            if verify:
                template_data = {"action_path": f"{url.path[1:]}?{query}"}
            else:
                template_data = {"action_query": query}
        else:
            template_data = {"product_name": product_name, "action_url": link}
        body = {"FromEmailAddress": self.settings["from_address"], "Destination": [recipient],
                "Subject": f"请验证你的 {product_name} 邮箱" if verify else f"{product_name} 密码重置",
                "Template": {"TemplateID": int(self.settings["verify_template" if verify else "reset_template"]),
                             "TemplateData": json.dumps(template_data, ensure_ascii=False)},
                "TriggerType": 1}
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            async with asyncio.timeout(8):
                async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
                    response = await client.post("https://ses.tencentcloudapi.com/", content=encoded, headers=ses_headers(encoded, self.settings))
                data = response.json().get("Response", {})
                if response.status_code != 200 or data.get("Error") or not data.get("MessageId"):
                    raise HTTPException(503, "邮件服务未接受这封邮件，请稍后重试或联系管理员检查发件身份与邮件模板。")
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise HTTPException(504, "邮件服务响应超时，发送结果尚未确认。请稍后查看邮箱，再尝试重发。") from exc
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "暂时无法连接邮件服务，请稍后重试或联系管理员。") from exc
