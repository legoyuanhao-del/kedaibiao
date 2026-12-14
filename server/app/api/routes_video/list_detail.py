"""列表/详情路由（routes_video 子模块）。端点 /videos、/videos/sub-categories、/videos/{video_key}、by-bvid。"""
from __future__ import annotations

from typing import Annotated

from ..shared import *
from .dashboard import _attach_new_classification
from app.services.version_chain import current_official_sql
from app.services import library_index
from app.services.paragraph_summary import get_paragraph_summary_bundle

router = APIRouter()

from app.core.video_key import video_identity


def _taxonomy_descendant_ids(db, node_id: int) -> list[int]:
    """学科节点及其全部子孙 id（含自身）。沿 taxonomy_nodes.parent_id 内存递归，只读。"""
    from app.services import taxonomy
    version_id = taxonomy._latest_published_version_id(db)
    rows = db.execute("SELECT id, parent_id FROM taxonomy_nodes WHERE version_id=? AND content_status='active'", (version_id,)).fetchall()
    if node_id not in {r["id"] for r in rows}:
        return []
    children: dict[int, list[int]] = {}
    for r in rows:
        if r["parent_id"] is not None:
            children.setdefault(int(r["parent_id"]), []).append(int(r["id"]))
    out: list[int] = []
    stack = [int(node_id)]
    seen = {int(node_id)}
    while stack:
        cur = stack.pop()
        out.append(cur)
        for cid in children.get(cur, []):
            if cid not in seen:
                seen.add(cid)
                stack.append(cid)
    return out

def _find_video_part(
    db, bvid: str, viewer: dict[str, Any] | None, p: int | None,
    content_fingerprint: str | None, *, with_fingerprint: bool = True,
) -> dict[str, Any] | None:
    page_clause = "" if p is not None else "AND NOT i.is_multipart"
    needs_fingerprint = with_fingerprint or content_fingerprint is not None
    fingerprint_column = ", i.content_fingerprint" if needs_fingerprint else ""
    video = db.execute(
        f"""SELECT v.*, i.creator_name{fingerprint_column}
            FROM library_current i JOIN videos v ON v.id=i.id
            WHERE i.bvid=? AND i.page_number=? {page_clause} AND {library_index.readable()}""",
        (bvid, p if p is not None else 1, *_video_viewer_params(viewer)),
    ).fetchone()
    if video and content_fingerprint is not None and content_fingerprint != video["content_fingerprint"]:
        return None
    return video


def _bybvid_row_for_viewer(
    bvid: str,
    viewer: dict[str, Any] | None,
    p: int | None = None,
    content_fingerprint: str | None = None,
) -> dict[str, Any] | None:
    with get_db() as db:
        return _find_video_part(db, bvid, viewer, p, content_fingerprint)


@router.get("/videos/by-bvid/{bvid}")
def get_video_by_bvid(
    bvid: str,
    p: Annotated[int | None, Query(ge=1)] = None,
    content_fingerprint: str | None = None,
) -> dict[str, Any]:
    video = _bybvid_row_for_viewer(bvid, _current_user(), p, content_fingerprint)
    if not video:
        raise HTTPException(status_code=404, detail="video not found")
    with get_db() as db:
        _attach_new_classification(db, [video])
    return {**video, **video_identity(video)}


@router.get("/videos/by-bvid/{bvid}/status")
def get_video_status_by_bvid(
    bvid: str,
    p: Annotated[int | None, Query(ge=1)] = None,
    content_fingerprint: str | None = None,
    mid: str | None = None,
) -> dict[str, Any]:
    from app.services.creator_blocks import blocked_video, blocked_mid, MESSAGE

    viewer = _current_user()
    with get_db() as db:
        db.execute("BEGIN")
        if blocked_video(db, bvid=bvid) or blocked_mid(db, mid):
            return {'creator_blocked': True, 'code': 'CREATOR_BLOCKED', 'message': MESSAGE}
        video = _find_video_part(db, bvid, viewer, p, content_fingerprint)
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        vid = video["id"]
        status = db.execute("""SELECT has_transcript,has_quick_record,has_formal_summary,has_analysis,
                                    has_conclusion,non_knowledge,public_visible
                               FROM library_current WHERE id=?""", (vid,)).fetchone()
        part_count = db.execute(
            f"""SELECT COUNT(*) AS count FROM library_current i WHERE i.bvid=? AND i.source_type!='merged'
                AND {library_index.readable()}""", (bvid, *_video_viewer_params(viewer)),
        ).fetchone()["count"]
    allowed = _is_admin() or not status["non_knowledge"]
    has_transcript, has_quick, has_formal, has_analysis, has_conclusion = (
        bool(allowed and status[key]) for key in (
            "has_transcript", "has_quick_record", "has_formal_summary", "has_analysis", "has_conclusion"
        )
    )
    return {
        "bvid": bvid,
        "page_number": video["page_number"],
        **video_identity(video),
        "content_fingerprint": video["content_fingerprint"],
        "video_id": vid,
        "has_transcript": has_transcript,
        "has_quick_summary": has_quick,
        "has_formal_summary": has_formal,
        "has_analysis": has_analysis,
        "has_merged_analysis": video["source_type"] == "merged" and (has_formal or has_analysis),
        "server_has_analysis": has_formal or has_analysis,
        "has_conclusion": has_conclusion,
        "merge_required": not status["public_visible"],
        "creator_id": video["creator_id"],
        "creator_name": video["creator_name"],
        "part_count": part_count,
    }

