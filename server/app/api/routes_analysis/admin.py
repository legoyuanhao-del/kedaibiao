"""管理路由（routes_analysis 子模块）。端点：video-type-override、issue backfill、rejudge(-sweep)、
reanalyze-mismatched-sweep、backfill/*、generate-official-prompt-async；对应 handler。"""
from __future__ import annotations

from ..shared import *
from app.services.jobs import register_handler
from app.services.official_prompt import generate_official_prompt_and_analysis
from app.services import classification_v2
from app.services.backfill import pause_backfill, reset_backfill_queue, resume_backfill, scan_backfill_targets, start_backfill_job
from .analysis import (
    NON_KNOWLEDGE_SUB_CATEGORY,
    _ensure_analysis_pipeline,
    _assert_m2_source,
    _has_formal_summary,
    _maybe_auto_assign_sub_category,
    _promote_generated_analysis_to_current,
)

router = APIRouter()

@router.post("/admin/videos/{video_key}/video-type-override")
def set_video_type_override(video_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """T-4：单条视频大类 override（最高优先级，不动 UP主，产品方 2026-06-30 方案 b）。
    传 video_type 设置；传空/null 清除。设置后清掉旧小分类——下次类型化分析（走依赖链）会在新大类下重判小分类。
    地基（_video_type_expr + schema）= 汇总线程；本端点为最小可用入口；前端 UI 交 Kimi。"""
    video_id = _resolve_video_id(video_key)
    _require_admin()
    override = (str(payload.get("video_type") or "").strip()) or None
    if override is not None and override not in VIDEO_TYPES:
        raise HTTPException(status_code=400, detail="invalid video_type")
    with get_db() as db:
        if not db.execute("SELECT 1 FROM videos WHERE id=?", (video_id,)).fetchone():
            raise HTTPException(status_code=404, detail="video not found")
        db.execute(
            """
            UPDATE videos
            SET video_type_override=?, sub_category=NULL,
                sub_category_status=NULL, sub_category_status_reason=NULL
            WHERE id=?
            """,
            (override, video_id),
        )
    return {"status": "ok", "video_type_override": override, "note": "小分类已清空，下次类型化分析将在新大类下重判"}

@router.post("/admin/videos/{video_key}/rejudge")
def rejudge_video_subcategory(video_key: str) -> dict[str, Any]:
    """一键重新判定：保留现行分类，待候选成功发布时原子替换。

    R1（blueprint §2.12.4）：废除"写入即锁死"——force_classify=True 显式重判新分类体系
    （video_classifications），旧记录由 set_classification 自动转 is_current=0 并保留在库；
    不再被"已有 current 分类 → 跳过"挡回去。给前端"重新判定"按钮用，也用于判据改进后对存量重判。
    include_analysis=False：只补齐到重判分类，不强制生成类型化分析。
    """
    video_id = _resolve_video_id(video_key)
    user = _require_admin()
    with get_db() as db:
        video = db.execute("SELECT id, bvid, page_number, source_type FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")

        _assert_m2_source(db, video_id)
        # R1：读旧分类供重判前后对比（旧记录由 set_classification 版本化转历史，不手工删）
        old = classification_v2.get_current(db, video_id)
    job_id = create_job(
        "rejudge_subcategory", target_bvid=_job_target_key(video), user_id=user.get("id"),
        params={"video_id": video_id, "old": (dict(old) if old else None)},
    )

    return {"job_id": job_id, "status": "queued"}

@register_handler("rejudge_subcategory")
async def _job_rejudge_subcategory(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    video_id = int(params["video_id"])
    old = params.get("old")
    result = await _ensure_analysis_pipeline(
        video_id, job_id, force=False, include_analysis=False, force_classify=True,
    )
    clf = result.get("classification_v2") or {}
    with get_db() as db:
        current = classification_v2.for_job(db, video_id, job_id)
        row = db.execute(
            "SELECT sub_category, sub_category_status, sub_category_status_reason FROM videos WHERE id=?",
            (video_id,),
        ).fetchone()
        old_snapshot = _classification_snapshot(db, old)
        new_snapshot = _classification_snapshot(db, current)
    return {
        "classification_v2": clf,
        "old_classification": old_snapshot,
        "current_classification": new_snapshot,
        "sub_category": row.get("sub_category") if row else None,
        "sub_category_status": row.get("sub_category_status") if row else None,
        "reason": row.get("sub_category_status_reason") if row else None,
    }

def _classification_snapshot(db, rec: dict[str, Any]) -> dict[str, Any] | None:
    """把一条 video_classifications 记录变成可展示/可对比的快照（含节点路径与类型名）。"""
    if not rec:
        return None
    node_name = None
    if rec.get("node_id") is not None:
        node = db.execute("SELECT name FROM taxonomy_nodes WHERE id = ?", (int(rec["node_id"]),)).fetchone()
        node_name = node["name"] if node else None
    type_name = None
    if rec.get("analysis_type_id"):
        atype = db.execute("SELECT name_zh FROM analysis_types WHERE type_id = ?", (rec["analysis_type_id"],)).fetchone()
        type_name = atype["name_zh"] if atype else None
    return {
        "id": rec.get("id"),
        "knowledge_status": rec.get("knowledge_status"),
        "node_id": rec.get("node_id"),
        "node_name": node_name,
        "path_text": rec.get("path_text"),
        "analysis_type_id": rec.get("analysis_type_id"),
        "analysis_type_name": type_name,
        "confidence": rec.get("confidence"),
        "reason": rec.get("reason"),
        "is_current": rec.get("is_current"),
        "classification_version": rec.get("classification_version"),
    }

@router.post("/admin/videos/rejudge-sweep")
def trigger_rejudge_sweep(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """一次性完整性补丁（blueprint §2.8.1）：扫"有标准总结但小分类空/pending"的视频（含旧 not_recommended 的 NULL），
    逐个清状态→重跑依赖链补小分类（结果=真类 / 非知识类 / pending / 未命中）。清存量"标准化没做完整"脏数据。
    已定的"非知识类"(sub_category 非空)不在内。in-app job（standalone 跑 LLM 会卡死）。payload.limit 可选（小批测试）。"""
    user = _require_admin()
    limit = int((payload or {}).get("limit") or 0)
    job_id = create_job(
        "rejudge_sweep", target_bvid=None, user_id=user.get("id"), params={"limit": limit},
    )

    return {"job_id": job_id, "status": "queued"}

@register_handler("rejudge_sweep")
async def _job_rejudge_sweep(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    import asyncio

    limit = int(params.get("limit") or 0)
    with get_db() as db:
        rows = db.execute(
            f"""SELECT v.id, v.bvid FROM videos v
            WHERE EXISTS(SELECT 1 FROM summaries s WHERE s.video_id=v.id
              AND s.summary_type='formal' AND s.is_official=1 AND s.publication_status='published'
              AND TRIM(s.content_markdown)<>'') AND {_visible_video_condition('v')}
              AND NOT {_non_knowledge_condition('v')} ORDER BY v.id"""
        ).fetchall()
        vids = [(r["id"], r["bvid"]) for r in rows if classification_v2.completion_state(
            db, classification_v2.get_current(db, r["id"])) != "completed"]
    if limit:
        vids = vids[:limit]
    append_job_log(job_id, f"完整性补丁：命中 {len(vids)} 条'有标准总结但小分类空/pending'视频，逐个补判定")
    classified = non_knowledge = pending = unclassified = fail = 0
    for i, (vid, bvid) in enumerate(vids, 1):
        append_job_log(job_id, f"[{i}/{len(vids)}] 补判 {bvid}")
        try:
            await asyncio.wait_for(
                _ensure_analysis_pipeline(vid, job_id, force=False, include_analysis=False),
                timeout=300,
            )
            with get_db() as db:
                row = classification_v2.for_job(db, vid, job_id)
                state = classification_v2.completion_state(db, row)
            if row and row["knowledge_status"] == "non_knowledge":
                non_knowledge += 1
            elif state == "completed":
                classified += 1
            elif state == "pending":
                pending += 1
            else:
                unclassified += 1
        except Exception as exc:
            fail += 1
            append_job_log(job_id, f"  跳过 {bvid}：{exc}")
    return {"total": len(vids), "classified": classified, "non_knowledge": non_knowledge, "pending": pending, "unclassified": unclassified, "fail": fail}

@router.post("/admin/videos/reanalyze-mismatched-sweep")
def trigger_reanalyze_mismatched(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """3.z-B 存量类型化重跑批：找"官方类型化分析的小分类 ≠ 视频当前小分类(或分析小分类空=粗兜底)"的视频，
    force 重跑类型化分析，让它按正确的小分类模板产出。清早期用粗默认模板做的旧分析。
    只针对有真实小分类(非空、非'非知识类')的视频。in-app job。payload.limit 可选(小批测试)。"""
    user = _require_admin()
    limit = int((payload or {}).get("limit") or 0)
    job_id = create_job(
        "reanalyze_mismatched_sweep", target_bvid=None, user_id=user.get("id"), params={"limit": limit},
    )

    return {"job_id": job_id, "status": "queued"}

@register_handler("reanalyze_mismatched_sweep")
async def _job_reanalyze_mismatched_sweep(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    import asyncio

    limit = int(params.get("limit") or 0)
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT DISTINCT v.id, v.bvid, v.sub_category FROM videos v
            JOIN analyses a ON a.video_id = v.id AND a.is_official = 1
            WHERE v.sub_category IS NOT NULL AND v.sub_category != '' AND v.sub_category != '非知识类'
              AND (a.sub_category IS NULL OR a.sub_category = '' OR a.sub_category != v.sub_category)
              AND {_visible_video_condition('v')}
            ORDER BY v.id
            """
        ).fetchall()
    vids = [(r["id"], r["bvid"], r["sub_category"]) for r in rows]
    if limit:
        vids = vids[:limit]
    append_job_log(job_id, f"存量类型化重跑：命中 {len(vids)} 条'分析小分类≠视频小分类'的视频")
    reanalyzed = fail = 0
    for i, (vid, bvid, sc) in enumerate(vids, 1):
        append_job_log(job_id, f"[{i}/{len(vids)}] 按「{sc}」重跑类型化 {bvid}")
        try:
            # 新分析先以候选落库；成功后才原子切当前版，生成失败时旧当前版不丢。
            # force=True：跳过 not_recommended 门；用视频当前(已补正的)小分类模板重跑
            # 超时给足：类型化分析 + 卡片2.0抽取 + 议题归一化 那步很重，300s 会误超时(TimeoutError空串→误记fail)
            artifact = await asyncio.wait_for(
                _generate_video_artifact(vid, "analysis", force=True, job_id=job_id),
                timeout=900,
            )
            _promote_generated_analysis_to_current(vid, artifact)
            reanalyzed += 1
        except Exception as exc:
            fail += 1
            append_job_log(job_id, f"  跳过 {bvid}：{exc}")
    return {"total": len(vids), "reanalyzed": reanalyzed, "fail": fail}

VALID_BACKFILL_CATEGORIES = {
    "rejectedSummary",
    "rejectedAnalysis",
    "missingCards",
}

def _parse_backfill_filters(payload: dict[str, Any] | None) -> tuple[set[str] | None, set[int] | None]:
    """从 payload 解析 categories / video_ids 过滤条件。"""
    payload = payload or {}
    categories = None
    raw_categories = payload.get("categories")
    if isinstance(raw_categories, list):
        filtered = [str(c).strip() for c in raw_categories if str(c).strip() in VALID_BACKFILL_CATEGORIES]
        if filtered:
            categories = set(filtered)
    video_ids = None
    raw_video_ids = payload.get("video_ids")
    if isinstance(raw_video_ids, list):
        filtered_ids = {int(v) for v in raw_video_ids if str(v).lstrip("-").isdigit()}
        if filtered_ids:
            video_ids = filtered_ids
    return categories, video_ids

@router.post("/admin/backfill/scan")
def backfill_scan(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """只读扫描：列出拒答污染/缺卡/旧版卡问题视频。支持 categories/video_ids 过滤。"""
    _require_admin()
    categories, video_ids = _parse_backfill_filters(payload)
    return scan_backfill_targets(categories=categories, video_ids=video_ids)

@router.post("/admin/backfill/run")
def backfill_run(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """启动或继续存量补救。payload.restart=true 时强制重新扫描队列；
    payload.categories / payload.video_ids 可控制只跑指定范围。"""
    user = _require_admin()
    payload = payload or {}
    categories, video_ids = _parse_backfill_filters(payload)

    if payload.get("restart"):
        reset_backfill_queue(categories=categories, video_ids=video_ids)

    # paused 状态走继续，其它走启动（会自动避开运行中）
    from app.services.backfill import _load_state
    state = _load_state()
    if state and state.get("status") == "paused":
        return resume_backfill(
            int(user["id"]),
            _generate_video_artifact,
            categories=categories,
            video_ids=video_ids,
        )
    return start_backfill_job(
        int(user["id"]),
        _generate_video_artifact,
        categories=categories,
        video_ids=video_ids,
    )

@router.post("/admin/backfill/pause")
def backfill_pause() -> dict[str, Any]:
    _require_admin()
    return pause_backfill()

@router.get("/admin/backfill/status")
def backfill_status() -> dict[str, Any]:
    _require_admin()
    from app.services.backfill import _load_state
    state = _load_state()
    if not state:
        return {"status": "idle", "state": None}
    return {"status": state.get("status", "idle"), "state": state}

async def _generate_official_prompt_sync(
    video_id: int,
    job_id: str,
    *,
    admin_user_id: int,
    replace_existing: bool,
    expected_official_id: int | None,
) -> dict[str, Any]:
    metadata, transcript = _load_video_context(video_id)

    def progress(stage: str, label: str, value: int) -> None:
        update_job(job_id, stage=stage, stage_label=label, progress=value, video_id=video_id)
        append_job_log(job_id, label)

    generated = await generate_official_prompt_and_analysis(metadata, transcript, progress)
    progress("saving_prompt", "保存视频专属 Prompt 和官方分析", 84)

    # 不改数据库结构：用现有 prompt_templates 保存可追溯的专属 Prompt。
    # official-auto 前缀代表系统生成、不可被普通模板入口选用或编辑。
    template_id = f"official-auto:{video_id}:{job_id[:12]}"
    with get_db() as db:
        db.execute(
            """
            INSERT INTO prompt_templates
            (id, video_type, name, version, prompt_text, enabled, is_default)
            VALUES (?, ?, ?, ?, ?, 0, 0)
            """,
            (template_id, generated["video_type"], generated["name"], f"auto-{job_id[:12]}", generated["prompt"]),
        )

    # 新版先作为非官方草稿落库；所有模型调用都成功后，才在一个事务里切换官方槽位。
    # 这样第二遍、落盘或替换过程失败，都不会先把旧官方版撤掉。
    version_id = save_analysis(
        video_id,
        generated["video_type"],
        generated["analysis_provider"].name,
        generated["analysis_provider"].model,
        generated["analysis"],
        json.dumps({
            "source": "official_prompt_generator",
            "prototype_reason": generated["reason"],
            "research_model": generated["research_provider"].model,
        }, ensure_ascii=False),
        created_by=admin_user_id,
        is_official=False,
        prompt_template_id=template_id,
        origin="system",
    )

    try:
        paths = write_html_artifact(
            video_id,
            "analysis",
            generated["analysis"],
            title=generated["name"],
            model_provider=generated["analysis_provider"].name,
            model_name=generated["analysis_provider"].model,
            prompt_template_id=template_id,
            created_by=admin_user_id,
        )
    except Exception:
        with get_db() as db:
            db.execute("DELETE FROM analyses WHERE id=? AND is_official=0", (version_id,))
            db.execute("DELETE FROM prompt_templates WHERE id=?", (template_id,))
        raise

    try:
        with get_db() as db:
            if replace_existing:
                demoted = db.execute(
                    """
                    UPDATE analyses SET is_official=0, version_status='superseded'
                    WHERE id=? AND video_id=? AND is_official=1
                    """,
                    (expected_official_id, video_id),
                )
                if not expected_official_id or demoted.rowcount != 1:
                    raise RuntimeError("原官方版已变化，本次替换已取消，请刷新后重试")
            else:
                occupied = db.execute(
                    "SELECT id FROM analyses WHERE video_id=? AND is_official=1",
                    (video_id,),
                ).fetchone()
                if occupied:
                    raise RuntimeError("官方槽位已被另一个任务抢先写入，请刷新后查看")
            # 18B/E5-3：写入当前正式版状态（官方线）
            from app.services.version_chain import promote_to_current
            promote_to_current(db, video_id, version_id)
            promoted = db.execute(
                "SELECT is_official FROM analyses WHERE id=? AND video_id=?",
                (version_id, video_id),
            ).fetchone()
            if not promoted or promoted["is_official"] != 1:
                raise RuntimeError("新版写入官方槽位失败，旧官方版保持不变")
    except Exception:
        # 槽位事务失败会自动回滚；同时清掉本任务的非官方草稿和专属模板。
        with get_db() as db:
            db.execute("DELETE FROM analyses WHERE id=? AND is_official=0", (version_id,))
            db.execute("DELETE FROM prompt_templates WHERE id=?", (template_id,))
        raise

    try:
        export_markdown(video_id)
    except Exception as exc:
        # 导出文件是附属产物，不让它把已经成功、且可在网页查看的官方版判成失败。
        append_job_log(job_id, f"官方版已保存，但 Markdown 导出失败：{str(exc).strip() or exc.__class__.__name__}")
    consume_credits("generate_official_prompt", video_id, charged_user_id=admin_user_id)
    aggregate_result = _apply_creator_aggregate_preference_for_video(video_id)
    append_job_log(job_id, f"官方版已生成：{generated['name']}")
    return {
        "video_id": video_id,
        "bvid": metadata["bvid"],
        "artifact_type": "official_prompt_analysis",
        "analysis_id": version_id,
        "template_id": template_id,
        "template_name": generated["name"],
        "video_type": generated["video_type"],
        "replaced": replace_existing,
        "paths": paths,
        "model_calls": 2,
        "creator_aggregate": aggregate_result,
    }

@router.post("/admin/videos/{video_key}/generate-official-prompt-async")
async def generate_official_prompt_async(video_key: str, replace_existing: bool = False) -> dict[str, Any]:
    """管理员「重跑并替换官方版」。视频有 sub_category 时走小分类模板，无则走 Stage D 两遍反刍。"""
    video_id = _resolve_video_id(video_key)
    admin = _require_admin()
    admin_user_id = int(admin["id"])
    with get_db() as db:
        video = db.execute("SELECT bvid, sub_category FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        _merge_gate_check(db, video_id)
        existing = db.execute(
            "SELECT id FROM analyses WHERE video_id=? AND is_official=1", (video_id,)
        ).fetchone()
    if existing and not replace_existing:
        raise HTTPException(
            status_code=409,
            detail="该视频已有官方系统标准版。如确需替换，请明确选择“重跑并替换”。",
        )

    active_job = find_active_job_by_bvid(_job_target_key(video))
    if active_job:
        if active_job["kind"] in {"generate_official_prompt", "generate_analysis", "admin_generate_analysis"}:
            return {"job_id": active_job["id"], "status": active_job["status"], "deduped": True}
        raise HTTPException(
            status_code=409,
            detail=f"该视频正在执行其他任务（{active_job['kind']}），完成后再生成官方版。",
        )

    sub_category = video["sub_category"]

    # --- 视频已有小分类：走小分类模板（复用 _generate_analysis 的正确路径）---
    if sub_category:
        job_id = create_job(
            "admin_generate_analysis", target_bvid=_job_target_key(video), user_id=admin_user_id,
            params={
                "video_id": video_id, "admin_user_id": admin_user_id,
                "replace_existing": replace_existing, "sub_category": sub_category,
            },
        )
        return {
            "job_id": job_id,
            "status": "queued",
            "estimated_model_calls": 1,
            "resource_notice": f"视频已分到「{sub_category}」，将使用该小分类模板重新生成，调用模型 1 次。",
        }

    # --- 视频无小分类：保留 Stage D 两遍反刍原路 ---
    job_id = create_job(
        "generate_official_prompt", target_bvid=_job_target_key(video), user_id=admin_user_id,
        params={
            "video_id": video_id, "admin_user_id": admin_user_id,
            "replace_existing": replace_existing,
            "expected_official_id": int(existing["id"]) if existing else None,
        },
    )

    append_job_log(job_id, "视频暂无小分类，走 Stage D 两遍反刍（预计调用模型 2 次）")
    return {
        "job_id": job_id,
        "status": "queued",
        "estimated_model_calls": 2,
        "resource_notice": "视频暂无小分类，将连续调用模型 2 次：先研究并生成专属 Prompt，再生成分析。",
    }

@register_handler("admin_generate_analysis")
async def _job_admin_generate_analysis(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    # admin 官方版：视频已有小分类 → 小分类模板重跑（与原 runner_subcat 同逻辑）
    import asyncio

    video_id = int(params["video_id"])
    replace_existing = bool(params.get("replace_existing"))
    sub_category = str(params.get("sub_category") or "")

    async def _run() -> dict[str, Any]:
        # 走 generate-async/analysis?force=true 的同款逻辑
        if not _has_formal_summary(video_id):
            append_job_log(job_id, "补齐标准总结前提")
            formal = await _generate_video_artifact(video_id, "formal_summary", force=False, job_id=job_id)
            if safety_refusal.artifact_refused(formal, "formal_summary"):
                return formal
        await _maybe_auto_assign_sub_category(video_id, job_id)
        result = await _generate_video_artifact(
            video_id, "analysis", force=True, job_id=job_id,
        )
        if safety_refusal.artifact_refused(result, "analysis"):
            return result
        if replace_existing:
            _promote_generated_analysis_to_current(video_id, result)
        append_job_log(job_id, f"官方版已通过小分类模板「{sub_category}」重新生成")
        return result

    return await _run()

@register_handler("generate_official_prompt")
async def _job_generate_official_prompt(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    # admin 官方版：视频无小分类 → Stage D 两遍反刍（与原 runner_stage_d 同逻辑）
    import asyncio

    video_id = int(params["video_id"])
    try:
        return await _generate_official_prompt_sync(
            video_id,
            job_id,
            admin_user_id=int(params.get("admin_user_id") or 0),
            replace_existing=bool(params.get("replace_existing")),
            expected_official_id=params.get("expected_official_id"),
        )
    except LLMSafetyEmpty as exc:
        safety_refusal.record(video_id, "analysis", exc)
        raise LLMSafetyEmpty(safety_refusal.REASON) from None
    except Exception as exc:
        append_job_log(job_id, f"失败原因：{str(exc).strip() or exc.__class__.__name__}")
        raise
