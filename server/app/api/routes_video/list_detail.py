"""列表/详情路由（routes_video 子模块）。端点 /videos、/videos/sub-categories、/videos/{video_key}、by-bvid。"""
from __future__ import annotations

from typing import Annotated

from ..shared import *
from .dashboard import _attach_new_classification
from app.services.version_chain import current_official_sql
from app.services.paragraph_summary import get_paragraph_summary_bundle
from .library_filters import paragraph_present_expr, register_outline_reader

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
    page_clause = "" if p is not None else f"AND NOT {_known_multipart_condition('v')}"
    video = db.execute(
        f"""SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id=v.creator_id
            WHERE v.bvid=? AND v.page_number=? {page_clause} AND {_readable_video_condition('v')}""",
        (bvid, p if p is not None else 1, *_video_viewer_params(viewer)),
    ).fetchone()
    if not video or (not with_fingerprint and content_fingerprint is None):
        return video
    transcript = db.execute(
        "SELECT content_text, content_hash FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1",
        (video["id"],),
    ).fetchone()
    fingerprint = _transcript_fingerprint(transcript)
    if content_fingerprint is not None and content_fingerprint != fingerprint:
        return None
    video["content_fingerprint"] = fingerprint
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
    with get_db() as db:
        if blocked_video(db,bvid=bvid) or blocked_mid(db,mid):
            return {'creator_blocked':True,'code':'CREATOR_BLOCKED','message':MESSAGE}
    video = get_video_by_bvid(bvid, p, content_fingerprint)
    vid = video["id"]
    with get_db() as db:
        has_transcript = db.execute(
            "SELECT 1 FROM transcripts WHERE video_id = ? LIMIT 1", (vid,)
        ).fetchone() is not None
        has_quick = db.execute(
            "SELECT 1 FROM summaries WHERE video_id = ? AND summary_type = 'quick' AND is_official=1 LIMIT 1", (vid,)
        ).fetchone() is not None
        has_formal = db.execute(
            "SELECT 1 FROM summaries WHERE video_id = ? AND summary_type = 'formal' AND is_official=1 AND publication_status='published' AND TRIM(content_markdown)<>'' LIMIT 1", (vid,)
        ).fetchone() is not None
        has_analysis = db.execute(
            f"SELECT 1 FROM analyses WHERE video_id = ? AND {current_official_sql('analyses')} LIMIT 1", (vid,)
        ).fetchone() is not None
        # 检查是否有B站官方结论（content_json里存了原始结论）
        conclusion_row = db.execute(
            "SELECT content_json FROM summaries WHERE video_id = ? AND summary_type = 'quick' AND model_provider = 'bilibili-official' AND is_official=1 LIMIT 1", (vid,)
        ).fetchone()
        has_conclusion = False
        # 本项目 DB 行按列名取值（不是整数下标），原来的 [0] 会 KeyError 致 /status 500
        cj_raw = conclusion_row["content_json"] if conclusion_row else None
        if cj_raw:
            try:
                cj = __import__("json").loads(cj_raw)
                has_conclusion = bool(cj.get("has_conclusion"))
            except Exception:
                pass
    if not _is_admin() and is_row_non_knowledge(video):
        has_transcript = has_quick = has_formal = has_analysis = has_conclusion = False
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
        **_merge_guidance(vid),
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
    facets_only = cards and facets_only
    with_facets = with_facets or facets_only
    paragraph_expr = paragraph_present_expr('v')
    # 与列表产物标志共用正式版/公开卡片规则，多项条件同时成立。
    content_exprs = {
        "transcript": "EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id = v.id)",
        "quick": paragraph_expr,
        "formal": "EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'')",
        "analysis": f"EXISTS(SELECT 1 FROM analyses a WHERE a.video_id = v.id AND {current_official_sql('a')})",
    }
    if status == "motion":
        content_status = ",".join(filter(None, [content_status, "motion"]))
    content_exprs["motion"] = "library_has_motion(v.id)"
    content_keys = set(token.strip() for token in (content_status or "").split(",") if token.strip())
    if content_keys - content_exprs.keys():
        raise HTTPException(status_code=422, detail="未知的已有内容筛选项")
    sql = """
            SELECT v.*, c.name AS creator_name, ctp.video_type AS creator_default_video_type,
                   ctp.source AS creator_default_source,
                   ctp.confidence AS creator_default_confidence,
               {type_expr} AS video_type,
               v.sub_category,
               (SELECT content_markdown FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'quick' AND s.is_official=1 ORDER BY s.id DESC LIMIT 1) AS summary,
               library_has_motion(v.id) AS has_motion,
               {paragraph_expr} AS has_quick_summary,
               EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'') AS has_formal_summary,
               EXISTS(SELECT 1 FROM analyses a WHERE a.video_id = v.id AND {current_analysis}) AS has_analysis,
               (SELECT COUNT(*) FROM analyses a WHERE a.video_id = v.id AND {current_analysis}) AS analysis_count,
               EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id = v.id) AS has_transcript
        FROM videos v
        LEFT JOIN creators c ON c.id = v.creator_id
        LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
    """.format(type_expr=_video_type_expr("v"), paragraph_expr=paragraph_expr, current_analysis=current_official_sql("a"))
    # 知识地图筛选（新增、只读）：按分析类型 / 学科节点（含子孙）过滤时才 JOIN 当前分类。
    # analysis_type_id 多值：逗号分隔（如 "a,b,c"），OR 语义；去空白/去重/丢空串，
    # 全空视为不筛选（与 node_id 共用 JOIN，多值仍只需要这一个 JOIN）。
    # 上限 50 防一长串参数拖垮 SQLite 计划器。
    type_ids: list[str] = []
    if analysis_type_id:
        seen: set[str] = set()
        for raw_token in analysis_type_id.split(","):
            token = raw_token.strip()
            if token and token not in seen:
                seen.add(token)
                type_ids.append(token)
    if len(type_ids) > 50:
        type_ids = type_ids[:50]
    if type_ids or node_id or with_facets:
        sql += "\n        LEFT JOIN video_classifications vc ON vc.video_id = v.id AND vc.is_current = 1"
    clauses: list[str] = []
    params: list[Any] = []
    # U5：creator_id 子句不并入公共 clauses——UP 主聚合（with_creators）要跟随其余全部
    # 筛选条件、但排除 creator_id 本身（facet 惯例：选中某 UP 主后仍能看到其他人的计数）。
    if q and q.strip():
        like = f"%{q.strip()}%"
        if deep_search:
            clauses.append(
                """
                (
                  v.title LIKE ?
                  OR v.bvid LIKE ?
                  OR v.description LIKE ?
                  OR c.name LIKE ?
                  OR EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id = v.id AND t.content_text LIKE ?)
                )
                """
            )
            params.extend([like, like, like, like, like])
        else:
            clauses.append(
                """
                (
                  v.title LIKE ?
                  OR v.bvid LIKE ?
                  OR v.description LIKE ?
                  OR c.name LIKE ?
                )
                """
            )
            params.extend([like, like, like, like])
    if video_type and video_type != "all":
        clauses.append(f"{_video_type_expr('v')} = ?")
        params.append(video_type)
    if type_ids:
        # 多值 OR：IN 占位符写法与下方 node_id 过滤同模式（不拼字符串，防注入）。
        placeholders = ",".join("?" for _ in type_ids)
        clauses.append(f"vc.analysis_type_id IN ({placeholders})")
        params.extend(type_ids)
    if node_id:
        # 子孙集合用 taxonomy_nodes.parent_id 递归求（54 个节点，内存算即可）；
        # 未分类视频没有当前分类行，带学科过滤时自然不出现，正确。
        with get_db() as db:
            descendant_ids = _taxonomy_descendant_ids(db, int(node_id))
        placeholders = ",".join("?" for _ in descendant_ids)
        node_clause = f"vc.node_id IN ({placeholders})"
    else:
        descendant_ids = []
        node_clause = None
    if sub_category and sub_category.strip():
        sub_value = sub_category.strip()
        if sub_value == "__unclassified__":
            clauses.append("(v.sub_category IS NULL OR v.sub_category = '')")
        else:
            clauses.append("v.sub_category = ?")
            params.append(sub_value)
    # 保留旧查询参数兼容。公开列表和聚合使用同一套正式资产判据。
    clauses.append(_visible_video_condition("v"))
    if status == "unanalysed":
        clauses.append(f"NOT EXISTS(SELECT 1 FROM analyses a WHERE a.video_id = v.id AND {current_official_sql('a')})")
    elif status == "analysed":
        clauses.append(f"EXISTS(SELECT 1 FROM analyses a WHERE a.video_id = v.id AND {current_official_sql('a')})")
    elif status == "needs_formal":
        clauses.append("NOT EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'')")
    elif status == "has_formal":
        clauses.append("EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'')")
    for key in sorted(content_keys):
        clauses.append(content_exprs[key])
    if content_keys and not _is_admin():
        # 非知识内容对普通访客会清空这些标志，SQL 筛选不能把它假匹配出来。
        clauses.append(f"NOT ({_non_knowledge_condition('v')})")

    def _filtered_sql(include_creator: bool, include_node: bool = True,
                      projection: str | None = None) -> tuple[str, list[Any]]:
        """拼出"当前筛选条件"的完整子查询（不含排序/分页）。

        include_creator=False 时排除 creator_id 子句，供 U5 的 UP 主聚合作 facet。
        """
        # 聚合只投影所需字段，避免为全量命中视频读取正文或计算全部产物。
        s = sql if projection is None else "SELECT " + projection + " " + sql[sql.index("FROM videos v"):]
        p = list(params)
        all_clauses = list(clauses)
        if include_node and node_clause:
            all_clauses.append(node_clause)
            p.extend(descendant_ids)
        if include_creator and creator_id:
            all_clauses.append("v.creator_id = ?")
            p.append(creator_id)
        if all_clauses:
            s += " WHERE " + " AND ".join(all_clauses)
        return s, p

    # 仅枚举四种受支持顺序；旧值和未指定仍保持发布时间逆序。
    orders = {
        "published": "CAST(NULLIF(v.published_at,'') AS INTEGER) DESC, v.saved_at DESC, v.id DESC",
        "published_asc": "CAST(NULLIF(v.published_at,'') AS INTEGER) ASC, v.saved_at ASC, v.id ASC",
        "imported": "v.saved_at DESC, v.id DESC",
        "imported_asc": "v.saved_at ASC, v.id ASC",
    }
    order_sql = " ORDER BY " + orders.get(sort, orders["published"])
    safe_limit = max(1, min(500, int(limit or 50)))
    safe_offset = max(0, int(offset or 0))
    # 多取一条用于判断 has_more，避免 COUNT
    fetch_limit = safe_limit + 1
    with get_db() as db:
        from app.services.library_motion import playable_video_ids
        db.execute('BEGIN')
        motion_ids = playable_video_ids(db) if not cards or "motion" in content_keys else None
        if motion_ids is not None:
            db.create_function('library_has_motion', 1, lambda video_id: int(video_id in motion_ids), deterministic=True)
        register_outline_reader(db)
        if cards:
            from .library_cards import card_page
            group = with_creators or with_facets
            node_projection = ",vc.node_id" if node_clause or with_facets else ""
            base_sql, base_params = _filtered_sql(not group, not group, projection=(
                "v.id,v.creator_id,v.published_at,v.saved_at,c.name AS creator_name" + node_projection
            ))
            rows, total, creator_facets, node_facets = card_page(
                db, base_sql, base_params, creator_id=creator_id if group else None,
                descendants=descendant_ids if group and node_clause else None, order_sql=order_sql,
                limit=fetch_limit, offset=safe_offset, with_creators=with_creators,
                with_facets=with_facets, facets_only=facets_only, motion_ids=motion_ids,
            )
        else:
            list_sql, list_params = _filtered_sql(include_creator=True)
            rows = db.execute(list_sql + order_sql + " LIMIT ? OFFSET ?",
                              (*list_params, fetch_limit, safe_offset)).fetchall()
            creator_facets: list[Any] = []
            total = None
            node_facets: list[Any] = []
            if with_creators or with_facets:
                count_sql, count_params = _filtered_sql(True, projection="COUNT(*) AS total")
                total = db.execute(count_sql, tuple(count_params)).fetchone()["total"]
                # U5：在同一筛选条件上 GROUP BY creator 聚合；creator_name 由基础 SELECT 的
                # LEFT JOIN creators 提供。与列表查询共用 _filtered_sql，判据不可能分叉。
                facet_sql, facet_params = _filtered_sql(
                    include_creator=False,
                    projection="v.creator_id, c.name AS creator_name, CAST(NULLIF(v.published_at, '') AS INTEGER) AS published_at",
                )
                facet_sql = (
                    "SELECT _c.creator_id AS id, _c.creator_name AS name, COUNT(*) AS video_count, MAX(_c.published_at) AS latest_published_at"
                    " FROM (" + facet_sql + ") AS _c WHERE _c.creator_id IS NOT NULL"
                    " GROUP BY _c.creator_id ORDER BY video_count DESC, _c.creator_name"
                )
                creator_facets = db.execute(facet_sql, tuple(facet_params)).fetchall()
            if with_facets:
                # 各主题候选省略主题自身，保留作者/类型/产物/搜索条件；计数向祖先累计。
                topic_sql, topic_params = _filtered_sql(
                    True, include_node=False, projection="v.id AS video_id, vc.node_id",
                )
                node_facets = db.execute(
                    "WITH RECURSIVE ancestors(descendant_id, node_id) AS ("
                    " SELECT id, id FROM taxonomy_nodes"
                    " UNION SELECT a.descendant_id, n.parent_id FROM ancestors a"
                    " JOIN taxonomy_nodes n ON n.id = a.node_id WHERE n.parent_id IS NOT NULL"
                    "), matches AS (" + topic_sql + ")"
                    " SELECT a.node_id, COUNT(DISTINCT m.video_id) AS count FROM matches m"
                    " JOIN ancestors a ON a.descendant_id = m.node_id"
                    " GROUP BY a.node_id ORDER BY a.node_id", tuple(topic_params),
                ).fetchall()
        if rows:
            _attach_new_classification(db, rows[:safe_limit])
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
    visible = _visible_video_condition("v")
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
                FROM videos v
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
                FROM videos v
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
