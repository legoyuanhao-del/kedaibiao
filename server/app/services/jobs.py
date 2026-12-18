from __future__ import annotations

import asyncio
import contextvars
import datetime
import functools
import hashlib
import inspect
import json
import logging
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from app.core.database import get_db
from app.core.job_lease import (
    JobLeaseLostError,
    assert_active_job_lease,
    bind_active_job_lease,
    reset_active_job_lease,
    suspend_active_job_lease_guard,
)
from app.services.account_identity import identity_verified

logger = logging.getLogger(__name__)


# =====================================================================
# E10-B：持久任务队列 + 独立 worker
# ---------------------------------------------------------------------
# Web 只负责「入队」：create_job 把任务参数/身份/来源持久化到 jobs.payload_json，
# 不再开 daemon thread 执行（旧的 run_job 已删除）。独立 worker
# （server/app/worker.py）用 SQLite 原子认领（BEGIN IMMEDIATE + lease），
# 从持久 payload 重建执行环境，不序列化闭包、不依赖 request contextvars。
# 至少一次执行：worker 崩溃 → lease 过期 → recover_stale_jobs 重排重跑；
# 同一 job 同一时刻只被一个 worker 持有，正式产物不会被两个 worker 重复发布。
# =====================================================================

_QUEUE_COLUMNS = {
    "payload_json": "ALTER TABLE jobs ADD COLUMN payload_json TEXT",
    "worker_id": "ALTER TABLE jobs ADD COLUMN worker_id TEXT",
    "lease_until": "ALTER TABLE jobs ADD COLUMN lease_until TEXT",
    "attempts": "ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
    "billing_key": "ALTER TABLE jobs ADD COLUMN billing_key TEXT",
    "billing_segment": "ALTER TABLE jobs ADD COLUMN billing_segment TEXT",
    "billing_duration_seconds": "ALTER TABLE jobs ADD COLUMN billing_duration_seconds INTEGER",
    "billing_plan_json": "ALTER TABLE jobs ADD COLUMN billing_plan_json TEXT",
}

_TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")


# execute_job 会把本次认领者放进 ContextVar。这样 handler 深处继续调用
# update_job/append_job_log 时，也带着「只准改我仍持有的 job」这个条件；不需要
# 为了传一个 worker_id 去改所有路由 handler。ThreadPoolExecutor 不会自动复制
# ContextVar，批处理代码已经显式 copy_context，因此该约束同样会传给子任务。
_ACTIVE_JOB_OWNER: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "active_job_owner", default=None,
)

_SUSPEND_PUBLICATION_GUARD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "suspend_publication_guard", default=False
)


class JobPublicationSuppressed(RuntimeError):
    """任务执行中提交者被封禁，当前业务事务必须回滚。"""


@contextmanager
def suspend_active_job_publication_guard():
    token = _SUSPEND_PUBLICATION_GUARD.set(True)
    try:
        yield
    finally:
        _SUSPEND_PUBLICATION_GUARD.reset(token)


def assert_active_job_publication_allowed(conn: sqlite3.Connection) -> None:
    """在每笔 worker 业务事务提交时实时复核封禁，避免模型等待后的公开写入。"""
    owner = _ACTIVE_JOB_OWNER.get()
    if not owner or _SUSPEND_PUBLICATION_GUARD.get():
        return
    row = conn.execute(
        "SELECT j.user_id, COALESCE(u.banned, 0) AS banned FROM jobs j "
        "LEFT JOIN users u ON u.id = j.user_id WHERE j.id = ?",
        (owner[0],),
    ).fetchone()
    if row and row.get("user_id") is not None and int(row.get("banned") or 0):
        raise JobPublicationSuppressed("账号已封禁，正式产物事务已回滚")


def active_job_id() -> str | None:
    owner = _ACTIVE_JOB_OWNER.get()
    return owner[0] if owner else None


def _suppress_partial_publications(db: sqlite3.Connection, job_id: str) -> None:
    """撤下本 job 的候选，保留已经公开的历史结果。"""
    from app.services.classification_v2 import suppress_job_classifications

    db.execute("UPDATE summaries SET is_official=0, publication_status='withdrawn' WHERE source_job_id=? AND publication_status='candidate'", (job_id,))
    db.execute("UPDATE analyses SET is_official=0, version_status='superseded', publication_status='withdrawn' WHERE source_job_id=? AND publication_status='candidate'", (job_id,))
    suppress_job_classifications(db, job_id)


