"""Durable, per-video catalogue. Source changes and their projection commit together."""
from __future__ import annotations

import json
import logging
import sqlite3
from subprocess import SubprocessError

SUMMARY = 1
MOTION = 2
TRANSCRIPT = 4
ANALYSIS = 8
ALL = SUMMARY | MOTION | TRANSCRIPT | ANALYSIS

logger = logging.getLogger(__name__)

DDL = (
    """CREATE TABLE library_index (
        id INTEGER PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,
        bvid TEXT NOT NULL, page_number INTEGER NOT NULL, source_type TEXT NOT NULL,
        parent_bvid TEXT, creator_id INTEGER, creator_name TEXT, imported_by INTEGER,
        title TEXT NOT NULL, cover_url TEXT, description TEXT, duration INTEGER,
        published_at TEXT, saved_at TEXT, sub_category TEXT, sub_category_status TEXT,
        video_type TEXT NOT NULL, node_id INTEGER, analysis_type_id TEXT,
        knowledge_status TEXT, path_text TEXT,
        public_visible INTEGER NOT NULL, creator_allowed INTEGER NOT NULL,
        is_multipart INTEGER NOT NULL, needs_disposition INTEGER NOT NULL,
        non_knowledge INTEGER NOT NULL, has_quick_summary INTEGER NOT NULL,
        has_formal_summary INTEGER NOT NULL, has_analysis INTEGER NOT NULL,
        analysis_count INTEGER NOT NULL, official_type_counts TEXT NOT NULL,
        has_transcript INTEGER NOT NULL, content_fingerprint TEXT,
        has_quick_record INTEGER NOT NULL, has_conclusion INTEGER NOT NULL,
        has_motion INTEGER NOT NULL, summary TEXT, transcript_count INTEGER NOT NULL,
        published_summary_count INTEGER NOT NULL
    )""",
    """CREATE TABLE library_index_changes (
        video_id INTEGER PRIMARY KEY, flags INTEGER NOT NULL
    )""",
    """CREATE TABLE library_transcript_search (
        id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
        content_text TEXT NOT NULL
    )""",
    """CREATE TABLE library_static_state (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), signature TEXT NOT NULL, video_ids TEXT NOT NULL
    )""",
    """CREATE VIEW library_current AS SELECT i.* FROM library_index i
        WHERE NOT EXISTS (SELECT 1 FROM library_index_changes q WHERE q.video_id=i.id)""",
    "CREATE INDEX idx_library_public_published ON library_index (public_visible, CAST(NULLIF(published_at,'') AS INTEGER), saved_at, id)",
    "CREATE INDEX idx_library_public_saved ON library_index (public_visible, saved_at, id)",
    "CREATE INDEX idx_library_bvid ON library_index (bvid, page_number)",
    "CREATE INDEX idx_library_creator ON library_index (creator_id, bvid, page_number)",
    "CREATE INDEX idx_library_node ON library_index (node_id, public_visible)",
    "CREATE INDEX idx_library_type ON library_index (analysis_type_id, public_visible)",
    "CREATE INDEX idx_library_motion ON library_index (public_visible, has_motion)",
    "CREATE INDEX idx_library_transcript_search_video ON library_transcript_search (video_id)",
    "CREATE INDEX IF NOT EXISTS idx_library_video_parent ON videos (parent_bvid)",
    "CREATE INDEX IF NOT EXISTS idx_library_motion_task_video ON motion_tasks (video_id)",
    "CREATE INDEX IF NOT EXISTS idx_library_motion_artifact_task ON motion_artifacts (task_id)",
)

CONTENT_COLUMNS = (
    "has_motion", "has_quick_summary", "has_formal_summary", "has_analysis", "analysis_count", "has_transcript",
)


def content_columns(alias: str = "i", *, with_count=True) -> str:
    return ", ".join(f"{alias}.{column}" for column in CONTENT_COLUMNS if with_count or column != "analysis_count")


def readable(alias: str = "i") -> str:
    """Bind the same admin and importer parameters as single-video reads."""
    return f"({alias}.public_visible OR ? OR ({alias}.imported_by=? AND {alias}.creator_allowed))"


