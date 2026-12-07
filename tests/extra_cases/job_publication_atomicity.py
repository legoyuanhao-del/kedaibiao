#!/usr/bin/env python3
"""C1：候选发布与 jobs.succeeded 必须是同一 SQLite 事务。"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from app.core import database


def _candidate(db, job_id: str, video_id: int) -> None:
    db.execute(
        """
        INSERT INTO summaries
        (video_id, summary_type, content_markdown, source_job_id, publication_status)
        VALUES (?, 'formal', '本 job 候选', ?, 'candidate')
        """,
        (video_id, job_id),
    )


old_db = database.DB_PATH
try:
    with tempfile.TemporaryDirectory() as directory:
        database.DB_PATH = Path(directory) / "publication-atomicity.db"
        database.init_db()
        # jobs 的持久队列列由应用启动迁移补齐，和真实 worker 使用同一路径。
        from app.main import create_app
        create_app()
        from app.services import jobs

        with database.get_db() as db:
            user_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES ('atomic','x','user')"
            ).lastrowid
            video_id = db.execute(
                "INSERT INTO videos(bvid,url,title,page_number,imported_by) "
                "VALUES ('BVATOMIC','https://x','atomic',1,?)",
                (user_id,),
            ).lastrowid

        job_id = jobs.create_job(
            "atomic-publication-test",
            target_bvid="BVATOMIC::p1",
            user_id=user_id,
            identity={"user": {"id": user_id}, "service_token_request": False},
        )
        with database.get_db() as db:
            db.execute(
                "UPDATE jobs SET status='running',worker_id='atomic-worker',"
                "lease_until='2099-01-01 00:00:00' WHERE id=?",
                (job_id,),
            )
            _candidate(db, job_id, video_id)
            # 精确模拟旧实现的崩溃窗口：候选发布 SQL 已执行后，最终把 jobs
            # 写为 succeeded 的 SQL 被进程/存储层中断。触发器会中止整笔事务。
            db.execute(
                """
                CREATE TRIGGER abort_succeeded_for_atomicity
                BEFORE UPDATE OF status ON jobs
                WHEN NEW.id = '%s' AND NEW.status = 'succeeded'
                BEGIN SELECT RAISE(ABORT, 'forced final-status interruption'); END
                """ % job_id.replace("'", "''")
            )

        active = jobs._ACTIVE_JOB_OWNER.set((job_id, "atomic-worker"))
        try:
            try:
                jobs._finalize_successful_job(job_id, {"video_id": video_id})
            except sqlite3.DatabaseError as exc:
                assert "forced final-status interruption" in str(exc), exc
            else:
                raise AssertionError("最终状态写入被中断时不应提交发布")
        finally:
            jobs._ACTIVE_JOB_OWNER.reset(active)

        with database.get_db() as db:
            interrupted_job = db.execute(
                "SELECT status FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            interrupted_summary = db.execute(
                "SELECT is_official,publication_status FROM summaries WHERE source_job_id=?",
                (job_id,),
            ).fetchone()
            db.execute("DROP TRIGGER abort_succeeded_for_atomicity")
        assert interrupted_job == {"status": "running"}, interrupted_job
        assert interrupted_summary == {"is_official": 0, "publication_status": "candidate"}, interrupted_summary

        # 移除故障后，同一个 running job 的发布和 succeeded 同时落盘；恢复
        # worker 因而不会把已经公开的链重新当作 running 执行。
        active = jobs._ACTIVE_JOB_OWNER.set((job_id, "atomic-worker"))
        try:
            jobs._finalize_successful_job(job_id, {"video_id": video_id})
        finally:
            jobs._ACTIVE_JOB_OWNER.reset(active)
        with database.get_db() as db:
            final_job = db.execute("SELECT status,worker_id,lease_until FROM jobs WHERE id=?", (job_id,)).fetchone()
            final_summary = db.execute(
                "SELECT is_official,publication_status FROM summaries WHERE source_job_id=?",
                (job_id,),
            ).fetchone()
        assert final_job == {"status": "succeeded", "worker_id": None, "lease_until": None}, final_job
        assert final_summary == {"is_official": 1, "publication_status": "published"}, final_summary
        print("JOB PUBLICATION ATOMICITY PASS")
finally:
    database.DB_PATH = old_db
