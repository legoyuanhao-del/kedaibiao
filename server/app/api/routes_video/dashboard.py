"""仪表盘路由 + 公共分类/kp 计数 helper（routes_video 子模块，最底层）。端点 GET /dashboard。"""
from __future__ import annotations

from ..shared import *
from app.services import classification_v2, taxonomy
from app.services.version_chain import current_official_sql
from .library_filters import register_outline_reader, paragraph_present_expr

router = APIRouter()


def _attach_new_classification(db, rows: list[dict[str, Any]]) -> None:
    """批量给视频行补 classification 子对象（新分类只读投影，无记录=unclassified）。

    字段命名与 GET /knowledge/videos/{key}/classification 单条接口保持一致；
    只读 video_classifications / taxonomy / analysis_types，不写任何分类数据。
    """
    ids = [int(r["id"]) for r in rows if r.get("id") is not None]
    current = classification_v2.get_current_map(db, ids)
    type_ids = sorted({str(rec["analysis_type_id"]) for rec in current.values() if rec["analysis_type_id"]})
    type_names: dict[str, Any] = {}
    if type_ids:
        placeholders = ",".join("?" for _ in type_ids)
        for t in db.execute(
            f"SELECT type_id, name_zh FROM analysis_types WHERE type_id IN ({placeholders})",
            type_ids,
        ).fetchall():
            type_names[str(t["type_id"])] = t["name_zh"]
    segments_cache: dict[int, Any] = {}
    from app.core.video_key import video_identity
    for r in rows:
        r.update(video_identity(r))
        rec = current.get(int(r["id"])) if r.get("id") is not None else None
        if not rec:
            r["classification"] = {
                "knowledge_status": "unclassified",
                "synthesized": True,
                "node_id": None,
                "path_text": None,
                "path_segments": None,
                "analysis_type_id": None,
                "analysis_type_name": None,
            }
            continue
        segments = None
        if rec["knowledge_status"] == "knowledge" and rec["node_id"] is not None:
            nid = int(rec["node_id"])
            if nid not in segments_cache:
                segments_cache[nid] = taxonomy.path_segments(db, nid)
            segments = segments_cache[nid]
        atid = rec["analysis_type_id"]
        r["classification"] = {
            "knowledge_status": rec["knowledge_status"],
            "synthesized": False,
            "completion_status": classification_v2.completion_state(db, rec),
            "node_id": rec["node_id"],
            "path_text": rec["path_text"],
            "path_segments": segments,
            "analysis_type_id": atid,
            "analysis_type_name": type_names.get(str(atid)) if atid else None,
        }

@router.get("/dashboard")
def dashboard() -> dict[str, Any]:
    type_expr = _video_type_expr("v")
    with get_db() as db:
        register_outline_reader(db)
        video_rows = db.execute(
            f"""
            SELECT {type_expr} AS video_type,
                   COUNT(DISTINCT v.id) AS video_count,
                   COUNT(DISTINCT v.creator_id) AS creator_count,
                   MAX(v.saved_at) AS latest_saved_at
            FROM videos v
            WHERE {_visible_video_condition('v')}
            GROUP BY video_type
            """
        ).fetchall()
        creator_rows = db.execute(
            f"""
            SELECT c.id, c.name, ctp.video_type AS default_video_type, COUNT(v.id) AS video_count
            FROM creators c
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
            LEFT JOIN videos v ON v.creator_id = c.id AND {_visible_video_condition('v')}
            WHERE ctp.video_type IS NOT NULL
            GROUP BY c.id
            HAVING COUNT(v.id) > 0
            ORDER BY ctp.video_type, video_count DESC, c.name
            """
        ).fetchall()
        recent_rows = db.execute(
            f"""
            SELECT v.id, v.bvid, v.page_number, v.title, v.saved_at, c.name AS creator_name, {type_expr} AS video_type,
                   {paragraph_present_expr('v')} AS has_quick_summary,
                   EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'') AS has_formal_summary,
                   EXISTS(SELECT 1 FROM analyses a WHERE a.video_id = v.id AND {current_official_sql('a')}) AS has_analysis,
                   (SELECT COUNT(*) FROM analyses a WHERE a.video_id = v.id AND {current_official_sql('a')}) AS analysis_count,
                   EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id = v.id) AS has_transcript
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            WHERE {_visible_video_condition('v')}
            ORDER BY v.saved_at DESC
            """
        ).fetchall()

    stats_by_type = {
        row["video_type"]: {
            "video_count": row["video_count"] or 0,
            "creator_count": row["creator_count"] or 0,
            "latest_saved_at": row["latest_saved_at"],
            "creators": [],
        }
        for row in video_rows
    }
    for creator in creator_rows:
        video_type = creator.get("default_video_type") if creator.get("default_video_type") in VIDEO_TYPES else "通用类型"
        if video_type not in stats_by_type:
            stats_by_type[video_type] = {"video_count": 0, "creator_count": 0, "latest_saved_at": None, "creators": []}
        stats_by_type[video_type]["creators"].append(creator)
        stats_by_type[video_type]["creator_count"] = max(
            int(stats_by_type[video_type].get("creator_count") or 0),
            len(stats_by_type[video_type]["creators"]),
        )
    for row in recent_rows:
        video_type = row.get("video_type") or "通用类型"
        if video_type not in stats_by_type:
            stats_by_type[video_type] = {"video_count": 0, "creator_count": 0, "latest_saved_at": None, "creators": []}
        stats_by_type[video_type].setdefault("recent_videos", [])
        if len(stats_by_type[video_type]["recent_videos"]) < 5:
            stats_by_type[video_type]["recent_videos"].append(row)

    # /dashboard 返回体积敏感：只给 recent_videos 部分批量补新分类
    recent = [v for t in stats_by_type.values() for v in t.get("recent_videos", [])]
    with get_db() as db:
        _attach_new_classification(db, recent)
    # P7：非知识视频对普通用户只见状态——recent_videos 内容字段剥离
    if not _is_admin():
        for row in recent:
            if is_row_non_knowledge(row):
                strip_non_knowledge_content(row)

    return {
        "video_types": [
            {
                "video_type": video_type,
                **stats_by_type.get(video_type, {"video_count": 0, "creator_count": 0, "latest_saved_at": None, "creators": [], "recent_videos": []}),
            }
            for video_type in VIDEO_TYPES
        ],
    }