@router.get("/videos")
def list_videos(
    creator_id: int | None = None,
    q: str | None = None,
    video_type: str | None = None,
    sub_category: str | None = None,
    status: str | None = None,
    include_parts: bool = False,
    sort: str | None = None,
    deep_search: bool = False,
    analysis_type_id: str | None = None,
    node_id: int | None = None,
    limit: int = 1000,
    offset: int = 0,
    # 17A：B5/B8 旧状态筛选参数（has_old_analysis / has_legacy_no_skeleton）已随新体系
    # 替代从公开接口撤下；历史分析数据与 B16/B17 兼容闸不动。
    # U5：with_creators=true 时返回 {"items", "has_more", "creators"}——creators 是按当前
    # 筛选条件（排除 creator_id 本身，facet 惯例）在后端 GROUP BY 聚合的 UP 主名单与计数，
    # 前端不得再整库拉回来统计（B9 教训）。默认 false 时返回结构与旧完全一致（纯 list）。
    with_creators: bool = False,
    with_facets: bool = False,
    content_status: str | None = None,
    cards: bool = False,
    facets_only: bool = False,
    with_page: bool = False,
) -> Any:
    from .library_cards import card_page

    facets_only = cards and facets_only
    with_facets = with_facets or facets_only
    content_columns = {
        "transcript": "has_transcript", "quick": "has_quick_summary",
        "formal": "has_formal_summary", "analysis": "has_analysis", "motion": "has_motion",
    }
    if status == "motion":
        content_status = ",".join(filter(None, [content_status, "motion"]))
    content_keys = {token.strip() for token in (content_status or "").split(",") if token.strip()}
    if content_keys - content_columns.keys():
        raise HTTPException(status_code=422, detail="未知的已有内容筛选项")

    clauses = ["v.public_visible = 1"]
    params: list[Any] = []
    if q and q.strip():
        like = f"%{q.strip()}%"
        matches = ["v.title LIKE ?", "v.bvid LIKE ?", "v.description LIKE ?", "v.creator_name LIKE ?"]
        params.extend([like] * len(matches))
        if deep_search:
            matches.append("""EXISTS(SELECT 1 FROM library_transcript_search t
                WHERE t.video_id=v.id AND t.content_text LIKE ?)""")
            params.append(like)
        clauses.append("(" + " OR ".join(matches) + ")")
    if video_type and video_type != "all":
        clauses.append("v.video_type = ?")
        params.append(video_type)
    type_ids = list(dict.fromkeys(token.strip() for token in (analysis_type_id or "").split(",") if token.strip()))[:50]
    if type_ids:
        placeholders = ",".join("?" for _ in type_ids)
        clauses.append(f"v.analysis_type_id IN ({placeholders})")
        params.extend(type_ids)
    if sub_category and sub_category.strip():
        sub_value = sub_category.strip()
        if sub_value == "__unclassified__":
            clauses.append("(v.sub_category IS NULL OR v.sub_category = '')")
        else:
            clauses.append("v.sub_category = ?")
            params.append(sub_value)
    old_status = {
        "unanalysed": "NOT v.has_analysis",
        "analysed": "v.has_analysis",
        "needs_formal": "NOT v.has_formal_summary",
        "has_formal": "v.has_formal_summary",
    }
    if status in old_status:
        clauses.append(old_status[status])
    for key in sorted(content_keys):
        clauses.append(f"v.{content_columns[key]} = 1")
    if content_keys and not _is_admin():
        clauses.append("NOT v.non_knowledge")
    orders = {
        "published": "CAST(NULLIF(v.published_at,'') AS INTEGER) DESC, v.saved_at DESC, v.id DESC",
        "published_asc": "CAST(NULLIF(v.published_at,'') AS INTEGER) ASC, v.saved_at ASC, v.id ASC",
        "imported": "v.saved_at DESC, v.id DESC",
        "imported_asc": "v.saved_at ASC, v.id ASC",
    }
    order_sql = " ORDER BY " + orders.get(sort, orders["published"])
    safe_limit = max(1, min(500, int(limit or 50)))
    safe_offset = max(0, int(offset or 0))
    with get_db() as db:
        db.execute("BEGIN")
        descendants = _taxonomy_descendant_ids(db, int(node_id)) if node_id else None
        base_sql = ("SELECT v.id,v.creator_id,v.published_at,v.saved_at,v.creator_name,v.node_id "
                    "FROM library_current v WHERE " + " AND ".join(clauses))
        rows, total, creator_facets, node_facets = card_page(
            db, base_sql, params, creator_id=creator_id, descendants=descendants, order_sql=order_sql,
            limit=safe_limit + 1, offset=safe_offset, with_creators=with_creators,
            with_facets=with_facets, facets_only=facets_only, cards=cards,
        )
        if rows:
            _attach_new_classification(db, rows[:safe_limit], catalogue=True)
    for row in rows[:safe_limit]:
        row['has_motion'] = bool(row['has_motion'])
    # P7：非知识视频对普通用户只见状态——剥离正文/分析/卡片等内容字段（信息最小化）
    if not _is_admin():
        for r in rows[:safe_limit]:
            if is_row_non_knowledge(r):
                strip_non_knowledge_content(r)
    if with_creators or with_facets:
        payload = {
            "items": rows[:safe_limit],
            "has_more": len(rows) > safe_limit,
            "total": total,
            "creators": creator_facets,
        }
        if with_facets:
            payload["nodes"] = node_facets
        return payload
    if with_page:
        return {"items": rows[:safe_limit], "has_more": len(rows) > safe_limit}
    return rows[:safe_limit]

