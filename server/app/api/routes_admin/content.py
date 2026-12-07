"""内容治理路由（routes_admin 子模块）。端点 content-issues、review-items、delete-*、merge-duplicates。"""
from __future__ import annotations

from typing import Literal
from app.services import admin_auth

from ..shared import *
from app.core.video_key import video_identity

router = APIRouter()

@router.delete("/admin/videos/{video_key}/analysis-data")
def delete_video_analysis_data(video_key: str) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    _require_admin()
    with get_db() as db:
        video = db.execute("SELECT id FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        # J21 历史引用不能通过级联删卡来解除。有关联时整次清理拒绝，
        # 保留原分析和全部历史行，避免半清理或制造悬挂引用。
        for table in ("knowledge_point_analysis_links", "knowledge_point_review_batches"):
            if db.execute(
                f"SELECT 1 FROM {table} h JOIN analyses a ON a.id=h.analysis_id "
                "WHERE a.video_id=? LIMIT 1", (video_id,)
            ).fetchone():
                raise HTTPException(409, detail={"code": "PHASE2_HISTORY_REFERENCED",
                    "message": "该专题仍被二期历史记录引用，已保留全部数据，未执行清理"})
        analysis_count = db.execute("SELECT COUNT(*) AS count FROM analyses WHERE video_id=?", (video_id,)).fetchone()["count"]
        summary_count = db.execute("SELECT COUNT(*) AS count FROM summaries WHERE video_id=?", (video_id,)).fetchone()["count"]
        db.execute("DELETE FROM analyses WHERE video_id=?", (video_id,))
        db.execute("DELETE FROM summaries WHERE video_id=?", (video_id,))
        db.execute("DELETE FROM artifacts WHERE video_id=? AND artifact_type!='transcript'", (video_id,))
    return {"ok": True, "video_id": video_id, "deleted_analyses": analysis_count, "deleted_summaries": summary_count}

@router.get("/admin/merge-duplicates")
def list_merge_duplicates() -> dict[str, Any]:
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            """
            SELECT source.id AS video_id, source.bvid, source.title, source.page_number,
                   c.name AS creator_name,
                   (SELECT COUNT(*) FROM analyses a WHERE a.video_id=source.id) AS analysis_count,
                   (SELECT COUNT(*) FROM summaries s WHERE s.video_id=source.id) AS summary_count,
                   GROUP_CONCAT(DISTINCT merged.id) AS merged_video_ids
            FROM videos source
            JOIN videos merged ON merged.parent_bvid=source.bvid AND merged.source_type='merged'
            LEFT JOIN creators c ON c.id=source.creator_id
            WHERE source.source_type!='merged'
              AND (EXISTS(SELECT 1 FROM analyses a WHERE a.video_id=source.id)
                   OR EXISTS(SELECT 1 FROM summaries s WHERE s.video_id=source.id AND s.summary_type='formal'))
            GROUP BY source.id
            ORDER BY source.saved_at DESC
            """
        ).fetchall()
    return {"items": [{**r, **video_identity(r)} for r in rows], "total": len(rows)}

