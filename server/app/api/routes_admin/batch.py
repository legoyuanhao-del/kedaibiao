"""批量分析/批量纠错路由（routes_admin 子模块）。端点 /admin/batch-analyze*、/admin/batch-rejudge*。"""
from __future__ import annotations

import contextvars

from ..shared import *
from app.core.config import load_batch_config
from app.services import taxonomy
from app.services.jobs import register_handler
from .correction import _launch_rejudge_batch

router = APIRouter()

@router.get("/admin/batch-analyze/candidates")
def batch_analyze_candidates(video_type: str = "", creator_id: int | None = None) -> dict[str, Any]:
    _require_admin()
    rows = _batch_candidates(video_type.strip(), creator_id)
    creators: dict[int, dict[str, Any]] = {}
    for row in rows:
        if row.get("creator_id"):
            creator = creators.setdefault(row["creator_id"], {"id": row["creator_id"], "name": row.get("creator_name") or "未知UP主", "video_count": 0})
            creator["video_count"] += 1
    return {"videos": rows, "creators": sorted(creators.values(), key=lambda item: (-item["video_count"], item["name"]))}

@router.post("/admin/batch-analyze")
def batch_analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """admin 批量补齐依赖链：标准总结 → 新判定器分类（含知识坐标），不自动跑类型化分析。

    - 必须复用 _ensure_analysis_pipeline（B1 铁律：不得另写绕过判定器的路径）；
    - 断点续跑：force=False，重跑时已有标准总结/当前分类的条目自动跳过；
    - 逐条真实结果：bvid / 是否新生成标准总结 / 分类结果 / 失败原因实时落 job.result_json；
    - 收尾诚实：任一条目未到终态（failed/中断）→ job 标 failed + batch_status='incomplete'。
    - 数量上限与并发节流读 config/batch.json（默认 100 条 / 并发 1，串行）。
    """
    admin = _require_admin()
    admin_user_id = int(admin["id"])
    batch_cfg = load_batch_config()
    max_batch_size = int(batch_cfg.get("max_batch_size") or 100)

    requested_ids = [int(v) for v in (payload.get("video_ids") or []) if str(v).isdigit()][:max_batch_size]
    rows = _batch_submission_rows(requested_ids)
    if not rows:
        return {"ok": True, "total": 0, "message": "没有选中可分析的视频（所选条目都已有标准总结与当前分类）"}

    # 同一时刻只允许一个批量任务，避免并发提交把服务打满
    active_batch = _find_active_batch_job()
    if active_batch:
        return {
            "ok": True,
            "already_running": True,
            "job_id": active_batch["id"],
            "total": len(rows),
            "queued": 0,
            "message": "已有批量分析任务在运行，请等待完成或查看其进度",
        }

    job_id = create_job(
        "batch_analyze", target_bvid=None, user_id=admin_user_id,
        params={"video_ids": requested_ids},
    )
    return {
        "ok": True,
        "total": len(rows),
        "queued": len(rows),
        "job_id": job_id,
        "max_batch_size": max_batch_size,
        "concurrency": int(batch_cfg.get("max_concurrent_items") or 1),
    }

