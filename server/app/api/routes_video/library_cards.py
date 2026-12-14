"""视频库专用只读投影。每次请求内共享候选目录，不跨用户缓存可见性。"""
from app.services.version_chain import current_official_sql
from .library_filters import paragraph_present_expr


def card_page(db, base_sql, params, *, creator_id, descendants, order_sql,
              limit, offset, with_creators, with_facets, facets_only, motion_ids):
    # 只保留排序和聚合需要的列。两个 facet 各自忽略本维度，不能拿当前页计数。
    import json
    from app.services.library_motion import playable_video_ids

    args = list(params)

    def bind(value):
        args.append(value)
        return f"?{len(args)}"

    creator = f"creator_id = {bind(creator_id)}" if creator_id else "1"
    node = (f"node_id IN (SELECT value FROM json_each({bind(json.dumps(descendants))}))"
            if descendants is not None else "1")
    fields = []
    if not facets_only:
        take, skip = bind(limit), bind(offset)
        fields.append(f"""(SELECT json_group_array(id) FROM (
            SELECT id FROM candidates v WHERE {creator} AND {node}
            {order_sql} LIMIT {take} OFFSET {skip})) AS page""")
    if with_creators or with_facets:
        fields.extend([
            f"(SELECT COUNT(*) FROM candidates WHERE {creator} AND {node}) AS total",
            f"""(SELECT json_group_array(json_object('id', creator_id, 'name', creator_name,
                'video_count', qty, 'latest_published_at', latest)) FROM (
                SELECT creator_id,creator_name,COUNT(*) qty,MAX(CAST(NULLIF(published_at,'') AS INTEGER)) latest
                FROM candidates WHERE creator_id IS NOT NULL AND {node}
                GROUP BY creator_id ORDER BY qty DESC, creator_name)) AS authors""",
        ])
    if with_facets:
        fields.append(f"""(WITH RECURSIVE ancestors(child, parent) AS (
            SELECT id,id FROM taxonomy_nodes UNION
            SELECT a.child,n.parent_id FROM ancestors a JOIN taxonomy_nodes n ON n.id=a.parent
            WHERE n.parent_id IS NOT NULL
        ), sizes AS (SELECT node_id,COUNT(*) AS qty FROM candidates WHERE {creator}
            AND node_id IS NOT NULL GROUP BY node_id)
        SELECT json_group_array(json_object('node_id', parent, 'count', n)) FROM (
            SELECT parent,SUM(qty) n FROM sizes JOIN ancestors ON child=node_id
            GROUP BY parent ORDER BY parent)) AS topics""")
    scope = 'MATERIALIZED' if with_creators or with_facets else ''
    result = db.execute(f"WITH candidates AS {scope} ({base_sql}) SELECT " + ','.join(fields), args).fetchone()
    total = result.get('total')
    authors = json.loads(result.get('authors', '[]'))
    topics = json.loads(result.get('topics', '[]'))
    ids = json.loads(result.get('page', '[]'))
    if not ids:
        return [], total, authors, topics
    if motion_ids is None:
        motion_ids = playable_video_ids(db, set(ids[:limit-1]))
    rows = db.execute(f"""
        SELECT v.id,v.bvid,v.page_number,v.creator_id,c.name AS creator_name,
            v.title,v.cover_url,v.duration,v.saved_at,v.published_at,v.sub_category,v.sub_category_status,
            {paragraph_present_expr('v')} AS has_quick_summary,
            EXISTS(SELECT 1 FROM summaries s WHERE s.video_id=v.id AND s.summary_type='formal'
                AND s.is_official=1 AND s.publication_status='published' AND TRIM(s.content_markdown)<>'') AS has_formal_summary,
            EXISTS(SELECT 1 FROM analyses a WHERE a.video_id=v.id AND {current_official_sql('a')}) AS has_analysis,
            EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id=v.id) AS has_transcript
        FROM json_each(?) j JOIN videos v ON v.id=j.value
        LEFT JOIN creators c ON c.id=v.creator_id ORDER BY j.key
    """, (json.dumps(ids),)).fetchall()
    for row in rows:
        row['has_motion'] = row['id'] in motion_ids
    return rows, total, authors, topics