@router.get("/videos/sub-categories")
def list_sub_categories(video_type: str | None = None) -> list[str]:
    """返回指定大分类下的所有小分类名（用于前端两级筛选）。"""
    visible = "v.public_visible = 1"
    with get_db() as db:
        if video_type and video_type.strip():
            template_rows = db.execute(
                """
                SELECT DISTINCT video_type AS sub_category
                FROM prompt_templates
                WHERE enabled=1
                  AND parent_category = ?
                  AND video_type IS NOT NULL
                  AND video_type != ''
                """,
                (video_type.strip(),),
            ).fetchall()
            video_rows = db.execute(
                f"""
                SELECT DISTINCT v.sub_category
                FROM library_current v
                LEFT JOIN prompt_templates pt ON pt.video_type = v.sub_category
                WHERE v.sub_category IS NOT NULL
                  AND v.sub_category != ''
                  AND v.sub_category != '非知识类'
                  AND pt.parent_category = ?
                  AND {visible}
                """,
                (video_type.strip(),),
            ).fetchall()
            rows = template_rows + video_rows
        else:
            rows = db.execute(
                f"""
                SELECT DISTINCT video_type AS sub_category
                FROM prompt_templates
                WHERE enabled=1
                  AND parent_category IS NOT NULL
                  AND parent_category != ''
                  AND video_type IS NOT NULL
                  AND video_type != ''
                UNION
                SELECT DISTINCT sub_category
                FROM library_current v
                WHERE sub_category IS NOT NULL
                  AND {visible}
                  AND sub_category != ''
                  AND sub_category != '非知识类'
                ORDER BY sub_category
                """
            ).fetchall()
    return sorted({r["sub_category"] for r in rows if r.get("sub_category")})