def _enqueue_sql(select: str, flags: int) -> str:
    # WHERE disambiguates ON CONFLICT from a SELECT ... JOIN's ON clause.
    return f"""INSERT INTO library_index_changes(video_id, flags)
        SELECT affected.id, {flags} FROM ({select}) affected WHERE affected.id IS NOT NULL
        ON CONFLICT(video_id) DO UPDATE SET flags=flags | excluded.flags"""


def _change_triggers(db, table, columns, targets, flags, *, eligible=None):
    """Queue old/new relationships, including writes from a plain SQLite client."""
    for event, sides in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
        watch = ""
        predicate = ""
        if event == "UPDATE":
            watch = " OF " + ", ".join(columns)
            predicate = " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in columns)
        if eligible:
            active = " OR ".join(f"({eligible(side)})" for side in sides)
            predicate = f"({predicate}) AND ({active})" if predicate else active
        queue = _enqueue_sql(" UNION ".join(targets(side) for side in sides), flags)
        db.execute(
            f"CREATE TRIGGER library_track_{table}_{event.lower()} AFTER {event}{watch} ON {table} "
            + (f"WHEN {predicate} " if predicate else "") + f"BEGIN {queue}; END"
        )


def _install_triggers(db):
    # Changes that alter the existence or ownership of a part affect sibling
    # parts and merged units, including units without their own creator_id.
    _change_triggers(
        db, "videos",
        ("id", "bvid", "page_number", "source_type", "creator_id"),
        lambda r: f"SELECT {r}.id AS id UNION SELECT id FROM videos WHERE bvid={r}.bvid OR parent_bvid={r}.bvid",
        MOTION,
    )
    video_metadata = (
        "parent_bvid", "title", "description", "imported_by", "video_type_override",
        "sub_category", "sub_category_status", "cover_url", "duration", "published_at", "saved_at",
    )
    watch = ", ".join(video_metadata)
    predicate = " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in video_metadata)
    # Only changes used by motion's source binding or public eligibility need file validation.
    motion_metadata = ("parent_bvid", "title", "published_at", "sub_category", "sub_category_status")
    motion_changed = " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in motion_metadata)
    db.execute(
        f"""CREATE TRIGGER library_track_videos_metadata AFTER UPDATE OF {watch} ON videos
        WHEN {predicate}
        BEGIN
            {_enqueue_sql('SELECT NEW.id', 0)};
            UPDATE library_index_changes SET flags=flags | {MOTION} WHERE video_id=NEW.id AND ({motion_changed});
        END"""
    )
    for table, columns in (
        ("bv_merge_state", ("bvid", "decision")),
        ("video_part_dispositions", ("bvid", "page_number", "disposition")),
    ):
        _change_triggers(db, table, columns, lambda r: f"SELECT id FROM videos WHERE bvid={r}.bvid", MOTION)

    _change_triggers(
        db, "creators", ("id", "mid", "name"),
        lambda r: f"""SELECT id FROM videos WHERE creator_id={r}.id
            UNION SELECT m.id FROM videos m JOIN videos p ON p.bvid=m.parent_bvid WHERE p.creator_id={r}.id""",
        MOTION,
    )
    _change_triggers(
        db, "creator_blocks", ("mid", "status"),
        lambda r: f"""SELECT v.id FROM videos v JOIN creators c ON c.id=v.creator_id WHERE LTRIM(TRIM(c.mid),'0')={r}.mid
            UNION SELECT m.id FROM videos m JOIN videos p ON p.bvid=m.parent_bvid
            JOIN creators c ON c.id=p.creator_id WHERE LTRIM(TRIM(c.mid),'0')={r}.mid""",
        MOTION,
    )
    _change_triggers(db, "creator_type_preferences", ("creator_id", "video_type"),
                     lambda r: f"SELECT id FROM videos WHERE creator_id={r}.creator_id", 0)

    targets = lambda r: f"SELECT {r}.video_id AS id"
    _change_triggers(db, "transcripts", ("id", "video_id", "content_text", "content_hash"), targets, TRANSCRIPT)
    _change_triggers(
        db, "summaries", ("id", "video_id", "summary_type", "is_official", "publication_status",
                          "model_provider", "content_markdown", "content_json"),
        targets, SUMMARY,
        eligible=lambda r: f"{r}.publication_status='published'",
    )
    _change_triggers(
        db, "analyses", ("id", "video_id", "video_type", "prompt_template_id", "is_official", "version_status",
                         "publication_status", "content_markdown", "content_json"),
        targets, ANALYSIS | MOTION, eligible=lambda r: f"{r}.is_official=1",
    )
    _change_triggers(
        db, "video_classifications", ("video_id", "is_current", "knowledge_status", "node_id", "analysis_type_id", "path_text"),
        targets, MOTION, eligible=lambda r: f"{r}.is_current=1",
    )
    _change_triggers(
        db, "motion_tasks", ("id", "video_id", "mode", "status", "binding_json", "input_json",
                             "input_sha256", "artifact_id", "created_at"),
        targets, MOTION, eligible=lambda r: f"{r}.mode='manual' AND {r}.status='integrated'",
    )
    _change_triggers(
        db, "motion_artifacts", ("id", "task_id", "manifest_json", "binding_json", "storage_key", "status"),
        lambda r: f"SELECT video_id AS id FROM motion_tasks WHERE id={r}.task_id",
        MOTION, eligible=lambda r: f"{r}.status='integrated'",
    )


