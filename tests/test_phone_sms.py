"""短信开关、真实 SDK 网络边界、限速和预算。禁止访问供应商。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
import pytest

from app.services import phone_sms as sms

PHONE = "+8613900000012"


@pytest.fixture()
def config(tmp_path, monkeypatch):
    for k in ("BLIH_PHONE_HMAC_KEY_FILE", "BLIH_PNVS_ACCESS_KEY_ID_FILE", "BLIH_PNVS_ACCESS_KEY_SECRET_FILE"):
        f = tmp_path / k
        f.write_text("isolated-" + k * 3)
        f.chmod(0o600)
        monkeypatch.setenv(k, str(f))
    monkeypatch.setenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "true")
    monkeypatch.setenv("BLIH_PHONE_AUTH_ENABLED", "true")
    monkeypatch.setenv("BLIH_PNVS_SIGN_NAME", "测试签名")
    monkeypatch.setenv("BLIH_PNVS_TEMPLATE_CODE", "100001")
    monkeypatch.setenv("BLIH_PHONE_SMS_DAILY_LIMIT", "100")
    return tmp_path


def test_trial_service_status(config, monkeypatch):
    from app.services.mature_auth import account_service_status
    monkeypatch.setenv("BLIH_PUBLIC_ACCOUNTS_ENABLED", "phone_trial")
    monkeypatch.setenv("BLIH_SUPERTOKENS_CONNECTION_URI", "https://core.invalid")
    file = config / "trial"
    monkeypatch.setenv("BLIH_PHONE_TRIAL_HASH_FILE", str(file))
    assert not asyncio.run(account_service_status())["public_accounts_enabled"]
    file.touch(mode=0o600)
    file.write_text(sms.phone_digest(PHONE))
    with patch("httpx.AsyncClient.get", return_value=SimpleNamespace(status_code=200, text="Hello\n")):
        status = asyncio.run(account_service_status())
        assert status["phone_available"] and status["phone_trial"]
        assert not any(status[k] for k in ("email_available", "registration_available", "login_available"))
        assert PHONE not in str(status) and file.read_text() not in str(status)
        file.chmod(0o644)
        assert not asyncio.run(account_service_status())["phone_available"]


def test_off_and_key_isolation(config, monkeypatch):
    assert sms._settings()
    hashed = sms.phone_digest(PHONE)
    assert hashed == sms.phone_digest(PHONE[3:])
    assert hashed != sms.phone_digest("13900000013")
    for name in ("BLIH_PUBLIC_ACCOUNTS_ENABLED", "BLIH_PHONE_AUTH_ENABLED", "BLIH_PNVS_SIGN_NAME",
                 "BLIH_PNVS_TEMPLATE_CODE", "BLIH_PHONE_SMS_DAILY_LIMIT"):
        with monkeypatch.context() as m:
            m.setenv(name, "")
            assert not sms.enabled()
    (config / "BLIH_PNVS_ACCESS_KEY_SECRET_FILE").chmod(0o644)
    assert not sms.enabled() and sms.phone_digest(PHONE) == hashed
    (config / "BLIH_PHONE_HMAC_KEY_FILE").unlink()
    with pytest.raises(HTTPException) as e:
        sms.phone_digest(PHONE)
    assert e.value.status_code == 503


def test_limits(config, monkeypatch):
    import sqlite3
    from app.core import database
    # 只替换短信模块的数据库句柄，避免整个测试进程切换业务库。
    from contextlib import contextmanager
    @contextmanager
    def connect():
        db = sqlite3.connect(config / "limits.db")
        try:
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            db.close()
    with connect() as db:
        db.executescript(database.SCHEMA)
    monkeypatch.setattr(sms, "get_db", connect)
    def req(host):
        return SimpleNamespace(client=SimpleNamespace(host=host))
    def send(i):
        try:
            sms.limit_attempt(req(f"192.0.2.{i}"), PHONE, "send")
            return True
        except HTTPException as err:
            assert err.status_code == 429 and int(err.headers["Retry-After"]) > 0
            return False
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert sum(pool.map(send, range(6))) == 1
    monkeypatch.setenv("BLIH_PHONE_SMS_DAILY_LIMIT", "1")
    with pytest.raises(HTTPException) as e:
        sms.limit_attempt(req("192.0.2.33"), "13900000077", "send")
    assert e.value.status_code == 429
    for _ in range(10):
        sms.limit_attempt(req("192.0.2.1"), PHONE, "verify")
    with pytest.raises(HTTPException) as e:
        sms.limit_attempt(req("192.0.2.22"), PHONE, "verify")
    assert e.value.status_code == 429
    with connect() as db:
        attempts = list(db.execute("SELECT * FROM phone_auth_attempts"))
        data = str([tuple(row) for row in attempts])
        assert len(attempts) == 11 and PHONE[3:] not in data and "192.0.2." not in data
        db.execute("UPDATE phone_auth_attempts SET tried_at=tried_at-86401")
    assert send(3)
    assert sms._source(req("2001:db8::1")) == sms._source(req("2001:db8::2"))
    assert sms._source(req("::ffff:192.0.2.1")) == sms._source(req("192.0.2.1"))


def test_actual_pnvs_sdk_without_transmission(config):
    pytest.importorskip("alibabacloud_dypnsapi20170525.client")
    from darabonba.core import DaraCore
    assert sms.enabled()
    async def exercise():
        with patch.object(DaraCore, "async_do_action") as transport:
            transport.return_value = SimpleNamespace(status_code=200, headers={},
                body=b'{"Code":"OK","Success":true,"Model":{"BizId":"demo"}}')
            await sms.send_code(PHONE, "012345", 300)
            request = transport.await_args.args[0]
            assert request.method == "POST" and request.headers["host"] == "dypnsapi.aliyuncs.com"
            assert request.headers["x-acs-action"] == "SendSmsVerifyCode"
            assert request.query["PhoneNumber"] == PHONE[3:]
            assert json.loads(request.query["TemplateParam"]) == {"code":"012345", "min":"5"}
            assert str(request.query["AutoRetry"]) == "0" and transport.await_count == 1
            transport.return_value.body = b'{"Code":"DENIED","Success":false}'
            with pytest.raises(HTTPException) as e:
                await sms.send_code(PHONE, "012345", 300)
            assert e.value.status_code == 503
            transport.side_effect = RuntimeError("private request " + PHONE)
            with pytest.raises(HTTPException) as e:
                await sms.send_code(PHONE, "012345", 300)
            assert PHONE not in str(e.value.detail) and transport.await_count == 3
            from darabonba.exceptions import RetryError
            for cause in (TimeoutError(), RetryError("private " + PHONE)):
                transport.side_effect = cause
                with pytest.raises(HTTPException) as e:
                    await sms.send_code(PHONE, "012345", 300)
                assert e.value.status_code == 504 and PHONE not in str(e.value.detail)
            assert transport.await_count == 5
    asyncio.run(exercise())