@router.get("/admin/content-issues")
def list_content_issues() -> dict[str, Any]:
    _require_admin()
    issues = {"garbage_quick": [], "stale_formal": [], "stale_analysis": [], "creator_aggregate_mismatch": [], "political_misclass": [], "domain_mismatch": [], "domain_mismatch_creator": []}
    with get_db() as db:
        rows = db.execute(
            """
            SELECT s.id AS summary_id, s.video_id, v.title AS video_title, v.bvid AS video_bvid, v.page_number, s.summary_type,
                   s.content_markdown, s.content_json
            FROM summaries s
            LEFT JOIN videos v ON v.id = s.video_id
            WHERE s.summary_type IN ('quick', 'formal')
            ORDER BY s.id DESC
            """
        ).fetchall()
        analysis_rows = db.execute(
            """
            SELECT a.id AS analysis_id, a.video_id, v.title AS video_title, v.bvid AS video_bvid, v.page_number, a.video_type,
                   a.content_markdown, a.model_provider, a.model_name, a.created_at
            FROM analyses a
            LEFT JOIN videos v ON v.id = a.video_id
            ORDER BY a.id DESC
            """
        ).fetchall()
        review_rows = db.execute(
            """
            SELECT ari.*, c.name AS creator_name, v.title AS video_title, v.bvid AS video_bvid, v.page_number
            FROM admin_review_items ari
            LEFT JOIN creators c ON c.id = ari.creator_id
            LEFT JOIN videos v ON v.id = ari.video_id
            WHERE ari.status='pending'
              AND ari.kind IN ('creator_aggregate_mismatch', 'political_misclass', 'domain_mismatch', 'domain_mismatch_creator')
            ORDER BY ari.updated_at DESC, ari.id DESC
            """
        ).fetchall()
    for row in rows:
        summary_type = row["summary_type"]
        text = row["content_markdown"] or ""
        if summary_type == "quick":
            hit = next((kw for kw in _GARBAGE_PATTERNS if kw in text), "")
            if hit:
                issues["garbage_quick"].append({
                    "summary_id": row["summary_id"],
                    "video_id": row["video_id"],
                    "video_bvid": row["video_bvid"],
                    "page_number": row["page_number"],
                    "video_title": row["video_title"] or "未知视频",
                    "summary_type": summary_type,
                    "reason": "命中垃圾关键词：" + hit,
                    "preview": _summary_preview(text),
                })
        elif summary_type == "formal":
            reason = _formal_summary_issue(row["content_json"])
            if reason:
                issues["stale_formal"].append({
                    "summary_id": row["summary_id"],
                    "video_id": row["video_id"],
                    "video_bvid": row["video_bvid"],
                    "page_number": row["page_number"],
                    "video_title": row["video_title"] or "未知视频",
                    "summary_type": summary_type,
                    "reason": reason,
                    "preview": _summary_preview(text),
                })
    for row in analysis_rows:
        reason = _analysis_issue(row)
        if reason:
            issues["stale_analysis"].append({
                "analysis_id": row["analysis_id"],
                "video_id": row["video_id"],
                "video_bvid": row["video_bvid"],
                "page_number": row["page_number"],
                "video_title": row["video_title"] or "未知视频",
                "summary_type": "analysis",
                "video_type": row["video_type"] or "",
                "reason": reason,
                "preview": _summary_preview(row["content_markdown"] or ""),
            })
    for row in review_rows:
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        item = {
            "id": row["id"],
            "kind": row["kind"],
            "creator_id": row.get("creator_id"),
            "creator_name": row.get("creator_name") or "",
            "video_id": row.get("video_id"),
            "video_bvid": row.get("video_bvid"),
            "page_number": row.get("page_number"),
            "video_title": row.get("video_title") or row.get("title") or "",
            "current_video_type": row.get("current_video_type") or "",
            "suggested_video_type": row.get("suggested_video_type") or "",
            "confidence": row.get("confidence"),
            "reason": row.get("reason") or "",
            "preview": _summary_preview(json.dumps(payload, ensure_ascii=False)),
            "updated_at": row.get("updated_at"),
        }
        if row["kind"] == "creator_aggregate_mismatch":
            issues["creator_aggregate_mismatch"].append(item)
        elif row["kind"] == "political_misclass":
            issues["political_misclass"].append(item)
        elif row["kind"] == "domain_mismatch":
            issues["domain_mismatch"].append(item)
        elif row["kind"] == "domain_mismatch_creator":
            issues["domain_mismatch_creator"].append(item)
    return {kind: [{**r, **video_identity(r)} for r in rows] for kind, rows in issues.items()}

@router.get("/admin/safety-refusals")
def list_safety_refusals(request: Request, status: Literal["pending", "resolved"] = "pending") -> dict[str, Any]:
    admin_auth.authenticate(request)
    _require_admin()
    with get_db() as db:
        return {"items": safety_refusal.list_for_admin(db, status)}


