"""对比台路由（routes_admin 子模块）。端点 /admin/compare/*。"""
from __future__ import annotations

from ..shared import *
from app.services.jobs import register_handler
from .concepts import _parent_category_for_sub_category, _register_sub_category

router = APIRouter()

def _compare_schema_error(exc: Exception) -> None:
    """对比台三张表由汇总线程迁移；未迁移时给出可读提示。"""
    if "no such table: compare_" in str(exc):
        raise HTTPException(status_code=503, detail="对比台数据库表尚未创建，请先按 PRD 应用 schema") from exc
    raise exc

def _compare_draft_row(db: Any, draft_id: int) -> dict[str, Any]:
    row = db.execute("SELECT * FROM compare_drafts WHERE id=?", (draft_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="待测 framework 不存在")
    return row

def _compare_run_row(db: Any, run_id: int) -> dict[str, Any]:
    row = db.execute(
        """
        SELECT cr.*, cd.sub_category, cd.content AS draft_content,
               v.title AS video_title, v.bvid
        FROM compare_runs cr
        LEFT JOIN compare_drafts cd ON cd.id=cr.draft_id
        LEFT JOIN videos v ON v.id=cr.video_id
        WHERE cr.id=?
        """,
        (run_id,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="对比记录不存在")
    return row

@router.post("/admin/compare/drafts")
def create_compare_draft(payload: dict[str, Any]) -> dict[str, Any]:
    """供汇总线程用 curl/命令推送 framework 草稿。"""
    user = _require_admin()
    sub_category = str(payload.get("sub_category") or "").strip()
    content = str(payload.get("content") or "").strip()
    if not sub_category or not content:
        raise HTTPException(status_code=400, detail="sub_category 和 content 不能为空")
    try:
        with get_db() as db:
            cur = db.execute(
                """
                INSERT INTO compare_drafts (sub_category, content, sample_basis, note, created_by)
                VALUES (?, ?, ?, ?, ?)
                """,
                (sub_category, content, str(payload.get("sample_basis") or "").strip(), str(payload.get("note") or "").strip(), user["id"]),
            )
            return _compare_draft_row(db, int(cur.lastrowid))
    except Exception as exc:
        _compare_schema_error(exc)

@router.get("/admin/compare/drafts")
def list_compare_drafts(sub_category: str = "") -> dict[str, Any]:
    _require_admin()
    try:
        with get_db() as db:
            if sub_category.strip():
                rows = db.execute(
                    "SELECT * FROM compare_drafts WHERE sub_category=? ORDER BY id DESC",
                    (sub_category.strip(),),
                ).fetchall()
            else:
                rows = db.execute("SELECT * FROM compare_drafts ORDER BY id DESC").fetchall()
        return {"items": rows}
    except Exception as exc:
        _compare_schema_error(exc)

@router.get("/admin/compare/drafts/{draft_id}")
def get_compare_draft(draft_id: int) -> dict[str, Any]:
    _require_admin()
    try:
        with get_db() as db:
            return _compare_draft_row(db, draft_id)
    except Exception as exc:
        _compare_schema_error(exc)

@router.delete("/admin/compare/drafts/{draft_id}")
def delete_compare_draft(draft_id: int) -> dict[str, Any]:
    _require_admin()
    try:
        with get_db() as db:
            draft = _compare_draft_row(db, draft_id)
            db.execute("DELETE FROM compare_drafts WHERE id=?", (draft_id,))
            return {
                "ok": True,
                "deleted_id": draft_id,
                "sub_category": draft.get("sub_category") or "",
            }
    except Exception as exc:
        _compare_schema_error(exc)

async def _run_compare_bench(video_id: int, draft: dict[str, Any], payload: dict[str, Any], job_id: str) -> dict[str, Any]:
    """一次 job 生成左右两栏，并把两栏作为同一条历史记录保存。"""
    import asyncio

    update_job(job_id, stage="loading", stage_label="读取视频、字幕和基线", progress=12, video_id=video_id)
    metadata, transcript = _load_video_context(video_id)
    left_model = str(payload.get("left_model") or "").strip() or None
    right_model = str(payload.get("right_model") or "").strip() or None
    sub_category = str(draft["sub_category"])
    left_prompt = build_analysis_prompt(
        sub_category,
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        transcript=transcript[:40000],
        framework=draft["content"],
    )

    right_kind = str(payload.get("right_kind") or "existing_analysis")
    right_label = "该视频现有类型化分析"
    existing_right = None
    right_prompt = ""
    if right_kind == "existing_analysis":
        with get_db() as db:
            existing_right = db.execute(
                "SELECT content_markdown, model_name FROM analyses WHERE video_id=? ORDER BY is_official DESC, id DESC LIMIT 1",
                (video_id,),
            ).fetchone()
        if not existing_right:
            raise HTTPException(status_code=409, detail="这条视频还没有类型化分析，不能把它作为基线")
    elif right_kind == "general":
        right_label = "通用版分析"
        right_prompt = build_analysis_prompt(
            "通用类型",
            title=metadata.get("title", ""),
            creator=(metadata.get("owner") or {}).get("name", ""),
            description=metadata.get("desc", ""),
            transcript=transcript[:40000],
        )
    elif right_kind == "template":
        template_id = str(payload.get("right_template_id") or "").strip()
        with get_db() as db:
            template = db.execute("SELECT * FROM prompt_templates WHERE id=? AND enabled=1", (template_id,)).fetchone()
        if not template:
            raise HTTPException(status_code=404, detail="指定的基线模板不存在或未启用")
        right_label = f"指定模板：{template['name']} · {template['version']}"
        right_prompt = build_analysis_prompt(
            template["video_type"],
            title=metadata.get("title", ""),
            creator=(metadata.get("owner") or {}).get("name", ""),
            description=metadata.get("desc", ""),
            transcript=transcript[:40000],
            framework=template["prompt_text"],
        )
    else:
        raise HTTPException(status_code=400, detail="right_kind 只能是 existing_analysis、general 或 template")

    update_job(job_id, stage="generating", stage_label="模型正在生成左右对比结果", progress=35)
    left_task = chat_completion(left_prompt, task="deep_analysis", model=left_model)
    if existing_right:
        left_result, left_provider = await left_task
        right_result = existing_right["content_markdown"]
        right_model_name = existing_right.get("model_name") or "历史模型"
    else:
        (left_result, left_provider), (right_result, right_provider) = await asyncio.gather(
            left_task,
            chat_completion(right_prompt, task="deep_analysis", model=right_model),
        )
        right_model_name = right_provider.model

    update_job(job_id, stage="saving", stage_label="保存对比历史", progress=90)
    try:
        with get_db() as db:
            cur = db.execute(
                """
                INSERT INTO compare_runs
                (draft_id, video_id, left_label, left_markdown, left_model, right_label, right_markdown, right_model)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (draft["id"], video_id, f"待测：{sub_category} · 草稿#{draft['id']}", left_result, left_provider.model,
                 right_label, right_result, right_model_name),
            )
            run_id = int(cur.lastrowid)
    except Exception as exc:
        _compare_schema_error(exc)
    return {"ok": True, "run_id": run_id}

@router.post("/admin/compare/runs")
def create_compare_run(payload: dict[str, Any]) -> dict[str, Any]:
    admin = _require_admin()
    admin_user_id = int(admin["id"])
    try:
        draft_id = int(payload.get("draft_id") or 0)
        video_id = int(payload.get("video_id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="draft_id 和 video_id 必须是数字")
    if not draft_id or not video_id:
        raise HTTPException(status_code=400, detail="请选择视频和待测 framework")
    try:
        with get_db() as db:
            draft = _compare_draft_row(db, draft_id)
            video = db.execute("SELECT id, bvid FROM videos WHERE id=?", (video_id,)).fetchone()
    except Exception as exc:
        _compare_schema_error(exc)
    if not video:
        raise HTTPException(status_code=404, detail="视频不存在")
    job_id = create_job(
        "compare_bench", target_bvid=video["bvid"], user_id=admin_user_id,
        params={"video_id": video_id, "draft_id": draft_id, "payload": payload},
    )

    return {"job_id": job_id, "status": "queued"}

@register_handler("compare_bench")
def _job_compare_bench(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.shared import _run_async_safely

    video_id = int(params["video_id"])
    draft_id = int(params.get("draft_id") or 0)
    with get_db() as db:
        draft = _compare_draft_row(db, draft_id)
    if not draft:
        raise ValueError(f"compare draft 不存在：{draft_id}")
    return _run_async_safely(_run_compare_bench(video_id, draft, params.get("payload") or {}, job_id))

@router.get("/admin/compare/runs")
def list_compare_runs(sub_category: str = "", limit: int = 100) -> dict[str, Any]:
    _require_admin()
    safe_limit = max(1, min(int(limit), 200))
    params: list[Any] = []
    where = ""
    if sub_category.strip():
        where = "WHERE cd.sub_category=?"
        params.append(sub_category.strip())
    params.append(safe_limit)
    try:
        with get_db() as db:
            rows = db.execute(
                f"""
                SELECT cr.id, cr.draft_id, cr.video_id, cr.left_label, cr.left_model,
                       cr.right_label, cr.right_model, cr.created_at, cd.sub_category,
                       v.title AS video_title,
                       (SELECT COUNT(*) FROM compare_annotations ca WHERE ca.run_id=cr.id) AS annotation_count
                FROM compare_runs cr
                LEFT JOIN compare_drafts cd ON cd.id=cr.draft_id
                LEFT JOIN videos v ON v.id=cr.video_id
                {where}
                ORDER BY cr.id DESC LIMIT ?
                """,
                params,
            ).fetchall()
        return {"items": rows}
    except Exception as exc:
        _compare_schema_error(exc)

@router.get("/admin/compare/runs/{run_id}")
def get_compare_run(run_id: int) -> dict[str, Any]:
    _require_admin()
    try:
        with get_db() as db:
            run = _compare_run_row(db, run_id)
            annotations = db.execute(
                "SELECT * FROM compare_annotations WHERE run_id=? ORDER BY id",
                (run_id,),
            ).fetchall()
        return {"run": run, "annotations": annotations}
    except Exception as exc:
        _compare_schema_error(exc)

@router.get("/admin/compare/runs/{run_id}/annotations")
def list_compare_annotations(run_id: int) -> dict[str, Any]:
    """汇总线程可直接读取某次对比的全部批注。"""
    _require_admin()
    try:
        with get_db() as db:
            _compare_run_row(db, run_id)
            rows = db.execute("SELECT * FROM compare_annotations WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        return {"items": rows}
    except Exception as exc:
        _compare_schema_error(exc)

@router.post("/admin/compare/runs/{run_id}/annotations")
def create_compare_annotation(run_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    _require_admin()
    side = str(payload.get("side") or "").strip()
    comment = str(payload.get("comment") or "").strip()
    if side not in {"left", "right"}:
        raise HTTPException(status_code=400, detail="side 只能是 left 或 right")
    if not comment:
        raise HTTPException(status_code=400, detail="批注文字不能为空")
    try:
        with get_db() as db:
            _compare_run_row(db, run_id)
            cur = db.execute(
                "INSERT INTO compare_annotations (run_id, side, snippet, comment) VALUES (?, ?, ?, ?)",
                (run_id, side, str(payload.get("snippet") or "").strip() or None, comment),
            )
            return db.execute("SELECT * FROM compare_annotations WHERE id=?", (cur.lastrowid,)).fetchone()
    except Exception as exc:
        _compare_schema_error(exc)

@router.post("/admin/compare/drafts/{draft_id}/promote")
def promote_compare_draft(draft_id: int) -> dict[str, Any]:
    """把草稿转正为该小分类唯一默认模板；同名小分类以后可覆盖。"""
    _require_admin()
    try:
        with get_db() as db:
            draft = _compare_draft_row(db, draft_id)
            sub_category = str(draft["sub_category"])
            _register_sub_category(sub_category)
            parent_category = _parent_category_for_sub_category(sub_category)
            template_id = "official-subcategory:" + hashlib.sha256(sub_category.encode("utf-8")).hexdigest()[:16]
            version = "draft-" + str(draft_id)
            db.execute("UPDATE prompt_templates SET is_default=0 WHERE video_type=?", (sub_category,))
            exists = db.execute("SELECT id FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
            if exists:
                db.execute(
                    """
                    UPDATE prompt_templates
                    SET video_type=?, parent_category=?, name=?, version=?, prompt_text=?, enabled=1, is_default=1, updated_at=CURRENT_TIMESTAMP
                    WHERE id=?
                    """,
                    (sub_category, parent_category, sub_category + "（官方）", version, draft["content"], template_id),
                )
            else:
                db.execute(
                    """
                    INSERT INTO prompt_templates (id, video_type, parent_category, name, version, prompt_text, enabled, is_default)
                    VALUES (?, ?, ?, ?, ?, ?, 1, 1)
                    """,
                    (template_id, sub_category, parent_category, sub_category + "（官方）", version, draft["content"]),
                )
            template = db.execute("SELECT * FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
        return {"ok": True, "template": template, "overwritable": True}
    except Exception as exc:
        _compare_schema_error(exc)
