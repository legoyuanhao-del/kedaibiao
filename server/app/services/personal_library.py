"""Personal analysis requests and the public catalogue, joined by exact video part."""
from __future__ import annotations

import json
import sqlite3

from app.core.video_key import video_identity
from app.services.version_chain import current_official_sql, official_line_sql

_KINDS = ("formal", "analysis", "motion")
_CONTENT_FLAGS = ("has_quick_summary", "has_transcript", "has_formal_summary", "has_analysis", "has_motion")

# The older async endpoints can lack jobs.video_id while queued. Prefer the
# stored numeric ID, then the frozen request ID, then an unambiguous job target.
# A bare BVID never chooses a part of a multi-part video.
_QUERY = f"""
WITH owned_jobs AS MATERIALIZED (
    SELECT j.id, j.kind, j.status, j.progress, j.updated_at, j.video_id, j.target_bvid,
           CASE WHEN j.video_id IS NULL AND json_valid(j.payload_json)
                THEN json_extract(j.payload_json, '$.params.video_id') END AS request_video_id
    FROM jobs j
    WHERE j.user_id=:user_id AND j.kind IN (
        'paragraph_summary', 'analysis_chain_standardize', 'analysis_chain_typed',
        'generate_quick_summary', 'generate_formal_summary', 'generate_summary_and_points',
        'generate_analysis', 'classify_video'
    )
), job_targets AS MATERIALIZED (
    SELECT j.id, j.kind, j.status, j.progress, j.updated_at,
           COALESCE(j.video_id,
               CASE WHEN CAST(CAST(j.request_video_id AS INTEGER) AS TEXT)=CAST(j.request_video_id AS TEXT)
                    AND CAST(j.request_video_id AS INTEGER)>0 THEN CAST(j.request_video_id AS INTEGER) END,
               (SELECT i.id FROM library_current i
                WHERE i.bvid=CASE
                    WHEN substr(j.target_bvid,13,3)='::p'
                         AND CAST(CAST(substr(j.target_bvid,16) AS INTEGER) AS TEXT)=substr(j.target_bvid,16)
                         THEN substr(j.target_bvid,1,12)
                    WHEN substr(j.target_bvid,13,2)='_p'
                         AND CAST(CAST(substr(j.target_bvid,15) AS INTEGER) AS TEXT)=substr(j.target_bvid,15)
                         THEN substr(j.target_bvid,1,12)
                    ELSE j.target_bvid END
                  AND (j.target_bvid=i.bvid AND (i.source_type='merged' OR NOT i.is_multipart)
                       OR j.target_bvid=i.bvid||'::p'||i.page_number
                       OR j.target_bvid=i.bvid||'_p'||i.page_number)
                LIMIT 1)) AS video_id
    FROM owned_jobs j
), owned_motion AS MATERIALIZED (
    SELECT t.id, t.video_id, t.status, t.updated_at, t.created_at, t.artifact_id, t.binding_json,
           h.status AS billing_status, h.released_amount
    FROM ledger_holds h
    JOIN motion_tasks t ON t.id=substr(h.billing_key, 8)
    WHERE h.user_id=:user_id AND h.segment='MOTION' AND h.billing_key='motion:'||t.id
      AND h.job_id=h.billing_key AND t.create_key=h.billing_key
      AND t.created_by=:user_id AND t.mode='manual'
), latest_requests AS MATERIALIZED (
    SELECT video_id, MAX(activity_at) AS activity_at
    FROM (
        SELECT video_id, CAST(strftime('%s',updated_at) AS REAL) AS activity_at
        FROM job_targets WHERE video_id IS NOT NULL
        UNION ALL
        SELECT video_id, updated_at FROM owned_motion
    )
    GROUP BY video_id
), catalogue AS MATERIALIZED (
    SELECT i.id, i.bvid, i.page_number, i.title, i.creator_name, i.duration, i.non_knowledge,
           i.has_quick_summary, i.has_transcript, i.has_formal_summary, i.has_analysis, i.has_motion,
           r.activity_at,
           (SELECT a.id FROM analyses a WHERE a.video_id=i.id AND {current_official_sql('a')}
            ORDER BY a.id DESC LIMIT 1) AS current_analysis_id
    FROM latest_requests r JOIN library_current i ON i.id=r.video_id
    WHERE i.public_visible=1 AND (:pattern IS NULL OR
        i.title LIKE :pattern ESCAPE '\\' OR i.bvid LIKE :pattern ESCAPE '\\'
        OR i.creator_name LIKE :pattern ESCAPE '\\' OR i.description LIKE :pattern ESCAPE '\\')
), motion_versions AS MATERIALIZED (
    SELECT t.id, t.video_id, t.created_at, t.binding_json,
           CASE WHEN json_valid(t.binding_json) THEN json_extract(t.binding_json,'$.analysisId') END AS analysis_id
    FROM catalogue c JOIN motion_tasks t ON t.video_id=c.id
    JOIN motion_artifacts a ON a.task_id=t.id AND a.id=t.artifact_id
    WHERE c.non_knowledge=0 AND t.mode='manual' AND t.status='integrated' AND a.status='integrated'
      AND EXISTS (SELECT 1 FROM owned_motion mine WHERE mine.video_id=c.id AND mine.billing_status='settled')
), motion_ownership AS (
    SELECT v.video_id,
           v.analysis_id IS NOT NULL AND v.analysis_id<>c.current_analysis_id AS old_source,
           EXISTS(SELECT 1 FROM motion_versions newer WHERE newer.video_id=v.video_id
                  AND newer.binding_json=v.binding_json AND (newer.created_at,newer.id)>(v.created_at,v.id)) AS replaced,
           -- The catalogue stores playability, not the selected artifact ID. It
           -- can prove dynamic ownership only if a static or other exact source
           -- binding cannot be the playable work. Do not verify files on reads.
           c.has_motion AND v.analysis_id=c.current_analysis_id
           AND NOT EXISTS (SELECT 1 FROM motion_versions other WHERE other.video_id=v.video_id
                           AND other.analysis_id=c.current_analysis_id AND other.binding_json<>v.binding_json)
           AND NOT EXISTS (SELECT 1 FROM library_static_state s, json_each(s.video_ids) entry
                           WHERE entry.value=v.video_id) AS playable_source
    FROM owned_motion mine JOIN motion_versions v ON v.id=mine.id
    JOIN catalogue c ON c.id=v.video_id
    WHERE mine.billing_status='settled'
), articles AS MATERIALIZED (
    SELECT c.*,
           NOT c.non_knowledge AND c.has_formal_summary AND EXISTS (
               SELECT 1 FROM summaries s JOIN job_targets j ON j.id=s.source_job_id AND j.video_id=s.video_id
               WHERE s.video_id=c.id AND s.summary_type='formal' AND s.is_official=1
                 AND s.publication_status='published'
                 AND (j.status='succeeded' OR (j.kind='analysis_chain_typed' AND EXISTS (
                       SELECT 1 FROM ledger_holds h WHERE h.billing_key=j.id||':A' AND h.job_id=j.id
                         AND h.user_id=:user_id AND h.segment='A' AND h.status='settled')))
           ) AS mine_formal,
           NOT c.non_knowledge AND c.has_analysis AND EXISTS (
               SELECT 1 FROM analyses a JOIN job_targets j ON j.id=a.source_job_id AND j.video_id=a.video_id
               WHERE a.id=c.current_analysis_id AND j.status='succeeded'
           ) AS mine_analysis,
           NOT c.non_knowledge AND c.current_analysis_id IS NOT NULL AND EXISTS (
               SELECT 1 FROM analyses a JOIN job_targets j ON j.id=a.source_job_id AND j.video_id=a.video_id
               WHERE a.video_id=c.id AND a.version_status='superseded' AND a.publication_status='published'
                 AND {official_line_sql('a')} AND j.status='succeeded'
           ) AS previous_analysis,
           EXISTS (SELECT 1 FROM motion_ownership m WHERE m.video_id=c.id AND m.playable_source AND NOT m.replaced) AS mine_motion,
           EXISTS (SELECT 1 FROM motion_ownership m WHERE m.video_id=c.id AND (m.old_source OR m.replaced)) AS previous_motion
    FROM catalogue c
), counts AS (
    SELECT COUNT(*) AS count_all,
           COALESCE(SUM(mine_formal),0) AS count_formal,
           COALESCE(SUM(mine_analysis OR previous_analysis),0) AS count_analysis,
           COALESCE(SUM(mine_motion OR previous_motion),0) AS count_motion
    FROM articles
), page AS MATERIALIZED (
    SELECT * FROM articles a
    WHERE CASE :scope WHEN 'formal' THEN mine_formal WHEN 'analysis' THEN mine_analysis OR previous_analysis
          WHEN 'motion' THEN mine_motion OR previous_motion ELSE 1 END
    ORDER BY a.activity_at DESC, a.id DESC
    LIMIT :page_size OFFSET :offset
), task_status AS (
    SELECT j.video_id, j.id, j.status, j.progress,
           CASE j.kind
               WHEN 'paragraph_summary' THEN 'paragraph' WHEN 'generate_quick_summary' THEN 'paragraph'
               WHEN 'analysis_chain_typed' THEN 'analysis' WHEN 'generate_analysis' THEN 'analysis'
               ELSE 'formal' END AS kind,
           j.status IN ('queued','running') AS is_pending,
           COALESCE((SELECT SUM(h.released_amount) FROM ledger_holds h
                     WHERE h.job_id=j.id AND h.user_id=:user_id),0) AS refunded_credits,
           CAST(strftime('%s',j.updated_at) AS REAL) AS activity_at
    FROM page p JOIN job_targets j ON j.video_id=p.id
    WHERE j.status IN ('queued','running','failed','partial','cancelled')
    UNION ALL
    SELECT m.video_id, m.id, m.status, NULL, 'motion',
           m.status NOT IN ('failed','cancelled','rejected','superseded'), m.released_amount, m.updated_at
    FROM page p JOIN owned_motion m ON m.video_id=p.id
    WHERE m.status<>'integrated'
), task_lists AS (
    SELECT video_id,
           json_group_array(json_object('id',id,'kind',kind,'status',status,'progress',progress,
               'refunded_credits',refunded_credits)) FILTER (WHERE is_pending) AS pending,
           json_group_array(json_object('id',id,'kind',kind,'status',status,'progress',progress,
               'refunded_credits',refunded_credits)) FILTER (WHERE NOT is_pending) AS failed
    FROM (SELECT * FROM task_status ORDER BY activity_at DESC, id DESC)
    GROUP BY video_id
)
SELECT p.*, c.*, tasks.pending, tasks.failed
FROM counts c LEFT JOIN page p ON 1 LEFT JOIN task_lists tasks ON tasks.video_id=p.id
ORDER BY p.activity_at DESC, p.id DESC
"""


