"""手机号与既有账号、积分、插件会话的合成边界，Core 用进程内回包替身。"""

import os
from pathlib import Path
import subprocess
import sys
import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_receipt_cross_process_expiry_and_limit(tmp_path, monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from app.services import phone_identity as identity

    key = tmp_path / "key"
    key.touch(mode=0o600)
    key.write_text("test-key-material-" * 3)
    directory = tmp_path / "receipts"
    monkeypatch.setenv("BLIH_PHONE_HMAC_KEY_FILE", str(key))
    monkeypatch.setenv("BLIH_PHONE_RECEIPT_DIR", str(directory))
    phone, attempt, original = "+8613800001234", "a"*32, "private.challenge"

    async def save():
        return identity._remember(phone, attempt, original, 300)

    path = asyncio.run(save())
    assert path.stat().st_mode & 0o777 == 0o600
    assert directory.stat().st_mode & 0o777 == 0o700
    assert all(text not in path.name + path.read_text() for text in (phone, attempt, original))
    env = {key: os.environ[key] for key in ("PATH", "BLIH_PHONE_HMAC_KEY_FILE", "BLIH_PHONE_RECEIPT_DIR")}
    env["PYTHONPATH"] = str(ROOT / "server")
    subprocess.run([sys.executable, "-B", "-c",
                    "from app.services.phone_identity import _recover; "
                    "assert _recover('+8613800001234', 'a'*32)[1] == 'private.challenge'"],
                   env=env, cwd=ROOT, timeout=20, check=True)
    from unittest.mock import patch
    import time
    with patch("time.time", return_value=time.time() + 310), pytest.raises(HTTPException) as error:
        identity._recover(phone, attempt)
    assert error.value.status_code == 400
    path.write_bytes(b"tampered")
    with pytest.raises(HTTPException):
        identity._recover(phone, attempt)
    path.unlink()
    for i in range(128):
        (directory / f"{i:064x}").touch()
    with pytest.raises(HTTPException):
        asyncio.run(save())
    assert len(list(directory.iterdir())) == 128
    for item in directory.iterdir():
        os.utime(item, (1, 1))
    assert asyncio.run(save()).is_file()
    assert len(list(directory.iterdir())) == 1


@pytest.mark.parametrize("mode", ["normal", "lost", "timeout", "denied"])
def test_phone_identity(tmp_path, mode):
    key = tmp_path / "phone-key"
    key.touch(mode=0o600)
    key.write_text("synthetic-phone-test-key-only-for-this-run", encoding="utf-8")
    env = {
        "DELIVERY_TEST": mode,
        "PATH": os.environ["PATH"], "TMPDIR": str(tmp_path), "PYTHONPATH": str(ROOT / "server"),
        "BLIH_DATA_DIR": str(tmp_path / "data"), "BLIH_PUBLIC_ACCOUNTS_ENABLED": "true",
        "BLIH_PHONE_AUTH_ENABLED": "true", "BLIH_PHONE_HMAC_KEY_FILE": str(key),
        "BLIH_SUPERTOKENS_CONNECTION_URI": "https://core.invalid",
        "BLIH_API_DOMAIN": "https://site.invalid", "BLIH_WEBSITE_DOMAIN": "https://site.invalid",
    }
    result = subprocess.run([sys.executable, "-B", __file__], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def check_personal_charge(client, starting):
    """合成手机会话申请两项，模拟梳理交付和专题失败，核对三个页面的读数。"""
    from unittest.mock import patch
    from app.core.database import get_db
    from app.services import credit_ledger as ledger

    with get_db() as db:
        db.execute("INSERT INTO videos(id,bvid,url,title,duration) VALUES(501,'BV1Billng501','https://test.invalid','合成材料',60)")
        db.execute("""INSERT INTO transcripts(video_id,content_text,segments_json)
                      VALUES(501,'合成字幕','[{"start":0,"end":60,"text":"合成字幕"}]')""")
    url = "/api/videos/501/analysis-chain/"
    prices = '{"pricing_version":"test","P":5,"A":15,"B":30,"non_knowledge":0}'
    with patch.dict(os.environ, {"BLIH_PHASE1_PRICES_JSON": prices}):
        price_table = client.get("/api/me/account").json()["pricing"]
        quote = client.get(url + "quote").json()
        assert quote["can_apply"] and quote["required_credits"] == price_table["rows"][3]["amounts"][0] == 45, quote
        key = {"quote_key": quote["quote_key"]}
        first = client.post(url + "typed-async", json=key)
        assert first.status_code == 200, first.text
        job = first.json()["job_id"]
        assert client.post(url + "typed-async", json=key).json()["job_id"] == job
        held = client.get("/api/me/account").json()["wallet"]
        assert held["held"] == 45 and held["available"] == held["gift_available"] == starting - 45
        assert client.get("/api/me/articles").json()["items"][0]["pending"][0]["id"] == job
        with get_db() as db:
            db.execute("BEGIN IMMEDIATE")
            ledger.settle_hold(db, billing_key=job + ":A")
            ledger.release_hold(db, billing_key=job + ":B", reason="测试失败退款")
            db.execute("""INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,publication_status,source_job_id)
                          VALUES(501,'formal','已完成的梳理',1,'published',?)""", (job,))
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
        final = client.get("/api/me/account").json()["wallet"]
        settled = [item for item in final["entries"] if item["entry_type"] == "settle"]
        assert len(settled) == 1 and settled[0]["charged"] == 15 and settled[0]["amount"] == 0
        assert final["held"] == 0 and final["gift_available"] == final["available"] == starting - 15
        assert client.get("/api/me").json()["credits"] == client.get("/api/me/ledger").json()["balance"] == starting - 15
        mine = client.get("/api/me/articles?scope=formal").json()
        assert mine["counts"] == dict(all=1,formal=1,analysis=0,motion=0), mine
        assert mine["items"][0]["mine"] == ["formal"] and mine["items"][0]["failed"][0]["refunded_credits"] == 30


def exercise():
    from contextlib import ExitStack
    from types import SimpleNamespace
    import socket
    import time
    from unittest.mock import patch

    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    import jwt
    from supertokens_python.querier import Querier
    from supertokens_python.recipe.session.recipe import SessionRecipe

    from app.core.database import get_db
    from app.main import app
    from app.services import phone_sms
    from app.services.credit_ledger import signup_bonus_amount

    phone = "+8613800001234"
    code = "070406"
    devices, users, sessions, sent = {}, {}, {}, []
    phone_user = "fixture-phone"
    email_user = "fixture-email"
    expiry = 300_000

    def user_info(user_id, *, mobile=None, email=None):
        now_ms = int(time.time() * 1000)
        method = {"recipeId": "passwordless" if mobile else "emailpassword", "recipeUserId": user_id,
                  "tenantIds": ["public"], "timeJoined": now_ms, "verified": True,
                  "phoneNumber": mobile, "email": email}
        return {"id": user_id, "isPrimaryUser": False, "tenantIds": ["public"],
                "emails": [email] if email else [], "phoneNumbers": [mobile] if mobile else [],
                "thirdParty": [], "loginMethods": [method], "timeJoined": now_ms}

    users[phone_user] = user_info(phone_user, mobile=phone)
    users[email_user] = user_info(email_user, email="legacy@preview.example")
    next_identity = phone_user

    async def core_post(querier, path, body, user_context=None):
        path = path.get_as_string_dangerous()
        now_ms = int(time.time() * 1000)
        if path == "/public/recipe/signinup/code":
            suffix = str(len(sent) + len(devices)) + str(now_ms)
            ident = "device-" + suffix
            result = {"preAuthSessionId": "challenge-" + suffix, "deviceId": ident, "codeId": "code-" + suffix,
                      "userInputCode": code, "linkCode": "private-link-test", "codeLifetime": expiry,
                      "timeCreated": now_ms, "phoneNumber": body["phoneNumber"], "failedCodeInputAttemptCount": 0}
            devices[ident] = result
            return result
        if path == "/public/recipe/signinup/code/consume":
            device = devices[body["deviceId"]]
            assert device["preAuthSessionId"] == body["preAuthSessionId"]
            assert "linkCode" not in body
            if body["userInputCode"] != code:
                device["failedCodeInputAttemptCount"] += 1
                return {"status": "INCORRECT_USER_INPUT_CODE_ERROR", "maximumCodeInputAttempts": 5,
                        "failedCodeInputAttemptCount": device["failedCodeInputAttemptCount"]}
            del devices[body["deviceId"]]
            return {"status": "OK", "user": users[next_identity], "recipeUserId": next_identity,
                    "consumedDevice": device, "createdNewUser": not sessions}
        if path == "/public/recipe/signin":
            assert body["email"] == "legacy@preview.example"
            return {"status": "OK", "user": users[email_user], "recipeUserId": email_user}
        if path == "/public/recipe/session":
            user_id = body["userId"]
            handle = "session-" + str(now_ms)
            payload = {**body["userDataInJWT"], "sub": user_id, "rsub": user_id, "sessionHandle": handle,
                       "iat": now_ms // 1000, "exp": now_ms // 1000 + 3600, "tId": "public",
                       "refreshTokenHash1": "fixture", "parentRefreshTokenHash1": None}
            access = jwt.encode(payload, "synthetic-key-omitted-from-build-products", algorithm="HS256", headers={"kid": "fixture"})
            return {"session": {"handle": handle, "userId": user_id, "recipeUserId": user_id,
                                "userDataInJWT": payload, "tenantId": "public"},
                    "accessToken": {"token": access, "expiry": now_ms + 3_600_000, "createdTime": now_ms},
                    "refreshToken": {"token": "refresh-" + handle, "expiry": now_ms + 86_400_000, "createdTime": now_ms}}
        if path == "/recipe/session/remove":
            handles = body["sessionHandles"]
            for token, session in list(sessions.items()):
                if session.get_handle() in handles:
                    del sessions[token]
            return {"sessionHandlesRevoked": handles}
        raise AssertionError(f"unexpected Core POST {path}")

    async def core_get(querier, path, params, user_context=None):
        path = path.get_as_string_dangerous()
        if path == "/public/recipe/signinup/codes":
            device = devices.get(params["deviceId"])
            return {"devices": [device] if device else []}
        if path == "/user/id":
            user = users.get(params["userId"])
            return {"status": "OK", "user": user} if user else {"status": "UNKNOWN_USER_ID_ERROR"}
        if path == "/public/users/by-accountinfo":
            assert params["email"] == "legacy@preview.example"
            return {"status": "OK", "users": [users[email_user]]}
        if path == "/public/recipe/multitenancy/tenant/v2":
            return {"status": "OK", "tenantId": "public", "thirdParty": {"providers": []}, "coreConfig": {}}
        if path == "/recipe/user/email/verify":
            assert params["userId"] == email_user
            return {"status": "OK", "isVerified": True}
        raise AssertionError(f"unexpected Core GET {path}")

    async def deliver(number, text, lifetime):
        sent.append((number, text, lifetime))
        if os.environ["DELIVERY_TEST"] == "timeout":
            raise HTTPException(504, "未确认")
        if os.environ["DELIVERY_TEST"] == "denied":
            raise HTTPException(503, "未发送")

    session_interface = SessionRecipe.get_instance().recipe_implementation
    sdk_create_session = session_interface.create_new_session

    async def remember_session(*args, **kwargs):
        session = await sdk_create_session(*args, **kwargs)
        sessions[session.get_access_token()] = session
        return session

    async def checked_session(access_token=None, **kwargs):
        # 只替代 Core 的会话签名/数据库检查，实际 ASGI 中间件仍读取并校验 Cookie 格式。
        return sessions.get(access_token)

    def no_network(*_):
        raise AssertionError("隔离测试禁止联网")

    with ExitStack() as stack:
        for method in ("connect", "connect_ex"):
            stack.enter_context(patch.object(socket.socket, method, no_network))
        stack.enter_context(patch.object(Querier, "send_post_request", core_post))
        stack.enter_context(patch.object(Querier, "send_get_request", core_get))
        stack.enter_context(patch.object(session_interface, "create_new_session", remember_session))
        stack.enter_context(patch.object(session_interface, "get_session", checked_session))
        provider = stack.enter_context(patch.object(phone_sms, "enabled", side_effect=lambda: os.environ["BLIH_PHONE_AUTH_ENABLED"] == "true"))
        stack.enter_context(patch.object(phone_sms, "send_code", deliver))
        client = stack.enter_context(TestClient(app, base_url="https://site.invalid"))
        other = stack.enter_context(TestClient(app, base_url="https://site.invalid"))
        with get_db() as db:
            db.execute("INSERT INTO users(auth_user_id,username,email,email_verified,phone,credits) VALUES(?,?,?,?,?,?)",
                       (email_user, "legacy", "legacy@preview.example", 1, "13800001234", 77))

        send_path = "/api/auth/phone/send"
        verify_path = "/api/auth/phone/verify"

        def new_challenge(browser=client):
            with get_db() as db:
                db.execute("UPDATE phone_auth_attempts SET tried_at=tried_at-60 WHERE action='send'")
            reply = browser.post(send_path, json={"phone": phone})
            assert reply.status_code == 200, reply.text
            assert phone not in reply.text and code not in reply.text and "private-link-test" not in reply.text
            assert sent[-1] == (phone, code, 300)
            result = reply.json()
            assert 295 <= result["expires_in"] <= 300 and result["resend_after"] == 60
            return {"phone": phone, "code": code, "challenge_id": result["challenge_id"]}

        assert client.get("/api/videos").status_code == 200
        # 正式开放手机时，禁止邮箱新注册不应影响下方已有邮箱账号的登录。
        stack.enter_context(patch.dict(os.environ, {"BLIH_EMAIL_SIGNUP_ENABLED": "false"}))
        with patch("app.services.mature_auth._configured_external_delivery", return_value=object()), \
                patch("httpx.AsyncClient.get", return_value=SimpleNamespace(status_code=200, text="Hello")):
            with patch.dict(os.environ, {"BLIH_EMAIL_SIGNUP_ENABLED": "true"}):
                assert client.get("/api/auth-status").json()["registration_available"]
            status = client.get("/api/auth-status").json()
            assert status["phone_available"] and status["email_available"] and status["login_available"]
            assert not status["registration_available"]
        signup = client.post("/api/auth/signup", headers={"rid": "emailpassword", "st-auth-mode": "cookie"},
                             json={"formFields": [{"id": key, "value": value} for key, value in
                                    (("email", "new@preview.example"), ("username", "new_user"), ("password", "Example987"))]})
        assert signup.json()["status"] == "GENERAL_ERROR" and "手机号" in signup.json()["message"]
        assert client.post("/api/auth/login", json={"phone": phone, "password": code}).status_code == 410
        for path in ("/signinup/code", "/signinup/code/consume", "/signinup/code/resend"):
            reply = client.post("/api/auth" + path, headers={"rid": "passwordless"}, json={"phoneNumber": phone})
            assert reply.status_code in (401, 404, 405), (path, reply.text)
        assert not devices and not sent and not sessions

        trial_file = Path(os.environ["BLIH_DATA_DIR"]) / "trial.hash"
        trial = {"BLIH_PUBLIC_ACCOUNTS_ENABLED": "phone_trial", "BLIH_PHONE_TRIAL_HASH_FILE": str(trial_file)}
        with patch.dict(os.environ, trial):
            assert client.post(send_path, json={"phone": phone}).status_code == 403
            trial_file.touch(mode=0o600)
            trial_file.write_text("invalid")
            assert client.post(send_path, json={"phone": phone}).status_code == 403
            trial_file.write_text(phone_sms.phone_digest(phone))
            for action in ("signup", "signin", "user/password/reset/token", "signinup/code", "signup/"):
                assert client.post("/api/auth/" + action, json={}).status_code == 403
            for path in (send_path, verify_path):
                assert client.post(path, json={"phone": "13800009999"}).status_code == 403
            assert client.get("/api/videos").status_code == 200
            assert not devices and not sent and not sessions
            with get_db() as db:
                assert not db.execute("SELECT 1 FROM phone_auth_attempts").fetchone()

        with patch.dict(os.environ, {"BLIH_PHONE_AUTH_ENABLED": "false"}):
            assert client.post(send_path, json={"phone": phone}).status_code == 403
            assert client.get("/api/videos").status_code == 200
        assert client.post(send_path, json={"phone": "+8612888888888"}).status_code == 400
        assert client.post(verify_path, json={"phone": phone, "code": code}).status_code == 400
        if os.environ["DELIVERY_TEST"] != "normal":
            attempt = "a" * 32
            payload = {"phone": phone, "code": code, "challenge_id": "retry:" + attempt}
            response = client.post(send_path, json={"phone": phone, "attempt_id": attempt})
            assert len(sent) == 1 and code not in response.text and phone not in response.text
            if os.environ["DELIVERY_TEST"] == "denied":
                assert response.status_code == 503
                assert client.post(verify_path, json=payload).status_code == 400
                assert not sessions
                return
            assert response.status_code == 200, response.text
            assert bool(response.json().get("delivery_pending")) == (os.environ["DELIVERY_TEST"] == "timeout")
            assert other.post(verify_path, json={**payload, "challenge_id": "retry:" + "b"*32}).status_code == 400
            assert other.post(verify_path, json={**payload, "phone": "+8613800009999"}).status_code == 400
            assert client.post(verify_path, json={**payload, "code": "880999"}).json()["detail"]["code"] == "PHONE_CODE_INVALID"
            assert not sessions
            assert client.post(verify_path, json=payload).status_code == 200
            assert client.get("/api/me").json()["identity_verified"]
            assert other.post(verify_path, json=payload).status_code == 400
            assert len(sent) == 1
            return
        with patch.dict(os.environ, trial):
            payload = new_challenge()
        assert client.post(send_path, json={"phone": phone}).status_code == 429
        assert client.post(verify_path, json={**payload, "phone": "+8613800009999"}).status_code == 400
        assert client.post(verify_path, json={**payload, "code": "880999"}).status_code == 400
        assert not sessions

        with patch.dict(os.environ, trial):
            signed = client.post(verify_path, json=payload, headers={"st-auth-mode": "header"})
        assert signed.status_code == 200, signed.text
        assert signed.json() == {"status": "OK"}
        assert signed.headers.get("front-token") and not signed.headers.get("st-access-token")
        assert "sAccessToken=" in signed.headers["set-cookie"] and "sRefreshToken=" in signed.headers["set-cookie"]
        assert other.post(verify_path, json=payload).status_code == 400

        profile = client.get("/api/me")
        assert profile.status_code == 200, profile.text
        identity = profile.json()
        assert identity["id"] and identity["identity_verified"] and not identity["email_verified"]
        assert identity["email"] is None and identity["phone_masked"] == "138****1234"
        assert identity["username"].startswith("user_") and not identity["username_required"] and identity["credits"] == signup_bonus_amount()
        assert phone not in profile.text and "13800001234" not in profile.text
        center = client.get("/api/me/account")
        assert center.json()["user"]["identity_verified"] and "no-store" in center.headers["cache-control"]
        wallet = center.json()["wallet"]
        assert wallet["available"] == wallet["gift_available"] == signup_bonus_amount()
        assert wallet["paid_available"] == wallet["other_available"] == wallet["expired_credits"] == 0
        assert wallet["expirations"][0]["amount"] == signup_bonus_amount()
        assert other.get("/api/me/articles").status_code == 401
        mine = client.get("/api/me/articles")
        assert mine.status_code == 200 and "no-store" in mine.headers["cache-control"], mine.text
        assert mine.json()["counts"] == dict(all=0, formal=0, analysis=0, motion=0)
        for invalid in ("scope=paragraph", "scope=transcript", "page_size=51", "page=0"):
            assert client.get("/api/me/articles?" + invalid).status_code == 422
        assert client.put("/api/me/nickname", json={"nickname": "知识区笔记"}).status_code == 200
        assert client.put("/api/me/display-pref", json={"display_pref": "nickname"}).status_code == 200
        assert client.get("/api/me/account").json()["user"]["display_pref"] == "nickname"
        for action in ("password", "password/recover", "email-change", "email-change/confirm"):
            rejected = client.post(f"/api/me/security/{action}", json={"current_password": "unused"})
            assert rejected.status_code == 403 and rejected.json()["detail"]["code"] == "EMAIL_SIGNIN_REQUIRED"
        with get_db() as db:
            assert not db.execute("SELECT 1 FROM account_security_operations").fetchone()
            assert not db.execute("SELECT 1 FROM account_email_changes").fetchone()

        check_personal_charge(client, identity["credits"])

        # 已登录会话与发短信服务的可用性分离。
        provider.side_effect = None
        provider.return_value = False
        assert client.get("/api/me").json()["id"] == identity["id"]
        provider.side_effect = lambda: os.environ["BLIH_PHONE_AUTH_ENABLED"] == "true"

        grant = client.post("/api/me/extension-authorizations", json={}).json()["token"]
        auth_header = {"Authorization": "Bearer " + grant}
        for path in ("/api/me/articles", "/api/me/account"):
            assert other.get(path, headers=auth_header).status_code in (401, 403)
        assert other.get("/api/me", headers=auth_header).json()["id"] == identity["id"]
        with patch.dict(os.environ, trial):
            assert client.get("/api/me").json()["id"] == identity["id"]
            assert other.get("/api/me", headers=auth_header).json()["id"] == identity["id"]
            trial_file.write_text(phone_sms.phone_digest("13800009999"))
            assert not client.get("/api/me").json()["id"]
            assert other.get("/api/me", headers=auth_header).status_code == 401
            trial_file.write_text(phone_sms.phone_digest(phone))
        with patch.dict(os.environ, {"BLIH_PHONE_AUTH_ENABLED": "false"}):
            assert not client.get("/api/me").json()["id"]
            assert other.get("/api/me", headers=auth_header).status_code == 401
        assert client.post("/api/auth/signout", headers={"rid": "session"}).status_code == 200
        assert other.get("/api/me", headers=auth_header).status_code == 401
        assert not client.get("/api/me").json()["id"]

        with patch.dict(os.environ, trial):
            login_again = client.post(verify_path, json=new_challenge())
        assert login_again.status_code == 200, login_again.text
        assert client.get("/api/me").json()["id"] == identity["id"]
        with get_db() as db:
            legacy = db.execute("SELECT * FROM users WHERE auth_user_id=?", (email_user,)).fetchone()
            assert legacy["id"] != identity["id"] and legacy["credits"] == 77 and not legacy["phone_masked"]
            row = db.execute("SELECT * FROM users WHERE id=?", (identity["id"],)).fetchone()
            assert row["phone"] is None and phone not in str(row)
            assert db.execute("SELECT COUNT(*) AS n FROM ledger_entries WHERE user_id=? AND billing_key LIKE 'signup_bonus:%'",
                              (identity["id"],)).fetchone()["n"] == 1
            db.execute("UPDATE users SET banned=1 WHERE id=?", (identity["id"],))
        assert not client.get("/api/me").json()["id"]
        assert other.post(verify_path, json=new_challenge(other)).status_code == 403

        next_identity = "fixture-unexpected-recreation"
        users[next_identity] = user_info(next_identity, mobile=phone)
        assert other.post(verify_path, json=new_challenge(other)).status_code == 403
        with get_db() as db:
            assert not db.execute("SELECT 1 FROM users WHERE auth_user_id=?", (next_identity,)).fetchone()

        with patch.dict(os.environ, {"BLIH_PHONE_AUTH_ENABLED": "false"}):
            email_login = other.post("/api/auth/signin", headers={"rid": "emailpassword", "st-auth-mode": "cookie"},
                                     json={"formFields": [{"id": "email", "value": "legacy"},
                                                          {"id": "password", "value": "synthetic-password"}]})
            assert email_login.status_code == 200 and email_login.json()["status"] == "OK", email_login.text
            profile = other.get("/api/me").json()
            assert profile["id"] == legacy["id"] and profile["username"] == legacy["username"], (
                profile, legacy["id"], legacy["username"], sorted(other.cookies.keys()),
            )
            assert profile["email_verified"] and profile["identity_verified"] and profile["phone_masked"] is None
            assert profile["credits"] == 77 + signup_bonus_amount()


if __name__ == "__main__":
    exercise()
