#!/usr/bin/env python3
"""服务令牌 job 持有凭证的隔离验收；不启动 worker、不调用 MiMo。"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.core import database


def password_hash(password: str) -> str:
    salt = bytes.fromhex("00" * 16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    return f"{salt.hex()}:{digest.hex()}"


old_db_path = database.DB_PATH
try:
    with tempfile.TemporaryDirectory() as directory:
        database.DB_PATH = Path(directory) / "service-job-access.db"
        database.init_db()
        with database.get_db() as db:
            admin_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES(?,?,'admin')",
                ("admin", password_hash("admin")),
            ).lastrowid
            owner_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES(?,?,'user')",
                ("owner", password_hash("owner")),
            ).lastrowid
            db.execute("INSERT INTO sessions(token,user_id) VALUES('admin-session',?)", (admin_id,))
            db.execute("INSERT INTO sessions(token,user_id) VALUES('owner-session',?)", (owner_id,))

        from app.main import create_app
        from app.services import jobs

        from fixture_account import account_test_client
        client = account_test_client(create_app)
        service_identity = {"user": None, "service_token_request": True}

        # 模拟已经通过本机 X-Service-Token 放行的创建请求：只有创建响应取得本 job 凭证。
        service_job = jobs.create_job(
            "service-token-test", target_bvid="BV-SERVICE-ONE", identity=service_identity,
        )
        response = jobs.job_creation_response(service_job, status="queued")
        service_token = response.get("job_access_token")
        assert response["job_id"] == service_job and service_token and len(service_token) >= 32, response
        assert jobs.take_anonymous_job_access_token(service_job) is None  # 一次性，不能二次取回

        other_job = jobs.create_job(
            "service-token-test", target_bvid="BV-SERVICE-TWO", identity=service_identity,
        )
        other_token = jobs.job_creation_response(other_job, status="queued")["job_access_token"]
        with database.get_db() as db:
            row = db.execute("SELECT access_token_hash FROM jobs WHERE id=?", (service_job,)).fetchone()
            assert row["access_token_hash"] and service_token not in row["access_token_hash"]

        # 无凭证、错误凭证、别的 job 凭证和服务令牌本身都不能枚举/读取该 job。
        job_url = f"/api/jobs/{service_job}"
        assert client.get(job_url).status_code == 404
        assert client.get(job_url, headers={"X-Job-Access-Token": "wrong"}).status_code == 404
        assert client.get(job_url, headers={"X-Job-Access-Token": other_token}).status_code == 404
        assert client.get(job_url, headers={"X-Service-Token": "not-a-reader"}).status_code == 404
        assert client.get(job_url, headers={"X-Job-Access-Token": service_token}).status_code == 200

        # 既有管理员/所属用户读取路径保持原样。
        owner_job = jobs.create_job(
            "owner-test", target_bvid="BV-OWNER", user_id=owner_id,
            identity={"user": {"id": owner_id, "role": "user"}, "service_token_request": False},
        )
        assert client.get(f"/api/jobs/{owner_job}", headers={"Authorization": "Bearer owner-session"}).status_code == 200
        assert client.get(job_url, headers={"Authorization": "Bearer admin-session"}).status_code == 200
        print("service job access isolation PASS: one-time token, per-job isolation, owner/admin preserved")
finally:
    database.DB_PATH = old_db_path