def _video_detail_payload(video_id: int) -> dict[str, Any]:
    viewer_params = _video_viewer_params(_current_user())
    with get_db() as db:
        video = db.execute(
            f"""
            SELECT v.*, c.name AS creator_name, c.profile_url, c.mid AS creator_mid,
                   ctp.video_type AS creator_default_video_type,
                   ctp.source AS creator_default_source,
                   ctp.confidence AS creator_default_confidence
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
            WHERE v.id = ? AND {_readable_video_condition("v")}
            """,
            (video_id, *viewer_params),
        ).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        transcript = db.execute("SELECT * FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
        quick_summary = db.execute(
            "SELECT s.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref FROM summaries s LEFT JOIN users u ON u.id = s.created_by WHERE s.video_id = ? AND s.summary_type = 'quick' AND s.is_official=1 ORDER BY s.id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
        formal_summary = db.execute(
            "SELECT s.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref FROM summaries s LEFT JOIN users u ON u.id = s.created_by WHERE s.video_id = ? AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'' ORDER BY s.id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
        all_analyses = db.execute(
            f"SELECT a.*, pt.name AS template_name, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref FROM analyses a LEFT JOIN users u ON u.id = a.created_by LEFT JOIN prompt_templates pt ON pt.id = a.prompt_template_id WHERE a.video_id = ? AND {current_official_sql('a')} ORDER BY a.id DESC",
            (video_id,),
        ).fetchall()
        # 17A：B5「旧坐标」/ B8「旧版无骨架」标记已从产品界面与公开 payload 撤下
        # （新体系已替代；历史分析数据本身不动）。
        attributed_analyses = [_attributed_row(a) for a in all_analyses]
        analysis = attributed_analyses[0] if attributed_analyses else None
        artifacts = list_artifacts(video_id)
        # 5A：详情也带当前新分类投影（与库列表 _attach_new_classification 同形状、同判据），
        # 供前端做非知识类级联（unclassified=无记录，绝不当成非知识）。
        _clf_rows = [dict(video)]
        _attach_new_classification(db, _clf_rows)
        classification = _clf_rows[0].get("classification")
        is_non_knowledge = is_row_non_knowledge(_clf_rows[0])
        paragraph = get_paragraph_summary_bundle(video_id, db=db)
        refusals = safety_refusal.pending_for_video(db, video_id)
    payload = {
        "video": {**video, **video_identity(video), "content_fingerprint": _transcript_fingerprint(transcript)},
        "merge_guidance": _merge_guidance(video_id),
        "merge_map": _merge_source_map(video_id) if video.get("source_type") == "merged" else [],
        "transcript": transcript,
        "summary": _attributed_row(quick_summary),
        "quick_summary": _attributed_row(quick_summary),
        # quick 是总体摘要原件；paragraph_summary 是“总体概要 + 可跳转章节”的
        # 组合视图，供网页、插件和 HTML 导出使用，绝不回写前者。
        "paragraph_summary": paragraph,
        "safety_refusals": refusals,
        "formal_summary": _attributed_row(formal_summary),
        "analysis": analysis,
        "analyses": attributed_analyses,
        "classification": classification,
        "artifacts": artifacts,
    }
    # P7：非知识视频对普通用户只见「非知识类，不分析」状态——
    # 正文（transcript/summary/formal_summary/analysis/analyses/artifacts）一律不返回；
    # 管理员保留判定依据（可翻案），不受影响。
    if is_non_knowledge and not _is_admin():
        payload["transcript"] = None
        payload["summary"] = None
        payload["quick_summary"] = None
        payload["paragraph_summary"] = None
        payload["formal_summary"] = None
        payload["analysis"] = None
        payload["analyses"] = []
        payload["artifacts"] = []
    return payload

@router.get("/videos/{video_key}")
def get_video(video_key: str) -> dict[str, Any]:
    video_id = _resolve_video_id(video_key)
    return _video_detail_payload(video_id)

def _extension_motion_status(video_id: int) -> dict[str, Any]:
    """插件仅消费M4已校验的当前v2；不查询历史静态作品。"""
    from app.services.plugin_motion import v2_items
    result = {"schema": "extension-motion-status/v2", "availability": "unavailable", "dynamic": [], "fixed": []}
    try:
        dynamic = v2_items(video_id)
        # 保留公共声明与presentation供插件再次核验三层来源；绝不传私有任务身份。
        fields = {"artifactId", "videoId", "analysisId", "articleSha256", "components", "title", "playerPath", "packageSha256", "transport", "presentation", "contentForm"}
        result.update(availability="ready" if dynamic else "none",
                      dynamic=[{k: v for k, v in item.items() if k in fields} for item in dynamic])
    except (HTTPException, ValueError, TypeError, KeyError, OSError):
        return result
    return result


@router.get("/videos/by-bvid/{bvid}/detail")
def get_video_detail_by_bvid(
    bvid: str,
    p: Annotated[int | None, Query(ge=1)] = None,
    content_fingerprint: str | None = None,
    include_motion: bool = False,
) -> dict[str, Any]:
    video = get_video_by_bvid(bvid, p, content_fingerprint)
    payload = _video_detail_payload(video["id"])
    if include_motion:
        payload["motion_status"] = _extension_motion_status(video["id"])
    return payload
