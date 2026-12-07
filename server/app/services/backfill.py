"""存量补救后台服务：扫描并分批修复拒答污染、缺卡、旧版卡。

设计原则：
- 扫描只读，先给体检报告；
- 每批 5 个串行跑，VPS 1.9GB 内存扛得住；
- 状态落库(backfill_state)，支持暂停/继续/服务重启后续跑；
- 单个视频失败不阻塞整批；
- 复用 _generate_video_artifact 与 extract_knowledge_points_v2，不再造轮子。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.core.database import get_db
from app.services.jobs import append_job_log, create_job, register_handler, update_job
from app.services.llm import _is_content_safety_rejection


LATEST_KNOWLEDGE_VERSION = "phase1-analysis"
BATCH_SIZE = 5
PER_VIDEO_TIMEOUT = 600  # 单个视频单动作最多 10 分钟
MAX_RETRIES = 1  # 失败后额外再试 1 次，共 2 次

# 阶段二终止后，存量补救只保留三类
VALID_BACKFILL_CATEGORIES = {
    "rejectedSummary",
    "rejectedAnalysis",
}

logger = logging.getLogger(__name__)


def _load_state() -> dict[str, Any] | None:
    """读取当前补救状态（单行记录，id=1）。"""
    with get_db() as db:
        row = db.execute("SELECT * FROM backfill_state WHERE id = 1").fetchone()
    if not row:
        return None
    return _parse_state_row(row)


def _parse_state_row(row: dict[str, Any]) -> dict[str, Any]:
    def _json(col: str, default: Any) -> Any:
        value = row.get(col)
        if not value:
            return default
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default

    return {
        "id": row["id"],
        "status": row["status"],
        "queue": _json("queue_json", []),
        "currentIndex": row["current_index"],
        "batchSize": row["batch_size"],
        "results": _json("results_json", []),
        "jobId": row["job_id"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _ensure_state() -> dict[str, Any]:
    """确保存在 id=1 的状态行，返回初始状态。"""
    with get_db() as db:
        row = db.execute("SELECT id FROM backfill_state WHERE id = 1").fetchone()
        if not row:
            db.execute(
                """
                INSERT INTO backfill_state (id, status, queue_json, current_index, batch_size, results_json, job_id)
                VALUES (1, 'idle', '[]', 0, ?, '[]', NULL)
                """,
                (BATCH_SIZE,),
            )
    state = _load_state()
    assert state is not None
    return state


def _update_state(**kwargs: Any) -> None:
    """增量更新状态行。允许字段：status, queue_json/current_index/batch_size/results_json/job_id。"""
    allowed = {"status", "queue_json", "current_index", "batch_size", "results_json", "job_id"}
    if not kwargs:
        return
    fields = []
    values = []
    for key, value in kwargs.items():
        if key not in allowed:
            continue
        fields.append(f"{key} = ?")
        if key in ("queue_json", "results_json") and not isinstance(value, str):
            values.append(json.dumps(value, ensure_ascii=False))
        else:
            values.append(value)
    if not fields:
        return
    values.append(1)
    with get_db() as db:
        db.execute(
            f"UPDATE backfill_state SET {', '.join(fields)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            tuple(values),
        )


def scan_backfill_targets(
    categories: set[str] | None = None,
    video_ids: set[int] | None = None,
) -> dict[str, Any]:
    """只读扫描：返回三类问题视频清单。

    categories 可选控制只返回哪些类别：rejectedSummary / rejectedAnalysis / missingCards / outdatedCards。
    video_ids 可选进一步限定只考虑哪些 video_id。
    """
    # 类别过滤：阶段二终止后，旧版观点卡类别不再扫描
    active = set(categories) if categories else {
        "rejectedSummary",
        "rejectedAnalysis",
        }

    rejected_summary: dict[int, dict[str, Any]] = {}
    rejected_analysis: dict[int, dict[str, Any]] = {}
    missing_rows: list[dict[str, Any]] = []

    with get_db() as db:
        if "rejectedSummary" in active:
            summary_rows = db.execute(
                """
                SELECT s.video_id, s.summary_type, s.content_markdown, v.bvid, v.title
                FROM summaries s
                JOIN videos v ON v.id = s.video_id
                WHERE s.is_official = 1 AND s.summary_type IN ('quick', 'formal')
                """
            ).fetchall()
            for row in summary_rows:
                if video_ids and row["video_id"] not in video_ids:
                    continue
                if not _is_content_safety_rejection(row["content_markdown"] or ""):
                    continue
                item = rejected_summary.setdefault(
                    row["video_id"],
                    {"videoId": row["video_id"], "bvid": row["bvid"], "title": row["title"], "summaryTypes": []},
                )
                if row["summary_type"] not in item["summaryTypes"]:
                    item["summaryTypes"].append(row["summary_type"])

        if "rejectedAnalysis" in active:
            analysis_rows = db.execute(
                """
                SELECT a.video_id, a.content_markdown, v.bvid, v.title
                FROM analyses a
                JOIN videos v ON v.id = a.video_id
                WHERE a.is_official = 1
                """
            ).fetchall()
            for row in analysis_rows:
                if video_ids and row["video_id"] not in video_ids:
                    continue
                if not _is_content_safety_rejection(row["content_markdown"] or ""):
                    continue
                rejected_analysis.setdefault(
                    row["video_id"],
                    {"videoId": row["video_id"], "bvid": row["bvid"], "title": row["title"]},
                )

    def _video_key(vid: int) -> dict[str, Any]:
        return {
            "videoId": vid,
            "bvid": "",
            "title": "",
            "actions": [],
            "summaryTypes": [],
        }

    queue_map: dict[int, dict[str, Any]] = {}
    if "rejectedSummary" in active:
        for item in rejected_summary.values():
            entry = queue_map.setdefault(item["videoId"], _video_key(item["videoId"]))
            entry["bvid"] = item["bvid"]
            entry["title"] = item["title"]
            entry["summaryTypes"] = item["summaryTypes"]
            entry.setdefault("categories", []).append("rejectedSummary")
            if "regenerate_summary" not in entry["actions"]:
                entry["actions"].append("regenerate_summary")
    if "rejectedAnalysis" in active:
        for item in rejected_analysis.values():
            entry = queue_map.setdefault(item["videoId"], _video_key(item["videoId"]))
            entry["bvid"] = item["bvid"]
            entry["title"] = item["title"]
            entry.setdefault("categories", []).append("rejectedAnalysis")
            if "regenerate_analysis" not in entry["actions"]:
                entry["actions"].append("regenerate_analysis")
    # 统一排序：按 video_id 稳定顺序，方便续跑
    queue = sorted(queue_map.values(), key=lambda x: x["videoId"])

    return {
        "latestVersion": LATEST_KNOWLEDGE_VERSION,
        "queue": queue,
        "rejectedSummary": {"count": len(rejected_summary), "videos": list(rejected_summary.values())},
        "rejectedAnalysis": {"count": len(rejected_analysis), "videos": list(rejected_analysis.values())},
        "missingCards": {"count": len(missing_rows), "videos": [{"videoId": r["video_id"], "bvid": r["bvid"], "title": r["title"]} for r in missing_rows]},
        "total": len(queue),
    }


def reset_backfill_queue(
    categories: set[str] | None = None,
    video_ids: set[int] | None = None,
) -> dict[str, Any]:
    """重新扫描并写入新队列，状态重置到起始。支持类别/指定视频过滤。"""
    report = scan_backfill_targets(categories=categories, video_ids=video_ids)
    _ensure_state()
    _update_state(
        status="idle",
        queue_json=report["queue"],
        current_index=0,
        batch_size=BATCH_SIZE,
        results_json=[],
        job_id=None,
    )
    return report


async def _run_with_retries(coro_factory, retries: int = MAX_RETRIES):
    """执行异步任务，失败时按 retries 重试。coro_factory 是返回协程的工厂，避免协程无法重跑。"""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return await asyncio.wait_for(coro_factory(), timeout=PER_VIDEO_TIMEOUT)
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(2 * (attempt + 1))
    raise last_exc or RuntimeError("未知错误")


async def _process_one(
    item: dict[str, Any],
    job_id: str,
    admin_user_id: int,
    generate_artifact_fn,
) -> dict[str, Any]:
    """处理单个视频：按 actions 执行所需补救。"""
    video_id = int(item["videoId"])
    bvid = item["bvid"]
    actions = list(item.get("actions") or [])
    summary_types = list(item.get("summaryTypes") or [])
    result: dict[str, Any] = {
        "videoId": video_id,
        "bvid": bvid,
        "actions": actions,
        "ok": [],
        "fail": [],
        "skipped": [],
    }

    # 1. 修复拒答的标准总结（quick/formal）
    # _generate_video_artifact 的 artifact_type 是 quick_summary / formal_summary
    for summary_type in summary_types:
        artifact_type = f"{summary_type}_summary"
        action = f"regenerate_summary_{summary_type}"
        try:
            # 先删掉受污染的官方总结，让新结果能占官方位
            with get_db() as db:
                db.execute(
                    "DELETE FROM summaries WHERE video_id = ? AND summary_type = ? AND is_official = 1",
                    (video_id, summary_type),
                )
            await _run_with_retries(lambda: generate_artifact_fn(video_id, artifact_type, force=True, job_id=job_id))
            result["ok"].append(action)
        except Exception as exc:
            result["fail"].append({"action": action, "error": _short_error(exc)})

    # 2. 修复拒答的类型化分析
    if "regenerate_analysis" in actions:
        from app.services.classification_v2 import is_non_knowledge
        with get_db() as db:
            non_knowledge = is_non_knowledge(db, video_id)
        if non_knowledge:
            result["skipped"].append(
                {"action": "regenerate_analysis", "reason": "视频已判定为非知识类，官方类型化分析入口已锁死"}
            )
        else:
            try:
                with get_db() as db:
                    db.execute("DELETE FROM analyses WHERE video_id = ? AND is_official = 1", (video_id,))
                await _run_with_retries(lambda: generate_artifact_fn(video_id, "analysis", force=True, job_id=job_id))
                result["ok"].append("regenerate_analysis")
            except Exception as exc:
                result["fail"].append({"action": "regenerate_analysis", "error": _short_error(exc)})

    return result


def _short_error(exc: Exception) -> str:
    text = f"{exc.__class__.__name__}: {exc}".strip()
    if len(text) > 300:
        text = text[:300] + "..."
    return text


async def _run_backfill_loop(job_id: str, admin_user_id: int, generate_artifact_fn) -> dict[str, Any]:
    """存量补救主循环（E10-B：由独立 worker 的 handler 调用，不再是 Web 后台线程）。"""
    state = _load_state()
    if not state or state.get("status") != "running":
        return {"status": "idle", "message": "状态不是运行中"}

    queue = state["queue"]
    current_index = int(state.get("currentIndex") or 0)
    results = list(state.get("results") or [])
    batch_size = int(state.get("batchSize") or BATCH_SIZE)
    total = len(queue)

    if total == 0:
        _update_state(status="completed", current_index=0)
        update_job(job_id, stage="completed", stage_label="队列空，无需补救", progress=100)
        return {"completed": True, "total": 0}

    while current_index < total:
        # 每跑完一个视频都重新读状态，响应暂停/继续
        state = _load_state()
        if not state or state.get("status") != "running":
            break

        item = queue[current_index]
        batch_no = current_index // batch_size + 1
        total_batches = (total + batch_size - 1) // batch_size
        progress = int(current_index / total * 100)
        stage_label = f"第 {batch_no}/{total_batches} 批 · {item.get('bvid') or item.get('videoId')}"
        update_job(job_id, stage="running", stage_label=stage_label, progress=progress)
        append_job_log(job_id, f"[{current_index + 1}/{total}] {item.get('bvid') or item.get('videoId')} · {', '.join(item.get('actions', []))}")

        try:
            outcome = await _process_one(item, job_id, admin_user_id, generate_artifact_fn)
        except Exception as exc:
            # _process_one 内部已捕获单动作异常，这里防最后一层
            outcome = {
                "videoId": item.get("videoId"),
                "bvid": item.get("bvid"),
                "actions": item.get("actions"),
                "ok": [],
                "fail": [{"action": "overall", "error": _short_error(exc)}],
                "skipped": [],
            }

        results.append(outcome)
        current_index += 1
        _update_state(current_index=current_index, results_json=results)

    # 收尾
    final_status = "completed" if current_index >= total else "paused"
    state = _load_state()
    if state and state.get("status") == "running":
        _update_state(status=final_status)

    if final_status == "completed":
        update_job(
            job_id,
            status="succeeded",
            stage="completed",
            stage_label="存量补救完成",
            progress=100,
            result={"completed": True, "total": total, "processed": current_index},
        )
        return {"completed": True, "total": total, "processed": current_index}

    # 被暂停(正常)或状态异常(失败)。暂停是干净退出，不应标失败，否则任务列表会误报失败。
    is_paused = bool(state and state.get("status") == "paused")
    update_job(
        job_id,
        status="succeeded" if is_paused else "failed",
        stage="paused",
        stage_label="已暂停，可点击继续" if is_paused else "补救中断",
        progress=int(current_index / total * 100) if total else 0,
        result={"completed": False, "total": total, "processed": current_index},
    )
    return {"completed": False, "total": total, "processed": current_index}


@register_handler("remediation_backfill")
async def _job_remediation_backfill(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.shared import _generate_video_artifact  # 惰性导入避免模块级循环依赖

    return await _run_backfill_loop(
        job_id, int(params.get("admin_user_id") or 0), _generate_video_artifact,
    )


def _queue_is_compatible(queue: list[dict[str, Any]], allowed: set[str]) -> bool:
    """检查队列里的条目是否都来自当前允许的类别（用于清掉旧/不兼容的遗留队列）。"""
    for item in queue:
        cats = item.get("categories") or []
        if not cats:
            return False
        if not set(cats).issubset(allowed):
            return False
    return True


def start_backfill_job(
    admin_user_id: int,
    generate_artifact_fn,
    categories: set[str] | None = None,
    video_ids: set[int] | None = None,
) -> dict[str, Any]:
    """启动新的补救任务；若已有运行中任务则返回现有任务。支持类别/指定视频过滤。"""
    state = _load_state()
    if state and state.get("status") == "running":
        return {"status": "running", "state": state, "message": "已有运行中的补救任务"}

    allowed = set(categories) if categories else VALID_BACKFILL_CATEGORIES

    # 如果传了过滤条件、或之前是 completed/无队列、或队列不兼容当前类别，都重新扫描
    needs_reset = (
        categories is not None
        or video_ids is not None
        or not state
        or state.get("status") == "completed"
        or not state.get("queue")
        or not _queue_is_compatible(state["queue"], allowed)
    )
    if needs_reset:
        report = reset_backfill_queue(categories=categories, video_ids=video_ids)
    else:
        report = {
            "queue": state["queue"],
            "total": len(state["queue"]),
        }

    _ensure_state()
    job_id = create_job(
        "remediation_backfill", target_bvid=None, user_id=admin_user_id,
        params={
            "admin_user_id": admin_user_id,
            "categories": sorted(categories) if categories else None,
            "video_ids": sorted(video_ids) if video_ids else None,
        },
    )
    _update_state(status="running", job_id=job_id)
    return {"status": "running", "job_id": job_id, "state": _load_state()}


def pause_backfill() -> dict[str, Any]:
    """暂停当前任务。"""
    state = _load_state()
    if not state:
        return {"status": "idle"}
    _update_state(status="paused")
    return {"status": "paused", "state": _load_state()}


def resume_backfill(
    admin_user_id: int,
    generate_artifact_fn,
    categories: set[str] | None = None,
    video_ids: set[int] | None = None,
) -> dict[str, Any]:
    """从 paused 或错误状态继续。支持重新指定过滤条件（会重建队列）。"""
    state = _load_state()
    if state and state.get("status") == "running":
        return {"status": "running", "state": state, "message": "已有运行中的补救任务"}

    allowed = set(categories) if categories else VALID_BACKFILL_CATEGORIES
    queue_ok = bool(state and state.get("queue") and _queue_is_compatible(state["queue"], allowed))

    if categories is not None or video_ids is not None or not queue_ok:
        return start_backfill_job(
            admin_user_id,
            generate_artifact_fn,
            categories=categories,
            video_ids=video_ids,
        )

    _ensure_state()
    job_id = create_job(
        "remediation_backfill", target_bvid=None, user_id=admin_user_id,
        params={
            "admin_user_id": admin_user_id,
            "categories": sorted(categories) if categories else None,
            "video_ids": sorted(video_ids) if video_ids else None,
        },
    )
    _update_state(status="running", job_id=job_id)
    return {"status": "running", "job_id": job_id, "state": _load_state()}
