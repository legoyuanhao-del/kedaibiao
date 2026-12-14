"""Catalogue pagination and facets for compact and legacy video lists."""
import json

from app.services.library_index import content_columns


def card_page(db, base_sql, params, *, creator_id, descendants, order_sql,
              limit, offset, with_creators, with_facets, facets_only, cards):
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
    if cards:
        projection = f"""i.id,i.bvid,i.page_number,i.creator_id,i.creator_name,
            i.title,i.cover_url,i.duration,i.saved_at,i.published_at,i.sub_category,i.sub_category_status,
            {content_columns(with_count=False)}"""
        joins = ""
    else:
        projection = f"""v.*, i.creator_name, ctp.video_type AS creator_default_video_type,
            ctp.source AS creator_default_source, ctp.confidence AS creator_default_confidence,
            i.video_type, i.summary, {content_columns()}"""
        joins = """JOIN videos v ON v.id=i.id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id=i.creator_id"""
    rows = db.execute(f"""
        SELECT {projection} FROM json_each(?) j
        JOIN library_current i ON i.id=j.value {joins} ORDER BY j.key
    """, (json.dumps(ids),)).fetchall()
    return rows, total, authors, topics
