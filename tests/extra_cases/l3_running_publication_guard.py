#!/usr/bin/env python3
"""L3：官方 handler 已开始后才封禁，事务不得发布正式产物。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from app.core import database


old_db = database.DB_PATH
try:
    with tempfile.TemporaryDirectory() as directory:
        database.DB_PATH = Path(directory) / "l3-running.db"
        database.init_db()
        # 与实际服务启动一致，补齐任务队列表的兼容列迁移。
        from app.main import create_app
        create_app()
        from app.services import jobs
        from app.services import library

        with database.get_db() as db:
            user_id = db.execute(
                "INSERT INTO users(phone,password_hash,role) VALUES ('l3-running','x','user')"
            ).lastrowid
            video_id = db.execute(
                "INSERT INTO videos(bvid,url,title,page_number,imported_by) VALUES ('BVL3RUN','https://example.invalid/l3','原视频',1,?)",
                (user_id,),
            ).lastrowid
            other_page_id = db.execute(
                "INSERT INTO videos(bvid,url,title,page_number,imported_by) VALUES ('BVL3RUN','https://example.invalid/l3p2','另一页',2,?)",
                (user_id,),
            ).lastrowid
        # 与 job 同秒的既有结果（含同 BVID 另一页）必须不受影响。
        library.save_summary(video_id, "quick", "mimo", "mimo-v2.5", "旧页一", created_by=user_id, is_official=True)
        library.save_summary(other_page_id, "quick", "mimo", "mimo-v2.5", "旧页二", created_by=user_id, is_official=True)

        # 使用 official group 的真实 worker 路径；handler 先开始，再模拟管理员封禁，
        # 最后尝试落一条正式 summary。get_db 的提交闸门应使它整体回滚。
        @jobs.register_handler("generate_formal_summary")
        def official_handler(job_id: str, params: dict):
            # 第一阶段已经提交了官方总结；随后整条 job 尚未结束时才发生封禁。
            library.save_summary(video_id, "formal", "mimo", "mimo-v2.5", "阶段一候选", created_by=user_id, is_official=True)
            # 模拟另一条管理员请求：账号管理写入不应受当前 worker 的产物闸门影响。
            with jobs.suspend_active_job_publication_guard():
                with database.get_db() as db:
                    db.execute("UPDATE users SET banned=1 WHERE id=?", (user_id,))
            library.save_analysis(video_id, "science_explanation", "mimo", "mimo-v2.5", "阶段二不得发布", created_by=user_id, is_official=True)
            return {"video_id": video_id}

        job_id = jobs.create_job(
            "generate_formal_summary", target_bvid="BVL3RUN::p1", user_id=user_id,
            identity={"user": {"id": user_id, "role": "user"}, "service_token_request": False},
        )
        with database.get_db() as db:
            db.execute("UPDATE jobs SET status='running', worker_id='l3-test', lease_until='2099-01-01 00:00:00' WHERE id=?", (job_id,))
        jobs.execute_job(job_id, worker_id="l3-test")
        with database.get_db() as db:
            job = db.execute("SELECT status, result_json FROM jobs WHERE id=?", (job_id,)).fetchone()
            count = db.execute("SELECT COUNT(*) AS c FROM summaries WHERE video_id=? AND summary_type='formal' AND is_official=1", (video_id,)).fetchone()["c"]
            analyses = db.execute("SELECT COUNT(*) AS c FROM analyses WHERE video_id=? AND is_official=1", (video_id,)).fetchone()["c"]
            old_page_one = db.execute("SELECT COUNT(*) AS c FROM summaries WHERE video_id=? AND summary_type='quick' AND is_official=1", (video_id,)).fetchone()["c"]
            old_page_two = db.execute("SELECT COUNT(*) AS c FROM summaries WHERE video_id=? AND summary_type='quick' AND is_official=1", (other_page_id,)).fetchone()["c"]
        assert job["status"] == "cancelled", job
        assert count == 0, count
        assert analyses == 0, analyses
        assert old_page_one == 1 and old_page_two == 1, (old_page_one, old_page_two)
        print("L3 running official publication guard PASS")
finally:
    database.DB_PATH = old_db
