"""LLM 调用监测（R1/E20）：每次 chat 调用写一条记录到独立监测库 data/llm_calls.db。

设计约束（任务书）：
- 独立 SQLite 文件（WAL），不碰主库 core/database.py 的 schema；
- prompt 只存 sha256 哈希与字数，不存原文——原文归属由报表脚本离线 JOIN
  prompt_compositions.final_prompt（同样取 sha256 比对）还原；
- 每次实际 HTTP 调用一条记录：重试（is_retry=1）与 fallback（is_fallback=1）各算一条；
- 打点是旁观者：record_call 任何异常都吞掉 + 日志，绝不影响主调用链。
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=10000;
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_start TEXT NOT NULL,              -- ISO8601 本地时间
  ts_end TEXT NOT NULL,
  duration_ms INTEGER NOT NULL,      -- 仅 HTTP 段耗时（建连→流读完/出错）；重试退避 sleep 不计入
  task TEXT NOT NULL,                  -- 轮次名（chat_completion 的 task 参数）
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt_hash TEXT NOT NULL,           -- sha256(prompt)，用于离线 JOIN prompt_compositions
  prompt_chars INTEGER NOT NULL,       -- 输入字数（字符数，含素材+约束；拆分由报表离线做）
  output_chars INTEGER NOT NULL DEFAULT 0,
  usage_prompt_tokens INTEGER,         -- 以下三个 usage 字段仅当厂商响应带 usage 时非空
  usage_completion_tokens INTEGER,
  usage_cached_tokens INTEGER,
  inflight_at_start INTEGER,           -- 请求真正开始时，本进程已有（含本次）多少在途请求
  inflight_wait_ms INTEGER NOT NULL DEFAULT 0,  -- 在全局闸门等待的毫秒数，不计入 HTTP duration
  is_fallback INTEGER NOT NULL DEFAULT 0,  -- 1 = 用的非首选 provider
  fallback_reason TEXT,                 -- safety_rejection/rate_limited/timeout/network_unavailable/server_error
  is_retry INTEGER NOT NULL DEFAULT 0,     -- 1 = 同一 provider 内的第 2+ 次尝试
  status TEXT NOT NULL,                -- ok | error
  error_kind TEXT,                     -- http_4xx/http_5xx/timeout/network/empty/safety
  error_detail TEXT,
  job_id TEXT,
  video_id INTEGER,
  segment TEXT,
  stage_run_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_llm_calls_task ON llm_calls(task);
CREATE INDEX IF NOT EXISTS ix_llm_calls_provider_model ON llm_calls(provider, model);
CREATE INDEX IF NOT EXISTS ix_llm_calls_ts ON llm_calls(ts_start);
CREATE INDEX IF NOT EXISTS ix_llm_calls_prompt_hash ON llm_calls(prompt_hash);
CREATE TABLE IF NOT EXISTS c4_stage_runs (
  id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  video_id INTEGER NOT NULL,
  segment TEXT NOT NULL CHECK(segment IN ('standardize', 'typed')),
  status TEXT NOT NULL DEFAULT 'running',
  started_at TEXT NOT NULL,
  ended_at TEXT,
  call_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_c4_stage_runs_job ON c4_stage_runs(job_id, segment);
CREATE TABLE IF NOT EXISTS c4_stage_run_artifacts (
  stage_run_id TEXT NOT NULL,
  artifact_kind TEXT NOT NULL,
  artifact_id TEXT NOT NULL,
  relation TEXT NOT NULL DEFAULT 'produced',
  PRIMARY KEY(stage_run_id, artifact_kind, artifact_id),
  FOREIGN KEY(stage_run_id) REFERENCES c4_stage_runs(id)
);
"""

_local = threading.local()
_STAGE_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar("c4_stage_context", default=None)