def _has_conclusion(content_json):
    try:
        value = json.loads(content_json)
        return int(isinstance(value, dict) and bool(value.get("has_conclusion")))
    except (TypeError, ValueError):
        return 0


def _fingerprint(content_text, content_hash):
    from app.services.transcript_guard import transcript_content_hash

    return (content_hash or transcript_content_hash(content_text)) if content_text else None


def _projection_sql():
    from app.api.shared import (
        _creator_allowed_condition, _known_multipart_condition, _non_knowledge_condition,
        _pending_merge_part_condition, _video_type_expr, _visible_video_condition,
    )
    from app.services.version_chain import current_official_sql

    columns = {
        **{column: f"v.{column}" for column in (
            "id", "bvid", "page_number", "source_type", "parent_bvid", "creator_id", "imported_by",
            "title", "cover_url", "description", "duration", "published_at", "saved_at",
            "sub_category", "sub_category_status",
        )},
        "creator_name": "c.name",
        "video_type": _video_type_expr("v"),
        **{column: f"vc.{column}" for column in ("node_id", "analysis_type_id", "knowledge_status", "path_text")},
        "public_visible": _visible_video_condition("v"),
        "creator_allowed": _creator_allowed_condition("v"),
        "is_multipart": _known_multipart_condition("v"),
        "needs_disposition": f"({_known_multipart_condition('v')} AND {_pending_merge_part_condition('v')})",
        "non_knowledge": _non_knowledge_condition("v"),
    }
    evaluated = {
        "has_quick_summary": (SUMMARY, """(
            COALESCE((SELECT library_has_outline(content_json, model_provider, 'quick')
                FROM summaries WHERE video_id=v.id AND summary_type='quick' AND is_official=1 AND publication_status='published'
                ORDER BY id DESC LIMIT 1),0)
            OR COALESCE((SELECT library_has_outline(content_json, model_provider, 'paragraph')
                FROM summaries WHERE video_id=v.id AND summary_type IN ('paragraph_complete','paragraph')
                AND is_official=1 AND publication_status='published' ORDER BY id DESC LIMIT 1),0))""", "0"),
        "has_formal_summary": (SUMMARY, """EXISTS(SELECT 1 FROM summaries WHERE video_id=v.id
            AND summary_type='formal' AND is_official=1 AND publication_status='published'
            AND TRIM(content_markdown)<>'')""", "0"),
        # The legacy full-list response carries the latest quick summary. Copy
        # that value only when the summary changes, alongside its status.
        "summary": (SUMMARY, """(SELECT content_markdown FROM summaries WHERE video_id=v.id
            AND summary_type='quick' AND is_official=1 AND publication_status='published' ORDER BY id DESC LIMIT 1)""", "NULL"),
        "has_quick_record": (SUMMARY, """EXISTS(SELECT 1 FROM summaries WHERE video_id=v.id
            AND summary_type='quick' AND is_official=1 AND publication_status='published')""", "0"),
        "has_conclusion": (SUMMARY, """COALESCE((SELECT library_has_conclusion(content_json) FROM summaries
            WHERE video_id=v.id AND summary_type='quick' AND model_provider='bilibili-official'
            AND is_official=1 AND publication_status='published' ORDER BY id LIMIT 1),0)""", "0"),
        "content_fingerprint": (TRANSCRIPT, """(SELECT library_transcript_fingerprint(content_text, content_hash)
            FROM transcripts WHERE video_id=v.id ORDER BY id DESC LIMIT 1)""", "NULL"),
        "official_type_counts": (ANALYSIS, """(SELECT json_group_array(json_object('name', video_type, 'count', n)) FROM (
            SELECT video_type, COUNT(*) AS n FROM analyses WHERE video_id=v.id AND is_official=1 GROUP BY video_type
        ))""", "'[]'"),
        "published_summary_count": (SUMMARY, """(SELECT COUNT(*) FROM summaries WHERE video_id=v.id
            AND publication_status='published')""", "0"),
        "analysis_count": (ANALYSIS, f"(SELECT COUNT(*) FROM analyses a WHERE a.video_id=v.id AND {current_official_sql('a')})", "0"),
        "transcript_count": (TRANSCRIPT, "(SELECT COUNT(*) FROM transcripts WHERE video_id=v.id)", "0"),
    }
    for column, (flag, expression, default) in evaluated.items():
        columns[column] = f"CASE WHEN q.flags & {flag} THEN {expression} ELSE COALESCE(old.{column},{default}) END"
    columns["has_analysis"] = f"({columns['analysis_count']}) > 0"
    columns["has_transcript"] = f"({columns['transcript_count']}) > 0"
    columns["has_motion"] = (
        f"CASE WHEN q.flags & {MOTION} THEN EXISTS(SELECT 1 FROM json_each(?) WHERE value=v.id) "
        "ELSE COALESCE(old.has_motion,0) END"
    )
    return f"""INSERT INTO library_index ({', '.join(columns)})
        SELECT {', '.join(columns.values())} FROM library_index_changes q
        JOIN videos v ON v.id=q.video_id LEFT JOIN library_index old ON old.id=v.id
        LEFT JOIN creators c ON c.id=v.creator_id
        LEFT JOIN video_classifications vc ON vc.video_id=v.id AND vc.is_current=1
        WHERE 1
        ON CONFLICT(id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in columns if c != 'id')}"""


