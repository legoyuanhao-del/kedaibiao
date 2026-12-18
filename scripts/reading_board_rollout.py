"""给已发布的旧稿更新板书。候选生成、传输和生产授权由调用方负责。"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from bisect import bisect_left, bisect_right
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.core.database import dict_factory
from app.services import library_index, paragraph_summary
from app.services.transcript_guard import transcript_content_hash

SCHEMA = "reading-board-rollout/v1"
SUMMARY_CONTENT = ("content_markdown", "content_json")
PROTECTED_QUERIES = {
    "video": "SELECT * FROM videos WHERE id=?",
    "transcripts": "SELECT * FROM transcripts WHERE video_id=? ORDER BY id",
    "analyses": "SELECT * FROM analyses WHERE video_id=? ORDER BY id",
    "provenance": "SELECT * FROM analysis_provenance WHERE video_id=? ORDER BY analysis_id",
    "classifications": "SELECT * FROM video_classifications WHERE video_id=? ORDER BY id",
    "artifacts": "SELECT * FROM artifacts WHERE video_id=? ORDER BY id",
    "motion_tasks": "SELECT * FROM motion_tasks WHERE video_id=? ORDER BY id",
    "motion_artifacts": """SELECT a.* FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
                           WHERE t.video_id=? ORDER BY a.id""",
}


class Conflict(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def connect_db(path, *, readonly=True):
    path = Path(path).resolve(strict=True)
    mode = "ro" if readonly else "rw"
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=15, isolation_level=None)
    db.row_factory = dict_factory
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def transaction(db, *, write=False):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _summary_state(db, video_id):
    return db.execute(
        """SELECT * FROM summaries WHERE video_id=? AND is_official=1
           AND summary_type IN ('formal','quick','paragraph','paragraph_complete')
           ORDER BY id""", (video_id,),
    ).fetchall()


def _formal(summaries):
    for row in reversed(summaries):
        if row["summary_type"] == "formal":
            if row["publication_status"] == "published" and row["content_markdown"].strip():
                return row
            raise Conflict("no_formal")
    raise Conflict("no_formal")


def _source_segments(transcript):
    try:
        segments = json.loads(transcript["segments_json"])
    except (TypeError, ValueError):
        segments = []
    if not isinstance(segments, list):
        return []
    return segments


def _sentences(segments):
    result = []
    for segment in segments:
        if not isinstance(segment, dict):
            raise Conflict("invalid_subtitle_segments")
        value = segment.get("text")
        if value is None:
            value = segment.get("content")
        result.append(str(value or "").strip())
    return result


def _segment_start(segment):
    value = segment.get("start", segment.get("from"))
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def _chapter_refs(outline, segments):
    starts = sorted((start, i) for i, segment in enumerate(segments, 1)
                    if (start := _segment_start(segment)) is not None)
    if not starts:
        return []
    whole_seconds = [int(start) for start, _ in starts]

    def ref(second):
        # Older outlines stored whole seconds, whereas the underlying segment
        # can start a fraction later in the same second.
        if int(second) == second:
            index = bisect_left(whole_seconds, int(second))
            if index < len(starts) and whole_seconds[index] == second:
                return starts[index][1]
        i = bisect_right(starts, (second, len(segments)))
        return starts[max(0, i - 1)][1]

    return [
        {"title": chapter["title"], "ref": ref(chapter["timestamp"]), "items": [
            {"ref": ref(item["timestamp"]), "content": item["content"]}
            for item in chapter["part_outline"]
        ]}
        for chapter in outline
    ]


def _json_object(value):
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _active_writer(db, video):
    from app.api.shared import _job_target_key
    from app.services.motion_tasks import ACTIVE

    if db.execute(
        """SELECT 1 FROM jobs WHERE status IN ('queued','running')
           AND (video_id=? OR target_bvid IN (?,?)) LIMIT 1""",
        (video["id"], _job_target_key(video), video["bvid"]),
    ).fetchone() is not None:
        raise Conflict("active_job")
    if db.execute(
        f"""SELECT 1 FROM motion_tasks WHERE video_id=? AND (
             status IN ('queued','retry_wait') OR
             (status IN ({','.join('?' for _ in ACTIVE)}) AND lease_expires_at>?)
           ) LIMIT 1""",
        (video["id"], *ACTIVE, time.time()),
    ).fetchone() is not None:
        raise Conflict("active_motion_task")


def _protected_state(db, video_id):
    return {key: digest(db.execute(query, (video_id,)).fetchall()) for key, query in PROTECTED_QUERIES.items()}


def read_baseline(db, video_id, *, include_protected=False):
    """在一个读事务内取候选输入。正式提交前在写事务内重新读取同样的前态。"""
    from app.api.shared import _non_knowledge_condition, _visible_video_condition

    if type(video_id) is not int or video_id <= 0:
        raise Conflict("invalid_video_id")
    video = db.execute(
        f"""SELECT v.* FROM videos v WHERE v.id=? AND {_visible_video_condition('v')}
            AND NOT ({_non_knowledge_condition('v')})""", (video_id,),
    ).fetchone()
    if video is None:
        raise Conflict("not_public_readable")
    summaries = _summary_state(db, video_id)
    formal = _formal(summaries)
    document = _json_object(formal["content_json"])
    structured = document.get("标准总结")
    if document.get("reading_guide") or (isinstance(structured, dict) and structured.get("reading_guide")):
        raise Conflict("already_board")
    if (formal.get("origin") or "").lower() in {"manual", "admin-reviewed", "manual_correction"}:
        raise Conflict("reviewed_formal")
    _active_writer(db, video)
    transcript = db.execute(
        "SELECT * FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1", (video_id,),
    ).fetchone()
    if (transcript is None or not transcript["content_text"].strip()
            or video["transcript_check_status"] == "mismatch"):
        raise Conflict("missing_or_mismatched_subtitles")
    source_hash = transcript_content_hash(transcript["content_text"])
    if ((transcript["content_hash"] and transcript["content_hash"] != source_hash)
            or (formal["source_transcript_hash"] and formal["source_transcript_hash"] != source_hash)):
        raise Conflict("subtitle_hash_mismatch")
    segments = _source_segments(transcript)
    sentences = _sentences(segments)
    if not any(sentences):
        # 保留无时间轴的字幕原文。定位只会从真实 segments 得到时间。
        sentences = transcript["content_text"].splitlines()
    paragraphs = paragraph_summary.get_paragraph_summary_bundle(video_id, db=db)
    baseline = {
        "video_id": video_id, "bvid": video["bvid"], "page_number": video["page_number"],
        "title": video["title"], "formal_id": formal["id"], "sentences": sentences,
        "segments": segments, "has_outline": paragraphs["has_outline"],
        "chapters": _chapter_refs(paragraphs["outline"], segments),
        "guard": {
            "identity_sha256": digest([video[k] for k in ("id", "bvid", "page_number", "source_type",
                                                        "parent_bvid", "title", "description")]),
            "transcript_id": transcript["id"], "transcript_sha256": source_hash,
            "transcript_row_sha256": digest(transcript), "formal_id": formal["id"],
            "summaries_sha256": digest(summaries),
            "classification_sha256": digest(db.execute(
                "SELECT * FROM video_classifications WHERE video_id=? AND is_current=1 ORDER BY id", (video_id,),
            ).fetchall()),
        },
    }
    if include_protected:
        baseline["protected"] = _protected_state(db, video_id)
    return baseline


def _text(value):
    return isinstance(value, str) and value.strip()


def _validate_formal(payload, sentences):
    from app.services.library import _is_rejection_content

    if not isinstance(payload, dict) or set(payload) != set(SUMMARY_CONTENT):
        raise Conflict("invalid_formal_payload")
    markdown = payload["content_markdown"]
    data = _json_object(payload["content_json"])
    if (not _text(markdown) or not markdown.startswith("## ")
            or re.search(r"^\s*(?:```|~~~)", markdown, re.M) or _is_rejection_content(markdown)):
        raise Conflict("invalid_formal_markdown")
    if not all(_text(data.get(k)) for k in ("主题", "逻辑来源", "视频结构", "核心论点")):
        raise Conflict("missing_guide_fields")
    guide = data.get("reading_guide")
    headings = list(re.finditer(r"^##[ \t]+([^\r\n]+)", markdown, re.M))
    if (not isinstance(guide, dict) or not headings
            or guide.get("titles") != [head[1].strip() for head in headings]
            or any(not markdown[head.end():next_head].strip()
                   for head, next_head in zip(headings, [h.start() for h in headings[1:]] + [len(markdown)]))):
        raise Conflict("invalid_guide_sections")
    sources, structure, claims = (guide.get(key) for key in ("sources", "structure", "claims"))
    if (not all(isinstance(group, list) for group in (sources, structure, claims))
            or len(sources) != len(headings)
            or any(not isinstance(section, list) or len(section) > 3 for section in sources)
            or len(structure) != len(data["视频结构"].split("→"))
            or len(claims) != len(data["核心论点"].splitlines())
            or any(index is not None and (type(index) is not int or not 0 <= index < len(headings))
                   for index in claims)):
        raise Conflict("invalid_guide_links")
    source = "".join(re.sub(r"\s", "", sentence) for sentence in sentences)
    quotes = [q for section in sources for q in section] + [q for q in structure if q is not None]
    for quote in quotes:
        if (not isinstance(quote, str) or len(quote) < 6 or len(quote.encode("utf-16-le")) > 96
                or (offset := source.find(quote)) == -1 or offset != source.rfind(quote)):
            raise Conflict("guide_quote_not_unique_in_subtitles")


def _paragraph_payload(chapters, segments, overview):
    sentences = _sentences(segments)

    def timestamp(ref):
        if type(ref) is not int or not 1 <= ref <= len(segments):
            raise Conflict("chapter_ref_out_of_range")
        value = _segment_start(segments[ref - 1])
        if value is None or not sentences[ref - 1]:
            raise Conflict("missing_chapter_timestamp")
        return value

    if not isinstance(chapters, list) or not chapters or not _text(overview):
        raise Conflict("invalid_chapter_shape")
    for chapter in chapters:
        if (not isinstance(chapter, dict) or not _text(chapter.get("title"))
                or not isinstance(chapter.get("items"), list) or not chapter["items"]
                or any(not isinstance(item, dict) or not _text(item.get("content"))
                       for item in chapter["items"])):
            raise Conflict("invalid_chapter_shape")
    outline = [
        {"title": chapter["title"], "timestamp": timestamp(chapter.get("ref")), "part_outline": [
            {"timestamp": timestamp(item.get("ref")), "content": item["content"]}
            for item in chapter["items"]
        ]}
        for chapter in chapters
    ]
    parsed = {"overview": overview, "outline": outline}
    if not paragraph_summary.has_usable_outline({"content_json": canonical(parsed)}):
        raise Conflict("invalid_chapter_order")
    paragraph_summary._validate_outline_in_current_timeline(parsed, segments)
    parsed["coverage"] = paragraph_summary._coverage_for(parsed, segments)
    if not paragraph_summary.has_complete_project_outline({"content_json": canonical(parsed)}):
        raise Conflict("incomplete_chapter_tail")
    return paragraph_summary._markdown_from_parsed_chunks([{"summary": overview, "outline": outline}]), canonical(parsed)


def seal_candidate(candidate):
    required = {"video_id", "guard", "formal_payload", "chapters"}
    if not isinstance(candidate, dict) or not required <= candidate.keys() <= required | {"chapter_overview"}:
        raise Conflict("invalid_candidate_fields")
    video_id = candidate["video_id"]
    if type(video_id) is not int or video_id <= 0 or not isinstance(candidate["guard"], dict):
        raise Conflict("invalid_candidate_identity")
    return {**candidate, "sha256": digest(candidate)}


def _validate_candidate(candidate, baseline):
    if candidate["guard"] != baseline["guard"]:
        raise Conflict("original_summary_or_source_changed")
    _validate_formal(candidate["formal_payload"], baseline["sentences"])
    chapters = candidate["chapters"]
    if chapters is None:
        if not baseline["has_outline"]:
            raise Conflict("missing_chapter_candidate")
        return None
    if baseline["has_outline"]:
        raise Conflict("existing_paragraph_outline")
    overview = candidate.get("chapter_overview")
    if overview is None:
        overview = _json_object(candidate["formal_payload"]["content_json"]).get("主题")
    return _paragraph_payload(chapters, baseline["segments"], overview)


def _batch_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise Conflict("invalid_batch_name")
    return value


def _atomic_json(path, value):
    handle = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write((canonical(value) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _backup_lock(path):
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _snapshot(db, video_id):
    rows = _summary_state(db, video_id)
    return _formal(rows), digest(rows)


def _read_backup(path, candidate, bundle_sha):
    if not path.exists():
        return None
    backup = json.loads(path.read_bytes())
    expected = backup.pop("backup_sha256")
    if (expected != digest(backup) or backup["candidate_sha256"] != candidate["sha256"]
            or backup["bundle_sha256"] != bundle_sha
            or backup["video_id"] != candidate["video_id"]
            or backup["formal_before_sha256"] != digest(backup["formal_before"])):
        raise Conflict("backup_integrity_or_identity_conflict")
    return backup


def _save_backup(path, backup):
    _atomic_json(path, {**backup, "backup_sha256": digest(backup)})


def _verify_index(db, video_id, *, chapter_written=False):
    indexed = db.execute("SELECT public_visible, non_knowledge, has_formal_summary, has_quick_summary "
                         "FROM library_current WHERE id=?", (video_id,)).fetchone()
    if not indexed or not indexed["public_visible"] or indexed["non_knowledge"] or not indexed["has_formal_summary"]:
        raise Conflict("catalogue_formal_not_visible")
    if chapter_written and not indexed["has_quick_summary"]:
        raise Conflict("catalogue_paragraph_not_visible")


def _verify_applied(db, backup):
    vid = backup["video_id"]
    formal, current_sha = _snapshot(db, vid)
    if current_sha != backup.get("summaries_after_sha256") or formal["id"] != backup["formal_before"]["id"]:
        raise Conflict("published_summary_changed")
    chapter_written = backup["paragraph_id"] is not None
    if chapter_written:
        paragraphs = paragraph_summary.get_paragraph_summary_bundle(vid, db=db)
        if (not paragraphs["has_outline"] or paragraphs["outline_summary"]["id"] != backup["paragraph_id"]
                or paragraphs["outline_source"] != "project"):
            raise Conflict("published_paragraph_not_selected")
    _verify_index(db, vid, chapter_written=chapter_written)


def _write_summaries(db, vid, formal_id, payload, paragraph, source_hash):
    db.execute(
        "UPDATE summaries SET content_markdown=?, content_json=? WHERE id=? AND video_id=?",
        (payload["content_markdown"], payload["content_json"], formal_id, vid),
    )
    if paragraph is None:
        return None
    existing = paragraph_summary.get_paragraph_summary_bundle(vid, db=db)
    taken = {row["summary_type"] for row in _summary_state(db, vid)}
    slots = ["paragraph_complete", "paragraph"]
    if not existing["overview"]:
        slots.insert(0, "quick")
    kind = next((slot for slot in slots if slot not in taken), None)
    if kind is None:
        raise Conflict("no_free_paragraph_slot")
    result = db.execute(
        """INSERT INTO summaries
           (video_id,summary_type,model_provider,model_name,prompt_version,content_markdown,
            content_json,origin,is_official,source_transcript_hash,publication_status)
           VALUES (?,?,'reading-board-import','offline-reading',?,?,?,'project-generated',1,?,'published')""",
        (vid, kind, SCHEMA, *paragraph, source_hash),
    )
    return result.lastrowid


def _receipt(backup, status):
    return {
        "video_id": backup["video_id"], "status": status,
        "formal_id": backup["formal_before"]["id"], "paragraph_id": backup.get("paragraph_id"),
        "candidate_sha256": backup["candidate_sha256"],
        "summaries_before_sha256": backup["summaries_before_sha256"],
        "summaries_after_sha256": backup.get("summaries_after_sha256"),
    }


def _prepare_apply(db, candidate, path, bundle_sha, manifest_row):
    vid = candidate["video_id"]
    backup = _read_backup(path, candidate, bundle_sha)
    if backup:
        if backup["state"] in ("reverting", "rolled_back"):
            raise Conflict("candidate_is_rolling_back_or_rolled_back")
        _, actual = _snapshot(db, vid)
        if actual == backup.get("summaries_after_sha256"):
            _verify_applied(db, backup)
            if manifest_row is not None:
                _check_manifest_protected(manifest_row, backup["protected_before"])
                _check_manifest_protected(manifest_row, _protected_state(db, vid))
                _check_manifest_identity(manifest_row, _live_manifest_identity(db, vid))
            return {"backup": backup}
        if backup["state"] != "prepared" or actual != backup["summaries_before_sha256"]:
            raise Conflict("backup_exists_but_current_summary_changed")
    baseline = read_baseline(db, vid, include_protected=True)
    paragraph = _validate_candidate(candidate, baseline)
    if manifest_row is not None:
        _check_manifest_baseline(manifest_row, baseline)
    return {"protected": baseline["protected"], "transcript_sha256": baseline["guard"]["transcript_sha256"],
            "paragraph": paragraph}


def _apply_in_transaction(db, candidate, path, bundle_sha, prepared):
    if "backup" in prepared:
        return prepared["backup"], "already_applied"
    vid = candidate["video_id"]
    formal, summary_hash = _snapshot(db, vid)
    old_rows = {row["id"]: row for row in _summary_state(db, vid) if row["id"] != formal["id"]}
    backup = {
        "state": "prepared", "video_id": vid, "candidate_sha256": candidate["sha256"],
        "bundle_sha256": bundle_sha, "formal_before": formal, "formal_before_sha256": digest(formal),
        "summaries_before_sha256": summary_hash, "protected_before": prepared["protected"],
    }
    # The original row is durable before either source row is touched.
    _save_backup(path, backup)
    backup["paragraph_id"] = _write_summaries(
        db, vid, formal["id"], candidate["formal_payload"], prepared["paragraph"], prepared["transcript_sha256"],
    )
    library_index.refresh_changes(db)
    formal_after, backup["summaries_after_sha256"] = _snapshot(db, vid)
    expected_formal = {**formal, **candidate["formal_payload"]}
    unaffected = {row["id"]: row for row in _summary_state(db, vid)
                  if row["id"] not in (formal["id"], backup["paragraph_id"])}
    if (formal_after != expected_formal or unaffected != old_rows
            or _protected_state(db, vid) != prepared["protected"]):
        raise Conflict("protected_data_changed_during_import")
    _verify_applied(db, backup)
    # Fingerprints must be durable before SQLite commits. A retry can
    # distinguish an interrupted write from an interrupted receipt.
    _save_backup(path, backup)
    return backup, "applied"


def apply_candidate(db, candidate, path, bundle_sha):
    return _run_writes(db, [(candidate, path)], bundle_sha, "apply")[0]


def verify_candidate(db, candidate, path, bundle_sha):
    with transaction(db):
        backup = _read_backup(path, candidate, bundle_sha)
        if backup is None:
            return {"video_id": candidate["video_id"], "status": "not_applied"}
        formal, actual = _snapshot(db, backup["video_id"])
        if actual == backup["summaries_before_sha256"] and digest(formal) == backup["formal_before_sha256"]:
            if backup["state"] == "applied":
                raise Conflict("applied_receipt_has_original_summary")
            status = "not_applied" if backup["state"] == "prepared" else "rolled_back"
            return _receipt(backup, status)
        if backup["state"] == "rolled_back":
            raise Conflict("rolled_back_receipt_has_modified_summary")
        _verify_applied(db, backup)
        receipt = _receipt(backup, "verified")
        now = _protected_state(db, backup["video_id"])
        receipt["later_protected_changes"] = [k for k, value in now.items() if value != backup["protected_before"][k]]
        return receipt


def _rollback_in_transaction(db, candidate, path, bundle_sha):
    vid = candidate["video_id"]
    backup = _read_backup(path, candidate, bundle_sha)
    if backup is None:
        return None, "not_applied"
    formal, actual = _snapshot(db, vid)
    if actual == backup["summaries_before_sha256"]:
        if backup["state"] == "applied":
            raise Conflict("applied_receipt_has_original_summary")
    else:
        if backup["state"] == "rolled_back" or actual != backup.get("summaries_after_sha256"):
            raise Conflict("later_summary_changes_preserved")
        video = db.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
        _active_writer(db, video)
        backup["state"] = "reverting"
        _save_backup(path, backup)
        original = backup["formal_before"]
        db.execute("UPDATE summaries SET content_markdown=?, content_json=? WHERE id=? AND video_id=?",
                   (original["content_markdown"], original["content_json"], formal["id"], vid))
        if backup["paragraph_id"] is not None:
            db.execute("UPDATE summaries SET is_official=0, publication_status='withdrawn' "
                       "WHERE id=? AND video_id=?", (backup["paragraph_id"], vid))
        library_index.refresh_changes(db)
        _, restored = _snapshot(db, vid)
        if restored != backup["summaries_before_sha256"]:
            raise Conflict("rollback_did_not_restore_original")
    return backup, "already_rolled_back" if backup["state"] == "rolled_back" else "rolled_back"


def rollback_candidate(db, candidate, path, bundle_sha):
    return _run_writes(db, [(candidate, path)], bundle_sha, "rollback")[0]


def _operation_error(vid, exc):
    if isinstance(exc, (Conflict, paragraph_summary.ParagraphSummaryFormatError)):
        return {"video_id": vid, "status": "conflict", "reason": str(exc)}
    return {"video_id": vid, "status": "error", "error_type": type(exc).__name__}


def _run_writes(db, entries, bundle_sha, action, *, manifest=None, report_errors=False):
    final_state = {"apply": "applied", "rollback": "rolled_back"}[action]
    eligible_errors = (OSError, sqlite3.Error, ValueError, KeyError, TypeError)
    staged = []
    vid = None
    with ExitStack() as locks:
        try:
            for candidate, path in sorted(entries, key=lambda entry: entry[0]["video_id"]):
                vid = candidate["video_id"]
                locks.enter_context(_backup_lock(path))
            with transaction(db, write=True):
                prepared = {}
                if action == "apply":
                    # All candidate and manifest checks use the write transaction's
                    # snapshot and finish before even the first backup or SQL write.
                    for candidate, path in entries:
                        vid = candidate["video_id"]
                        prepared[vid] = _prepare_apply(
                            db, candidate, path, bundle_sha, manifest[vid] if manifest is not None else None,
                        )
                for candidate, path in entries:
                    vid = candidate["video_id"]
                    if action == "apply":
                        backup, status = _apply_in_transaction(db, candidate, path, bundle_sha, prepared[vid])
                    else:
                        backup, status = _rollback_in_transaction(db, candidate, path, bundle_sha)
                    staged.append((vid, path, backup, status))
        except eligible_errors as exc:
            if not report_errors:
                raise
            return [_operation_error(entry["video_id"], exc) if entry["video_id"] == vid
                    else {"video_id": entry["video_id"], "status": "batch_aborted"}
                    for entry, _ in entries]
        results = []
        for vid, path, backup, status in staged:
            if backup is None:
                results.append({"video_id": vid, "status": status})
                continue
            try:
                backup["state"] = final_state
                _save_backup(path, backup)
                results.append(_receipt(backup, status))
            except OSError:
                if not report_errors:
                    raise
                results.append(_receipt(backup, "committed_receipt_pending"))
    return results


def seal_bundle(batch, candidates):
    _batch_name(batch)
    if not isinstance(candidates, list) or not candidates:
        raise Conflict("empty_candidate_list")
    entries = [seal_candidate(candidate) for candidate in candidates]
    if len({entry["video_id"] for entry in entries}) != len(entries):
        raise Conflict("duplicate_video_ids")
    return {"schema": SCHEMA, "batch_id": batch, "candidates": entries}


def _load_bundle(path, sha256, *, with_bytes=False):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise Conflict("bundle_sha256_mismatch")
    bundle = json.loads(raw)
    if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA:
        raise Conflict("invalid_bundle_schema")
    candidates = bundle.get("candidates")
    if not isinstance(candidates, list) or not all(isinstance(candidate, dict) for candidate in candidates):
        raise Conflict("invalid_bundle_candidates")
    verified = seal_bundle(bundle.get("batch_id"), [
        {key: value for key, value in candidate.items() if key != "sha256"}
        for candidate in candidates
    ])
    if bundle != verified:
        raise Conflict("candidate_fingerprint_mismatch")
    return (bundle, len(raw)) if with_bytes else bundle


def _is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _load_manifest(path, sha256, bundle, bundle_sha, bundle_bytes):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise Conflict("manifest_sha256_mismatch")
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise Conflict("invalid_manifest_json") from exc
    if not isinstance(manifest, dict) or manifest.get("batch_id") != bundle["batch_id"]:
        raise Conflict("manifest_batch_mismatch")
    package = manifest.get("bundle")
    if (not isinstance(package, dict) or package.get("sha256") != bundle_sha
            or type(package.get("bytes")) is not int or package["bytes"] != bundle_bytes):
        raise Conflict("manifest_bundle_mismatch")
    videos = manifest.get("videos")
    if not isinstance(videos, list) or len(videos) != len(bundle["candidates"]):
        raise Conflict("manifest_video_list_mismatch")
    rows = {}
    for row, candidate in zip(videos, bundle["candidates"]):
        vid = candidate["video_id"]
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != vid:
            raise Conflict("manifest_video_list_mismatch")
        if (row.get("candidate_sha256") != candidate["sha256"] or row.get("guard") != candidate["guard"]
                or type(row.get("formal_id")) is not int or row["formal_id"] != candidate["guard"].get("formal_id")
                or row.get("adds_paragraph") is not (candidate["chapters"] is not None)):
            raise Conflict(f"manifest_candidate_mismatch:{vid}")
        if (not _text(row.get("bvid")) or type(row.get("page")) is not int or row["page"] < 1
                or not _is_sha256(row.get("segments_sha256"))):
            raise Conflict(f"invalid_manifest_video_identity:{vid}")
        protected = row.get("protected")
        if (not isinstance(protected, dict) or protected.keys() != PROTECTED_QUERIES.keys()
                or not all(_is_sha256(value) for value in protected.values())):
            raise Conflict(f"invalid_manifest_protected:{vid}")
        rows[vid] = row
    return rows


def _check_manifest_protected(row, protected):
    changed = [key for key in PROTECTED_QUERIES if row["protected"][key] != protected.get(key)]
    if changed:
        raise Conflict("manifest_protected_changed:" + ",".join(changed))


def _check_manifest_identity(row, identity):
    expected = (row["bvid"], row["page"], row["formal_id"], row["segments_sha256"])
    if identity != expected:
        raise Conflict("manifest_video_identity_changed")


def _check_manifest_baseline(row, baseline):
    _check_manifest_protected(row, baseline["protected"])
    _check_manifest_identity(row, (baseline["bvid"], baseline["page_number"], baseline["formal_id"],
                                   digest(baseline["segments"])))


def _live_manifest_identity(db, vid):
    video = db.execute("SELECT bvid,page_number FROM videos WHERE id=?", (vid,)).fetchone()
    source = db.execute("SELECT segments_json FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1",
                        (vid,)).fetchone()
    if video is None or source is None:
        raise Conflict("manifest_video_identity_changed")
    formal_id = _formal(_summary_state(db, vid))["id"]
    return video["bvid"], video["page_number"], formal_id, digest(_source_segments(source))


def _backup_folder(root, batch):
    path = root.resolve() / _batch_name(batch)
    missing = []
    directory = path
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return path


def _batch_operation(args):
    bundle, bundle_bytes = _load_bundle(args.bundle, args.sha256, with_bytes=True)
    manifest_path = getattr(args, "manifest", None)
    manifest_sha = getattr(args, "manifest_sha256", None)
    if (manifest_path is None) != (manifest_sha is None):
        raise Conflict("manifest_path_and_sha256_required_together")
    manifest = (_load_manifest(manifest_path, manifest_sha, bundle, args.sha256, bundle_bytes)
                if manifest_path is not None else None)
    candidates = bundle["candidates"]
    if args.video_id:
        requested = set(args.video_id)
        candidates = [entry for entry in candidates if entry["video_id"] in requested]
        if len(candidates) != len(requested):
            raise Conflict("requested_video_is_outside_bundle")
        if args.command in ("apply", "rollback") and len(candidates) != len(bundle["candidates"]):
            raise Conflict("seal_selected_videos_as_independent_batch")
    backups = None
    if args.command != "preflight":
        if args.backup_dir is None:
            raise Conflict("backup_directory_required")
        backups = args.backup_dir.resolve() / bundle["batch_id"]
        if args.command == "apply":
            backups = _backup_folder(args.backup_dir, bundle["batch_id"])
    results = []
    with closing(connect_db(args.db, readonly=args.command in ("preflight", "verify"))) as db:
        if args.command in ("apply", "rollback"):
            if args.command == "rollback" and not backups.exists():
                results = [{"video_id": candidate["video_id"], "status": "not_applied"} for candidate in candidates]
            else:
                entries = [(candidate, backups / f"{candidate['video_id']}.json") for candidate in candidates]
                results = _run_writes(db, entries, args.sha256, args.command, manifest=manifest, report_errors=True)
        else:
            for candidate in candidates:
                vid = candidate["video_id"]
                try:
                    if args.command == "preflight":
                        with transaction(db):
                            baseline = read_baseline(db, vid, include_protected=manifest is not None)
                            paragraph = _validate_candidate(candidate, baseline)
                            if manifest is not None:
                                _check_manifest_baseline(manifest[vid], baseline)
                        result = {"video_id": vid, "status": "ready", "formal_id": baseline["formal_id"],
                                  "adds_paragraph": paragraph is not None}
                    else:
                        result = verify_candidate(db, candidate, backups / f"{vid}.json", args.sha256)
                except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                    result = _operation_error(vid, exc)
                results.append(result)
    ok_status = {"preflight": {"ready"}, "apply": {"applied", "already_applied"},
                 "verify": {"verified"}, "rollback": {"rolled_back", "already_rolled_back", "not_applied"}}
    counts = {}
    for result in results:
        status = result["status"]
        counts[status] = counts.get(status, 0) + 1
    receipt = {"batch_id": bundle["batch_id"], "bundle_sha256": args.sha256, "counts": counts, "videos": results}
    if manifest_sha is not None:
        receipt["manifest_sha256"] = manifest_sha
    print(canonical(receipt))
    return int(any(status not in ok_status[args.command] for status in counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seal = commands.add_parser("seal", help="固定候选名单与内容，返回文件 SHA256")
    seal.add_argument("--batch", required=True)
    seal.add_argument("--candidates", type=Path, required=True, help="未签封候选的 JSON 数组")
    seal.add_argument("--output", type=Path, required=True)
    for action in ("preflight", "apply", "verify", "rollback"):
        command = commands.add_parser(action)
        command.add_argument("--db", type=Path, required=True)
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--sha256", required=True)
        command.add_argument("--backup-dir", type=Path)
        command.add_argument("--video-id", action="append", type=int)
        if action in ("preflight", "apply"):
            command.add_argument("--manifest", type=Path, help="冻结的逐篇业务与保护指纹清单")
            command.add_argument("--manifest-sha256", help="冻结清单的文件 SHA256")
    args = parser.parse_args()
    try:
        if args.command != "seal":
            return _batch_operation(args)
        bundle = seal_bundle(args.batch, json.loads(args.candidates.read_bytes()))
        _atomic_json(args.output, bundle)
        print(canonical({"batch_id": args.batch, "bundle_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest(),
                         "videos": len(bundle["candidates"])}))
        return 0
    except Conflict as exc:
        print(canonical({"status": "conflict", "reason": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
