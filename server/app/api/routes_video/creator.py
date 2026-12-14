"""UP 主页/创作者路由（routes_video 子模块）。端点 /creators、/creators/{key}/home、by-mid、type-preference。"""
from __future__ import annotations

from ..shared import *
from .dashboard import _attach_new_classification
from app.services.version_chain import current_official_sql
from .library_filters import register_outline_reader, paragraph_present_expr

router = APIRouter()

def _creator_home_payload(creator_id: int, viewer: dict[str, Any] | None = None) -> dict[str, Any]:
    """UP主主页 payload。18A：未转正的多P原料只对「该 BV 导入者 / 管理员」可见，
    其他登录用户与匿名访客连分组都看不到（不是前端隐藏，是 payload 就不给）。
    merged 主题单元是资产，人人可见；已独立转正的分P 人人可见。
    stats 按当前访客可见的行统计。"""
    viewer_params = _video_viewer_params(viewer)
    with get_db() as db:
        from app.services.library_motion import playable_video_ids
        db.execute('BEGIN')
        register_outline_reader(db)
        creator = db.execute("SELECT * FROM creators WHERE id = ?", (creator_id,)).fetchone()
        if not creator:
            raise HTTPException(status_code=404, detail="creator not found")
        from app.services.creator_blocks import blocked_mid
        if blocked_mid(db,creator['mid']) and not (viewer or {}).get('role') == 'admin':
            raise HTTPException(404, 'creator not found')
        rows = db.execute(
            f"""
            SELECT v.*, {_video_type_expr('v')} AS video_type,
                   {_known_multipart_condition('v')} AS is_multipart,
                   ({_known_multipart_condition('v')} AND {_pending_merge_part_condition('v')}) AS needs_disposition,
                   {paragraph_present_expr('v')} AS has_quick_summary,
                   EXISTS(SELECT 1 FROM summaries s WHERE s.video_id=v.id AND s.summary_type='formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'') AS has_formal_summary,
                   EXISTS(SELECT 1 FROM analyses a WHERE a.video_id=v.id AND {current_official_sql('a')}) AS has_analysis,
                   (SELECT COUNT(*) FROM analyses a WHERE a.video_id=v.id AND {current_official_sql('a')}) AS analysis_count,
                   EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id=v.id) AS has_transcript
            FROM videos v
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            WHERE v.creator_id = ? AND {_readable_video_condition("v")}
            ORDER BY v.bvid, v.page_number
            """,
            (creator_id, *viewer_params),
        ).fetchall()
        # 作者主页视频列表行要显示完整领域路径：批量补新分类（只读）
        _attach_new_classification(db, rows)
        motion_ids = playable_video_ids(db, {row['id'] for row in rows})
        for row in rows:
            row['has_motion'] = row['id'] in motion_ids
        decisions = {row["bvid"]: row["decision"] for row in db.execute("SELECT bvid, decision FROM bv_merge_state").fetchall()}
        pending = db.execute(
            f"""SELECT v.bvid, v.imported_by FROM videos v
                WHERE v.bvid IN (SELECT bvid FROM videos WHERE creator_id=?)
                  AND {_known_multipart_condition('v')} AND {_pending_merge_part_condition('v')}""",
            (creator_id,),
        ).fetchall()
        pending_by_bvid: dict[str, list[dict[str, Any]]] = {}
        for part in pending:
            pending_by_bvid.setdefault(part["bvid"], []).append(part)

    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["source_type"] == "merged":
            key = r["parent_bvid"] or r["bvid"]
            g = groups.setdefault(key, {"bvid": key, "title": "", "parts": [], "merged_units": []})
            g["merged_units"].append(r)
        else:
            key = r["bvid"]
            g = groups.setdefault(key, {"bvid": key, "title": r["title"], "parts": [], "merged_units": []})
            g["title"] = g["title"] or r["title"]
            g["parts"].append(r)

    out_groups = []
    visible_rows: list[dict[str, Any]] = []
    for key, g in groups.items():
        parts = g["parts"]
        merged_units = g["merged_units"]
        is_series = bool(merged_units) or any(part["is_multipart"] for part in parts)
        for row in parts + merged_units:
            row.pop("is_multipart", None)
        decision = decisions.get(key, "pending") if is_series else "single"
        pending_parts = pending_by_bvid.get(key, [])
        can_manage = bool(pending_parts and _can_manage_multipart(pending_parts, viewer))
        out_groups.append({
            "bvid": key,
            "title": g["title"] or merged_units[0]["title"],
            "part_count": len(parts),
            "is_series": is_series,
            "can_manage": can_manage,
            "decision": decision,
            "needs_decision": can_manage and (len(parts) > 1 or decision != "pending"),
            "parts": parts,
            "merged_units": merged_units,
        })
        visible_rows.extend(parts)
        visible_rows.extend(merged_units)
    out_groups.sort(key=lambda x: (0 if x["is_series"] else 1, x["title"]))
    # P7：非知识视频对普通用户只见状态——UP 主主页/统计不携带其内容标志，
    # 且不计入「分析类型分布」（它不是分析资产）。admin 保留判定依据标志。
    viewer_is_admin = bool(viewer and viewer.get("role") == "admin")
    if not viewer_is_admin:
        for r in visible_rows:
            if is_row_non_knowledge(r):
                strip_non_knowledge_content(r)
    type_counts: dict[str, int] = {}
    for r in visible_rows:
        if not viewer_is_admin and is_row_non_knowledge(r):
            continue
        vt = str(r["video_type"] or "未分类").strip()
        type_counts[vt] = type_counts.get(vt, 0) + 1
    main_video_type = max(type_counts, key=type_counts.get) if type_counts else None
    total_videos = len(visible_rows)
    exception_count = sum(1 for r in visible_rows if str(r["video_type"] or "未分类").strip() != main_video_type) if main_video_type else 0
    stats = {
        "videos": total_videos,
        "transcript": sum(1 for r in visible_rows if r["has_transcript"]),
        "quick": sum(1 for r in visible_rows if r["has_quick_summary"]),
        "formal": sum(1 for r in visible_rows if r["has_formal_summary"]),
        "analysis": sum(1 for r in visible_rows if r["has_analysis"]),
        "merged": sum(1 for r in visible_rows if r["source_type"] == "merged"),
        "video_type_distribution": type_counts,
        "main_video_type": main_video_type,
        "exception_count": exception_count,
        "exception_ratio": round(exception_count / total_videos, 4) if total_videos else 0.0,
    }
    return {"creator": creator, "groups": out_groups, "stats": stats}