def _ensure_compatible_schema(conn: sqlite3.Connection) -> None:
    """给已有 R1 监测库补列；独立库允许就地向前兼容，绝不触碰主库。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_calls)")}
    if "inflight_at_start" not in columns:
        conn.execute("ALTER TABLE llm_calls ADD COLUMN inflight_at_start INTEGER")
    if "inflight_wait_ms" not in columns:
        conn.execute("ALTER TABLE llm_calls ADD COLUMN inflight_wait_ms INTEGER NOT NULL DEFAULT 0")
    if "fallback_reason" not in columns:
        conn.execute("ALTER TABLE llm_calls ADD COLUMN fallback_reason TEXT")
    for name, ddl in (
        ("job_id", "ALTER TABLE llm_calls ADD COLUMN job_id TEXT"),
        ("video_id", "ALTER TABLE llm_calls ADD COLUMN video_id INTEGER"),
        ("segment", "ALTER TABLE llm_calls ADD COLUMN segment TEXT"),
        ("stage_run_id", "ALTER TABLE llm_calls ADD COLUMN stage_run_id TEXT"),
    ):
        if name not in columns:
            conn.execute(ddl)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_llm_calls_stage_run ON llm_calls(stage_run_id)")
    conn.commit()


def _db_path() -> Path:
    # 延迟 import：与主库同源取 DATA_DIR（worktree/部署目录各自解析），避免循环依赖
    from app.core.config import DATA_DIR

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / "llm_calls.db"


def _conn() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(_db_path(), timeout=15)
        conn.executescript(_SCHEMA)
        _ensure_compatible_schema(conn)
        _local.conn = conn
    return conn


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def current_stage_context() -> dict[str, Any] | None:
    """返回当前 C4 阶段上下文的副本；没有 J13 阶段时返回 None。"""
    value = _STAGE_CONTEXT.get()
    return dict(value) if value else None


@contextmanager
def stage_run(*, job_id: str, video_id: int, segment: str):
    """为一次 J13 标准化/类型化分段建立可回溯的独立账本上下文。

    阶段追踪是旁观者：建表、写状态或链接失败只记录日志，不影响主业务。
    """
    run_id = uuid.uuid4().hex
    started_at = datetime.now().isoformat(timespec="milliseconds")
    try:
        conn = _conn()
        conn.execute(
            "INSERT INTO c4_stage_runs (id, job_id, video_id, segment, started_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, str(job_id), int(video_id), str(segment), started_at),
        )
        conn.commit()
    except Exception:
        logger.warning("C4 阶段账本创建失败（已吞掉）", exc_info=True)
    token = _STAGE_CONTEXT.set({
        "job_id": str(job_id), "video_id": int(video_id),
        "segment": str(segment), "stage_run_id": run_id,
    })
    failed = False
    outcome: str | None = None
    try:
        yield run_id
    except BaseException:
        failed = True
        raise
    finally:
        outcome = (_STAGE_CONTEXT.get() or {}).get("outcome")
        _STAGE_CONTEXT.reset(token)
        try:
            conn = _conn()
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM llm_calls WHERE stage_run_id=?", (run_id,)
            ).fetchone()
            count = int(row[0] or 0) if row else 0
            status = "failed" if failed else (outcome or ("completed" if count else "reused"))
            conn.execute(
                "UPDATE c4_stage_runs SET status=?, ended_at=?, call_count=? WHERE id=?",
                (status, datetime.now().isoformat(timespec="milliseconds"), count, run_id),
            )
            conn.commit()
        except Exception:
            logger.warning("C4 阶段账本收尾失败（已吞掉）", exc_info=True)


def link_stage_run_artifacts(stage_run_id: str, artifacts: list[dict[str, Any]]) -> None:
    """把一个阶段运行关联到阶段级产物；同一产物重复链接不会复制成本。"""
    try:
        conn = _conn()
        for artifact in artifacts:
            kind = str(artifact.get("artifact_kind") or "").strip()
            artifact_id = str(artifact.get("artifact_id") or "").strip()
            if not kind or not artifact_id:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO c4_stage_run_artifacts
                   (stage_run_id, artifact_kind, artifact_id, relation)
                   VALUES (?, ?, ?, ?)""",
                (str(stage_run_id), kind, artifact_id, str(artifact.get("relation") or "produced")),
            )
        conn.commit()
    except Exception:
        logger.warning("C4 阶段产物链接失败（已吞掉）", exc_info=True)