@router.get("/admin/review-items")
def list_admin_review_items(kind: str | None = None, status: str = "pending") -> dict[str, Any]:
    _require_admin()
    clauses = ["ari.status = ?", "ari.kind<>'safety_refusal'"]
    params: list[Any] = [status or "pending"]
    if kind:
        clauses.append("ari.kind = ?")
        params.append(kind)
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT ari.*, c.name AS creator_name, v.title AS video_title, v.bvid AS video_bvid, v.page_number
            FROM admin_review_items ari
            LEFT JOIN creators c ON c.id = ari.creator_id
            LEFT JOIN videos v ON v.id = ari.video_id
            WHERE {' AND '.join(clauses)}
            ORDER BY ari.updated_at DESC, ari.id DESC
            LIMIT 300
            """,
            tuple(params),
        ).fetchall()
    return {"items": [{**r, **video_identity(r)} for r in rows]}

@router.post("/admin/review-items/{item_id}/resolve")
def resolve_admin_review_item(item_id: int) -> dict[str, Any]:
    _require_admin()
    with get_db() as db:
        row = db.execute("SELECT * FROM admin_review_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="review item not found")
        if row["kind"] == safety_refusal.KIND:
            raise HTTPException(409, "模型拒答记录在对应正式内容成功生成后自动关闭")
        db.execute(
            "UPDATE admin_review_items SET status='resolved', updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (item_id,),
        )
    return {"ok": True, "id": item_id}

@router.post("/admin/delete-summaries")
def delete_summaries(payload: dict[str, Any]) -> dict[str, Any]:
    _require_admin()
    raw_ids = payload.get("summary_ids") or []
    summary_ids = sorted({int(sid) for sid in raw_ids if str(sid).isdigit()})
    if not summary_ids:
        return {"deleted_count": 0}
    placeholders = ",".join("?" for _ in summary_ids)
    with get_db() as db:
        rows = db.execute(
            f"SELECT id, video_id, summary_type FROM summaries WHERE id IN ({placeholders})",
            summary_ids,
        ).fetchall()
        for row in rows:
            artifact_type = "quick_summary" if row["summary_type"] == "quick" else "formal_summary"
            db.execute(
                "DELETE FROM artifacts WHERE video_id = ? AND artifact_type = ?",
                (row["video_id"], artifact_type),
            )
        db.execute(f"DELETE FROM summaries WHERE id IN ({placeholders})", summary_ids)
    return {"deleted_count": len(rows)}

@router.post("/admin/delete-analyses")
def delete_analyses(payload: dict[str, Any]) -> dict[str, Any]:
    _require_admin()
    raw_ids = payload.get("analysis_ids") or []
    analysis_ids = sorted({int(aid) for aid in raw_ids if str(aid).isdigit()})
    if not analysis_ids:
        return {"deleted_count": 0}
    placeholders = ",".join("?" for _ in analysis_ids)
    with get_db() as db:
        rows = db.execute(
            f"SELECT id, video_id FROM analyses WHERE id IN ({placeholders})",
            analysis_ids,
        ).fetchall()
        video_ids = sorted({row["video_id"] for row in rows})
        db.execute(f"DELETE FROM analyses WHERE id IN ({placeholders})", analysis_ids)
        for video_id in video_ids:
            remains = db.execute("SELECT 1 FROM analyses WHERE video_id = ? LIMIT 1", (video_id,)).fetchone()
            if not remains:
                db.execute("DELETE FROM artifacts WHERE video_id = ? AND artifact_type = 'analysis'", (video_id,))
    return {"deleted_count": len(rows)}

# --- 旧接口：保留兼容，不在 UI 暴露；新入口使用 /admin/content-issues + /admin/delete-summaries ---

@router.post("/admin/cleanup-garbage-summaries")
def cleanup_garbage_summaries():
    _require_admin()
    with get_db() as db:
        rows = db.execute(
            "SELECT id, video_id, content_markdown FROM summaries WHERE summary_type = 'quick'"
        ).fetchall()
        deleted = []
        for row in rows:
            sid, vid, text = row[0], row[1], row[2] or ""
            if any(kw in text for kw in _GARBAGE_PATTERNS):
                db.execute("DELETE FROM summaries WHERE id = ?", (sid,))
                # 同时删除对应的 html artifact
                db.execute("DELETE FROM artifacts WHERE video_id = ? AND artifact_type = 'quick_summary'", (vid,))
                deleted.append({"id": sid, "video_id": vid})
        return {"deleted_count": len(deleted), "deleted": deleted}