def refresh_changes(db):
    """Use the caller's write transaction, so flags cannot race their source."""
    try:
        changes = db.execute("SELECT video_id, flags FROM library_index_changes").fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: library_index_changes":
            raise
        # get_db also serves standalone identity and pre-migration databases.
        # A partially present catalogue indicates damage, so abort the write.
        present = db.execute("""SELECT 1 FROM sqlite_master WHERE name IN (
            'library_index','library_current','library_static_state','library_transcript_search'
        ) OR (type='trigger' AND name GLOB 'library_track_*') LIMIT 1""").fetchone()
        if present:
            raise
        return False
    if not changes:
        return False
    motions = {row["video_id"] for row in changes if row["flags"] & MOTION}
    playable = ()
    if motions:
        from app.services.library_motion import playable_video_ids
        playable = playable_video_ids(db, motions)
    from app.api.routes_video.library_filters import has_outline
    db.create_function("library_has_outline", 3, has_outline, deterministic=True)
    db.create_function("library_has_conclusion", 1, _has_conclusion, deterministic=True)
    db.create_function("library_transcript_fingerprint", 2, _fingerprint, deterministic=True)
    db.execute(_projection_sql(), (json.dumps(sorted(playable)),))
    db.execute("""DELETE FROM library_index WHERE id IN (SELECT q.video_id FROM library_index_changes q
        WHERE NOT EXISTS (SELECT 1 FROM videos v WHERE v.id=q.video_id))""")
    db.execute(f"""DELETE FROM library_transcript_search WHERE video_id IN (
        SELECT q.video_id FROM library_index_changes q WHERE q.flags & {TRANSCRIPT}
        OR NOT EXISTS (SELECT 1 FROM videos v WHERE v.id=q.video_id))""")
    db.execute(f"""INSERT INTO library_transcript_search (id,video_id,content_text)
        SELECT t.id,t.video_id,t.content_text FROM library_index_changes q JOIN transcripts t ON t.video_id=q.video_id
        JOIN videos v ON v.id=t.video_id WHERE q.flags & {TRANSCRIPT}""")
    db.execute("DELETE FROM library_index_changes")
    return True