@register_handler("batch_analyze")
def _job_batch_analyze(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.routes_analysis import _ensure_analysis_pipeline  # 惰性导入避免模块级循环依赖

    video_ids = [int(v) for v in (params.get("video_ids") or [])]
    batch_cfg = load_batch_config()
    rows = _batch_submission_rows(video_ids)
    result = _run_batch_analyze(rows, job_id, batch_cfg, _ensure_analysis_pipeline)
    if result.get("batch_status") != "completed":
        # 收尾诚实：未完成绝不报成功，让 execute_job 把 job 标 failed；result_json 保留逐条结果
        raise RuntimeError(
            f"批次未完成：completed={result.get('completed_count')} "
            f"failed={result.get('failed_count')} "
            f"未处理={result.get('total', 0) - result.get('done_count', 0)}"
        )
    return result

def _batch_submission_rows(requested_ids: list[int]) -> list[dict[str, Any]]:
    """校验可提交的批量条目：无官方标准总结 或 无当前分类（后者用于断点续跑）。"""
    if not requested_ids:
        return []
    placeholders = ",".join("?" for _ in requested_ids)
    with get_db() as db:
        return db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.part_title, v.source_type, v.creator_id,
                   c.name AS creator_name, {_video_type_expr("v")} AS video_type, v.saved_at
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            WHERE v.id IN ({placeholders})
              AND (
                NOT EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1)
                OR NOT EXISTS(SELECT 1 FROM video_classifications vc WHERE vc.video_id = v.id AND vc.is_current = 1)
              )
              AND {_visible_video_condition("v")}
            ORDER BY v.saved_at DESC
            """,
            tuple(requested_ids),
        ).fetchall()

def _find_active_batch_job(kind: str = "batch_analyze") -> dict[str, Any] | None:
    """当前是否有进行中的批量任务（queued/running）。"""
    with get_db() as db:
        return db.execute(
            "SELECT * FROM jobs WHERE kind = ? AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
            (kind,),
        ).fetchone()

def _mark_summary_origin_system(video_id: int) -> None:
    """保留原批量行为：本次新生成的标准总结标记 origin='system'。"""
    with get_db() as db:
        db.execute(
            "UPDATE summaries SET origin = 'system' WHERE id = (SELECT id FROM summaries WHERE video_id = ? AND summary_type = 'formal' ORDER BY id DESC LIMIT 1)",
            (video_id,),
        )

def _classification_record(clf: dict[str, Any], video_id: int) -> dict[str, Any]:
    """把 _maybe_classify_v2 的返回整理成前端可展示的分类结果（知识状态/内容领域/分析类型/node_id）。"""
    status = clf.get("status") or "unknown"
    rec: dict[str, Any] = {
        "status": status,
        "reason": clf.get("reason") or clf.get("error") or "",
    }
    if status != "done":
        return rec
    rec["knowledge_status"] = clf.get("knowledge_status")
    rec["path_text"] = clf.get("path_text")
    rec["analysis_type_id"] = clf.get("analysis_type_id")
    rec["analysis_type_name"] = ""
    rec["node_id"] = None
    rec["confidence"] = clf.get("confidence")
    rec["model"] = clf.get("model")
    atype_id = clf.get("analysis_type_id")
    if atype_id:
        with get_db() as db:
            atype = db.execute("SELECT name_zh FROM analysis_types WHERE type_id = ?", (atype_id,)).fetchone()
            rec["analysis_type_name"] = atype["name_zh"] if atype else ""
    # node_id 以落库为准（摘要里不直接给 node_id）
    with get_db() as db:
        cur = db.execute(
            "SELECT node_id FROM video_classifications WHERE video_id = ? AND is_current = 1",
            (video_id,),
        ).fetchone()
        rec["node_id"] = cur["node_id"] if cur else None
    return rec

def _run_one_batch_item(row: dict[str, Any], job_id: str, ensure_pipeline: Any) -> dict[str, Any]:
    """跑单条：_ensure_analysis_pipeline(video_id, job_id, force=False, include_analysis=False)。

    返回逐条真实结果：bvid / 是否新生成标准总结 / 分类结果 / 失败原因。
    """
    video_id = int(row["id"])
    bvid = row["bvid"]
    item: dict[str, Any] = {
        "video_id": video_id,
        "bvid": bvid,
        "title": row.get("title") or "",
        "creator_name": row.get("creator_name") or "",
        "status": "running",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary_created": False,
        "classification": None,
        "error": None,
    }
    append_job_log(job_id, f"[{bvid}] 开始：标准总结 → 新判定器分类")
    try:
        result = _run_async_safely(ensure_pipeline(video_id, job_id, force=False, include_analysis=False))
        fs = result.get("formal_summary") or {}
        summary_new = not bool(fs.get("skipped"))
        if summary_new:
            _mark_summary_origin_system(video_id)
        item["summary_created"] = summary_new

        clf = result.get("classification_v2") or {}
        item["classification"] = _classification_record(clf, video_id)
        clf_status = str(clf.get("status") or "unknown")
        # 终态判定：done → 完成；skipped(already_classified/not_recommended) → 目标态已满足，视为完成
        skipped_ok = clf_status == "skipped" and clf.get("reason") in ("already_classified", "not_recommended")
        if clf_status == "done" or skipped_ok:
            item["status"] = "completed"
            item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if skipped_ok:
                append_job_log(job_id, f"[{bvid}] 完成（分类跳过：{clf.get('reason')}）")
            else:
                append_job_log(job_id, f"[{bvid}] 完成")
        else:
            # 未到终态：先核对标准总结是否真的落库，给出诚实原因
            with get_db() as db:
                has_fs = db.execute(
                    "SELECT 1 FROM summaries WHERE video_id=? AND summary_type='formal' AND is_official=1",
                    (video_id,),
                ).fetchone()
            if not has_fs:
                item["error"] = "标准总结未生成（可能是模型拒答或字幕异常），分类无依据"
            else:
                reason = clf.get("reason") or clf.get("error") or f"classification status={clf_status}"
                item["error"] = f"分类未完成：{reason}"
            item["status"] = "failed"
            item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            append_job_log(job_id, f"[{bvid}] 失败：{item['error']}")
    except Exception as exc:
        item["status"] = "failed"
        item["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        append_job_log(job_id, f"[{bvid}] 失败：{item['error']}")
    return item

def _run_batch_analyze(rows: list[dict[str, Any]], job_id: str, batch_cfg: dict[str, Any], ensure_pipeline: Any) -> dict[str, Any]:
    """批量 runner：并发上限内逐条跑依赖链，每条完成即落盘结果（断点），收尾诚实。"""
    import concurrent.futures
    import threading

    total = len(rows)
    results: list[dict[str, Any] | None] = [None] * total
    max_workers = max(1, min(3, int(batch_cfg.get("max_concurrent_items") or 1)))
    lock = threading.Lock()

    def _persist() -> None:
        done_items = [r for r in results if r is not None]
        payload = {
            "batch_status": "running",
            "total": total,
            "done_count": len(done_items),
            "completed_count": sum(1 for r in done_items if r["status"] == "completed"),
            "failed_count": sum(1 for r in done_items if r["status"] == "failed"),
            "items": done_items,
        }
        update_job(job_id, progress=round(100 * len(done_items) / total) if total else 100, result=payload)

    def _worker(idx: int, row: dict[str, Any]) -> None:
        item = _run_one_batch_item(row, job_id, ensure_pipeline)
        with lock:
            results[idx] = item
            _persist()

    append_job_log(job_id, f"批次开始：{total} 条，并发 {max_workers}（{batch_cfg.get('max_batch_size')}）")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        # ContextVar 不会自动跨 ThreadPoolExecutor 传播。正式批次任务由
        # execute_job 注入的 MiMo 严格策略必须跟随每一条子视频，不能在线程
        # 边界悄悄退回普通模型策略。
        futures = []
        for i, row in enumerate(rows):
            context = contextvars.copy_context()
            futures.append(pool.submit(context.run, _worker, i, row))
        for fut in futures:
            try:
                fut.result()
            except Exception as exc:  # 理论上 _run_one_batch_item 已兜底；再兜一层避免整批炸掉
                append_job_log(job_id, f"批次 worker 异常：{type(exc).__name__}: {exc}")

    done_items = [r for r in results if r is not None]
    completed = sum(1 for r in done_items if r.get("status") == "completed")
    failed = sum(1 for r in done_items if r.get("status") == "failed")
    non_terminal = total - len(done_items)
    incomplete = failed > 0 or non_terminal > 0
    payload = {
        "batch_status": "incomplete" if incomplete else "completed",
        "total": total,
        "done_count": len(done_items),
        "completed_count": completed,
        "failed_count": failed,
        "items": done_items,
    }
    if incomplete:
        append_job_log(job_id, f"批次未完成：completed={completed} failed={failed} 未处理={non_terminal}")
    else:
        append_job_log(job_id, f"批次完成：completed={completed} failed=0")
    # 最终结果落盘（断点：重启后 result_json 保留完整逐条结果与最终 batch_status）
    update_job(job_id, result=payload)
    return payload

# ---- R1：批量重判（blueprint §2.12.4：新增二级簇后必须能批量重判待细分视频）----

def _batch_rejudge_candidates(
    video_type: str = "",
    creator_id: int | None = None,
    pending_subdivision: bool = False,
    l1_name: str = "",
) -> list[dict[str, Any]]:
    """可重判的候选：已有当前分类（is_current=1）的视频。

    pending_subdivision=True 时只返回挂在 depth==1 节点上的视频（待细分，
    新增二级簇后需要重判的那批）。depth 直接取自 taxonomy_nodes.depth，不加冗余字段。
    l1_name 按一级学科名过滤（K4：待细分筛选按学科看）。
    """
    params: list[Any] = []
    type_expr = _video_type_expr("v")
    where = [
        "EXISTS(SELECT 1 FROM video_classifications vc WHERE vc.video_id = v.id AND vc.is_current = 1)",
        _visible_video_condition("v"),
    ]
    if pending_subdivision:
        where.append(
            "EXISTS(SELECT 1 FROM video_classifications vc JOIN taxonomy_nodes tn ON tn.id = vc.node_id "
            "WHERE vc.video_id = v.id AND vc.is_current = 1 AND vc.knowledge_status = 'knowledge' AND tn.depth = 1)"
        )
    if video_type:
        where.append(f"{type_expr} = ?")
        params.append(video_type)
    if creator_id:
        where.append("v.creator_id = ?")
        params.append(int(creator_id))
    if l1_name:
        where.append(
            "EXISTS(SELECT 1 FROM video_classifications vc2 JOIN taxonomy_nodes tn2 ON tn2.id = vc2.node_id "
            "WHERE vc2.video_id = v.id AND vc2.is_current = 1 AND vc2.knowledge_status = 'knowledge' "
            "AND tn2.depth = 1 AND tn2.name = ?)"
        )
        params.append(l1_name)
    with get_db() as db:
        return db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.part_title, v.source_type, v.creator_id,
                   c.name AS creator_name, {type_expr} AS video_type, v.saved_at,
                   COALESCE((SELECT tn3.name FROM video_classifications vc3
                             JOIN taxonomy_nodes tn3 ON tn3.id = vc3.node_id
                             WHERE vc3.video_id = v.id AND vc3.is_current = 1 AND vc3.knowledge_status = 'knowledge'), '') AS l1_name
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            WHERE {' AND '.join(where)}
            ORDER BY v.saved_at DESC
            LIMIT 500
            """,
            params,
        ).fetchall()