@router.get("/creators/{creator_key}/home")
def creator_home(creator_key: str) -> dict[str, Any]:
    """M26.3 UP主主页数据：该 UP主 名下视频按 BV 分组折叠，含分P、主题单元、合并决定。
    18A：未转正原料仅导入者/admin 可见（payload 级过滤）。"""
    creator_id = _resolve_creator_id(creator_key)
    return _creator_home_payload(creator_id, _current_user())

@router.get("/creators/by-mid/{mid}/home")
def creator_home_by_mid(mid: str) -> dict[str, Any]:
    """按 B 站 mid 访问 UP 主主页，兼容老数字 id（纯数字时优先当 mid 查，fallback id）。"""
    with get_db() as db:
        creator = db.execute("SELECT * FROM creators WHERE mid = ?", (mid,)).fetchone()
        if not creator and mid.isdigit():
            creator = db.execute("SELECT * FROM creators WHERE id = ?", (int(mid),)).fetchone()
    if not creator:
        raise HTTPException(status_code=404, detail="creator not found")
    return _creator_home_payload(creator["id"], _current_user())

@router.get("/creators")
def list_creators(video_type: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    type_clause = ""
    params: list[Any] = []
    if video_type and video_type != "all":
        type_clause = f" AND {_video_type_expr('v')} = ?"
        params.append(video_type)
    safe_limit = max(1, min(100, int(limit))) if limit else None
    limit_clause = " LIMIT ?" if safe_limit else ""
    query_params = params
    if safe_limit:
        query_params.append(safe_limit)
    with get_db() as db:
        return db.execute(
            f"""
            SELECT c.*, ctp.video_type AS default_video_type,
                   ctp.source AS default_source,
                   ctp.confidence AS default_confidence,
                   COUNT(v.id) AS video_count,
                   MAX(v.saved_at) AS latest_saved_at
            FROM creators c
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
            LEFT JOIN videos v ON v.creator_id = c.id AND {_visible_video_condition('v')} {type_clause}
            GROUP BY c.id
            HAVING video_count > 0
            ORDER BY video_count DESC, c.name ASC
            {limit_clause}
            """,
            tuple(query_params),
        ).fetchall()

@router.put("/creators/{creator_key}/type-preference")
def update_creator_type_preference(creator_key: str, payload: CreatorTypePayload) -> dict[str, Any]:
    creator_id = _resolve_creator_id(creator_key)
    if payload.video_type not in [*VIDEO_TYPES, "未分类"]:
        raise HTTPException(status_code=400, detail="unknown video_type")
    with get_db() as db:
        creator = db.execute("SELECT * FROM creators WHERE id = ?", (creator_id,)).fetchone()
        if not creator:
            raise HTTPException(status_code=404, detail="creator not found")
        if payload.video_type == "未分类":
            db.execute("DELETE FROM creator_type_preferences WHERE creator_id = ?", (creator_id,))
            preference = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
            return {"creator": creator, "preference": preference}
        db.execute(
            """
            INSERT INTO creator_type_preferences (creator_id, video_type, source, confidence)
            VALUES (?, ?, 'manual', NULL)
            ON CONFLICT(creator_id) DO UPDATE SET
              video_type = excluded.video_type,
              source = 'manual',
              confidence = NULL,
              updated_at = CURRENT_TIMESTAMP
            """,
            (creator_id, payload.video_type),
        )
        preference = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
        return {"creator": creator, "preference": preference}

@router.post("/admin/creators/{creator_key}/reclassify")
async def reclassify_creator_type_preference(creator_key: str) -> dict[str, Any]:
    creator_id = _resolve_creator_id(creator_key)
    _require_admin()
    with get_db() as db:
        creator = db.execute("SELECT * FROM creators WHERE id = ?", (creator_id,)).fetchone()
        if not creator:
            raise HTTPException(status_code=404, detail="creator not found")
        video = db.execute(
            "SELECT id FROM videos WHERE creator_id = ? ORDER BY saved_at DESC, id DESC LIMIT 1",
            (creator_id,),
        ).fetchone()
        db.execute("DELETE FROM creator_type_preferences WHERE creator_id = ?", (creator_id,))

    aggregate = _apply_creator_aggregate_preference(creator_id)
    if aggregate.get("status") == "updated":
        return {"ok": True, "creator": creator, "preference": aggregate.get("preference"), "aggregate": aggregate}

    partition_result = None
    if video:
        prior = await _partition_prior_for_video(int(video["id"]))
        if prior and prior.get("video_type") in VIDEO_TYPES:
            confidence = prior.get("confidence")
            try:
                confidence_value = float(confidence) if confidence is not None else None
            except (TypeError, ValueError):
                confidence_value = None
            _save_creator_type_preference(int(video["id"]), prior["video_type"], source="auto_partition", confidence=confidence_value)
            with get_db() as db:
                preference = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
            partition_result = prior
            return {"ok": True, "creator": creator, "preference": preference, "aggregate": aggregate, "partition": partition_result}
        partition_result = prior

    with get_db() as db:
        preference = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
    return {"ok": True, "creator": creator, "preference": preference, "aggregate": aggregate, "partition": partition_result}