def refresh_static_sources(db, state=None):
    """Called by the writer at startup/publication checks, never by lists."""
    from app.services.library_motion import static_source_state

    signature, ids = state if state is not None else static_source_state()
    previous = db.execute("SELECT signature,video_ids FROM library_static_state WHERE singleton=1").fetchone()
    if previous and previous["signature"] == signature:
        return
    affected = ids | (set(json.loads(previous["video_ids"])) if previous else set())
    # Framework assets can change across releases. Use the same validator for
    # candidate dynamic works when upgrading the code that validates them.
    if previous and json.loads(previous["signature"])[0] != json.loads(signature)[0]:
        affected.update(row["video_id"] for row in db.execute(
            "SELECT DISTINCT video_id FROM motion_tasks WHERE mode='manual' AND status='integrated'"
        ))
    if affected:
        db.execute(_enqueue_sql("SELECT value AS id FROM json_each(?)", MOTION), (json.dumps(sorted(affected)),))
    db.execute("""INSERT INTO library_static_state VALUES(1,?,?)
        ON CONFLICT(singleton) DO UPDATE SET signature=excluded.signature,video_ids=excluded.video_ids""",
        (signature, json.dumps(sorted(ids))))
    return signature


def initialise(db):
    """Initial backfill and its schema are atomic, including across two starters."""
    db.execute("BEGIN IMMEDIATE")
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_index'").fetchone()
    if not exists:
        for sql in DDL:
            db.execute(sql)
        _install_triggers(db)
        db.execute(_enqueue_sql("SELECT id FROM videos", ALL))
    signature = refresh_static_sources(db)
    refresh_changes(db)
    _check_static_snapshot(signature)


def _check_static_snapshot(signature):
    if signature is not None:
        from app.services.library_motion import static_source_state
        if static_source_state()[0] != signature:
            raise RuntimeError("静态动画登记在索引更新期间变化，稍后重试")


def reconcile():
    """Process any standalone SQLite writes and atomically published static data."""
    from app.core.database import get_db
    from app.services.library_motion import static_source_state

    state = static_source_state()
    with get_db() as db:
        previous = db.execute("SELECT signature FROM library_static_state WHERE singleton=1").fetchone()
        dirty = db.execute("SELECT 1 FROM library_index_changes LIMIT 1").fetchone()
        if not dirty and previous and previous["signature"] == state[0]:
            return
        db.execute("BEGIN IMMEDIATE")
        signature = refresh_static_sources(db)
        refresh_changes(db)
        _check_static_snapshot(signature)


def observe_motion(video_id, *, ready):
    """Playback can correct availability after out-of-band file deletion or repair."""
    from app.core.database import get_db

    def needs_check(db):
        row = db.execute("SELECT has_motion FROM library_current WHERE id=?", (video_id,)).fetchone()
        return row and bool(row["has_motion"]) != ready

    try:
        with get_db() as db:
            if not needs_check(db):
                return
            db.execute("BEGIN IMMEDIATE")
            if needs_check(db):
                db.execute(_enqueue_sql("SELECT ? AS id", MOTION), (video_id,))
                refresh_changes(db)
    except (sqlite3.Error, OSError, RuntimeError, SubprocessError):
        # The playback result already reflects the file check. A concurrent
        # publication or an unavailable index must not change that response.
        logger.exception("视频 %s 的动画索引纠正失败", video_id)