@router.get("/admin/batch-rejudge/candidates")
def batch_rejudge_candidates(video_type: str = "", creator_id: int | None = None, pending_subdivision: bool = False, l1_name: str = "") -> dict[str, Any]:
    _require_admin()
    rows = _batch_rejudge_candidates(video_type.strip(), creator_id, bool(pending_subdivision), l1_name.strip())
    creators: dict[int, dict[str, Any]] = {}
    for row in rows:
        if row.get("creator_id"):
            creator = creators.setdefault(row["creator_id"], {"id": row["creator_id"], "name": row.get("creator_name") or "未知UP主", "video_count": 0})
            creator["video_count"] += 1
    # K4：学科筛选下拉——列出最新版本的全部一级学科（含当前无待细分的），
    # 供管理员按学科查看两类情况（有待细分 / 无待细分）
    l1_options: list[str] = []
    with get_db() as db:
        vid = taxonomy._latest_published_version_id(db)
        if vid is not None:
            rows_l1 = db.execute(
                "SELECT name FROM taxonomy_nodes WHERE version_id = ? AND depth = 1 ORDER BY name",
                (vid,),
            ).fetchall()
            l1_options = [r["name"] for r in rows_l1]
    return {"videos": rows, "creators": sorted(creators.values(), key=lambda item: (-item["video_count"], item["name"])), "l1_options": l1_options}

