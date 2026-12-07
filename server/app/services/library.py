from __future__ import annotations

import json
import os
import re
import html
import sqlite3
from pathlib import Path
from typing import Any

from app.core.config import LIBRARY_DIR
from app.core.database import get_db
from app.services.prompts import DEFAULT_ANALYSIS_PROMPTS
from app.services.transcript_guard import transcript_content_hash, update_transcript_check_status

# 内容风控拒答串识别：直接复用 llm.py 的单一判定逻辑（保守判定，避免误杀正常长分析），
# 防止拒答串被当成正文落库。惰性 import 避免模块级循环依赖。
def _is_rejection_content(content: str) -> bool:
    if not content:
        return False
    from app.services.llm import _is_content_safety_rejection
    return _is_content_safety_rejection(content)

EXPORT_FOOTER_TEXT = "本文件由课代表自动生成"
if site_url := os.getenv("BLIH_WEBSITE_DOMAIN", "").strip():
    EXPORT_FOOTER_TEXT += f" · {site_url}"


def _slug(value: str) -> str:
    value = re.sub(r"[\\/:*?\"<>|]+", "_", value).strip()
    return value[:80] or "untitled"


def register_artifact(
    video_id: int,
    artifact_type: str,
    path: str | Path,
    fmt: str,
    *,
    title: str | None = None,
    model_provider: str | None = None,
    model_name: str | None = None,
    prompt_template_id: str | None = None,
    created_by: int | None = None,
) -> None:
    with get_db() as db:
        db.execute(
            """
            INSERT INTO artifacts
            (video_id, artifact_type, path, format, title, model_provider, model_name, prompt_template_id, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(video_id, artifact_type, format) DO UPDATE SET
              path = excluded.path,
              title = excluded.title,
              model_provider = excluded.model_provider,
              model_name = excluded.model_name,
              prompt_template_id = excluded.prompt_template_id,
              created_by = excluded.created_by,
              updated_at = CURRENT_TIMESTAMP
            """,
            (
                video_id,
                artifact_type,
                str(path),
                fmt,
                title,
                model_provider,
                model_name,
                prompt_template_id,
                created_by,
            ),
        )


def list_artifacts(video_id: int) -> list[dict[str, Any]]:
    with get_db() as db:
        return db.execute(
            "SELECT * FROM artifacts WHERE video_id = ? ORDER BY artifact_type, format",
            (video_id,),
        ).fetchall()


class VideoContentConflictError(ValueError):
    """重复导入试图改写既有项目内容时的明确拒绝。"""

    def __init__(self, fields: list[str]):
        self.fields = fields
        super().__init__("已入库视频的既有内容与本次提交不一致：" + "、".join(fields))


def upsert_creator(owner: dict[str, Any]) -> int:
    """只创建作者；既有作者资料也属于项目内容，不能随导入原位改写。"""
    mid = str(owner.get("mid") or "")
    name = owner.get("name") or "未知UP主"
    with get_db() as db:
        row = db.execute("SELECT id FROM creators WHERE mid = ?", (mid,)).fetchone() if mid else None
        if row:
            return int(row["id"])
        cur = db.execute(
            "INSERT INTO creators (mid, name, avatar_url, profile_url) VALUES (?, ?, ?, ?)",
            (mid or None, name, owner.get("face"), f"https://space.bilibili.com/{mid}" if mid else None),
        )
        return int(cur.lastrowid)


def _video_partition_label(metadata: dict[str, Any]) -> str:
    tname = str(metadata.get("tname") or "").strip()
    if tname:
        return tname
    tid = metadata.get("tid") or metadata.get("typeid")
    if tid is None or str(tid).strip() == "":
        return ""
    return f"分区{str(tid).strip()}"


