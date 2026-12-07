#!/usr/bin/env python3
"""L7 联合验收：入口建单 → worker 真实失败/取消/封禁终态 → 账本。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

import app.core.database as database  # noqa: E402
from app.services import jobs  # noqa: E402


def must(value: bool, label: str) -> None:
    if not value:
        raise AssertionError(label)
    print("[PASS]", label)


def hold(db, key: str) -> str:
    row = db.execute("SELECT status FROM ledger_holds WHERE billing_key=?", (key,)).fetchone()
    return str((row or {}).get("status") or "")


def run(job_id: str, worker: str = "l7-test-worker") -> None:
    claimed = jobs.claim_next_jobs(worker, limit=1)
    assert claimed and claimed[0]["id"] == job_id
    jobs.execute_job(job_id, worker_id=worker)


def main() -> None:
    os.environ["BLIH_PHASE1_PRICES_JSON"] = '{"pricing_version":"test-only","A":8,"B":22,"MOTION":10}'
    with tempfile.TemporaryDirectory(prefix="biliup-l7-lifecycle-") as folder:
        database.DB_PATH = Path(folder) / "app.db"
        database.DATA_DIR = Path(folder)
        database.init_db()
        jobs.ensure_jobs_columns()
        with database.get_db() as db:
            db.execute("INSERT INTO users (credits) VALUES (100)")
            video = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BV-L7-fixture','隔离材料','https://example.invalid')").lastrowid

        @jobs.register_handler("l7-test-fails")
        def fail(_job_id, _params):
            raise RuntimeError("故意失败")

        failed_id = jobs.create_job("l7-test-fails", user_id=1, billing_segments=["B"], billing_duration_seconds=10)
        run(failed_id)
        with database.get_db() as db:
            must(hold(db, f"{failed_id}:B") == "released", "真实 worker 失败路径释放 B 预占")
            must(db.execute("SELECT credits FROM users WHERE id=1").fetchone()["credits"] == 100, "失败任务余额完整返还")

        cancelled_id = jobs.create_job("l7-test-fails", user_id=1, billing_segments=["A"], billing_duration_seconds=10)
        jobs.cancel_queued_jobs_for_user(1, "测试取消")
        with database.get_db() as db:
            must(hold(db, f"{cancelled_id}:A") == "released", "真实取消路径释放 A 预占")

        banned_id = jobs.create_job("l7-test-fails", user_id=1, billing_segments=["B"], billing_duration_seconds=10)
        with database.get_db() as db:
            db.execute("UPDATE users SET banned=1 WHERE id=1")
        run(banned_id)
        with database.get_db() as db:
            must(hold(db, f"{banned_id}:B") == "released", "真实封禁路径释放预占")
            db.execute("UPDATE users SET banned=0 WHERE id=1")

        @jobs.register_handler("l7-test-a-then-b-fails")
        def a_then_b_fails(job_id, _params):
            jobs.update_job(job_id, video_id=video)
            with database.get_db() as db:
                db.execute("INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,publication_status,source_job_id) VALUES(?, 'formal','隔离总结',0,'candidate',?)", (video,job_id))
                db.execute("INSERT INTO video_classifications(video_id,knowledge_status,is_current,publication_status,source_job_id,source) VALUES(?, 'non_knowledge',0,'candidate',?,'mechanical_mapping')", (video,job_id))
            jobs.settle_job_segment(job_id, "A")
            raise RuntimeError("B 故意失败")

        split_id = jobs.create_job("l7-test-a-then-b-fails", user_id=1, params={"video_id": video}, billing_segments=["A", "B"], billing_duration_seconds=10)
        run(split_id)
        with database.get_db() as db:
            must(hold(db, f"{split_id}:A") == "settled" and hold(db, f"{split_id}:B") == "released", "A 成功 B 失败仅保留 A 结算")
            must(db.execute("SELECT credits FROM users WHERE id=1").fetchone()["credits"] == 92, "完整链 30 点中 B 失败后只扣 A 的 8 点")

        unknown_duration_id = jobs.create_job(
            "l7-test-fails", user_id=1, billing_segments=["A"], billing_duration_seconds=None,
        )
        with database.get_db() as db:
            row = db.execute("SELECT amount, status, price_snapshot_json FROM ledger_holds WHERE job_id=?", (unknown_duration_id,)).fetchone()
            must(row["amount"] == 8 and row["status"] == "reserved", "未知时长仍按明确配置预占")
            must('"duration_seconds":null' in row["price_snapshot_json"], "保留未知时长")
        jobs.cancel_queued_jobs_for_user(1, "清理隔离任务")
    print("L7 job lifecycle acceptance: PASS")


if __name__ == "__main__":
    main()
