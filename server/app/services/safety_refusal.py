"""Official-stage safety refusals. The existing admin review slot is keyed by video and stage."""
from __future__ import annotations

import json
import re
from contextlib import suppress
from datetime import datetime, timezone

KIND = "safety_refusal"
STAGES = ("formal_summary", "paragraph", "analysis")
REASON = "模型因内容安全限制拒答，本环节已记录并跳过。"
SUPPORT_MESSAGE = "该环节触发模型安全限制，已记录给管理员处理。"

_SUMMARY_STAGE = {"formal": "formal_summary", "quick": "paragraph",
                  "paragraph": "paragraph", "paragraph_complete": "paragraph"}


def _identifier(value):
    if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,95}", value)
            and "://" not in value and not value.lower().startswith(("sk-", "tp-", "eyj", "bearer", "api_key"))):
        return value
    return None


def _has_published(db, video_id: int, stage: str) -> bool:
    if stage == "paragraph":
        from app.services.paragraph_summary import get_paragraph_summary_bundle
        return bool(get_paragraph_summary_bundle(video_id, db=db)["has_outline"])
    if stage == "analysis":
        from app.services.version_chain import current_official_sql
        return db.execute(
            f"SELECT 1 FROM analyses a WHERE a.video_id=? AND {current_official_sql('a')} "
            "AND TRIM(a.content_markdown)<>'' LIMIT 1", (video_id,),
        ).fetchone() is not None
    if stage == "formal_summary":
        return db.execute(
            """SELECT 1 FROM summaries WHERE video_id=? AND summary_type='formal'
               AND is_official=1 AND publication_status='published' AND TRIM(content_markdown)<>'' LIMIT 1""",
            (video_id,),
        ).fetchone() is not None
    raise ValueError("unknown safety refusal stage")


def _pending_rows(db, video_id):
    return db.execute(
        """SELECT target_type, updated_at FROM admin_review_items
           WHERE kind=? AND video_id=? AND status='pending'""", (KIND, video_id),
    ).fetchall()


def pending_for_video(db, video_id: int) -> dict:
    # Use fixed public copy, including for older or malformed review records.
    return {row["target_type"]: {"stage": row["target_type"], "reason": REASON, "updated_at": row["updated_at"]}
            for row in _pending_rows(db, video_id)
            if row["target_type"] in STAGES and not _has_published(db, video_id, row["target_type"])}


def resolve_if_published(db, video_id: int, stage: str) -> None:
    pending = db.execute(
        """SELECT 1 FROM admin_review_items
           WHERE kind=? AND target_type=? AND target_id=? AND status='pending'""",
        (KIND, stage, video_id),
    ).fetchone()
    if pending and _has_published(db, video_id, stage):
        stamp = _timestamp()
        db.execute(
            """UPDATE admin_review_items SET status='resolved',
               updated_at=?, payload_json=CASE WHEN json_valid(payload_json) THEN json_set(payload_json, '$.updated_at', ?) ELSE payload_json END
               WHERE kind=? AND target_type=? AND target_id=? AND status='pending'""",
            (stamp, stamp, KIND, stage, video_id),
        )


def resolve_summary_if_published(db, video_id: int, summary_type: str) -> None:
    stage = _SUMMARY_STAGE.get(summary_type)
    if stage:
        resolve_if_published(db, video_id, stage)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def record(video_id: int, stage: str, refusal) -> None:
    from app.core.database import get_db
    with get_db() as db:
        # A concurrent successful publication either wins now or resolves this slot in its own transaction.
        db.execute("BEGIN IMMEDIATE")
        if _has_published(db, video_id, stage):
            resolve_if_published(db, video_id, stage)
            return
        stamp = _timestamp()
        payload = json.dumps({
            "provider": _identifier(refusal.provider),
            "model": _identifier(refusal.model),
            "stage": stage,
            "updated_at": stamp,
        })
        db.execute(
            """INSERT INTO admin_review_items(kind, target_type, target_id, video_id, status, reason, payload_json, updated_at)
               SELECT ?, ?, id, id, 'pending', ?, ?, ? FROM videos WHERE id=?
               ON CONFLICT(kind, target_type, target_id) DO UPDATE SET
                   video_id=excluded.video_id, status='pending', reason=excluded.reason,
                   payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
            (KIND, stage, REASON, payload, stamp, video_id),
        )


def list_for_admin(db, status: str) -> list[dict]:
    rows = db.execute(
        """SELECT r.video_id, r.target_type, r.updated_at, r.payload_json, v.bvid, v.page_number, v.title
           FROM admin_review_items r JOIN videos v ON v.id=r.video_id
           WHERE r.kind=? AND r.status=? ORDER BY r.updated_at DESC, r.id DESC""", (KIND, status),
    )
    items = []
    for row in rows:
        if row["target_type"] not in STAGES:
            continue
        item = dict(row)
        raw = item.pop("payload_json")
        if status == "pending" and _has_published(db, item["video_id"], item["target_type"]):
            continue
        payload = {}
        with suppress(TypeError, ValueError):
            loaded = json.loads(raw or "{}")
            if isinstance(loaded, dict):
                payload = loaded
        items.append({**item, "model": _identifier(payload.get("model")), "provider": _identifier(payload.get("provider")), "status": status})
    return items


def artifact_refused(result: dict, artifact: str) -> bool:
    return (result.get("results") or {}).get(artifact, {}).get("safety_empty") is True


class FormalSummaryRefused(RuntimeError):
    """A mandatory prerequisite refused after its durable marker was saved."""