@router.post("/admin/batch-rejudge")
def batch_rejudge(payload: dict[str, Any]) -> dict[str, Any]:
    """admin 对勾选视频批量重判分类（force_classify=True，blueprint §2.12.4）。

    - 断点续跑：逐条结果实时落 job.result_json，重跑自动跳过已完成条目（前端按结果重试）；
    - 逐条真实结果：旧分类 / 新分类（node_id、path、confidence、reason）/ 失败原因；
    - 收尾诚实：任一条目未到终态 → job 标 failed + batch_status='incomplete'。
    - 不新增字段、不改 schema：旧记录由 set_classification 版本化转 is_current=0 并保留。
    """
    admin = _require_admin()
    admin_user_id = int(admin["id"])
    batch_cfg = load_batch_config()
    max_batch_size = int(batch_cfg.get("max_batch_size") or 100)
    requested_ids = [int(v) for v in (payload.get("video_ids") or []) if str(v).isdigit()][:max_batch_size]
    if not requested_ids:
        return {"ok": True, "total": 0, "message": "没有选中可重判的视频"}
    placeholders = ",".join("?" for _ in requested_ids)
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.creator_id, c.name AS creator_name
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.id IN ({placeholders})
              AND EXISTS(SELECT 1 FROM video_classifications vc WHERE vc.video_id = v.id AND vc.is_current = 1)
              AND {_visible_video_condition('v')}
            """,
            tuple(requested_ids),
        ).fetchall()
    if not rows:
        return {"ok": True, "total": 0, "message": "没有可重判的视频（所选条目均无当前分类）"}

    active_batch = _find_active_batch_job("batch_rejudge")
    if active_batch:
        return {
            "ok": True,
            "already_running": True,
            "job_id": active_batch["id"],
            "total": len(rows),
            "queued": 0,
            "message": "已有批量重判任务在运行，请等待完成或查看其进度",
        }

    job_id = _launch_rejudge_batch(rows, admin_user_id)
    return {
        "ok": True,
        "total": len(rows),
        "queued": len(rows),
        "job_id": job_id,
        "max_batch_size": max_batch_size,
        "concurrency": int(batch_cfg.get("max_concurrent_items") or 1),
    }

def _run_one_rejudge_item(row: dict[str, Any], job_id: str, ensure_pipeline: Any) -> dict[str, Any]:
    """重判单条：读旧分类 → force 重判 → 记录新旧对比。旧记录由 set_classification 版本化保留。"""
    from app.api.routes_analysis import _classification_snapshot
    from app.services import classification_v2

    video_id = int(row["id"])
    bvid = row["bvid"]
    item: dict[str, Any] = {
        "video_id": video_id,
        "bvid": bvid,
        "title": row.get("title") or "",
        "creator_name": row.get("creator_name") or "",
        "status": "running",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "old_classification": None,
        "current_classification": None,
        "legacy_before": None,
        "legacy_after": None,
        "error": None,
    }
    append_job_log(job_id, f"[{bvid}] 开始：重判分类")
    try:
        with get_db() as db:
            old = classification_v2.get_current(db, video_id)
            item["old_classification"] = _classification_snapshot(db, old)
            # B16：记录重判前的旧兜底字段，供审计对比（清理由 _ensure_analysis_pipeline
            # 在 force_classify=True 分支统一完成，口径同单视频 rejudge）。
            legacy = db.execute(
                "SELECT sub_category, sub_category_status, sub_category_status_reason FROM videos WHERE id=?",
                (video_id,),
            ).fetchone()
            item["legacy_before"] = legacy
        result = _run_async_safely(ensure_pipeline(video_id, job_id, force=False, include_analysis=False, force_classify=True))
        clf = result.get("classification_v2") or {}
        with get_db() as db:
            current = classification_v2.get_current(db, video_id)
            item["current_classification"] = _classification_snapshot(db, current)
            item["legacy_after"] = db.execute(
                "SELECT sub_category, sub_category_status, sub_category_status_reason FROM videos WHERE id=?",
                (video_id,),
            ).fetchone()
        clf_status = str(clf.get("status") or "unknown")
        if clf_status == "done":
            item["status"] = "completed"
            append_job_log(job_id, f"[{bvid}] 重判完成")
        elif clf_status == "skipped" and clf.get("reason") in ("already_classified", "not_recommended"):
            # force 下不应出现，但保险起见视为已满足终态
            item["status"] = "completed"
            append_job_log(job_id, f"[{bvid}] 重判跳过（{clf.get('reason')}）")
        else:
            item["status"] = "failed"
            item["error"] = f"重判未完成：{clf.get('reason') or clf.get('error') or clf_status}"
            append_job_log(job_id, f"[{bvid}] 失败：{item['error']}")
    except Exception as exc:
        item["status"] = "failed"
        item["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        append_job_log(job_id, f"[{bvid}] 失败：{item['error']}")
    item["completed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return item

def _run_batch_rejudge(rows: list[dict[str, Any]], job_id: str, batch_cfg: dict[str, Any], ensure_pipeline: Any) -> dict[str, Any]:
    """批量重判 runner：并发上限内逐条跑，每条完成即落盘结果（断点），收尾诚实。"""
    import concurrent.futures
    import threading

    total = len(rows)
    results: list[dict[str, Any] | None] = [None] * total
    max_workers = max(1, min(3, int(batch_cfg.get("max_concurrent_items") or 1)))
    lock = threading.Lock()

    def _persist() -> None:
        done_items = [r for r in results if r is not None]
        payload = {
            "batch_status": "running",
            "total": total,
            "done_count": len(done_items),
            "completed_count": sum(1 for r in done_items if r["status"] == "completed"),
            "failed_count": sum(1 for r in done_items if r["status"] == "failed"),
            "items": done_items,
        }
        update_job(job_id, progress=round(100 * len(done_items) / total) if total else 100, result=payload)

    def _worker(idx: int, row: dict[str, Any]) -> None:
        item = _run_one_rejudge_item(row, job_id, ensure_pipeline)
        with lock:
            results[idx] = item
            _persist()

    append_job_log(job_id, f"批次开始：{total} 条，并发 {max_workers}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        # 同上：保留正式任务的严格模型上下文，防止批量纠错的子线程降级。
        futures = []
        for i, row in enumerate(rows):
            context = contextvars.copy_context()
            futures.append(pool.submit(context.run, _worker, i, row))
        for fut in futures:
            try:
                fut.result()
            except Exception as exc:
                append_job_log(job_id, f"批次 worker 异常：{type(exc).__name__}: {exc}")

    done_items = [r for r in results if r is not None]
    completed = sum(1 for r in done_items if r.get("status") == "completed")
    failed = sum(1 for r in done_items if r.get("status") == "failed")
    non_terminal = total - len(done_items)
    incomplete = failed > 0 or non_terminal > 0
    payload = {
        "batch_status": "incomplete" if incomplete else "completed",
        "total": total,
        "done_count": len(done_items),
        "completed_count": completed,
        "failed_count": failed,
        "items": done_items,
    }
    if incomplete:
        append_job_log(job_id, f"批次未完成：completed={completed} failed={failed} 未处理={non_terminal}")
    else:
        append_job_log(job_id, f"批次完成：completed={completed} failed=0")
    update_job(job_id, result=payload)
    return payload

@register_handler("batch_rejudge")
def _job_batch_rejudge(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.core.config import load_batch_config
    from app.api.routes_analysis import _ensure_analysis_pipeline  # 惰性导入避免模块级循环依赖

    rows = [dict(r) for r in (params.get("rows") or [])]
    if not rows:
        return {"batch_status": "completed", "total": 0, "completed_count": 0, "failed_count": 0, "done_count": 0, "items": []}
    batch_cfg = load_batch_config()
    result = _run_batch_rejudge(rows, job_id, batch_cfg, _ensure_analysis_pipeline)
    if result.get("batch_status") != "completed":
        raise RuntimeError(
            f"批次未完成：completed={result.get('completed_count')} "
            f"failed={result.get('failed_count')} "
            f"未处理={result.get('total', 0) - result.get('done_count', 0)}"
        )
    return result
