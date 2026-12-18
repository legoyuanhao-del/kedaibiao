"""在指定的全新本机 SuperTokens Core 演练。真实会话和 SQLite，阿里云在网络发送前截断。"""
import argparse
import json
import os
from pathlib import Path
import secrets
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from tempfile import TemporaryDirectory
import sys

import httpx
from fastapi.testclient import TestClient
from darabonba.core import DaraCore

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))


def run(directory: Path, port: int):
    site = "http://127.0.0.1:19856"
    core = f"http://127.0.0.1:{port}"
    with httpx.Client(trust_env=False, timeout=4) as probe:
        assert probe.get(core + "/hello").text.strip() == "Hello"
        users = probe.get(core + "/users").json()
        if users.get("users") != []:
            raise RuntimeError("仅允许全新空 Core")
    for name in tuple(os.environ):
        if name.startswith("BLIH_"):
            del os.environ[name]
    os.environ.update(
        BLIH_DATA_DIR=str(directory / "data"), BLIH_WEBSITE_DOMAIN=site, BLIH_API_DOMAIN=site,
        BLIH_SUPERTOKENS_CONNECTION_URI=core, BLIH_PUBLIC_ACCOUNTS_ENABLED="true", BLIH_PHONE_AUTH_ENABLED="true",
        BLIH_PNVS_SIGN_NAME="测试", BLIH_PNVS_TEMPLATE_CODE="100001", BLIH_VOUCHER_HMAC_KEY=secrets.token_hex(32),
        BLIH_LOCAL_MAILBOX_DIR=str(directory / "mail"),
    )
    for name in ("BLIH_PHONE_HMAC_KEY_FILE", "BLIH_PNVS_ACCESS_KEY_ID_FILE", "BLIH_PNVS_ACCESS_KEY_SECRET_FILE"):
        path = directory / name
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(32))
        os.environ[name] = str(path)
    from app.main import app
    from app.services import redemption, extension_authorizations
    from app.services.credit_ledger import signup_bonus_amount
    from app.core.database import get_db

    phone = "13900000012"
    codes = []

    async def capture(request, *_args, **_kwargs):
        assert request.query["PhoneNumber"] == phone
        assert request.headers["x-acs-action"] == "SendSmsVerifyCode"
        codes.append(json.loads(request.query["TemplateParam"])["code"])
        return SimpleNamespace(status_code=200, headers={}, body=b'{"Code":"OK","Success":true}')

    with patch.object(DaraCore, "async_do_action", capture), TestClient(
        app, base_url=site, headers={"Origin": site, "st-auth-mode": "cookie"}
    ) as client:
        def post(path, body, status=200, **kwargs):
            reply = client.post("/api/" + path, json=body, **kwargs)
            assert reply.status_code == status, (path, reply.status_code)
            return reply.json()

        def get(path):
            reply = client.get("/api/" + path)
            assert reply.status_code == 200, (path, reply.status_code)
            return reply.json()

        def login():
            sent = post("auth/phone/send", {"phone": phone})
            assert sent["expires_in"] > 0 and sent["resend_after"] == 60
            post("auth/phone/send", {"phone": phone}, 429)
            proof = {"phone": phone, "challenge_id": sent["challenge_id"], "code": codes[-1]}
            wrong = "123456" if codes[-1] != "123456" else "123457"
            post("auth/phone/verify", {**proof, "code": wrong}, 400)
            assert post("auth/phone/verify", proof)["status"] == "OK"
            assert client.cookies.get("sAccessToken") and client.cookies.get("sRefreshToken")
            me = get("me")
            assert me["identity_verified"] and not me["email_verified"] and not me["username_required"]
            assert phone not in str(me)
            return me, proof

        def logout():
            assert post("auth/signout", {}, headers={"rid": "session"})["status"] == "OK"

        assert get("auth-status")["phone_available"]
        account, proof = login()
        initial = signup_bonus_amount()
        assert account["credits"] == initial
        batch = redemption.create_batch("isolated", "", 500, 2, None, 1)
        inventory = "\n".join(batch["codes"]).splitlines()
        voucher = {"code": inventory.pop(0)}
        assert post("me/redemption", voucher)["amount"] == 500
        post("me/redemption", voucher, 400)
        assert get("me/account")["wallet"]["available"] == initial + 500
        token = post("me/extension-authorizations", {})["token"]
        assert extension_authorizations.resolve_authorization(token)["id"] == account["id"]
        logout()
        assert not extension_authorizations.resolve_authorization(token)
        post("auth/phone/verify", proof, 400)
        with get_db() as db:
            db.execute("UPDATE phone_auth_attempts SET tried_at=tried_at-65")
        second, _ = login()
        assert len(codes) == 2 and second["id"] == account["id"] and second["credits"] == initial + 500
        logout()

        email = "reader@preview.example"
        fields = [{"id": "email", "value": email}, {"id": "password", "value": secrets.token_hex(15) + "Q4"}]
        assert post("auth/signup", {"formFields": [*fields, {"id": "username", "value": "test_reader"}]})["status"] == "OK"
        assert not get("me")["identity_verified"]
        headers = {"rid": "emailverification"}
        post("auth/user/email/verify/token", {}, headers=headers)
        mail = json.loads(next((directory / "mail").glob("*.json")).read_text())
        mail_token = parse_qs(urlsplit(mail["emailVerifyLink"]).query)["token"][0]
        assert post("auth/user/email/verify", {"token": mail_token}, headers=headers)["status"] == "OK"
        logout()
        assert post("auth/signin", {"formFields": fields})["status"] == "OK"
        old = get("me")
        assert old["id"] != second["id"] and old["email_verified"] and not old["phone_masked"]
        assert old["credits"] == initial
        print(f"通过。手机首次赠分 {initial}，一次兑换后 {second['credits']}，重登不重复赠分。原邮箱验证、登录和插件撤销正常。")
        print("真实本机 Core，短信截断于 SDK 传输层，模拟单列库存，未连接淘宝和短信服务。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolated-core-port", type=int, required=True)
    args = parser.parse_args()
    if not 1024 <= args.isolated_core_port <= 65535 or not __debug__:
        parser.error("必须是本机临时端口，且不可关闭断言")
    (ROOT / "data/reports").mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ROOT / "data/reports") as temp:
        run(Path(temp), args.isolated_core_port)