def _record_collection_topology(
    db: sqlite3.Connection, bvid: str, page_count: int, *, creating: bool,
) -> None:
    """在同一事务里保留已决定的分 P，新增或未确认原料保持隐藏。"""
    state = db.execute("SELECT decision, declared_page_count FROM bv_merge_state WHERE bvid=?", (bvid,)).fetchone()
    if state and state["decision"] in {"merged", "declined"} and creating:
        # 旧版整组决定在没有逐项记录时生效。先保留旧行归宿，新行不能继承。
        db.execute(
            """
            INSERT INTO video_part_dispositions (bvid, page_number, disposition, decided_by, decided_at)
            SELECT v.bvid, v.page_number,
                   CASE
                       WHEN state.decision='declined' THEN 'standalone'
                       WHEN EXISTS (SELECT 1 FROM video_merge_map mm WHERE mm.source_video_id=v.id) THEN 'merged'
                       ELSE 'discarded'
                   END,
                   state.decided_by, state.decided_at
            FROM videos v JOIN bv_merge_state state ON v.bvid=state.bvid
            WHERE v.bvid=? AND v.source_type='part'
              AND NOT EXISTS (SELECT 1 FROM video_part_dispositions WHERE bvid=?)
            """,
            (bvid, bvid),
        )
    if state is None:
        if page_count > 1 or (creating and page_count == 0):
            db.execute(
                "INSERT INTO bv_merge_state (bvid, decision, declared_page_count) VALUES (?, 'pending', ?)",
                (bvid, page_count),
            )
        return
    stored_count = state["declared_page_count"]
    if state["decision"] == "pending" and stored_count == 0 and page_count == 1:
        db.execute("DELETE FROM bv_merge_state WHERE bvid=?", (bvid,))
    elif page_count > 1 and page_count > (stored_count or 0):
        # 来源清单后来公布更多分 P，只扩大完整性边界，不重写已经决定的归宿。
        db.execute("UPDATE bv_merge_state SET declared_page_count=? WHERE bvid=?", (page_count, bvid))



def _video_file_stem(video: dict[str, Any], suffix: str = "") -> str:
    """导出文件的资产身份：同 BV 的不同分 P 必须是不同文件。"""
    if video.get("source_type") == "merged":
        unit = f"merged-{int(video.get('id') or 0)}"
    else:
        unit = f"p{int(video.get('page_number') or 1)}"
    # Linux 文件名按字节计长，先给标题留 120 字节，再追加资产身份。
    title = _slug(video["title"]).encode("utf-8")[:120].decode("utf-8", errors="ignore")
    return f"{title}_{video['bvid']}_{unit}{suffix}"