def _release_job_billing(job_id: str, reason: str, *, withdraw_candidates: bool = False) -> bool:
    """释放待结算预占，按需撤下候选。返回 False 表示旧执行应退出收尾。"""
    # 封禁账号仍可退款。账本和候选一起提交，写入前以及提交前都复核租约。
    try:
        with suspend_active_job_publication_guard(), get_db() as db:
            row = db.execute("SELECT billing_key, billing_plan_json FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return False
            if not withdraw_candidates and not (row["billing_key"] or row["billing_plan_json"]):
                return True
            db.execute("BEGIN IMMEDIATE")
            assert_active_job_lease(db)
            plan = _billing_plan(row)
            if withdraw_candidates:
                _suppress_partial_publications(db, job_id)

            from app.services.credit_ledger import LedgerError, release_hold

            for item in plan:
                try:
                    release_hold(db, billing_key=item["billing_key"], reason=reason)
                except LedgerError as exc:
                    # A 段已结算时，B 段失败也必须保留 A 段扣款。
                    if "不能释放" not in str(exc):
                        raise
        return True
    except JobLeaseLostError:
        logger.info("job %s 已丢失租约，旧执行退出失败收尾", job_id)
        return False


def _billing_plan(row: dict[str, Any]) -> list[dict[str, Any]]:
    """读出任务创建时冻结的分段价格计划，兼容上一版单 billing_key 任务。"""
    raw = row.get("billing_plan_json")
    if raw:
        try:
            plan = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            raise RuntimeError("任务计费计划损坏，拒绝继续结算")
        if isinstance(plan, list):
            return [item for item in plan if isinstance(item, dict) and item.get("billing_key")]
    if row.get("billing_key"):
        return [{"billing_key": str(row["billing_key"]), "segment": row.get("billing_segment")}]
    return []


def _settle_job_billing_in_db(db: sqlite3.Connection, job_id: str, *, non_knowledge: bool = False) -> None:
    """仅结算仍处于 reserved 的分段；已结算/已释放是幂等终态。"""
    row = db.execute("SELECT billing_key, billing_plan_json FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return
    from app.services.credit_ledger import release_hold, settle_hold
    for item in _billing_plan(row):
        hold = db.execute("SELECT status FROM ledger_holds WHERE billing_key=?", (item["billing_key"],)).fetchone()
        if not hold or hold.get("status") != "reserved":
            continue
        segment = str(item.get("segment") or "")
        if non_knowledge and segment == "B":
            release_hold(db, billing_key=item["billing_key"], reason="非知识视频，B 段不适用")
        else:
            settle_hold(db, billing_key=item["billing_key"], non_knowledge=non_knowledge and segment == "A", note="正式产物与任务成功状态同一事务结算")


def settle_job_segment(job_id: str, segment: str, *, non_knowledge: bool = False) -> None:
    """类型化任务自动补 A 时，A 已完成可单独结算，B 仍维持预占。"""
    with get_db() as db:
        row = db.execute("SELECT billing_key, billing_plan_json FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            return
        from app.services.credit_ledger import release_hold, settle_hold
        if segment == "A":
            job = db.execute("SELECT kind, video_id, payload_json FROM jobs WHERE id=?", (job_id,)).fetchone()
            video_id = int(job.get("video_id") or json.loads(job.get("payload_json") or "{}").get("params", {}).get("video_id") or 0)
            state = _assert_standard_materials_in_db(
                db, job_id, video_id, for_typed=job["kind"] == "analysis_chain_typed",
            )
            # 先公开可用的全文与分类，B 失败也保留。分类待细分时 A 仍不收费。
            db.execute("""UPDATE summaries SET is_official=1, publication_status='published'
                WHERE source_job_id=? AND publication_status='candidate' AND NOT EXISTS
                (SELECT 1 FROM summaries old WHERE old.video_id=summaries.video_id AND old.summary_type=summaries.summary_type AND old.is_official=1 AND old.publication_status='published')""", (job_id,))
            from app.services.safety_refusal import resolve_if_published
            resolve_if_published(db, video_id, "formal_summary")
            from app.services.classification_v2 import publish_job_classifications
            publish_job_classifications(db, job_id)
        for item in _billing_plan(row):
            if item.get("segment") != segment:
                continue
            hold = db.execute("SELECT status FROM ledger_holds WHERE billing_key=?", (item["billing_key"],)).fetchone()
            if not hold or hold.get("status") != "reserved":
                return
            if segment == "A" and state == "pending":
                release_hold(db, billing_key=item["billing_key"], reason="分类待细分，未完成 A 段收费条件")
            elif non_knowledge and segment == "B":
                release_hold(db, billing_key=item["billing_key"], reason="非知识视频，B 段不适用")
            else:
                settle_hold(db, billing_key=item["billing_key"], non_knowledge=non_knowledge and segment == "A", note="分段链路完成结算")
            return


def _publish_job_publications_in_db(
    db: sqlite3.Connection,
    job_id: str,
) -> dict[int, list[int]]:
    """在调用方事务里发布一期候选；不发布或整理休眠观点资产。"""
    candidates: dict[int, list[int]] = {}
    from app.services.classification_v2 import publish_job_classifications
    from app.services.version_chain import promote_to_current
    from app.services import safety_refusal
    # first_wins：已有合法正式标准总结则保留它，本 job 候选撤下，不覆盖历史。
    rows = db.execute("SELECT id, video_id, summary_type FROM summaries WHERE source_job_id=? AND publication_status='candidate'", (job_id,)).fetchall()
    for row in rows:
        exists = db.execute("SELECT 1 FROM summaries WHERE video_id=? AND summary_type=? AND is_official=1 AND publication_status='published'", (row['video_id'], row['summary_type'])).fetchone()
        if exists:
            db.execute("UPDATE summaries SET publication_status='withdrawn' WHERE id=?", (row['id'],))
        else:
            db.execute("UPDATE summaries SET is_official=1, publication_status='published' WHERE id=?", (row['id'],))
        safety_refusal.resolve_summary_if_published(db, row["video_id"], row["summary_type"])
    publish_job_classifications(db, job_id)
    analyses = db.execute("SELECT id, video_id FROM analyses WHERE source_job_id=? AND publication_status='candidate'", (job_id,)).fetchall()
    for row in analyses:
        # 组件完整性仍由既有 version_chain 严格检查；不合格则整个 job 失败。
        promote_to_current(db, int(row['video_id']), int(row['id']))
        db.execute("UPDATE analyses SET publication_status='published' WHERE id=?", (row['id'],))
        safety_refusal.resolve_if_published(db, row["video_id"], "analysis")
    return candidates


def _assert_typed_package_ready_in_db(db: sqlite3.Connection, job_id: str) -> None:
    """B 包发布前的机械完整性闸门（调用方已持有同一原子事务）。

    这里不把“已有旧正文/旧卡”当作本轮完成：typed job 必须明确带着自己的
    candidate 正文和完成的组件；补缺可复用既有正式正文。
    任一缺失就抛错，让收尾事务回滚，随后 execute_job 的既有失败分支撤回候选。
    """
    job = db.execute("SELECT kind, video_id, payload_json FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job or job.get("kind") != "analysis_chain_typed":
        return
    video_id = job.get("video_id")
    if video_id is None:
        raise RuntimeError("B 包缺少 video_id，拒绝发布不完整候选")
    _assert_standard_materials_in_db(db, job_id, int(video_id), for_typed=True)
    # 类型化入口允许在同一个 job 里先补 A。若 A 的正式分类结果为非知识，
    # 产品链路在这里合法终止：按预占时策略处理 A、释放 B 预占，绝不能因为
    # “没有 B 正文”反过来把已完成的非知识筛选标成失败。仍要求这确实是本
    # job 写出的唯一候选分类和正式总结，避免把旧的非知识记录误当作本轮成果。
    classification = db.execute(
        """
        SELECT knowledge_status FROM video_classifications
        WHERE video_id=? AND ((source_job_id=? AND publication_status='candidate') OR is_current=1)
        ORDER BY id DESC LIMIT 1
        """,
        (int(video_id), job_id),
    ).fetchall()
    if len(classification) == 1 and classification[0].get("knowledge_status") == "non_knowledge":
        return
    analysis = db.execute(
        """
        SELECT id, content_markdown, content_json FROM analyses
        WHERE video_id=? AND ((source_job_id=? AND publication_status='candidate')
          OR (is_official=1 AND COALESCE(publication_status,'published')='published' AND COALESCE(version_status,'current')='current'))
        ORDER BY id DESC LIMIT 1
        """,
        (int(video_id), job_id),
    ).fetchone()
    if not analysis or not str(analysis.get("content_markdown") or "").strip():
        raise RuntimeError("B 包缺少本 job 的候选类型化正文，拒绝假成功")
    try:
        content_json = json.loads(analysis.get("content_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        content_json = {}
    structure = content_json.get("structure") if isinstance(content_json, dict) else None
    if not isinstance(structure, dict) or structure.get("status") != "completed":
        raise RuntimeError("B 包候选正文的组件未完成，拒绝假成功")


def _assert_standardize_package_ready_in_db(db: sqlite3.Connection, job_id: str, result: dict[str, Any]) -> str | None:
    """一期全文完成条件为有效总结和分类，允许补缺时复用正式总结。"""
    job = db.execute("SELECT kind, video_id, payload_json FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job or job.get("kind") not in {"analysis_chain_standardize", "analysis_chain_typed", "classify_video", "rejudge_subcategory", "override_non_knowledge"}:
        return
    video_id = int(job.get("video_id") or json.loads(job.get("payload_json") or "{}").get("params", {}).get("video_id") or 0)
    return _assert_standard_materials_in_db(db, job_id, video_id, allow_pending=True)


def _assert_standard_materials_in_db(
    db, job_id: str, video_id: int, *, allow_pending: bool = False, for_typed: bool = False,
) -> str:
    summary = db.execute("""SELECT id FROM summaries WHERE video_id=? AND summary_type='formal'
        AND TRIM(content_markdown)<>'' AND ((source_job_id=? AND publication_status='candidate')
        OR (is_official=1 AND COALESCE(publication_status,'published')='published')) LIMIT 1""", (video_id, job_id)).fetchone()
    from app.services import classification_v2
    classification = classification_v2.for_job(db, video_id, job_id)
    state = classification_v2.completion_state(db, classification)
    if for_typed and classification and classification["knowledge_status"] == "knowledge":
        ready = classification_v2.ready_for_typed_analysis(db, classification)
    else:
        ready = state == "completed" or (allow_pending and state == "pending")
    if not ready or (classification["knowledge_status"] != "non_knowledge" and not summary):
        raise RuntimeError("全文梳理缺少有效总结或内容簇分类，拒绝发布和收费")
    return state


def _publish_paragraph_in_db(db: sqlite3.Connection, job_id: str, result: dict[str, Any]) -> None:
    from app.services import safety_refusal
    from app.services.credit_ledger import release_hold
    from app.services.paragraph_summary import get_paragraph_summary_bundle

    video_id = int(result["video_id"])
    if get_paragraph_summary_bundle(video_id, db=db)["has_outline"]:
        # 等待模型时另一入口补齐了成品，免费读现有结果，撤下本次候选。
        _suppress_partial_publications(db, job_id)
        release_hold(db, billing_key=f"{job_id}:P", reason="已有可用分段概要，退回预占")
        safety_refusal.resolve_if_published(db, video_id, "paragraph")
        result["status"] = "existing"
        return
    from app.api.shared import _is_non_knowledge_video
    if _is_non_knowledge_video(video_id, db=db):
        raise RuntimeError("该内容已判为非知识类，分段概要未生成，积分已退回")
    picked = get_paragraph_summary_bundle(video_id, db=db, job_id=job_id)["outline_summary"]
    if not picked or picked.get("source_job_id") != job_id or picked.get("publication_status") != "candidate":
        raise RuntimeError("缺少可用的章节时间轴，退回分段概要预占")
    # 无可用正式时轴已在同一写锁下确认。只有同槽位的失效旧时轴退出正式位，
    # 保留原行和正文，原有的 quick 总体摘要仍由其独立槽位提供。
    db.execute("""UPDATE summaries SET is_official=0, publication_status='withdrawn'
        WHERE video_id=? AND summary_type=? AND is_official=1""", (video_id, picked["summary_type"]))
    db.execute("UPDATE summaries SET is_official=1, publication_status='published' WHERE id=?", (picked["id"],))
    safety_refusal.resolve_if_published(db, video_id, "paragraph")
    result["status"] = "generated"


def _finalize_successful_job(job_id: str, result: dict[str, Any]) -> dict[int, list[int]]:
    """同一 SQLite 事务内完成候选发布和 jobs.succeeded。

    commit 前崩溃、封禁或租约失效都会让 ``get_db`` 回滚两者；commit 后两者
    同时可见，恢复 worker 也不会把已公开结果当成 running 任务重跑。
    """
    owner = _expected_owner_for(job_id)
    owner_sql, owner_params = _owner_clause(owner)
    # 终态会清空 worker_id/lease_until，若沿用通用提交护栏会把我们自己刚刚
    # 合法写成的 succeeded 误判成“租约丢失”。这里先 BEGIN IMMEDIATE 锁住短
    # 事务并手动校验 holder，随后临时跳过该护栏；封禁护栏仍在 get_db 提交点生效。
    with suspend_active_job_lease_guard(), get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        # 先验证本 worker 仍持有 running job。若不成立，绝不能先发布候选、
        # 再发现尾部的状态 UPDATE 没有命中。
        current = db.execute(
            f"SELECT id, kind FROM jobs WHERE id=? AND status='running'{owner_sql}",
            (job_id, *owner_params),
        ).fetchone()
        if not current:
            raise JobLeaseLostError(f"任务 {job_id} 已不归当前 worker 持有")
        pending = _assert_standardize_package_ready_in_db(db, job_id, result) == "pending"
        chain = result.get("chain") if isinstance(result, dict) else None
        if current["kind"] == "analysis_chain_typed" and isinstance(chain, dict) and chain.get("overall_status") == "completed":
            _assert_typed_package_ready_in_db(db, job_id)
            pending = False
        elif not pending:
            _assert_typed_package_ready_in_db(db, job_id)
        from app.services.paragraph_summary import PARAGRAPH_JOB_KIND
        if current["kind"] == PARAGRAPH_JOB_KIND:
            _publish_paragraph_in_db(db, job_id, result)
            candidates = {}
        else:
            candidates = _publish_job_publications_in_db(db, job_id)
        if pending:
            from app.services.credit_ledger import release_hold
            for hold in db.execute("SELECT billing_key FROM ledger_holds WHERE job_id=? AND status='reserved'", (job_id,)).fetchall():
                release_hold(db, billing_key=hold["billing_key"], reason="分类待细分，未完成收费条件")
        else:
            _settle_job_billing_in_db(
                db, job_id,
                non_knowledge=bool(isinstance(chain, dict) and chain.get("non_knowledge")),
            )
        cur = db.execute(
            f"""
            UPDATE jobs
            SET status=?, stage=?, stage_label=?,
                progress=100, result_json=COALESCE(?, result_json),
                video_id=COALESCE(?, video_id), updated_at=CURRENT_TIMESTAMP,
                worker_id=NULL, lease_until=NULL
            WHERE id=? AND status='running'{owner_sql}
            """,
            (
                "partial" if pending else "succeeded",
                "classification_pending" if pending else "completed",
                "分类待细分" if pending else "处理完成",
                json.dumps(result, ensure_ascii=False),
                result.get("video_id"),
                job_id,
                *owner_params,
            ),
        )
        if cur.rowcount != 1:
            # SQLite 单写者下不应发生，仍显式抛错来中止事务，禁止降级为
            # “已公开但 job 未成功”的可提交状态。
            raise JobLeaseLostError(f"任务 {job_id} 收尾时已失去有效租约")
        return candidates

# L2：明文凭证绝不能进 jobs/payload/log。创建请求同一上下文内临时保存，
# 由具体 HTTP 入口放进一次性响应字段；持久库只保存 SHA-256 摘要。
_CREATED_ANON_JOB_TOKENS: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "created_anon_job_tokens", default={}
)


def _access_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def take_anonymous_job_access_token(job_id: str) -> str | None:
    """取走本请求刚创建的无登录身份任务持有凭证。

    名称为兼容既有调用保留。匿名与服务令牌都没有用户身份，均只能拿到自己
    这一次创建响应中的凭证；服务令牌本身仍不能读取任何任务。
    """
    tokens = dict(_CREATED_ANON_JOB_TOKENS.get())
    token = tokens.pop(str(job_id), None)
    _CREATED_ANON_JOB_TOKENS.set(tokens)
    return token


def job_creation_response(job_id: str, **fields: Any) -> dict[str, Any]:
    """构造新 job 的 HTTP 响应，并至多附带一次该 job 的持有凭证。

    凭证只存在当前请求 ContextVar，取走后无法再次从服务端获得；数据库仅存
    摘要。已登录任务不会有凭证，因而管理员/所属用户的既有授权不受影响。
    """
    response = {"job_id": job_id, **fields}
    access_token = take_anonymous_job_access_token(job_id)
    if access_token:
        response["job_access_token"] = access_token
    return response


def is_job_access_authorized(job: dict[str, Any], user: dict[str, Any], access_token: str | None = None) -> bool:
    """L2 任务读取授权：管理员、任务所属登录用户或匿名持有凭证三选一。

    服务令牌不是用户身份，也不拥有匿名持有权；旧匿名任务没有凭证摘要时保持
    不公开，避免升级后把历史任务继续暴露给任意 job id 枚举。
    """
    if user.get("role") == "admin" and user.get("id"):
        return True
    job_user_id = job.get("user_id")
    if user.get("id") and job_user_id is not None:
        return int(user["id"]) == int(job_user_id)
    expected_hash = str(job.get("access_token_hash") or "")
    return bool(
        not user.get("id")
        and expected_hash
        and access_token
        and secrets.compare_digest(expected_hash, _access_token_hash(str(access_token)))
    )


def cancel_queued_jobs_for_user(user_id: int, reason: str = "账号已封禁，排队任务已取消") -> int:
    """封禁时只取消尚未开始的任务；running 任务保持由现有 worker 安全收尾。"""
    with get_db() as db:
        rows = db.execute(
            "SELECT billing_key, billing_plan_json FROM jobs WHERE user_id=? AND status='queued' AND billing_key IS NOT NULL",
            (int(user_id),),
        ).fetchall()
        cur = db.execute(
            """
            UPDATE jobs
            SET status = 'cancelled', stage = 'cancelled', stage_label = '任务已取消',
                error = ?, worker_id = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE user_id = ? AND status = 'queued'
            """,
            (reason, int(user_id)),
        )
        if rows:
            from app.services.credit_ledger import LedgerError, release_hold
            for row in rows:
                for item in _billing_plan(row):
                    try:
                        release_hold(db, billing_key=item["billing_key"], reason=reason)
                    except LedgerError as exc:
                        if "不能释放" not in str(exc):
                            raise
        return int(cur.rowcount or 0)


def is_job_submitter_banned(job_id: str) -> bool:
    """实时检查任务发起账号是否已封禁。

    worker 不能相信 payload 内的旧用户快照：封禁可能发生在认领之后、执行之前。
    匿名/服务任务没有用户账号，不会被本规则误拦截。
    """
    with get_db() as db:
        row = db.execute(
            """
            SELECT u.banned
            FROM jobs j JOIN users u ON u.id = j.user_id
            WHERE j.id = ?
            """,
            (job_id,),
        ).fetchone()
    return bool(row and row.get("banned"))


# J12：任务是否互斥取决于它会不会动官方产出，而不是是否碰巧属于同一视频。
# 未列出的 kind 默认按官方写入处理，避免新增官方任务时漏登记而重新引入重复烧钱。
_OFFICIAL_READ_KINDS = {
    "compare_bench",
    "generate_comparison",
}
_NON_EXCLUSIVE_KINDS = {
    "run_custom_analysis",
    "extract_user_review_drafts",
    "run_prompt",
    "prompt_experiment_formal",
    "prompt_experiment_analysis",
}


def _exclusion_group_for_kind(kind: str) -> str | None:
    from app.services.paragraph_summary import PARAGRAPH_EXCLUSION_GROUP, PARAGRAPH_JOB_KIND
    if kind == PARAGRAPH_JOB_KIND:
        return PARAGRAPH_EXCLUSION_GROUP
    if kind in _NON_EXCLUSIVE_KINDS:
        return None
    if kind in _OFFICIAL_READ_KINDS:
        return "official_read"
    return "official_write"


_J12_UNIQUE_CONSTRAINT_MESSAGE = "UNIQUE constraint failed: jobs.target_bvid, jobs.exclusion_group"


def _is_j12_unique_conflict(exc: sqlite3.IntegrityError) -> bool:
    """仅识别 J12 活跃任务索引的唯一约束冲突。

    SQLite 没有把 partial index 名称放进异常对象；该索引报错固定指向其两个
    键列。不能因为库里恰好存在同组任务，就把触发器、CHECK、FK 等其它
    IntegrityError 误当成一次去重成功。
    """
    # 报错文字可被 trigger 的 RAISE(ABORT, ...) 伪造，不能单独作为依据。
    # Python 3.11+ 会保留 SQLite 扩展错误码：真正 UNIQUE 是 2067 /
    # SQLITE_CONSTRAINT_UNIQUE；触发器 ABORT 则是 SQLITE_CONSTRAINT_TRIGGER。
    return (
        getattr(exc, "sqlite_errorcode", None)
        == getattr(sqlite3, "SQLITE_CONSTRAINT_UNIQUE", 2067)
        and getattr(exc, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
        and str(exc) == _J12_UNIQUE_CONSTRAINT_MESSAGE
    )


def _expected_owner_for(job_id: str) -> str | None:
    """返回当前执行上下文对该 job 的认领者；普通 Web 写进度不附加租约条件。"""
    active = _ACTIVE_JOB_OWNER.get()
    if active and active[0] == job_id:
        return active[1]
    return None


def _owner_clause(worker_id: str | None) -> tuple[str, tuple[Any, ...]]:
    """构造「仍是本 worker 且租约尚未到期」的 SQL 条件。

    只比较 worker_id 不足以挡住「旧 worker 在租约到期后、恢复程序尚未重排前」
    的最后一次写入；因此每次带 owner 的写入都同时检查 running 状态与 lease。
    """
    if not worker_id:
        return "", ()
    return " AND worker_id = ? AND status = 'running' AND lease_until >= ?", (worker_id, _now_iso())


# =====================================================================
# E21：多槽并发下的 SQLite 写锁韧性（「database is locked」有限重试）
# ---------------------------------------------------------------------
# WORKER_CONCURRENCY>1 时多个槽并发写 jobs 表（认领 / 心跳续租 / 进度 / 日志）。
# 库已是 WAL 且 get_db 已设 busy_timeout（地基 database.py 处理，默认 30s），
# 但极端争用下忙等耗尽仍可能抛 OperationalError("database is locked")。
# 这里在服务层加**有限重试**：指数退避，最多 5 次尝试、总退避预算 ~10s，
# 只拦截写锁类错误，其余异常原样抛出。
# 只装饰可**整体重放**的写路径：本文件的写函数都是独立短事务
# （读-改-写 或 BEGIN IMMEDIATE 块，异常时已回滚），整体重跑安全。
# =====================================================================

_BUSY_MAX_ATTEMPTS = 5       # 含首次尝试
_BUSY_BASE_DELAY_S = 0.2     # 退避基数（秒），每次 ×2
_BUSY_MAX_DELAY_S = 3.0      # 单次退避上限（秒）
_BUSY_TOTAL_BUDGET_S = 10.0  # 累计退避预算（秒），超出即放弃抛出


def _is_busy_error(exc: BaseException) -> bool:
    """只认 SQLite 写锁类错误（SQLITE_BUSY 或 locked/busy 消息），其它异常不重试。"""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    if getattr(exc, "sqlite_errorcode", None) == getattr(sqlite3, "SQLITE_BUSY", 5):
        return True
    message = str(exc).lower()
    return "database is locked" in message or "database is busy" in message or "database table is locked" in message


def _busy_retry(fn: Callable) -> Callable:
    """装饰器：对写锁错误做有限重试（指数退避、上限明确）。触发时记 warning 日志。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        attempt = 0
        slept = 0.0
        while True:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                attempt += 1
                if attempt >= _BUSY_MAX_ATTEMPTS or not _is_busy_error(exc):
                    raise
                delay = min(_BUSY_BASE_DELAY_S * (2 ** (attempt - 1)), _BUSY_MAX_DELAY_S)
                if slept + delay > _BUSY_TOTAL_BUDGET_S:
                    raise
                logger.warning(
                    "jobs.%s 撞 SQLite 写锁（第 %d 次，共 %d 次机会），%.1fs 后重试：%s",
                    fn.__name__, attempt, _BUSY_MAX_ATTEMPTS, delay, exc,
                )
                time.sleep(delay)
                slept += delay

    return wrapper


@_busy_retry
def ensure_jobs_columns() -> None:
    """幂等补列：jobs 表的队列字段（payload_json / worker_id / lease_until / attempts）。

    只在 jobs.py 内做（不动 database.py 地基文件）；Web 与 worker 启动时都会调用，
    旧库首次启动自动补列。ALTER TABLE 是 DDL，SQLite 会串行化，重入安全。
    """
    with get_db() as db:
        existing = {str(row.get("name") or "") for row in db.execute("PRAGMA table_info(jobs)")}
        for column, sql in _QUEUE_COLUMNS.items():
            if column not in existing:
                db.execute(sql)


def _now_iso(delta_seconds: int = 0) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=delta_seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _iso_to_dt(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _user_snapshot() -> dict[str, Any] | None:
    """入队时把当前请求用户快照进 payload——worker 执行时用它重建 _current_user()。

    旧实现靠 contextvars.copy_context() 把请求身份带进子线程；worker 是独立进程，
    必须持久化身份，禁止依赖 request contextvars。
    """
    from app.api.shared import _current_user, _is_service_token_request

    user = _current_user()
    snapshot: dict[str, Any] | None = None
    if user and user.get("id"):
        snapshot = {
            k: user.get(k)
            for k in (
                "id", "phone", "credits", "role", "bili_uid", "bili_name",
                "nickname", "display_pref", "created_at",
            )
        }
    return {"user": snapshot, "service_token_request": bool(_is_service_token_request())}


def last_chain_id(db, target_bvid: str) -> str | None:
    row = db.execute("""SELECT id FROM jobs WHERE target_bvid=?
        AND kind IN ('analysis_chain_standardize','analysis_chain_typed')
        ORDER BY created_at DESC, rowid DESC LIMIT 1""", (target_bvid,)).fetchone()
    return row["id"] if row else None


@_busy_retry
def create_job(
    kind: str,
    target_bvid: str | None = None,
    user_id: int | None = None,
    params: dict[str, Any] | None = None,
    identity: dict[str, Any] | None = None,
    exclusion_group_override: str | None = None,
    billing_segment: str | None = None,
    billing_duration_seconds: int | None = None,
    billing_segments: list[str] | None = None,
    billing_price_snapshots: list[dict[str, Any]] | None = None,
    panel_guard: tuple[int, str | None] | None = None,
) -> str:
    """创建持久化任务：参数/身份随 payload_json 落库，worker 据此重建执行。

    ``identity``：_user_snapshot() 的返回（含 user 快照 + service_token_request 标记）；
    不入队则默认取当前请求身份。params 必须 JSON 可序列化。
    """
    # EA-19：只在新任务进入持久队列前检查维护状态。worker 的认领/执行路径
    # 不检查此开关，因此已经 queued/running 的任务能够自然完成，不会被发版强杀。
    from app.services.maintenance import require_new_work_allowed
    require_new_work_allowed()

    job_id = uuid.uuid4().hex
    exclusion_group = exclusion_group_override if exclusion_group_override is not None else _exclusion_group_for_kind(kind)
    identity = identity if identity is not None else _user_snapshot()
    payload = {
        "params": params or {},
        "user": (identity or {}).get("user"),
        "service_token_request": bool((identity or {}).get("service_token_request")),
    }
    # 无登录身份的创建者（匿名或服务令牌）没有可持续的用户身份可供轮询，
    # 因此只给“本次创建响应”一枚任务自身持有凭证。它不等同服务令牌，也不
    # 会让服务令牌获得其它 job 的读取权限。
    needs_access_token = not (identity or {}).get("user")
    access_token = secrets.token_urlsafe(32) if needs_access_token else None
    access_token_hash = _access_token_hash(access_token) if access_token else None
    from app.services.credit_ledger import LedgerError, normalize_duration_seconds, stored_subtitle_chars
    from app.services.paragraph_summary import PARAGRAPH_JOB_KIND
    segments = [str(value).upper() for value in (billing_segments or ([billing_segment] if billing_segment else []))]
    article_chain = kind in ("analysis_chain_standardize", "analysis_chain_typed")
    paragraph = kind == PARAGRAPH_JOB_KIND
    if paragraph:
        if segments != ["P"] or not billing_price_snapshots:
            raise ValueError("分段任务必须携带明确确认的 P 报价")
    elif any(value not in ("A", "B") for value in segments) or len(set(segments)) != len(segments):
        raise ValueError("计费分段只能是互不重复的 A/B")
    duration = normalize_duration_seconds(billing_duration_seconds) if segments else None
    video_id = int((params or {}).get("video_id") or 0) if article_chain or paragraph else 0
    plan = [
        {"segment": segment, "billing_key": f"{job_id}:{segment}", "duration_seconds": duration}
        for segment in segments
    ]
    with get_db() as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            if panel_guard is not None:
                # 与扣点同一写锁。连接在报价后撤销，或同一报价已提交且任务很快失败，也不再扣第二笔。
                from app.services.extension_authorizations import PANEL_SCOPE
                grant_id, previous_job = panel_guard
                grant = db.execute("""SELECT scopes_json FROM extension_authorizations
                    WHERE id=? AND user_id=? AND revoked_at IS NULL AND expires_at>CURRENT_TIMESTAMP""",
                    (grant_id, user_id)).fetchone()
                if not article_chain or not grant or PANEL_SCOPE not in json.loads(grant["scopes_json"]):
                    raise LedgerError("插件授权已变化，请重新连接")
                if last_chain_id(db, target_bvid) != previous_job:
                    raise LedgerError("分析进度已变化，请刷新后重新确认")
            if article_chain or paragraph:
                account = db.execute("SELECT email_verified,phone_masked,banned FROM users WHERE id=?", (user_id,)).fetchone()
                if not identity_verified(account) or account.get("banned"):
                    raise LedgerError("分析申请需要已验证且正常的登录账号")
            if paragraph:
                from app.services.paragraph_summary import (
                    get_paragraph_summary_bundle, load_paragraph_source, require_paragraph_generation,
                )
                row = load_paragraph_source(db, video_id)
                if get_paragraph_summary_bundle(video_id, db=db)["has_outline"]:
                    raise LedgerError("已有分段概要，直接阅读即可")
                require_paragraph_generation(db, row)
            if article_chain:
                from app.services.creator_blocks import require_video
                require_video(db, video_id)
                summary = db.execute("SELECT 1 FROM summaries WHERE video_id=? AND summary_type='formal' AND is_official=1 AND COALESCE(publication_status,'published')='published' AND TRIM(content_markdown)<>''", (video_id,)).fetchone()
                from app.services import classification_v2
                current_classification = classification_v2.get_current(db, video_id)
                classification = classification_v2.completion_state(db, current_classification) == "completed" or (
                    kind == "analysis_chain_typed" and classification_v2.ready_for_typed_analysis(db, current_classification)
                )
                analysis = db.execute("SELECT content_json FROM analyses WHERE video_id=? AND is_official=1 AND COALESCE(publication_status,'published')='published' AND COALESCE(version_status,'current')='current' AND TRIM(content_markdown)<>'' ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
                b_complete = False
                if analysis:
                    try:
                        b_complete = json.loads(analysis.get("content_json") or "{}").get("structure", {}).get("status") == "completed"
                    except (ValueError, AttributeError):
                        pass
                # 价格和缺项在同一写锁内再次确认，堵住前一任务恰已完成的竞态。
                plan = [item for item in plan if not (item["segment"] == "A" and summary) and not (item["segment"] == "B" and b_complete)]
                if not summary and not any(item["segment"] == "A" for item in plan):
                    raise LedgerError("全文梳理尚未完成，请重新报价")
                if kind == "analysis_chain_typed" and not b_complete and not any(item["segment"] == "B" for item in plan):
                    raise LedgerError("专题尚未完成，请重新报价")
                if not plan and summary and classification and (kind == "analysis_chain_standardize" or b_complete):
                    raise LedgerError("已有所需正式结果，直接阅读即可")
            db.execute(
                """
                INSERT INTO jobs (id, kind, status, target_bvid, exclusion_group, user_id, video_id, stage, stage_label, progress, logs_json, payload_json, access_token_hash, attempts, billing_key, billing_segment, billing_duration_seconds, billing_plan_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    job_id, kind, "queued", target_bvid, exclusion_group, user_id, video_id if paragraph else None,
                    "queued", "任务已创建", 0, "[]", json.dumps(payload, ensure_ascii=False), access_token_hash,
                    plan[0]["billing_key"] if plan else None, plan[0]["segment"] if plan else None, duration,
                    json.dumps(plan, ensure_ascii=False, sort_keys=True) if plan else None,
                ),
            )
            if article_chain or paragraph:
                from app.services.runtime_ops import admit
                admit(db, 'analysis', job_id)
            if plan:
                if user_id is None:
                    raise RuntimeError("正式计费任务必须有登录用户")
                from app.services.credit_ledger import migrate_opening_balances, reserve_hold, price_quote
                confirmed = {item["segment"]: item for item in (billing_price_snapshots or [])}
                chars = stored_subtitle_chars(db, video_id) if video_id else 0
                priced = {item["segment"]: price_quote(item["segment"], duration, subtitle_chars=chars) for item in plan}
                if billing_price_snapshots is not None and any(confirmed.get(key) != value for key, value in priced.items()):
                    raise LedgerError("报价已变化，请重新确认积分")
                migrate_opening_balances(db, [int(user_id)])
                for item in plan:
                    segment = item["segment"]
                    reserve_hold(
                        db, user_id=int(user_id), billing_key=item["billing_key"], job_id=job_id,
                        segment=segment, duration_seconds=duration,
                        note="分段概要 AI 处理费预占" if paragraph else "任务入队预占",
                        price_snapshot=priced[segment],
                    )
            db.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            if db.in_transaction:
                db.execute("ROLLBACK")
            # 只把 J12 partial unique index 的冲突解释成去重。其它 IntegrityError
            # （NOT NULL/FK/CHECK/触发器/别的 UNIQUE）必须原样抛回，即使同键
            # winner 碰巧已存在也不能伪装成成功。
            if (
                not _is_j12_unique_conflict(exc)
                or exclusion_group is None
                or target_bvid is None
            ):
                raise
            winner = db.execute(
                """
                SELECT id
                FROM jobs
                WHERE target_bvid = ?
                  AND exclusion_group = ?
                  AND status IN ('queued', 'running')
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (target_bvid, exclusion_group),
            ).fetchone()
            if not winner:
                raise
            return str(winner["id"])
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    if access_token:
        tokens = dict(_CREATED_ANON_JOB_TOKENS.get())
        tokens[job_id] = access_token
        _CREATED_ANON_JOB_TOKENS.set(tokens)
    return job_id


def count_active_write_jobs() -> int:
    """发布闸门的等待口径：queued/running 且会产生/修改业务结果的任务数。

    ``_OFFICIAL_READ_KINDS`` 是明确只读的模型任务；其余（包括
    ``exclusion_group IS NULL`` 的用户自定义任务）都算写任务，不能因为不互斥
    就在发布时漏等。
    """
    read_kinds = tuple(sorted(_OFFICIAL_READ_KINDS))
    placeholders = ", ".join("?" for _ in read_kinds)
    with get_db() as db:
        row = db.execute(
            f"""
            SELECT COUNT(*) AS count
            FROM jobs
            WHERE status IN ('queued', 'running')
              AND kind NOT IN ({placeholders})
            """,
            read_kinds,
        ).fetchone()
    return int((row or {}).get("count") or 0)


@_busy_retry
def update_job(
    job_id: str,
    status: str | None = None,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    video_id: int | None = None,
    stage: str | None = None,
    stage_label: str | None = None,
    progress: int | None = None,
    *,
    expected_worker_id: str | None = None,
) -> bool:
    """更新任务；worker 执行上下文中只允许当前、未过期的租约持有者写入。

    返回 ``True`` 表示本次确实写入。租约丢失后的旧执行会得到 ``False``，
    这不是任务失败，更不能再把它写成 failed 覆盖新持有者。
    """
    owner = expected_worker_id if expected_worker_id is not None else _expected_owner_for(job_id)
    owner_sql, owner_params = _owner_clause(owner)
    with suspend_active_job_lease_guard(), get_db() as db:
        current = db.execute(
            f"SELECT * FROM jobs WHERE id = ?{owner_sql}",
            (job_id, *owner_params),
        ).fetchone()
        if not current:
            return False
        next_status = status or current["status"]
        next_stage = stage or current["stage"]
        next_label = stage_label or current["stage_label"]
        if (
            next_status == "failed" and current["status"] == "running"
            and current["stage"] not in ("running", "failed")
            and result is None
            and current["kind"] in ("analysis_chain_standardize", "analysis_chain_typed")
        ):
            # 异常退出会把 stage 改成 failed；保留当时实际阶段，供分析链公开状态定位。
            result = {"failure_stage": current["stage"]}
        # 阶段可以如实切换（例如 writing → structuring），但同一 job 对外的
        # 百分比不能倒退。不同子流程各自沿用旧进度标尺时，直接覆盖会造成
        # “已经 40%，切到结构化又变 20%”的假回退；重试/复用已保存正文同样适用。
        # 终态仍可把进度提升到 100，失败则保留已达到的真实进度。
        requested_progress = current["progress"] if progress is None else max(0, min(100, int(progress)))
        next_progress = max(int(current["progress"] or 0), requested_progress)
        started_at_sql = ""
        if next_status == "running" and current["status"] != "running":
            started_at_sql = ", started_at = COALESCE(started_at, CURRENT_TIMESTAMP)"
        # 终态清理租约：任务完成/失败后不再被 recover_stale_jobs 误重排
        lease_clear_sql = ""
        if next_status in _TERMINAL_STATUSES:
            lease_clear_sql = ", worker_id = NULL, lease_until = NULL"
        cur = db.execute(
            f"""
            UPDATE jobs
            SET status = ?, stage = ?, stage_label = ?, progress = ?,
                result_json = COALESCE(?, result_json),
                error = COALESCE(?, error),
                video_id = COALESCE(?, video_id),
                updated_at = CURRENT_TIMESTAMP
                {started_at_sql}
                {lease_clear_sql}
            WHERE id = ?{owner_sql}
            """,
            (
                next_status,
                next_stage,
                next_label,
                next_progress,
                json.dumps(result, ensure_ascii=False) if result is not None else None,
                error,
                video_id,
                job_id,
                *owner_params,
            ),
        )
        return cur.rowcount == 1


@_busy_retry
def append_job_log(job_id: str, message: str, *, expected_worker_id: str | None = None) -> bool:
    """追加日志，并和状态写入使用同一份租约所有权检查。"""
    owner = expected_worker_id if expected_worker_id is not None else _expected_owner_for(job_id)
    owner_sql, owner_params = _owner_clause(owner)
    with suspend_active_job_lease_guard(), get_db() as db:
        current = db.execute(
            f"SELECT logs_json FROM jobs WHERE id = ?{owner_sql}",
            (job_id, *owner_params),
        ).fetchone()
        if not current:
            return False
        try:
            logs = json.loads(current.get("logs_json") or "[]")
        except json.JSONDecodeError:
            logs = []
        logs.append(message)
        logs = logs[-80:]
        cur = db.execute(
            f"UPDATE jobs SET logs_json = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?{owner_sql}",
            (json.dumps(logs, ensure_ascii=False), job_id, *owner_params),
        )
        return cur.rowcount == 1


def _readable_error(exc: Exception) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    message = message.replace("\r\n", "\n").strip()
    if len(message) > 1200:
        message = message[:1200].rstrip() + "..."
    return message


def get_job(job_id: str) -> dict[str, Any] | None:
    with get_db() as db:
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not job:
        return None
    if job.get("result_json"):
        try:
            job["result"] = json.loads(job["result_json"])
        except json.JSONDecodeError:
            job["result"] = None
    if job.get("logs_json"):
        try:
            job["logs"] = json.loads(job["logs_json"])
        except json.JSONDecodeError:
            job["logs"] = []
    if job.get("payload_json"):
        try:
            job["payload"] = json.loads(job["payload_json"])
        except json.JSONDecodeError:
            job["payload"] = None
    return job


def find_active_job_by_bvid(
    bvid: str,
    *,
    kind: str | None = None,
    exclusion_group: str | None = "official_write",
) -> dict[str, Any] | None:
    """按视频和互斥组查活跃任务。

    旧调用不传参数时仍查 ``official_write``，所以现有官方写入路由的前置
    预检查不会把 official_read 任务误判成自己的去重 winner。新调用可传
    ``kind`` 自动换算所属组，或直接传 ``exclusion_group``；传 ``None`` 时
    查询不互斥的自制/实验任务。
    """
    normalized = bvid.strip()
    if not normalized:
        return None
    group = _exclusion_group_for_kind(kind) if kind is not None else exclusion_group
    with get_db() as db:
        group_condition = "j.exclusion_group IS NULL" if group is None else "j.exclusion_group = ?"
        parameters: tuple[Any, ...] = (normalized, normalized)
        if group is not None:
            parameters += (group,)
        return db.execute(
            f"""
            SELECT j.*
            FROM jobs j
            LEFT JOIN videos v ON v.id = j.video_id
            WHERE j.status IN ('queued', 'running')
              AND (
                v.bvid = ?
                OR j.target_bvid = ?
              )
              AND {group_condition}
            ORDER BY j.created_at DESC
            LIMIT 1
            """,
            parameters,
        ).fetchone()


@_busy_retry
def fail_stale_active_jobs(reason: str = "服务重启，旧任务线程已中止") -> int:
    """⚠️ 维护工具，**禁止**在 Web 启动时调用（E10-B：Web 重启不得把 queued/running 标 failed）。

    只用于显式人工清理（如确需废弃整批旧任务）。worker 场景的失联恢复走 recover_stale_jobs。
    """
    with get_db() as db:
        rows = db.execute(
            """
            SELECT id, logs_json
            FROM jobs
            WHERE status IN ('queued', 'running')
            """
        ).fetchall()
        for row in rows:
            try:
                logs = json.loads(row.get("logs_json") or "[]")
            except json.JSONDecodeError:
                logs = []
            logs.append(reason)
            logs = logs[-80:]
            db.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    stage = 'failed',
                    stage_label = '服务重启，任务已中止',
                    progress = 0,
                    error = ?,
                    logs_json = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (reason, json.dumps(logs, ensure_ascii=False), row["id"]),
            )
    return len(rows)


# =====================================================================
# Handler 注册：每个任务 kind 对应一个可重建的执行函数 (job_id, params)
# =====================================================================

_HANDLERS: dict[str, Callable[[str, dict[str, Any]], Any]] = {}


def register_handler(kind: str) -> Callable[[Callable], Callable]:
    """装饰器：把某个 kind 的执行函数注册进 worker 分发表。

    handler 签名：``def handler(job_id: str, params: dict) -> dict | Awaitable[dict]``。
    函数可以定义在任何模块（routes_* / backfill / prompts），worker 导入这些模块
    即完成注册。handler 内可自由 import asyncio 并 run 协程。
    """

    def deco(fn: Callable) -> Callable:
        _HANDLERS[kind] = fn
        return fn

    return deco


def _set_payload_identity(payload: dict[str, Any]) -> None:
    """worker 进程内重建请求身份：持久化的 user 快照 + service_token 来源标记。"""
    from app.api.shared import _set_request_user, _set_request_service_token

    _set_request_user(payload.get("user") or None)
    _set_request_service_token(bool(payload.get("service_token_request")))


def _result_outcome(result: Any) -> tuple[str, str | None]:
    """把 handler 的可观察结果归为成功、残缺或失败。

    不把业务里的 ``skipped`` 一概视作失败：它有时是合法的业务终态。这里只
    检查已经约定为“本次工作完整度”的字段：组件结构化、前向链和批次收尾。
    """
    if not isinstance(result, dict) or not result:
        return "failed", "handler 未返回可验证结果"

    classification = result.get('classification_v2')
    if isinstance(classification, dict) and (classification.get('status') == 'failed' or
            (classification.get('status') == 'skipped' and classification.get('reason') != 'already_classified')):
        return 'failed', str(classification.get('error') or classification.get('reason') or '分类未完成')

    structure_states: list[Any] = []
    if "structure_status" in result:
        structure_states.append(result.get("structure_status"))
    nested = result.get("results")
    if isinstance(nested, dict):
        for key in ("formal_summary", "quick_summary", "paragraph", "analysis"):
            artifact = nested.get(key)
            if isinstance(artifact, dict) and artifact.get("safety_empty") is True:
                return "failed", str(artifact.get("reason") or "模型因内容安全策略拒答")
        nested_analysis = nested.get("analysis")
        if isinstance(nested_analysis, dict):
            if "structure_status" in nested_analysis:
                structure_states.append(nested_analysis.get("structure_status"))
            structure = nested_analysis.get("structure")
            if isinstance(structure, dict) and "status" in structure:
                structure_states.append(structure.get("status"))
    for state in structure_states:
        if state == "completed":
            continue
        if state == "failed":
            return "failed", "组件结构化失败"
        if state == "partial":
            return "partial", "组件结构化不完整（partial）"
        if state in ("", None):
            return "failed", "组件结构化没有返回终态"
        return "failed", f"组件结构化未完成（{state}）"

    chain = result.get("chain")
    if isinstance(chain, dict):
        chain_status = chain.get("overall_status")
        if chain_status == "failed":
            return "failed", "前向分析链失败"
        if chain_status == "partial":
            if chain.get("non_knowledge"):
                # 分类把视频判为非知识是官方链的合法终点；后续步骤不适用不等于任务失败。
                return "completed", None
            return "partial", "前向分析链不完整（partial）"

    if "batch_status" in result and result.get("batch_status") != "completed":
        return "failed", f"批次未完成（{result.get('batch_status') or '缺少终态'}）"
    return "completed", None


def execute_job(
    job_id: str,
    payload: dict[str, Any] | None = None,
    lease_ok: Callable[[], bool] | None = None,
    worker_id: str | None = None,
) -> None:
    """worker 侧执行一个已认领的任务（job 已处于 running）。

    - 从持久 payload 重建身份（user / service_token 标记）；
    - 分发到注册的 handler；handler 返回 dict 或协程；
    - 收尾状态机与旧 run_job 一致：structure_status=='failed' 单独处理、
      succeeded/failed + 错误可读化。异常一律落 failed，绝不静默变成功。
    - ``lease_ok``：worker 传入的租约存活回调；执行完成但租约已丢失时
      不写任何收尾，避免覆盖已重排或新认领的执行。
    - ``worker_id``：认领者身份。worker 必传；保留默认值以兼容纯函数离线测试。
    """
    job = get_job(job_id)
    if not job:
        return
    owner = worker_id or (str(job.get("worker_id") or "").strip() or None)
    owner_token = _ACTIVE_JOB_OWNER.set((job_id, owner) if owner else None)
    lease_token = bind_active_job_lease(job_id, owner)
    try:
        kind = str(job.get("kind") or "")
        if payload is None:
            payload = job.get("payload") or {}
        params = payload.get("params") if isinstance(payload, dict) else {}
        handler = _HANDLERS.get(kind)
        if handler is None:
            append_job_log(job_id, f"任务类型未注册：{kind}")
            if not _release_job_billing(job_id, "任务类型未注册"):
                return
            update_job(job_id, "failed", error=f"未注册的任务类型: {kind}", stage="failed", stage_label="任务失败")
            return
        # 认领后到真正开始之间也可能已经过期/易主。写不进去就直接退出，
        # 不能让旧执行继续碰 handler 或在 except 里伪造失败。
        if not update_job(job_id, "running", stage="running", stage_label="任务开始执行", progress=5):
            logger.info("job %s 已非当前有效租约，跳过执行", job_id)
            return
        _set_payload_identity(payload)
        # L3：封禁可能发生在 worker 认领后。此时不启动 handler，避免任何
        # 正式写入；running 任务以明确的 cancelled 终态安全收尾，而不是伪造成功。
        if is_job_submitter_banned(job_id):
            if not _release_job_billing(job_id, "账号封禁，任务取消"):
                return
            with suspend_active_job_publication_guard():
                append_job_log(job_id, "账号已封禁：任务不再发布正式产物，已安全取消")
                update_job(job_id, "cancelled", result={"publication_suppressed": True, "reason": "submitter_banned"}, error="账号已封禁，任务未发布正式产物", stage="cancelled", stage_label="账号封禁，任务已取消")
            return
        # C1：所有正式任务（写入和只读的官方链）都在最外层固定为
        # mimo/mimo-v2.5。自制 prompt / 实验任务的 exclusion_group=None，
        # 不进入该上下文，继续走其独立的用户配置通道。
        if _exclusion_group_for_kind(kind) is not None:
            from app.services.llm import mimo_inflight_snapshot, mimo_strict_mode

            gate = mimo_inflight_snapshot()
            append_job_log(
                job_id,
                "C1 严格模型策略：mimo/mimo-v2.5，"
                f"全局实际请求在途上限={gate['limit']}",
            )
            with mimo_strict_mode():
                result = handler(job_id, params)
                if inspect.isawaitable(result):
                    result = asyncio.run(result)
        else:
            result = handler(job_id, params)
            if inspect.isawaitable(result):
                result = asyncio.run(result)
        if isinstance(result, dict) and result.get("publication_suppressed"):
            if not _release_job_billing(job_id, "账号封禁，运行中任务取消"):
                return
            with suspend_active_job_publication_guard():
                append_job_log(job_id, "账号已封禁：运行中任务未发布正式产物")
                update_job(job_id, "cancelled", result=result, error="账号已封禁，任务未发布正式产物", stage="cancelled", stage_label="账号封禁，任务已取消")
            return
        if lease_ok is not None and not lease_ok():
            # 执行期间租约丢失（如被 recover_stale_jobs 判定失联重排）：
            # 旧 holder 此刻连 failed/log 都不能写，避免覆盖新 holder 的状态。
            append_job_log(job_id, "执行完成但租约已丢失，结果不落成功；任务已重排由其他 worker 承接")
            return
        outcome, reason = _result_outcome(result)
        if outcome != "completed":
            if not _release_job_billing(job_id, reason or "任务失败", withdraw_candidates=True):
                return
            # 已落下的文章/局部组件可以保留，但 job 不能把残缺或失败宣称为成功。
            update_job(
                job_id,
                "failed",
                result=result,
                error=reason,
                video_id=result.get("video_id") if isinstance(result, dict) else None,
                stage="failed",
                stage_label="任务结果不完整" if outcome == "partial" else "任务失败",
            )
            return
        # 发布前复核提交者；候选、账本与成功状态在后续同一事务提交。
        if is_job_submitter_banned(job_id):
            if not _release_job_billing(job_id, "账号封禁，候选不公开", withdraw_candidates=True):
                return
            with suspend_active_job_publication_guard():
                update_job(job_id, "cancelled", result={"publication_suppressed": True, "reason": "submitter_banned"}, error="账号已封禁，候选未公开", stage="cancelled", stage_label="账号封禁，任务已取消")
            return
        # 候选公开与 jobs.succeeded 必须同一笔提交：不能先公开、再单独更新
        # job，否则进程恰在两步之间退出时 recover worker 会重跑已经公开的链。
        published_cards = _finalize_successful_job(job_id, result or {})
        from app.services.paragraph_summary import PARAGRAPH_JOB_KIND, export_paragraph_artifacts, get_paragraph_summary_bundle
        generated_paragraph = (kind == PARAGRAPH_JOB_KIND and result.get("status") == "generated"
                               or kind == "resume_classified_paragraph" and result.get("paragraph_status") == "generated")
        if generated_paragraph:
            try:
                with suspend_active_job_lease_guard():
                    summary = get_paragraph_summary_bundle(result["video_id"])["outline_summary"]
                    if summary and summary.get("source_job_id") == job_id:
                        export_paragraph_artifacts(summary)
            except Exception:
                logger.exception("分段概要已发布，导出文件生成失败: %s", job_id)
        # 旧卡的主次/去重/议题整理是发布后的 best-effort 补充，可能等待 LLM，
        # 因而不能持有上面的 SQLite 事务。此时 job 已 succeeded，候选也已公开；
        # 失败仅记录日志，不改变这条完整官方链的成功事实。
    except JobPublicationSuppressed:
        if not _release_job_billing(job_id, "执行中封禁，正式产物回滚", withdraw_candidates=True):
            return
        with suspend_active_job_publication_guard():
            append_job_log(job_id, "账号已在执行中被封禁：正式产物事务已回滚，任务已取消")
            update_job(job_id, "cancelled", result={"publication_suppressed": True, "reason": "submitter_banned"}, error="账号已封禁，任务未发布正式产物", stage="cancelled", stage_label="账号封禁，任务已取消")
    except JobLeaseLostError:
        # 提交护栏已经回滚旧执行的业务产物；此时 job 已由新 worker 接管或
        # 租约到期，旧 holder 不能再写日志/failed 覆盖它。
        logger.info("job %s 在发布业务产物前丢失租约，旧执行退出", job_id)
    except Exception as exc:
        if not _release_job_billing(job_id, f"任务异常：{exc.__class__.__name__}", withdraw_candidates=True):
            return
        append_job_log(job_id, f"任务失败：{exc.__class__.__name__}")
        update_job(
            job_id,
            "failed",
            error=_readable_error(exc),
            stage="failed",
            stage_label="任务失败",
        )
    finally:
        reset_active_job_lease(lease_token)
        _ACTIVE_JOB_OWNER.reset(owner_token)


# =====================================================================
# 原子认领 / 租约 / 失联恢复
# =====================================================================

@_busy_retry
def claim_next_jobs(worker_id: str, limit: int = 1, lease_seconds: int = 900) -> list[dict[str, Any]]:
    """原子认领 queued 任务：BEGIN IMMEDIATE 拿 SQLite 写锁后取任务并标记 running+租约。

    多 worker 进程并发调用时只有一方能拿到写锁，未拿到锁的一方读到的是已被认领后的
    状态（status != queued），天然不会重复认领同一 job。
    """
    claimed: list[dict[str, Any]] = []
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            rows = db.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at ASC, id ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            lease_until = _now_iso(lease_seconds)
            for row in rows:
                db.execute(
                    """
                    UPDATE jobs
                    SET status = 'running', worker_id = ?, lease_until = ?,
                        stage = 'running', stage_label = '任务开始执行', progress = 5,
                        started_at = COALESCE(started_at, CURRENT_TIMESTAMP),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (worker_id, lease_until, row["id"]),
                )
                row["worker_id"] = worker_id
                row["lease_until"] = lease_until
                row["status"] = "running"
                claimed.append(row)
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return claimed


@_busy_retry
def renew_job_lease(job_id: str, worker_id: str, lease_seconds: int = 900) -> int:
    """心跳续租。返回受影响行数：0 = 租约已被回收/任务已终态，执行方应立即停止。"""
    with get_db() as db:
        cur = db.execute(
            """
            UPDATE jobs SET lease_until = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND worker_id = ? AND status = 'running' AND lease_until >= ?
            """,
            (_now_iso(lease_seconds), job_id, worker_id, _now_iso()),
        )
        return cur.rowcount


@_busy_retry
def release_job(job_id: str, worker_id: str) -> None:
    """worker 异常退出/主动让出时：把仍由自己持有的 running job 放回队列。

    只有 worker_id 匹配且未终态才放行（防误抢他人/已完成的 job）。
    """
    with get_db() as db:
        db.execute(
            """
            UPDATE jobs SET status = 'queued', worker_id = NULL, lease_until = NULL,
                            stage = 'queued', stage_label = '任务已重新排队', progress = 0,
                            updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND worker_id = ? AND status = 'running' AND lease_until >= ?
            """,
            (job_id, worker_id, _now_iso()),
        )


@_busy_retry
def recover_stale_jobs(
    stale_after_seconds: int = 1800,
    max_attempts: int = 3,
    reason: str = "worker 失联，租约过期",
) -> tuple[int, int]:
    """worker 启动/周期巡检：把 lease 过期的 running job 重排回 queued（可重试）。

    返回 (requeued, failed)。attempts >= max_attempts 的 job 不再重排，标 failed
    （有可读日志，不静默变成功）。只处理租约已过期/无租约的 running job，
    绝不碰 web 重启后仍在 queued 的正常任务。
    """
    requeued = failed = 0
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            rows = db.execute(
                "SELECT * FROM jobs WHERE status = 'running' AND (lease_until IS NULL OR lease_until < ?)",
                (_now_iso(),),
            ).fetchall()
            for row in rows:
                attempts = int(row.get("attempts") or 0)
                job_id = row["id"]
                try:
                    logs = json.loads(row.get("logs_json") or "[]")
                except json.JSONDecodeError:
                    logs = []
                if attempts + 1 >= max_attempts:
                    logs.append(f"任务重试 {attempts + 1} 次仍未完成，标失败（{reason}）")
                    db.execute(
                        """
                        UPDATE jobs SET status = 'failed', stage = 'failed',
                            stage_label = '任务多次重试失败', error = ?, logs_json = ?,
                            worker_id = NULL, lease_until = NULL, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (f"{reason}；已重试 {attempts + 1} 次仍失败", json.dumps(logs, ensure_ascii=False), job_id),
                    )
                    for item in _billing_plan(row):
                        from app.services.credit_ledger import LedgerError, release_hold
                        try:
                            release_hold(db, billing_key=item["billing_key"], reason="worker 多次失联，任务失败")
                        except LedgerError as exc:
                            if "不能释放" not in str(exc):
                                raise
                    failed += 1
                else:
                    logs.append(f"{reason}，任务重排（第 {attempts + 1} 次）")
                    db.execute(
                        """
                        UPDATE jobs SET status = 'queued', stage = 'queued',
                            stage_label = '任务已重新排队', progress = 0,
                            worker_id = NULL, lease_until = NULL, attempts = ?,
                            logs_json = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (attempts + 1, json.dumps(logs, ensure_ascii=False), job_id),
                    )
                    requeued += 1
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return requeued, failed


def active_job_count() -> int:
    """当前租约有效的 running job 数（部署护栏用：有活跃任务时拒绝普通同步）。"""
    with get_db() as db:
        row = db.execute(
            "SELECT COUNT(*) AS c FROM jobs WHERE status = 'running' AND lease_until >= ?",
            (_now_iso(),),
        ).fetchone()
        return int(row["c"] or 0) if row else 0


# 兼容：旧 run_job(job_id, fn) 已删除（E10-B）。历史 import（如 shared.py）仍能 import，
# 但任何残留调用都会显式失败，避免静默退回 daemon thread 执行。


def run_job(job_id: str, fn: Callable) -> None:
    raise RuntimeError(
        "E10-B: run_job 已移除——任务不再在 Web 进程线程执行。"
        "请改用 create_job(kind, params=...) 入队，由独立 worker（server/app/worker.py）执行。"
        f"残留调用点：job_id={job_id}"
    )
