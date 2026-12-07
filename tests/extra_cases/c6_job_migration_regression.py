#!/usr/bin/env python3
"""C6 jobs 表旧库兼容验收：启动升级、重复幂等和已验证账号真实 HTTP 入队。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import tempfile
import os
from pathlib import Path

import httpx
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

REPORT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])

from app.core import database  # noqa: E402


REQUIRED_COLUMNS = {
    "target_bvid", "exclusion_group", "user_id", "stage", "stage_label", "progress",
    "logs_json", "started_at", "access_token_hash", "payload_json", "worker_id",
    "lease_until", "attempts", "billing_key", "billing_segment",
    "billing_duration_seconds", "billing_plan_json",
}


def metadata(bvid: str) -> dict:
    return {
        "bvid": bvid,
        "title": "旧 jobs 表升级验收视频",
        "desc": "验证登录账号异步入队不依赖额外 Web 启动补列",
        "aid": 7001,
        "cid": 7002,
        "pubdate": 1700000000,
        "duration": 120,
        "tags": ["知识"],
        "owner": {"mid": "c6-migration-owner", "name": "C6 迁移验收", "face": ""},
    }


async def post(app: FastAPI, path: str, payload: dict) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


def legacy_jobs_schema(path: Path) -> None:
    """模拟 C6 前的 jobs 表：保留足够旧列，但刻意不含队列/账本新列。"""
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE jobs (
              id TEXT PRIMARY KEY,
              kind TEXT NOT NULL,
              status TEXT NOT NULL,
              video_id INTEGER,
              result_json TEXT,
              error TEXT,
              created_at TEXT DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def columns(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {str(row[1]) for row in conn.execute("PRAGMA table_info(jobs)")}


def main() -> None:
    old_path = database.DB_PATH
    old_data_dir = database.DATA_DIR
    outcomes: list[str] = []
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="biliup-c6-job-migration-") as folder:
        root = Path(folder)
        db_path = root / "legacy-jobs.db"
        legacy_jobs_schema(db_path)
        database.DB_PATH = db_path
        database.DATA_DIR = root
        try:
            # 只有正式启动迁移；不调用 create_app()/worker，也不手工 ALTER。
            database.init_db()
            first_columns = columns(db_path)
            assert REQUIRED_COLUMNS <= first_columns, sorted(REQUIRED_COLUMNS - first_columns)
            outcomes.append("旧 jobs 表首次 init_db 补齐队列与账本列")

            # 重复启动必须是低成本幂等迁移，结构不漂移，也不需要再补列。
            database.init_db()
            second_columns = columns(db_path)
            assert second_columns == first_columns
            outcomes.append("旧 jobs 表第二次 init_db 幂等，列集合不变")

            # 登录账号通过真实 HTTP 路由写完整队列和 billing 可空字段。
            from app.api import shared
            from app.api.routes_video import upload

            with database.get_db() as db:
                user_id = db.execute(
                    "INSERT INTO users (email, username, email_verified) VALUES ('c6@example.invalid','c6fixture',1)"
                ).lastrowid
            app = FastAPI()

            @app.middleware("http")
            async def isolated_session(request, call_next):
                shared._set_request_user({"id": user_id})
                return await call_next(request)

            app.include_router(upload.router)
            response = asyncio.run(post(app, "/videos/save-async", {
                "bvid": "BV1C6MIGRAT1",
                "page_number": 1,
                "metadata": metadata("BV1C6MIGRAT1"),
                "subtitle_text": "旧库升级后的登录账号字幕",
                "subtitle_segments": [{"from": 0, "content": "旧库升级后的登录账号字幕"}],
            }))
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["status"] == "queued" and "job_access_token" not in body
            with database.get_db() as db:
                job = db.execute(
                    "SELECT payload_json, access_token_hash, attempts, billing_key, user_id FROM jobs WHERE id=?",
                    (body["job_id"],),
                ).fetchone()
            assert job and job["payload_json"] and job["access_token_hash"] is None and job["attempts"] == 0 and job["user_id"] == user_id
            assert job["billing_key"] is None
            outcomes.append("已验证账号 /videos/save-async 在升级旧库后真实入队")

            result = {"ok": True, "database": "legacy jobs schema", "cases": outcomes}
            (REPORT_DIR / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            (REPORT_DIR / "failed_cases.txt").write_text("", encoding="utf-8")
            (REPORT_DIR / "README.md").write_text(
                "# C6 jobs 旧库迁移回归\n\n"
                "运行：`PYTHONPATH=server .venv/bin/python scripts/c6_job_migration_regression.py`。\n\n"
                "构造 C6 前的 `jobs` 表，不经 `create_app()` 或 worker 的额外补列，"
                "只调用 `init_db()`；验收首次补列、二次幂等和已验证账号 HTTP 入队。\n",
                encoding="utf-8",
            )
            print(json.dumps(result, ensure_ascii=False))
        finally:
            database.DB_PATH = old_path
            database.DATA_DIR = old_data_dir


if __name__ == "__main__":
    main()