def stage_run_snapshot(stage_run_id: str) -> dict[str, Any]:
    """只读阶段状态，供调用方区分真实调用与复用旧产物。"""
    try:
        row = _conn().execute(
            "SELECT id, job_id, video_id, segment, status, call_count FROM c4_stage_runs WHERE id=?",
            (str(stage_run_id),),
        ).fetchone()
        if not row:
            return {}
        keys = ("id", "job_id", "video_id", "segment", "status", "call_count")
        return dict(zip(keys, row))
    except Exception:
        logger.warning("C4 阶段状态读取失败（已吞掉）", exc_info=True)
        return {}


def mark_stage_run_outcome(status: str) -> None:
    """在阶段正常返回但产物为 partial 时，记录业务终态而非误报 completed。"""
    context = _STAGE_CONTEXT.get()
    if context is not None:
        context["outcome"] = str(status)


def _extract_usage(usage: dict[str, Any] | None) -> tuple[int | None, int | None, int | None]:
    """从 OpenAI 兼容 usage 对象取 (prompt, completion, cached) token 数；没有则为 None。"""
    if not isinstance(usage, dict):
        return None, None, None

    def _int(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    cached = _int(usage.get("cached_tokens"))
    if cached is None:
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            cached = _int(details.get("cached_tokens"))
    if cached is None:
        cached = _int(usage.get("prompt_cache_hit_tokens"))
    return _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens")), cached


def record_call(
    *,
    ts_start: str,
    ts_end: str,
    duration_ms: int,
    task: str,
    provider: str,
    model: str,
    prompt: str,
    output: str,
    usage: dict[str, Any] | None,
    is_fallback: bool,
    fallback_reason: str | None = None,
    is_retry: bool,
    status: str,
    error_kind: str | None = None,
    error_detail: str | None = None,
    inflight_at_start: int | None = None,
    inflight_wait_ms: int = 0,
) -> int | None:
    """写一条调用记录。任何异常吞掉 + 日志——监测永远不能打挂主调用链。"""
    try:
        prompt_tokens, completion_tokens, cached_tokens = _extract_usage(usage)
        conn = _conn()
        context = current_stage_context() or {}
        conn.execute(
            """
            INSERT INTO llm_calls (
              ts_start, ts_end, duration_ms, task, provider, model,
              prompt_hash, prompt_chars, output_chars,
              usage_prompt_tokens, usage_completion_tokens, usage_cached_tokens,
              inflight_at_start, inflight_wait_ms,
              is_fallback, fallback_reason, is_retry, status, error_kind, error_detail,
              job_id, video_id, segment, stage_run_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts_start,
                ts_end,
                int(duration_ms),
                str(task),
                str(provider),
                str(model),
                prompt_hash(prompt),
                len(prompt),
                len(output or ""),
                prompt_tokens,
                completion_tokens,
                cached_tokens,
                inflight_at_start,
                max(int(inflight_wait_ms), 0),
                1 if is_fallback else 0,
                fallback_reason if is_fallback else None,
                1 if is_retry else 0,
                str(status),
                error_kind,
                (error_detail or "")[:500] or None,
                context.get("job_id"),
                context.get("video_id"),
                context.get("segment"),
                context.get("stage_run_id"),
            ),
        )
        call_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.commit()
        return call_id
    except Exception:
        logger.warning("llm_meter 写入失败（已吞掉，不影响主调用链）", exc_info=True)
        return None
