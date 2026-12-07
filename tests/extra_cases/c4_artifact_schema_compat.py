#!/usr/bin/env python3
"""C4 账本附件兼容旧表：缺 source_job_id 不得打断前向链。"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.api.routes_analysis import analysis  # noqa: E402
from app.core.database import dict_factory  # noqa: E402


@contextmanager
def _db_at(path: Path):
    conn = sqlite3.connect(path)
    conn.row_factory = dict_factory
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _relations(items: list[dict[str, str]]) -> dict[str, str]:
    return {str(item["artifact_kind"]): str(item["relation"]) for item in items}


def main() -> int:
    original_get_db = analysis.get_db
    with tempfile.TemporaryDirectory(prefix="c4-artifact-schema-") as directory:
        path = Path(directory) / "legacy.db"
        with _db_at(path) as db:
            # 模拟未跑 C1 增量迁移的旧/简化夹具：四类表都没有 source_job_id。
            db.executescript("""
                CREATE TABLE summaries (id INTEGER PRIMARY KEY, video_id INTEGER, summary_type TEXT);
                CREATE TABLE video_classifications (id INTEGER PRIMARY KEY, video_id INTEGER, is_current INTEGER);
                CREATE TABLE knowledge_points (id INTEGER PRIMARY KEY, video_id INTEGER, origin TEXT, status TEXT);
                CREATE TABLE analyses (id INTEGER PRIMARY KEY, video_id INTEGER, is_official INTEGER, content_json TEXT);
                INSERT INTO summaries VALUES (1, 7, 'formal');
                INSERT INTO video_classifications VALUES (2, 7, 1);
                INSERT INTO knowledge_points VALUES (3, 7, 'auto', 'active');
                INSERT INTO knowledge_points VALUES (4, 7, 'auto_v2', 'active');
                INSERT INTO analyses VALUES (5, 7, 1, '{"structure":{"status":"completed"}}');
            """)

        analysis.get_db = lambda: _db_at(path)
        try:
            # 没有归属列就没有候选可见性可放宽的空间；账本只能保守标为 reused。
            assert set(_relations(analysis._c4_stage_artifacts(7, "job-own", "standardize")).values()) == {"reused"}
            assert set(_relations(analysis._c4_stage_artifacts(7, "job-own", "typed")).values()) == {"reused"}

            with _db_at(path) as db:
                for table in ("summaries", "video_classifications", "knowledge_points", "analyses"):
                    db.execute(f"ALTER TABLE {table} ADD COLUMN source_job_id TEXT")
                db.execute("UPDATE summaries SET source_job_id='job-own' WHERE id=1")
                db.execute("UPDATE video_classifications SET source_job_id='job-old' WHERE id=2")
                db.execute("UPDATE knowledge_points SET source_job_id='job-own' WHERE id=3")
                db.execute("UPDATE knowledge_points SET source_job_id='job-old' WHERE id=4")
                db.execute("UPDATE analyses SET source_job_id='job-own' WHERE id=5")

            # 有列时仍精确区分本 job produced 与历史 reused，不能把候选隔离放宽。
            assert _relations(analysis._c4_stage_artifacts(7, "job-own", "standardize")) == {
                "formal_summary": "produced", "classification": "reused",
            }
            assert _relations(analysis._c4_stage_artifacts(7, "job-own", "typed")) == {
                "typed_analysis": "produced", "components": "produced",
            }
        finally:
            analysis.get_db = original_get_db
    print("PASS C4 artifact schema compatibility: absent=conservative-reused present=precise")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