def _present(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _missing_stored_value(column: str, value: Any) -> bool:
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    # 时长 0 是历史导入时“未知”的占位值；后续可补真实分 P 时长。
    return column == "duration" and value == 0


def _creator_candidate(db: Any, owner: dict[str, Any]) -> tuple[int | None, dict[str, Any] | None]:
    """只查不写，供先完成冲突判断使用。"""
    mid = str(owner.get("mid") or "").strip()
    if not mid:
        return None, None
    row = db.execute("SELECT * FROM creators WHERE mid=?", (mid,)).fetchone()
    return (int(row["id"]), row) if row else (None, None)


def _insert_creator_in_db(db: Any, owner: dict[str, Any]) -> int:
    mid = str(owner.get("mid") or "").strip()
    name = str(owner.get("name") or "未知UP主").strip() or "未知UP主"
    row = db.execute("SELECT id FROM creators WHERE mid=?", (mid,)).fetchone() if mid else None
    if row:
        return int(row["id"])
    cur = db.execute(
        "INSERT INTO creators (mid, name, avatar_url, profile_url) VALUES (?, ?, ?, ?)",
        (mid or None, name, owner.get("face"), f"https://space.bilibili.com/{mid}" if mid else None),
    )
    return int(cur.lastrowid)


def upsert_video(
    metadata: dict[str, Any],
    transcript_text: str,
    segments: list[dict[str, Any]],
    imported_by: int | None = None,
    *,
    outcome: dict[str, Any] | None = None,
    transcript_check: dict[str, Any] | None = None,
) -> int:
    """导入视频，但绝不原位改写已经进入项目的内容。

    新视频正常创建；旧视频只允许追加真正缺失的元数据或空字幕后的字幕。
    任何已存在且不同的字段在写入前拒绝，异步 worker 也复用这道最终闸门。
    """
    owner = metadata.get("owner") or {}
    bvid = metadata["bvid"]
    tags = metadata.get("tags") or []

    # M26.1：分P 级。从 metadata 解析当前分P 信息，按 (bvid, page_number) upsert。
    page_number = int(metadata.get("page_number") or 1)
    pages = metadata.get("pages") or []
    selected_page = next(
        (item for index, item in enumerate(pages, 1)
         if int(item.get("page", item.get("page_number", index))) == page_number),
        {},
    )
    part_title = metadata.get("page_title") or selected_page.get("part") or None
    source_type = metadata.get("source_type") or "part"
    parent_bvid = metadata.get("parent_bvid")
    cid = metadata.get("cid") or selected_page.get("cid")
    # 分P 行存「当前分P 自己的时长」（多分P 的 metadata.duration 是总时长，不能用）。
    duration = (
        metadata.get("page_duration")
        or selected_page.get("duration")
        or (metadata.get("duration") if page_number == 1 and len(pages) <= 1 and metadata.get("total_pages") in (None, 1) else None)
        or 0
    )

    text_hash = transcript_content_hash(transcript_text) if transcript_text.strip() else None
    incoming_segments = json.dumps(segments, ensure_ascii=False)
    page_count = max(page_number, len(pages), metadata.get("total_pages") or 0)
    if page_count == 1 and not pages and metadata.get("total_pages") == 0:
        page_count = 0

    with get_db() as db:
        # 先锁定写事务，再查身份和决定。并发请求等待前一个事务提交后复用结果。
        db.execute("BEGIN IMMEDIATE")
        from app.services.creator_blocks import require_metadata
        require_metadata(db, metadata)
        row = db.execute(
            "SELECT * FROM videos WHERE bvid = ? AND page_number = ?", (bvid, page_number)
        ).fetchone()
        candidate_creator_id, _candidate_creator = _creator_candidate(db, owner)
        # 仅供新建分支的 INSERT 参数占位；旧视频分支不会使用该 tuple。
        creator_id = candidate_creator_id or 0
        owner_mid = str(owner.get("mid") or "").strip()
        owner_name = str(owner.get("name") or "").strip()

        # 这些是视频行上的项目事实。旧值存在时只能相同，不能被新导入覆盖。
        # 只有调用方实际给出的字段才参与旧记录的冲突比较；缺省值不能被误当成
        # “要把已存内容改为空/默认值”。新建分支仍使用上面的完整默认值。
        candidate_values = {
            "part_title": part_title if (metadata.get("page_title") or selected_page.get("part")) else None,
            "source_type": source_type if "source_type" in metadata else None,
            "parent_bvid": parent_bvid if "parent_bvid" in metadata else None,
            "aid": metadata.get("aid"),
            "cid": cid,
            "title": metadata.get("title"),
            "url": f"https://www.bilibili.com/video/{bvid}" + (f"?p={page_number}" if page_number > 1 else ""),
            "cover_url": metadata.get("pic"),
            "description": metadata.get("desc") if "desc" in metadata else None,
            "category": _video_partition_label(metadata) if (metadata.get("tname") or metadata.get("tid") or metadata.get("typeid")) else None,
            "tags": json.dumps(tags, ensure_ascii=False) if "tags" in metadata else None,
            "published_at": str(metadata.get("pubdate") or "") if "pubdate" in metadata else None,
            "duration": duration if (metadata.get("page_duration") is not None or selected_page.get("duration") is not None or metadata.get("duration") is not None) else None,
        }
        values = (
            page_number,
            part_title,
            source_type,
            parent_bvid,
            metadata.get("aid"),
            cid,
            metadata.get("title") or bvid,
            # 分P 链接带 ?p=，点击能跳到对应分P
            f"https://www.bilibili.com/video/{bvid}" + (f"?p={page_number}" if page_number > 1 else ""),
            creator_id,
            metadata.get("pic"),
            metadata.get("desc") or "",
            _video_partition_label(metadata),
            json.dumps(tags, ensure_ascii=False),
            str(metadata.get("pubdate") or ""),
            duration,
            1 if transcript_text else 0,
        )
        if row:
            video_id = int(row["id"])
            conflicts = [
                column for column, candidate in candidate_values.items()
                if _present(candidate) and not _missing_stored_value(column, row.get(column)) and row.get(column) != candidate
            ]
            if row.get("creator_id"):
                existing_creator = db.execute("SELECT * FROM creators WHERE id=?", (row["creator_id"],)).fetchone()
                if existing_creator:
                    if owner_mid and owner_mid != str(existing_creator.get("mid") or ""):
                        conflicts.append("creator_mid")
                    if owner_name and owner_name != str(existing_creator.get("name") or ""):
                        conflicts.append("creator_name")

            existing_transcript = next(
                (item for item in db.execute(
                    "SELECT content_text, content_hash FROM transcripts WHERE video_id=? ORDER BY id DESC",
                    (video_id,),
                ) if str(item.get("content_text") or "").strip()),
                None,
            )
            if text_hash and existing_transcript:
                stored_hash = existing_transcript["content_hash"] or transcript_content_hash(existing_transcript["content_text"])
                if text_hash != stored_hash:
                    conflicts.append("subtitle")
            if conflicts:
                raise VideoContentConflictError(sorted(set(conflicts)))

            updates: dict[str, Any] = {
                column: candidate for column, candidate in candidate_values.items()
                if _present(candidate) and _missing_stored_value(column, row.get(column))
            }
            if not row.get("creator_id") and (owner_mid or owner_name):
                creator_id = candidate_creator_id or _insert_creator_in_db(db, owner)
                updates["creator_id"] = creator_id
            if text_hash and not existing_transcript:
                # 空字幕是“尚缺内容”，新字幕追加为新记录，旧记录保持可追溯、字节不变。
                db.execute(
                    """
                    INSERT INTO transcripts (video_id, source, language, content_text, segments_json, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (video_id, "bilibili-subtitle", "zh-CN", transcript_text, incoming_segments, text_hash),
                )
                updates["has_subtitle"] = 1
                supplemented = True
            else:
                supplemented = False
            if updates:
                assignments = ", ".join(f"{column}=?" for column in updates)
                db.execute(f"UPDATE videos SET {assignments} WHERE id=?", (*updates.values(), video_id))
            if source_type != "merged":
                _record_collection_topology(db, bvid, page_count, creating=False)
            if outcome is not None:
                outcome.update({"status": "supplemented" if supplemented or updates else "existing", "created": False, "supplemented": bool(supplemented or updates), "subtitle_added": supplemented})
        else:
            if source_type != "merged":
                _record_collection_topology(db, bvid, page_count, creating=True)
            creator_id = candidate_creator_id or _insert_creator_in_db(db, owner)
            insert_values = list(values)
            insert_values[8] = creator_id
            cur = db.execute(
                """
                INSERT INTO videos
                (bvid, page_number, part_title, source_type, parent_bvid,
                 aid, cid, title, url, creator_id, cover_url, description, category,
                 tags, published_at, duration, has_subtitle, imported_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bvid, *insert_values, imported_by),
            )
            video_id = int(cur.lastrowid)
            if text_hash:
                db.execute(
                    """
                    INSERT INTO transcripts (video_id, source, language, content_text, segments_json, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (video_id, "bilibili-subtitle", "zh-CN", transcript_text, incoming_segments, text_hash),
                )
            if transcript_check is not None:
                update_transcript_check_status(video_id, transcript_check, db, transcript_text=transcript_text)
            if outcome is not None:
                outcome.update({"status": "created", "created": True, "supplemented": False, "subtitle_added": bool(text_hash)})
        return video_id


def _job_publication_state() -> tuple[str | None, str]:
    """返回当前 worker 的产物归属和可见性。

    有 job 上下文的写入绝不能直接成为正式公开结果：它只是本次链路的候选，
    由 jobs 层在整链成功后按 job id 统一发布。普通 HTTP/人工写入没有 job
    上下文，保持原有的立即 published 行为。
    """
    from app.services.jobs import active_job_id
    job_id = active_job_id()
    return job_id, "candidate" if job_id else "published"


def _release_withdrawn_formal_summary_slot(
    db: sqlite3.Connection, video_id: int, summary_type: str,
) -> None:
    if summary_type == "formal":
        # 历史撤回行可能仍带正式标记。仅释放唯一索引占位，保留正文和任务归属。
        db.execute(
            """UPDATE summaries SET is_official=0
               WHERE video_id=? AND summary_type='formal'
                 AND publication_status='withdrawn' AND is_official=1""",
            (video_id,),
        )


def save_summary(video_id: int, summary_type: str, provider: str, model: str, content: str, content_json: str | None = None, created_by: int | None = None, origin: str = "user", bili_uid: str | None = None, bili_name: str | None = None, is_official: bool | None = None, experiment_prompt: str | None = None, source_transcript_hash: str | None = None) -> int:
    if _is_rejection_content(content):
        raise ValueError(f"标准总结内容疑似模型风控拒答串，拒绝落库：{content[:200]}")
    with get_db() as db:
        _release_withdrawn_formal_summary_slot(db, video_id, summary_type)
        if is_official is None:
            exists = db.execute("SELECT 1 FROM summaries WHERE video_id=? AND summary_type=? AND is_official=1", (video_id, summary_type)).fetchone()
            is_official = not bool(exists)
        source_job_id, publication_status = _job_publication_state()
        # 在 worker 中产出的内容必须先隐藏；即使这个槽位此前没有正式版本，
        # 也不能在后续步骤/结算/封禁检查之前提前公开。
        if publication_status == "candidate":
            is_official = False
        values = (video_id, summary_type, provider, model, "v1", content, content_json, created_by, origin, bili_uid, bili_name, 1 if is_official else 0, experiment_prompt, source_transcript_hash, source_job_id, publication_status)
        try:
            cursor = db.execute(
                """
                INSERT INTO summaries
                (video_id, summary_type, model_provider, model_name, prompt_version, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, experiment_prompt, source_transcript_hash, source_job_id, publication_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
        except sqlite3.IntegrityError:
            cursor = db.execute(
                """
                INSERT INTO summaries
                (video_id, summary_type, model_provider, model_name, prompt_version, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, experiment_prompt, source_transcript_hash, source_job_id, publication_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (*values[:11], values[12], values[13], values[14], values[15]),
            )
        from app.services import safety_refusal
        if publication_status == "published":
            safety_refusal.resolve_summary_if_published(db, video_id, summary_type)
        return int(cursor.lastrowid)


def save_summary_if_absent(video_id: int, summary_type: str, provider: str, model: str, content: str, content_json: str | None = None, created_by: int | None = None, origin: str = "user", bili_uid: str | None = None, bili_name: str | None = None, source_transcript_hash: str | None = None) -> bool:
    with get_db() as db:
        _release_withdrawn_formal_summary_slot(db, video_id, summary_type)
        source_job_id, publication_status = _job_publication_state()
        if source_job_id:
            # first_wins 在官方 job 内不再抢占或覆盖正式槽位。它只保证同一 job
            # 重试不重复写候选；旧 published 正式版完全不参与这个判断。
            cursor = db.execute(
                """
                INSERT INTO summaries
                (video_id, summary_type, model_provider, model_name, prompt_version, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, source_transcript_hash, source_job_id, publication_status)
                SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'candidate'
                WHERE NOT EXISTS (
                    SELECT 1 FROM summaries
                    WHERE video_id = ? AND summary_type = ?
                      AND source_job_id = ? AND publication_status = 'candidate'
                )
                """,
                (video_id, summary_type, provider, model, "v1", content, content_json, created_by, origin, bili_uid, bili_name, source_transcript_hash, source_job_id, video_id, summary_type, source_job_id),
            )
            return cursor.rowcount > 0
        cursor = db.execute(
            """
            INSERT INTO summaries
            (video_id, summary_type, model_provider, model_name, prompt_version, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, source_transcript_hash, publication_status)
            SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'published'
            WHERE NOT EXISTS (
                SELECT 1 FROM summaries WHERE video_id = ? AND summary_type = ? AND is_official=1
            )
            """,
            (video_id, summary_type, provider, model, "v1", content, content_json, created_by, origin, bili_uid, bili_name, source_transcript_hash, video_id, summary_type),
        )
        if cursor.rowcount > 0:
            from app.services import safety_refusal
            safety_refusal.resolve_summary_if_published(db, video_id, summary_type)
            return True
        return False


def save_analysis(video_id: int, video_type: str, provider: str, model: str, content: str, content_json: str | None = None, created_by: int | None = None, origin: str = "user", bili_uid: str | None = None, bili_name: str | None = None, is_official: bool | None = None, prompt_template_id: str | None = None, experiment_prompt: str | None = None, sub_category: str | None = None, source_transcript_hash: str | None = None, composition_id: int | None = None) -> int:
    """composition_id：产出这篇分析的 prompt 组合（prompt_compositions.id）。

    有了它才能回答「这篇分析是在哪套知识坐标、哪版镜头、哪版骨架下写的」——
    组合记录里存着 taxonomy_version_id / 模块版本快照。走组合器的生成链必须传，
    其余写入路径（人工、实验、旧链）留 None。
    18B/E5-3：新落库的分析按官方线归属写 version_status（官方线候选先记 superseded，
    转正由 promote 路径改为 current；用户自制/其它记 user）。
    """
    from app.services.version_chain import is_official_line, VERSION_STATUS_CURRENT, VERSION_STATUS_SUPERSEDED, VERSION_STATUS_USER
    if _is_rejection_content(content):
        raise ValueError(f"类型化分析内容疑似模型风控拒答串，拒绝落库：{content[:200]}")
    with get_db() as db:
        if is_official is None:
            exists = db.execute("SELECT 1 FROM analyses WHERE video_id=? AND is_official=1", (video_id,)).fetchone()
            is_official = not bool(exists)
        source_job_id, publication_status = _job_publication_state()
        # worker 中的分析同样只能是候选。current 只能由整链统一发布动作写入。
        if publication_status == "candidate":
            is_official = False
        # 18B/E5-3：官方线候选按是否当前槽位写状态；非官方线一律 user
        if is_official_line(prompt_template_id):
            version_status = VERSION_STATUS_CURRENT if is_official else VERSION_STATUS_SUPERSEDED
        else:
            version_status = VERSION_STATUS_USER
        values = (video_id, video_type, prompt_template_id or f"{video_type}:v1", provider, model, content, content_json, created_by, origin, bili_uid, bili_name, 1 if is_official else 0, experiment_prompt, sub_category, source_transcript_hash, composition_id, version_status, source_job_id, publication_status)
        try:
            cursor = db.execute(
                """
                INSERT INTO analyses
                (video_id, video_type, prompt_template_id, model_provider, model_name, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, experiment_prompt, sub_category, source_transcript_hash, composition_id, version_status, source_job_id, publication_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
        except sqlite3.IntegrityError:
            cursor = db.execute(
                """
                INSERT INTO analyses
                (video_id, video_type, prompt_template_id, model_provider, model_name, content_markdown, content_json, created_by, origin, bili_uid, bili_name, is_official, experiment_prompt, sub_category, source_transcript_hash, composition_id, version_status, source_job_id, publication_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*values[:11], values[12], values[13], values[14], values[15], values[16], values[17], values[18]),
            )
        if publication_status == "published":
            from app.services import safety_refusal
            safety_refusal.resolve_if_published(db, video_id, "analysis")
        return int(cursor.lastrowid)


def _simple_markdown_to_html(markdown: str) -> str:
    lines = markdown.splitlines()
    html_lines: list[str] = []
    list_mode: str | None = None
    in_code = False
    code_lines: list[str] = []

    def inline(value: str) -> str:
        escaped = html.escape(value)
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)

    def close_list() -> None:
        nonlocal list_mode
        if list_mode:
            html_lines.append(f"</{list_mode}>")
            list_mode = None

    def open_list(mode: str) -> None:
        nonlocal list_mode
        if list_mode == mode:
            return
        close_list()
        html_lines.append(f"<{mode}>")
        list_mode = mode

    for line in lines:
        raw = line.rstrip()
        stripped = raw.strip()
        if stripped.startswith("```"):
            if in_code:
                html_lines.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
                code_lines = []
                in_code = False
            else:
                close_list()
                in_code = True
            continue
        if in_code:
            code_lines.append(raw)
            continue
        if not stripped:
            close_list()
            continue
        if stripped.startswith("### "):
            close_list()
            html_lines.append(f"<h3>{inline(stripped[4:])}</h3>")
        elif stripped.startswith("## "):
            close_list()
            html_lines.append(f"<h2>{inline(stripped[3:])}</h2>")
        elif stripped.startswith("# "):
            close_list()
            html_lines.append(f"<h1>{inline(stripped[2:])}</h1>")
        elif stripped.startswith(("- ", "* ")):
            open_list("ul")
            html_lines.append(f"<li>{inline(stripped[2:])}</li>")
        elif re.match(r"^\d+[.)]\s+", stripped):
            open_list("ol")
            item_text = re.sub(r"^\d+[.)]\s+", "", stripped)
            html_lines.append(f"<li>{inline(item_text)}</li>")
        else:
            close_list()
            html_lines.append(f"<p>{inline(stripped)}</p>")
    close_list()
    if in_code:
        html_lines.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    return "\n".join(html_lines)


def write_html_artifact(
    video_id: int,
    artifact_type: str,
    markdown: str,
    *,
    title: str,
    model_provider: str | None = None,
    model_name: str | None = None,
    prompt_template_id: str | None = None,
    created_by: int | None = None,
) -> dict[str, str] | None:
    with get_db() as db:
        video = db.execute(
            """
            SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
    if not video:
        return None
    creator = video.get("creator_name") or "未知UP主"
    folder = LIBRARY_DIR / _slug(creator)
    folder.mkdir(parents=True, exist_ok=True)
    stem = _video_file_stem(video, f"_{artifact_type}")
    md_path = folder / f"{stem}.md"
    html_path = folder / f"{stem}.html"
    md_doc = markdown.rstrip() + "\n\n---\n" + EXPORT_FOOTER_TEXT + "\n"
    md_path.write_text(md_doc, encoding="utf-8")

    body = _simple_markdown_to_html(markdown)
    footer = html.escape(EXPORT_FOOTER_TEXT)
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(title)}</title>
  <style>
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", sans-serif; color: #172033; background: #fff; }}
    main {{ max-width: 880px; margin: 0 auto; padding: 28px 24px 64px; line-height: 1.75; }}
    h1 {{ font-size: 28px; line-height: 1.25; margin: 0 0 18px; }}
    h2 {{ font-size: 20px; margin: 30px 0 12px; border-top: 1px solid #dfe3ea; padding-top: 18px; }}
    h3 {{ font-size: 16px; margin: 22px 0 8px; }}
    p, li {{ font-size: 15px; }}
    ul {{ padding-left: 22px; }}
    pre {{ overflow: auto; background: #f6f7f9; border: 1px solid #dfe3ea; border-radius: 8px; padding: 12px; }}
    .export-footer {{ margin-top: 36px; padding-top: 14px; border-top: 1px solid #dfe3ea; color: #6b7280; font-size: 12px; }}
  </style>
</head>
<body><main>{body}<div class="export-footer">{footer}</div></main></body>
</html>
"""
    html_path.write_text(doc, encoding="utf-8")
    register_artifact(
        video_id,
        artifact_type,
        md_path,
        "md",
        title=title,
        model_provider=model_provider,
        model_name=model_name,
        prompt_template_id=prompt_template_id,
        created_by=created_by,
    )
    register_artifact(
        video_id,
        artifact_type,
        html_path,
        "html",
        title=title,
        model_provider=model_provider,
        model_name=model_name,
        prompt_template_id=prompt_template_id,
        created_by=created_by,
    )
    return {"markdown": str(md_path), "html": str(html_path)}


def _format_timestamp(seconds: float | int | str | None, *, lrc: bool = False) -> str:
    try:
        value = max(0.0, float(seconds or 0))
    except (TypeError, ValueError):
        value = 0.0
    minutes_total, sec = divmod(value, 60)
    hours, minutes = divmod(int(minutes_total), 60)
    if lrc:
        return f"{hours * 60 + minutes:02d}:{sec:05.2f}"
    return f"{hours:02d}:{minutes:02d}:{int(sec):02d}"


def export_transcript_files(video_id: int) -> dict[str, str] | None:
    with get_db() as db:
        video = db.execute(
            """
            SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
        transcript = db.execute(
            "SELECT * FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
    if not video or not transcript:
        return None

    creator = video.get("creator_name") or "未知UP主"
    folder = LIBRARY_DIR / _slug(creator)
    folder.mkdir(parents=True, exist_ok=True)
    stem = _video_file_stem(video, "_transcript")

    try:
        segments = json.loads(transcript.get("segments_json") or "[]")
    except json.JSONDecodeError:
        segments = []

    md_lines = [
        f"# {video['title']}",
        "",
        f"- UP主: {creator}",
        f"- BV: {video['bvid']}",
        f"- 链接: {video['url']}",
        f"- 分区: {video.get('category') or ''}",
        f"- 发布时间: {video.get('published_at') or ''}",
        "",
        "## 字幕",
        "",
    ]
    lrc_lines = [
        f"[ti:{video['title']}]",
        f"[ar:{creator}]",
        "[by:B站课代表]",
    ]

    if segments:
        for segment in segments:
            text = str(segment.get("text") or segment.get("content") or "").strip()
            if not text:
                continue
            start = segment.get("start", segment.get("from", 0))
            md_lines.append(f"[{_format_timestamp(start)}] {text}")
            lrc_lines.append(f"[{_format_timestamp(start, lrc=True)}]{text}")
    else:
        for line in (transcript.get("content_text") or "").splitlines():
            cleaned = line.strip()
            if cleaned:
                md_lines.append(cleaned)

    md_path = folder / f"{stem}.md"
    lrc_path = folder / f"{stem}.lrc"
    json_path = folder / f"{stem}.json"
    md_path.write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8")
    lrc_path.write_text("\n".join(lrc_lines).rstrip() + "\n", encoding="utf-8")
    json_path.write_text(transcript.get("segments_json") or "[]", encoding="utf-8")
    register_artifact(video_id, "transcript", md_path, "md", title="原文")
    register_artifact(video_id, "transcript", lrc_path, "lrc", title="原文 LRC")
    register_artifact(video_id, "transcript", json_path, "json", title="原始字幕 JSON")
    return {"markdown": str(md_path), "lrc": str(lrc_path), "json": str(json_path)}


def ensure_default_prompt_templates() -> None:
    with get_db() as db:
        for video_type, prompt_text in DEFAULT_ANALYSIS_PROMPTS.items():
            template_id = f"{video_type}:v1"
            exists = db.execute("SELECT id FROM prompt_templates WHERE id = ?", (template_id,)).fetchone()
            default_exists = db.execute(
                "SELECT id FROM prompt_templates WHERE video_type=? AND is_default=1",
                (video_type,),
            ).fetchone()
            if exists:
                if not default_exists:
                    db.execute("UPDATE prompt_templates SET is_default=1 WHERE id=?", (template_id,))
                if video_type == "金融投资":
                    db.execute(
                        """
                        UPDATE prompt_templates
                        SET prompt_text = ?, name = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND (prompt_text IS NOT ? OR name IS NOT ?)
                        """,
                        (prompt_text, f"{video_type}默认模板", template_id,
                         prompt_text, f"{video_type}默认模板"),
                    )
                continue
            db.execute(
                """
                INSERT INTO prompt_templates (id, video_type, name, version, prompt_text, enabled, is_default)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (template_id, video_type, f"{video_type}默认模板", "v1", prompt_text, 0 if default_exists else 1),
            )


def get_prompt_template(video_type: str) -> dict[str, Any] | None:
    with get_db() as db:
        selected = db.execute(
            """
            SELECT * FROM prompt_templates
            WHERE video_type = ?
              AND enabled = 1
              AND is_default = 1
              AND (review_status IS NULL OR review_status = 'approved')
            LIMIT 1
            """,
            (video_type,),
        ).fetchone()
        if selected:
            return selected
        return db.execute(
            """
            SELECT * FROM prompt_templates
            WHERE video_type = ?
              AND enabled = 1
              AND (review_status IS NULL OR review_status = 'approved')
            ORDER BY updated_at DESC, version DESC
            LIMIT 1
            """,
            (video_type,),
        ).fetchone()


def export_markdown(video_id: int) -> Path | None:
    with get_db() as db:
        video = db.execute(
            """
            SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
        if not video:
            return None
        transcript = db.execute("SELECT content_text FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
        summary = db.execute("SELECT * FROM summaries WHERE video_id = ? AND is_official=1 ORDER BY (summary_type='formal') DESC, id DESC LIMIT 1", (video_id,)).fetchone()
        analysis = db.execute("SELECT * FROM analyses WHERE video_id = ? AND is_official=1 ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()

    creator = video.get("creator_name") or "未知UP主"
    folder = LIBRARY_DIR / _slug(creator)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / _video_file_stem(video, "_video_note.md")
    body = [
        f"# {video['title']}",
        "",
        f"- UP主: {creator}",
        f"- 链接: {video['url']}",
        f"- 类型: {(analysis or {}).get('video_type', '未分类')}",
        "",
    ]
    if summary:
        body += ["## 快速总结", "", summary["content_markdown"], ""]
    if analysis:
        body += ["## 深度分析", "", analysis["content_markdown"], ""]
    if transcript:
        body += ["## 字幕原文", "", transcript["content_text"], ""]
    path.write_text("\n".join(body), encoding="utf-8")
    register_artifact(video_id, "video_note", path, "md", title="完整视频笔记")
    return path