def list_articles(
    db: sqlite3.Connection, user_id: int, *, scope: str = "all", q: str = "",
    page: int = 1, page_size: int = 20,
) -> dict:
    """Search one account's exact parts, count the four filters, then page them."""
    if scope not in ("all", *_KINDS):
        raise ValueError("未知的个人分析筛选项")
    page, page_size = max(1, page), max(1, min(100, page_size))
    keyword = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = db.execute(_QUERY, {
        "user_id": user_id, "scope": scope, "pattern": f"%{keyword}%" if keyword else None,
        "page_size": page_size, "offset": min((page - 1) * page_size, 2**63 - 1),
    }).fetchall()
    counts = {key: rows[0][f"count_{key}"] for key in ("all", *_KINDS)}
    items = []
    for row in rows:
        if row["id"] is None:
            continue
        mine = [key for key in _KINDS if row[f"mine_{key}"]]
        items.append({
            "video_id": row["id"], **video_identity(dict(row)), "title": row["title"],
            "creator_name": row["creator_name"], "duration": row["duration"],
            **{flag: not row["non_knowledge"] and bool(row[flag]) for flag in _CONTENT_FLAGS},
            "mine": mine, "previous": [key for key in ("analysis", "motion") if row[f"previous_{key}"] and key not in mine],
            "pending": json.loads(row["pending"] or "[]"), "failed": json.loads(row["failed"] or "[]"),
        })
    return {"items": items, "total": counts[scope], "page": page, "page_size": page_size, "counts": counts}
