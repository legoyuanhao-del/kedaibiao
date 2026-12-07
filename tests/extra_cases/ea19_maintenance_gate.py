#!/usr/bin/env python3
"""EA-19：维护闸门 HTTP + 持久队列 worker 隔离验收。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.core import database


old_db_path = database.DB_PATH
old_state_path = os.environ.get("BILIUP_MAINTENANCE_STATE_FILE")
old_token = os.environ.get("BILI_MAINTENANCE_TOKEN")

try:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        database.DB_PATH = root / "app.db"
        os.environ["BILIUP_MAINTENANCE_STATE_FILE"] = str(root / "shared" / "maintenance.json")
        os.environ["BILI_MAINTENANCE_TOKEN"] = "ea19-test-maintenance-token"
        database.init_db()

        from app.main import create_app
        from app.services import jobs, maintenance

        with database.get_db() as db:
            admin_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES('ea19-admin','x','admin')"
            ).lastrowid
            user_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES('ea19-user','x','user')"
            ).lastrowid
            db.execute("INSERT INTO sessions(user_id,token) VALUES(?, 'ea19-admin-session')", (admin_id,))
            db.execute("INSERT INTO sessions(user_id,token) VALUES(?, 'ea19-user-session')", (user_id,))

        completed: list[str] = []

        @jobs.register_handler("ea19_existing_write")
        def _existing_write(job_id: str, _params: dict) -> dict:
            completed.append(job_id)
            return {"status": "completed"}

        # 测试专用 kind 不走官方 Mimo 严格上下文，仍属于写任务统计口径。
        jobs._NON_EXCLUSIVE_KINDS.add("ea19_existing_write")
        existing_job = jobs.create_job("ea19_existing_write", target_bvid="BV-EA19")

        from fixture_account import account_test_client
        client = account_test_client(create_app)
        maintenance_headers = {"X-Maintenance-Token": "ea19-test-maintenance-token"}

        # 未配/空/错误 token 必须被全局认证挡住，正确 token 可以到维护路由。
        os.environ.pop("BILI_MAINTENANCE_TOKEN")
        assert client.get("/api/admin/maintenance", headers=maintenance_headers).status_code == 401
        os.environ["BILI_MAINTENANCE_TOKEN"] = "ea19-test-maintenance-token"
        assert client.get("/api/admin/maintenance").status_code == 401
        # 即使浏览器里是 admin，也不能替代部署维护令牌。
        assert client.get(
            "/api/admin/maintenance", headers={"Authorization": "Bearer ea19-admin-session"}
        ).status_code == 401
        assert client.get("/api/admin/maintenance", headers={"X-Maintenance-Token": ""}).status_code == 401
        assert client.get("/api/admin/maintenance", headers={"X-Maintenance-Token": "wrong"}).status_code == 401
        before = client.get("/api/admin/maintenance", headers=maintenance_headers)
        assert before.status_code == 200 and before.json()["enabled"] is False, before.text
        assert before.json()["active_write_jobs"] == 1, before.text

        enabled = client.post(
            "/api/admin/maintenance",
            headers=maintenance_headers,
            json={"enabled": True, "reason": "release:ea19-isolated"},
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["enabled"] is True
        assert enabled.json()["active_write_jobs"] == 1
        assert maintenance.get_maintenance_state()["reason"] == "release:ea19-isolated"

        # 公开 GET/HEAD 与 OPTIONS 不受影响；匿名、登录用户的四种业务写方法
        # 都在认证/路由前统一得到 503，避免登录、偏好、J21 审核等同步写漏网。
        assert client.get("/api/health").status_code == 200
        assert client.head("/api/health").status_code == 200
        assert client.options("/api/comparisons").status_code != 503
        anonymous_post = client.post("/api/comparisons", json={"type": "pk", "point_ids": []})
        assert anonymous_post.status_code == 503 and anonymous_post.headers.get("Retry-After") == "60", anonymous_post.text
        blocked = client.post(
            "/api/comparisons",
            headers={"Authorization": "Bearer ea19-user-session"},
            json={"type": "pk", "point_ids": []},
        )
        assert blocked.status_code == 503 and "维护" in blocked.json()["detail"], blocked.text
        for method in ("put", "patch", "delete"):
            response = client.request(
                method.upper(),
                "/api/me/display-pref",
                headers={"Authorization": "Bearer ea19-user-session"},
                json={"display_pref": "register"},
            )
            assert response.status_code == 503 and response.headers.get("Retry-After") == "60", response.text

        # 闸门不影响此前已入队任务：独立 worker 仍可认领、执行并正常收尾。
        claimed = jobs.claim_next_jobs("ea19-worker", limit=1)
        assert [row["id"] for row in claimed] == [existing_job], claimed
        jobs.execute_job(existing_job, worker_id="ea19-worker")
        finished = jobs.get_job(existing_job)
        assert completed == [existing_job] and finished and finished["status"] == "succeeded", finished
        assert client.get("/api/admin/maintenance", headers=maintenance_headers).json()["active_write_jobs"] == 0

        disabled = client.post(
            "/api/admin/maintenance",
            headers=maintenance_headers,
            json={"enabled": False, "reason": "release:ea19-complete"},
        )
        assert disabled.status_code == 200 and disabled.json()["enabled"] is False, disabled.text
        resumed = jobs.create_job("ea19_existing_write", target_bvid="BV-EA19-RESUMED")
        assert resumed and resumed != existing_job

        print("EA-19 maintenance gate PASS")
finally:
    database.DB_PATH = old_db_path
    if old_state_path is None:
        os.environ.pop("BILIUP_MAINTENANCE_STATE_FILE", None)
    else:
        os.environ["BILIUP_MAINTENANCE_STATE_FILE"] = old_state_path
    if old_token is None:
        os.environ.pop("BILI_MAINTENANCE_TOKEN", None)
    else:
        os.environ["BILI_MAINTENANCE_TOKEN"] = old_token
