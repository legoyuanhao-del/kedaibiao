#!/usr/bin/env python3
"""C4 阶段账本离线验收；不联网、不启动服务、不读取真实生产数据。"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.services import llm_meter  # noqa: E402


def _record(task: str, *, status: str = "ok", retry: bool = False, fallback: bool = False) -> None:
    llm_meter.record_call(
        ts_start="2026-09-09T00:00:00.000",
        ts_end="2026-09-09T00:00:00.010",
        duration_ms=10,
        task=task,
        provider="mimo",
        model="mimo-v2.5",
        prompt=f"fake prompt {task}",
        output="fake output" if status == "ok" else "",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "cached_tokens": 3} if status == "ok" else None,
        is_fallback=fallback,
        fallback_reason="server_error" if fallback else None,
        is_retry=retry,
        status=status,
        error_kind="http_500" if status == "error" else None,
    )


def _assert_schema_migrates(db_path: Path) -> None:
    """先造旧版表，再让新连接迁移；旧字段必须继续可读。"""
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE llm_calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts_start TEXT NOT NULL, ts_end TEXT NOT NULL,
        duration_ms INTEGER NOT NULL, task TEXT NOT NULL, provider TEXT NOT NULL,
        model TEXT NOT NULL, prompt_hash TEXT NOT NULL, prompt_chars INTEGER NOT NULL,
        output_chars INTEGER NOT NULL DEFAULT 0, usage_prompt_tokens INTEGER,
        usage_completion_tokens INTEGER, usage_cached_tokens INTEGER,
        inflight_at_start INTEGER, inflight_wait_ms INTEGER NOT NULL DEFAULT 0,
        is_fallback INTEGER NOT NULL DEFAULT 0, fallback_reason TEXT,
        is_retry INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
        error_kind TEXT, error_detail TEXT)"""
    )
    conn.execute(
        "INSERT INTO llm_calls (ts_start,ts_end,duration_ms,task,provider,model,prompt_hash,prompt_chars,status) "
        "VALUES ('s','e',1,'legacy','mimo','mimo-v2.5','h',1,'ok')"
    )
    conn.commit()
    conn.close()

    llm_meter._local = threading.local()
    _record("migrated")
    conn = sqlite3.connect(db_path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_calls)")}
    assert {"job_id", "video_id", "segment", "stage_run_id"} <= columns, columns
    assert conn.execute("SELECT task FROM llm_calls WHERE id=1").fetchone() == ("legacy",)
    assert conn.execute("SELECT COUNT(*) FROM c4_stage_runs").fetchone() == (0,)
    conn.close()


def _assert_nested_and_concurrent_context() -> None:
    async def one(job: str, video_id: int, segment: str) -> None:
        with llm_meter.stage_run(job_id=job, video_id=video_id, segment=segment) as run_id:
            _record(f"{job}-first")
            await asyncio.sleep(0)
            _record(f"{job}-second", retry=True)
            if segment == "typed":
                with llm_meter.stage_run(job_id=job, video_id=video_id, segment="standardize") as pre_run:
                    _record(f"{job}-pre")
                pre = llm_meter.stage_run_snapshot(pre_run)
                assert pre["segment"] == "standardize" and pre["call_count"] == 1
            llm_meter.link_stage_run_artifacts(run_id, [
                {"artifact_kind": "summary", "artifact_id": job + "-1"},
                {"artifact_kind": "analysis", "artifact_id": job + "-2"},
                {"artifact_kind": "analysis", "artifact_id": job + "-2"},
            ])

    async def run() -> None:
        await asyncio.gather(one("job-a", 101, "standardize"), one("job-b", 202, "typed"))

    asyncio.run(run())
    conn = sqlite3.connect(llm_meter._db_path())
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT job_id, video_id, segment, stage_run_id, task, is_retry FROM llm_calls "
        "WHERE task LIKE 'job-%' ORDER BY id"
    ).fetchall()
    assert len(rows) == 5, [dict(row) for row in rows]
    assert all(row["job_id"] == ("job-a" if row["video_id"] == 101 else "job-b") for row in rows)
    assert {row["segment"] for row in rows if row["task"] != "job-b-pre"} == {"standardize", "typed"}
    assert conn.execute(
        "SELECT COUNT(*) FROM c4_stage_run_artifacts WHERE artifact_id='job-b-2'"
    ).fetchone()[0] == 1
    conn.close()


def _assert_flags_and_stage_status() -> None:
    with llm_meter.stage_run(job_id="job-c", video_id=303, segment="standardize"):
        _record("retry-fallback", status="error", retry=True, fallback=True)
    conn = sqlite3.connect(llm_meter._db_path())
    row = conn.execute(
        "SELECT is_retry, is_fallback, fallback_reason, status, job_id, segment FROM llm_calls WHERE task='retry-fallback'"
    ).fetchone()
    assert row == (1, 1, "server_error", "error", "job-c", "standardize"), row
    stage = conn.execute(
        "SELECT status, call_count FROM c4_stage_runs WHERE job_id='job-c'"
    ).fetchone()
    assert stage == ("completed", 1), stage
    conn.close()


def main() -> int:
    original_path = llm_meter._db_path
    original_local = llm_meter._local
    with tempfile.TemporaryDirectory(prefix="c4-stage-meter-") as temp_dir:
        db_path = Path(temp_dir) / "llm_calls.db"
        try:
            llm_meter._db_path = lambda: db_path  # type: ignore[assignment]
            _assert_schema_migrates(db_path)
            _assert_nested_and_concurrent_context()
            _assert_flags_and_stage_status()
            print("PASS C4 stage meter: migration=ok context_isolation=ok nested_segments=ok "
                  "retry_fallback=preserved artifact_dedup=ok")
        finally:
            llm_meter._db_path = original_path  # type: ignore[assignment]
            llm_meter._local = original_local
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
