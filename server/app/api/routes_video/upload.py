"""上传/导入路由（routes_video 子模块）。端点 /videos/summary、transcript、capture、save(-async)、exists、parts-status、delete。"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from typing import Annotated

from ..shared import *
from .list_detail import _find_video_part
from app.core.video_key import video_identity
from app.services.jobs import is_job_submitter_banned, job_creation_response, register_handler
from app.services.library import VideoContentConflictError
from app.services.credit_ledger import LedgerError, price_quote
from app.services.llm import LLMError
from app.services.paragraph_summary import (
    PARAGRAPH_EXCLUSION_GROUP,
    PARAGRAPH_JOB_KIND,
    ParagraphSummaryFormatError,
    ensure_project_paragraph_summary,
    get_paragraph_summary_bundle,
    load_paragraph_source,
    paragraph_subtitle,
    require_paragraph_generation,
)

router = APIRouter()


def _upsert_import_video(
    metadata: dict[str, Any], transcript: str, segments: list[dict[str, Any]], check: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """所有导入入口共用服务层的不可覆盖闸门。"""
    metadata = {**metadata, "source_type": "part"}
    metadata.pop("parent_bvid", None)
    viewer = _current_user()
    outcome: dict[str, Any] = {}
    try:
        video_id = upsert_video(
            metadata, transcript, segments, imported_by=viewer.get("id"),
            outcome=outcome, transcript_check=check,
        )
    except VideoContentConflictError as exc:
        with get_db() as db:
            visible = db.execute(
                f"""SELECT v.id FROM videos v
                    WHERE v.bvid=? AND v.page_number=? AND {_readable_video_condition('v')}""",
                (metadata["bvid"], metadata["page_number"], *_video_viewer_params(viewer)),
            ).fetchone()
        detail = {
            "code": "existing_video_content_conflict",
            "message": "本次提交与既有收录不一致，系统未覆盖任何内容。",
        }
        if visible:
            detail["fields"] = exc.fields
        raise HTTPException(status_code=409, detail=detail) from exc
    return video_id, outcome


async def _generate_paragraph(row: dict[str, Any], user_id: int | None) -> dict[str, Any]:
    try:
        raw_segments = json.loads(row.get("segments_json") or "[]")
    except (TypeError, ValueError):
        raw_segments = []
    return await ensure_project_paragraph_summary(
        row["id"],
        metadata={
            "title": row.get("title") or "",
            "desc": row.get("description") or "",
            "owner": {"name": row.get("creator_name") or ""},
        },
        transcript=paragraph_subtitle(row),
        subtitle_segments=raw_segments if isinstance(raw_segments, list) else [],
        created_by=user_id,
    )


def _paragraph_response(video_id: int, result: dict[str, Any]) -> dict[str, Any]:
    paragraph = result["paragraph_summary"]
    return {
        "video_id": video_id,
        "status": result["status"],
        "source": paragraph.get("outline_source"),
        "summary": (paragraph.get("overview") or {}).get("content_markdown") or "",
        "outline": paragraph.get("outline") or [],
        "paragraph_summary": paragraph,
        "paths": result.get("paths"),
    }


@router.post("/videos/{video_key}/paragraph-summary")
async def generate_paragraph_summary(video_key: str) -> dict[str, Any]:
    """保留私有管理员维护入口，可补跑已登记拒答的缺项。"""
    admin = _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        row = load_paragraph_source(db, video_id)
        existing = get_paragraph_summary_bundle(video_id, db=db)
    if existing["has_outline"]:
        return _paragraph_response(video_id, {"status": "existing", "paragraph_summary": existing})
    try:
        result = await _generate_paragraph(row, admin.get("id"))
    except ParagraphSummaryFormatError as exc:
        raise HTTPException(
            502, {"code": "invalid_paragraph_summary", "message": "暂未整理出可靠的章节时间轴，请稍后重试。"},
        ) from exc
    except LLMSafetyEmpty as exc:
        raise HTTPException(502, {"code": "safety_refusal", "message": safety_refusal.SUPPORT_MESSAGE}) from exc
    except LLMError as exc:
        raise HTTPException(502, {"code": "paragraph_summary_failed", "message": "暂未生成可用的段落梗概，请稍后重试。"}) from exc
    except ValueError as exc:
        if str(exc) == "no_subtitle":
            raise HTTPException(409, {"code": "empty_subtitle", "message": "字幕为空，无法生成段落总结"}) from exc
        raise HTTPException(400, str(exc)) from exc
    return _paragraph_response(video_id, result)


def _paragraph_quote(db, row: dict[str, Any], user: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    video_id = row["id"]
    account = db.execute(
        "SELECT credits, email_verified, banned FROM users WHERE id=?", (user.get("id"),),
    ).fetchone()
    balance = int((account or {}).get("credits") or 0)
    existing = get_paragraph_summary_bundle(video_id, db=db)["has_outline"]
    active = db.execute("""SELECT id, user_id FROM jobs
        WHERE target_bvid=? AND exclusion_group=? AND status IN ('queued', 'running') LIMIT 1""",
        (_job_target_key(row), PARAGRAPH_EXCLUSION_GROUP)).fetchone()
    response = {"video_id": video_id, "page_number": row["page_number"], "segment": "P",
                "configured": False, "required_credits": 0 if existing else None, "available_credits": balance,
                "existing": existing, "active": bool(active), "active_job_id": None, "can_apply": False,
                "quote_key": None, "reason": ""}
    if existing:
        response["reason"] = "已有分段概要，免费阅读。"
        return response, None
    if active:
        response["active_job_id"] = active["id"] if account and active["user_id"] == user.get("id") else None
        response["reason"] = "这篇分段概要正在处理，完成后可免费阅读。"
        return response, None
    try:
        require_paragraph_generation(db, row)
        price = price_quote("P", row.get("duration"), subtitle_chars=len(paragraph_subtitle(row).strip()))
    except (HTTPException, LedgerError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        response["reason"] = detail.get("message") if isinstance(detail, dict) else str(detail)
        return response, None
    signed = json.dumps([video_id, price], sort_keys=True, separators=(",", ":")).encode()
    reason = ""
    if not account:
        reason = "请先登录。"
    elif account["banned"]:
        reason = "账号已封禁。"
    elif not account["email_verified"]:
        reason = "请先验证邮箱。"
    elif balance < price["amount"]:
        reason = "积分不足。"
    response.update(price, configured=True, required_credits=price["amount"], quote_key=sha256(signed).hexdigest(),
                    can_apply=not reason, reason=reason)
    return response, price


@router.get("/videos/{video_key}/paragraph-summary/quote")
def get_paragraph_summary_quote(video_key: str) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        _require_readable_video(db, video_id)
        offer, _ = _paragraph_quote(db, load_paragraph_source(db, video_id), _current_user())
        return offer


@router.post("/videos/{video_key}/paragraph-summary-async")
def start_paragraph_summary(video_key: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    user = _require_auth()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        _require_readable_video(db, video_id)
        row = load_paragraph_source(db, video_id)
        offer, confirmed_price = _paragraph_quote(db, row, user)
        if offer["existing"]:
            return _paragraph_response(video_id, {"status": "existing",
                "paragraph_summary": get_paragraph_summary_bundle(video_id, db=db)})
    if offer["active"]:
        return {"status": "processing", "job_id": offer["active_job_id"], "deduped": True}
    if not offer["can_apply"]:
        raise HTTPException(409, offer["reason"])
    if (payload or {}).get("quote_key") != offer["quote_key"]:
        raise HTTPException(409, "报价已变化或尚未确认，请重新查看 AI 处理费。")
    try:
        job_id = create_job(
            PARAGRAPH_JOB_KIND, target_bvid=_job_target_key(row), user_id=user["id"],
            params={"video_id": video_id}, billing_segment="P", billing_duration_seconds=row.get("duration"),
            billing_price_snapshots=[confirmed_price],
        )
    except LedgerError as exc:
        with get_db() as db:
            existing = get_paragraph_summary_bundle(video_id, db=db)
        if existing["has_outline"]:
            return _paragraph_response(video_id, {"status": "existing", "paragraph_summary": existing})
        raise HTTPException(409, str(exc)) from exc
    job = get_job(job_id)
    if job["user_id"] != user["id"]:
        return {"status": "processing", "job_id": None, "deduped": True}
    return job_creation_response(job_id, status=job["status"])


@register_handler(PARAGRAPH_JOB_KIND)
async def _job_paragraph_summary(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.services import llm_meter

    video_id = int(params["video_id"])
    job = get_job(job_id)
    with get_db() as db:
        row = load_paragraph_source(db, video_id)
        if get_paragraph_summary_bundle(video_id, db=db)["has_outline"]:
            return {"video_id": video_id, "status": "existing"}
        require_paragraph_generation(db, row)
        hold = db.execute("SELECT status, price_snapshot_json FROM ledger_holds WHERE billing_key=?",
                          (f"{job_id}:P",)).fetchone()
        if not hold or hold["status"] != "reserved":
            raise RuntimeError("缺少分段概要预占，任务已停止。")
        snapshot = json.loads(hold["price_snapshot_json"])
        if snapshot.get("subtitle_chars") != len(paragraph_subtitle(row).strip()):
            raise RuntimeError("字幕已更新，原预占退回，请重新确认 AI 处理费。")
    update_job(job_id, video_id=video_id, stage="paragraph", stage_label="正在整理分段概要", progress=20)
    try:
        with llm_meter.stage_run(job_id=job_id, video_id=video_id, segment="paragraph"):
            result = await _generate_paragraph(row, job["user_id"])
    except ParagraphSummaryFormatError:
        raise RuntimeError("未生成可靠的章节时间轴，积分已退回。") from None
    except LLMSafetyEmpty:
        raise RuntimeError(safety_refusal.SUPPORT_MESSAGE) from None
    except LLMError:
        raise RuntimeError("分段概要生成失败，积分已退回。") from None
    return {"video_id": video_id, "status": result["status"]}


@router.post("/videos/summary")
async def summarize_video(payload: VideoPayload) -> dict[str, Any]:
    _require_admin()  # 旧段落生成仅供后台维护，不能绕开申请积分链。
    metadata = await _metadata(payload)
    transcript, _segments = _transcript(payload)
    if not transcript.strip():
        raise HTTPException(status_code=400, detail="this video has no subtitle transcript")
    check = _check_transcript_match(metadata, transcript)
    if check["status"] == "mismatch":
        raise HTTPException(status_code=400, detail=f"字幕疑似不属于本视频：{check['reason']}")

    with get_db() as db:
        saved = db.execute(
            "SELECT id FROM videos WHERE bvid=? AND page_number=? AND source_type='part'",
            (metadata["bvid"], metadata["page_number"]),
        ).fetchone()
        if saved:
            _merge_gate_check(db, saved["id"])
    formal_summary = ""
    if saved:
        row = _latest_summary(saved["id"], "formal")
        formal_summary = row["content_markdown"] if row else ""
    prompt = build_paragraph_summary_prompt(
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        formal_summary=formal_summary or "",
        transcript=transcript,
    )
    try:
        content, provider = await chat_completion(prompt, task="quick_summary")
    except LLMSafetyEmpty as exc:
        return {
            "summary": "",
            "provider": "",
            "model": "",
            "empty": True,
            "safety_empty": True,
            "reason": str(exc),
            "metadata": metadata,
            "transcript_count": len(_segments),
            "transcript_preview": _preview_text(transcript),
        }
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "summary": content,
        "provider": provider.name,
        "model": provider.model,
        "metadata": metadata,
        "transcript_count": len(_segments),
        "transcript_preview": _preview_text(transcript),
    }

def _collection_receipt(video_id: int, *, include_analysis: bool = False) -> dict[str, Any]:
    """收录确认允许带待合并提示，其余已有资料沿用前台的公开可见性。"""
    with get_db() as db:
        db.execute("BEGIN")
        visible = db.execute(
            f"""SELECT v.id,v.bvid,v.page_number,c.id AS creator_id,c.name AS creator_name,
                    (SELECT COUNT(*) FROM videos part WHERE part.bvid=v.bvid AND part.source_type!='merged'
                     AND {_visible_video_condition('part')}) AS part_count
                FROM videos v LEFT JOIN creators c ON c.id=v.creator_id
                WHERE v.id=? AND {_visible_video_condition('v')}""",
            (video_id,),
        ).fetchone()
        if not visible or _is_non_knowledge_video(video_id, db=db):
            return {
                "video_id": None, "creator_id": None, "creator_name": None, "part_count": None,
                "merge_required": not visible and bool(_raw_material_reason(db, video_id)),
                "summary": "", "has_analysis": False, "video_type": None,
            }
        result = {
            **video_identity(visible), "video_id": video_id, "creator_id": visible["creator_id"], "creator_name": visible["creator_name"],
            "part_count": visible["part_count"], "merge_required": False,
        }
        if include_analysis:
            summary = db.execute(
                """SELECT content_markdown FROM summaries WHERE video_id=? AND summary_type='quick' AND is_official=1
                   AND COALESCE(publication_status,'published')='published' ORDER BY id DESC LIMIT 1""",
                (video_id,),
            ).fetchone()
            analysis = db.execute(
                """SELECT video_type FROM analyses WHERE video_id=? AND is_official=1
                   AND COALESCE(publication_status,'published')='published'
                   AND COALESCE(version_status,'current')='current' ORDER BY id DESC LIMIT 1""",
                (video_id,),
            ).fetchone()
            result.update({
                "summary": (summary or {}).get("content_markdown") or "",
                "has_analysis": bool(analysis), "video_type": (analysis or {}).get("video_type"),
            })
        return result


def _missing_subtitle() -> HTTPException:
    return HTTPException(status_code=400, detail="需要提供非空字幕")


def _accepted_transcript(metadata: dict[str, Any], transcript: str) -> dict[str, Any]:
    check = _check_transcript_match(metadata, transcript)
    if check["status"] == "mismatch":
        raise HTTPException(status_code=400, detail=f"字幕疑似不属于本视频：{check['reason']}")
    return check


def _collection_result(
    metadata: dict[str, Any], transcript: str, segments: list[dict[str, Any]],
    check: dict[str, Any], outcome: dict[str, Any], receipt: dict[str, Any],
) -> dict[str, Any]:
    public = receipt["video_id"] is not None
    return {
        **video_identity(metadata), "video_id": receipt["video_id"],
        "bvid": metadata["bvid"],
        "page_number": metadata["page_number"],
        "transcript_count": len(segments),
        "transcript_preview": _preview_text(transcript) if public else "",
        "transcript_paths": None,
        "llm_skipped": True,
        "import_status": outcome.get("status") if public else "accepted",
        "transcript_check": {"status": check["status"], "reason": check["reason"]} if public else None,
    }


def _ensure_collection_exports(
    video_id: int, *, transcript: bool, note: bool, refresh_transcript: bool = False, refresh_note: bool = False,
) -> None:
    """原文事务已提交。导出中断后重试只补缺失文件，不重复写原文。"""
    with get_db() as db:
        rows = db.execute(
            "SELECT artifact_type, format, path FROM artifacts WHERE video_id=?", (video_id,),
        ).fetchall()
    present = {(row["artifact_type"], row["format"]) for row in rows if Path(row["path"]).is_file()}
    transcript_exports = {("transcript", "md"), ("transcript", "lrc"), ("transcript", "json")}
    if transcript and (refresh_transcript or not transcript_exports <= present):
        export_transcript_files(video_id)
    if note and (refresh_note or ("video_note", "md") not in present):
        export_markdown(video_id)


@router.post("/videos/transcript")
async def save_transcript_only(payload: VideoPayload) -> dict[str, Any]:
    transcript, segments = _transcript(payload)
    if not transcript.strip():
        raise _missing_subtitle()
    metadata = await _metadata(payload)
    check = _accepted_transcript(metadata, transcript)
    video_id, import_outcome = _upsert_import_video(metadata, transcript, segments, check)
    _ensure_collection_exports(
        video_id, transcript=True, note=False, refresh_transcript=bool(import_outcome.get("subtitle_added")),
    )
    receipt = _collection_receipt(video_id)
    return _collection_result(metadata, transcript, segments, check, import_outcome, receipt)


def _collected_source_for_official_summary(metadata: dict[str, Any], conclusion: dict[str, Any]) -> int:
    """允许给已有字幕补 B 站摘要；没有原文的空提交不能创建新收录。"""
    viewer = _current_user()
    cid = metadata.get("cid")
    if conclusion.get("cid") is not None:
        cid = _positive_source_number(conclusion["cid"], "摘要 CID")
    with get_db() as db:
        row = db.execute(
            f"""SELECT v.id FROM videos v
                WHERE v.bvid=? AND v.page_number=? AND v.source_type='part'
                  AND {_readable_video_condition('v')}
                  AND (? IS NULL OR v.cid IS NULL OR v.cid=?)
                  AND EXISTS (SELECT 1 FROM transcripts t WHERE t.video_id=v.id AND TRIM(t.content_text)<>'')""",
            (metadata["bvid"], metadata["page_number"], *_video_viewer_params(viewer), cid, cid),
        ).fetchone()
    if not row:
        raise _missing_subtitle()
    return int(row["id"])


def _validate_official_summary_identity(metadata: dict[str, Any], conclusion: dict[str, Any]) -> None:
    for field, label in (("bvid", "BV"), ("page_number", "分 P"), ("cid", "CID")):
        supplied = conclusion.get(field)
        expected = metadata.get(field)
        if supplied is None or expected is None:
            continue
        if field != "bvid":
            supplied = _positive_source_number(supplied, f"摘要{label}")
        if supplied != expected:
            raise HTTPException(status_code=400, detail=f"B 站摘要的{label}与当前分 P 不一致")


@router.post("/videos/capture")
async def capture_video_assets(payload: VideoPayload) -> dict[str, Any]:
    transcript, segments = _transcript(payload)
    official_conclusion = dict(payload.official_conclusion or {})
    official_markdown = _official_conclusion_to_markdown(official_conclusion)
    if not transcript.strip() and not official_markdown:
        raise _missing_subtitle()

    metadata = await _metadata(payload)
    if official_markdown:
        _validate_official_summary_identity(metadata, official_conclusion)
    if transcript.strip():
        check = _accepted_transcript(metadata, transcript)
        video_id, import_outcome = _upsert_import_video(metadata, transcript, segments, check)
    else:
        video_id = _collected_source_for_official_summary(metadata, official_conclusion)
        import_outcome = {"status": "existing"}
        check = {"status": "unchecked", "reason": "已收录原文，本次只补官方摘要"}
    _remember_bili_identity(payload.bili_uid, payload.bili_name)
    official_saved = bool(official_markdown and _save_official_summary(video_id, official_conclusion)["saved"])
    subtitle_added = bool(import_outcome.get("subtitle_added"))
    _ensure_collection_exports(
        video_id, transcript=bool(transcript.strip()), note=True,
        refresh_transcript=subtitle_added, refresh_note=subtitle_added or official_saved,
    )
    receipt = _collection_receipt(video_id, include_analysis=True)
    if not official_markdown:
        receipt["summary"] = ""
    public = receipt["video_id"] is not None
    return {
        **_collection_result(metadata, transcript, segments, check, import_outcome, receipt),
        "title": metadata.get("title") if public else None,
        "creator": (metadata.get("owner") or {}).get("name") if public else None,
        "quick_summary_paths": None,
        "markdown_path": None,
        "official_summary_used": bool(official_markdown and public),
        "dedupe": {"quick_summary": bool(official_markdown and not official_saved and receipt["summary"])},
        **receipt,
    }


def _require_legacy_save_account() -> dict[str, Any]:
    if _extension_authorization_scopes() is not None:
        raise HTTPException(status_code=403, detail="插件权限仅允许收录原文")
    return _require_auth()


@router.post("/videos/save")
async def save_video(payload: VideoPayload) -> dict[str, Any]:
    _require_legacy_save_account()
    return await _save_video_sync(payload)


async def _save_video_sync(payload: VideoPayload, job_id: str | None = None) -> dict[str, Any]:
    """兼容旧收录端点，分析另走积分申请。"""
    if job_id and is_job_submitter_banned(job_id):
        return {"publication_suppressed": True, "reason": "submitter_banned"}
    result = await capture_video_assets(payload)
    if job_id:
        update_job(job_id, stage="completed", stage_label="收录完成，请选择分析项目", progress=100)
    return result


async def _reanalyze_video_sync(video_id: int, job_id: str | None = None) -> dict[str, Any]:
    return await _generate_video_artifact(video_id, "analysis", force=True, job_id=job_id)

@router.post("/videos/save-async")
async def save_video_async(payload: VideoPayload) -> dict[str, Any]:
    user = _require_legacy_save_account()
    transcript, _segments = _transcript(payload)
    if not transcript.strip() and not _official_conclusion_to_markdown(payload.official_conclusion):
        raise _missing_subtitle()
    metadata = await _metadata(payload)
    target = _job_target_key(metadata)
    normalized = payload.model_dump()
    normalized.update(bvid=metadata["bvid"], page_number=metadata["page_number"], metadata={
        key: value for key, value in metadata.items() if key != "total_pages" or value
    })
    # 去重只复用同一个用户的同一份提交。别人的任务或不同原文必须走自己的入库核对。
    submitted = sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    job_id = create_job(
        "save_video", target_bvid=target, user_id=user["id"], params={"payload": normalized},
        exclusion_group_override=f"save_video:{user['id']}:{submitted}",
    )
    return job_creation_response(job_id, status="queued")


@register_handler("save_video")
async def _job_save_video(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    from app.api.shared import VideoPayload

    payload = VideoPayload(**params.get("payload") or {})
    return await _save_video_sync(payload, job_id=job_id)

class VideoExistsPart(BaseModel):
    bvid: str
    page_number: int = Field(ge=1)
    content_fingerprint: str | None = None


class VideoExistsPayload(BaseModel):
    parts: list[VideoExistsPart] = Field(default_factory=list)
    bvids: list[str] = Field(default_factory=list)


@router.post("/videos/exists")
def batch_check_videos(payload: VideoExistsPayload) -> dict[str, bool]:
    """旧的裸 BV 查重保留给单 P。多 P 查重显式携带分 P 和可选指纹。"""
    viewer = _current_user()
    with get_db() as db:
        result = {
            bvid: _find_video_part(db, bvid, viewer, None, None, with_fingerprint=False) is not None
            for bvid in dict.fromkeys(raw.strip() for raw in payload.bvids) if bvid
        }
        for part in payload.parts:
            key = f"{part.bvid}:{part.page_number}"
            result[key] = _find_video_part(
                db, part.bvid, viewer, part.page_number, part.content_fingerprint,
                with_fingerprint=False,
            ) is not None
    return result


@router.get("/videos/parts-status")
def parts_status(
    bvid: str,
    p: Annotated[int | None, Query(ge=1)] = None,
    content_fingerprint: str | None = None,
) -> dict[str, Any]:
    """按分 P 返回可读字幕和总结状态。"""
    viewer = _current_user()
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT v.page_number, t.content_text, t.content_hash,
                   EXISTS(SELECT 1 FROM summaries s WHERE s.video_id=v.id AND s.summary_type='quick' AND s.is_official=1) AS has_quick
            FROM videos v
            LEFT JOIN transcripts t ON t.id=(SELECT id FROM transcripts WHERE video_id=v.id ORDER BY id DESC LIMIT 1)
            WHERE v.bvid=? AND v.source_type='part'
              AND (? IS NULL OR v.page_number=?)
              AND {_readable_video_condition('v')}
            ORDER BY v.page_number
            """,
            (bvid, p, p, *_video_viewer_params(viewer)),
        ).fetchall()
    result = {}
    for row in rows:
        fingerprint = _transcript_fingerprint(row)
        if content_fingerprint is None or content_fingerprint == fingerprint:
            result[str(row["page_number"])] = {
                "has_transcript": bool(fingerprint),
                "has_quick": bool(row["has_quick"]),
                "content_fingerprint": fingerprint,
            }
    return result


@router.delete("/videos/{video_key}")
def delete_video(video_key: str) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    _require_admin()
    return _delete_video_record(video_id)
