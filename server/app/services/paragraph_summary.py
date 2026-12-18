"""段落总结的正式产物读写与项目兜底生成。

``quick`` 保存已有的总体摘要；``paragraph`` 是在总体摘要没有可跳转章节时
新增的项目章节补充。两者都是只增不改的正式记录，读取时组合，而非以新结果
覆盖旧结果。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any

from fastapi import HTTPException

from app.core.database import get_db
from app.services.library import save_summary_if_absent, write_html_artifact
from app.services import safety_refusal
from app.services.llm import (
    LLMSafetyEmpty, LLMContextLengthError, official_model_policy,
    reading_qwen_completion as chat_completion, same_model_correction,
)
from app.services.llm_output import record_output_validation
from app.services.prompts import build_paragraph_summary_prompt
from app.services.transcript_guard import assert_stored_transcript_safe, transcript_content_hash


_TIME_RE = re.compile(r"^(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)(?:\s+|$)")
PARAGRAPH_JOB_KIND = "paragraph_summary"
PARAGRAPH_EXCLUSION_GROUP = "official_paragraph"
_GENERATION_LOCKS: dict[int, asyncio.Lock] = {}
_FULL_TIMELINE_CHAR_LIMIT = 28_000
_REDUCED_TIMELINE_CHAR_LIMIT = 16_000


class ParagraphSummaryFormatError(ValueError):
    """模型没有交付可点击的章节时间轴，不能把半成品写进正式槽位。"""


class _ParagraphTailMissing(ParagraphSummaryFormatError):
    def __init__(self, parsed: dict[str, Any], coverage: dict[str, float]) -> None:
        super().__init__("段落梗概未覆盖字幕尾段")
        self.parsed = parsed
        self.output_last_second = coverage["output_last_second"]


def _segment_start(segment: dict[str, Any]) -> float | None:
    try:
        start = float(segment.get("start", segment.get("from", 0)) or 0)
    except (AttributeError, TypeError, ValueError):
        return None
    return start if math.isfinite(start) and start >= 0 else None


def _seconds(token: str) -> int | None:
    match = _TIME_RE.match(token.strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    return hours * 3600 + int(match.group(2)) * 60 + int(match.group(3))


def _timestamp_text(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def timestamped_subtitle(transcript: str, segments: list[dict[str, Any]] | None = None) -> str:
    """把当前视频/分 P 的字幕变成模型可据以定位的时间轴材料。"""
    rows: list[str] = []
    for segment in segments or []:
        start = _segment_start(segment)
        if start is None:
            continue
        text = str(segment.get("text") or segment.get("content") or "").strip()
        if text:
            rows.append(f"[{_timestamp_text(start)}] {text}")
    return "\n".join(rows) if rows else str(transcript or "")


def _timeline_chunks(segments: list[dict[str, Any]], limit: int) -> list[list[dict[str, Any]]]:
    """按字幕行边界连续切块，绝不从中间截断或丢掉尾部。"""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    previous_second = None
    for segment in segments:
        start = _segment_start(segment)
        second = int(start) if start is not None else None
        line_size = len(timestamped_subtitle("", [segment])) + 1
        if current and size + line_size > limit and second != previous_second:
            chunks.append(current)
            current, size = [], 0
        current.append(segment)
        size += line_size
        previous_second = second
    if current:
        chunks.append(current)
    return chunks


def _markdown_from_parsed_chunks(chunks: list[dict[str, Any]]) -> str:
    overview = "\n".join(str(chunk.get("summary") or "").strip() for chunk in chunks if str(chunk.get("summary") or "").strip())
    lines = ["# 分析站模拟段落摘要", "", "## 概要", "", overview or "本视频按时间段梳理。", "", "## 章节", ""]
    for chunk in chunks:
        for chapter in chunk.get("outline") or []:
            lines.append(f"### {_timestamp_text(float(chapter['timestamp']))} {chapter['title']}")
            for part in chapter.get("part_outline") or []:
                lines.append(f"- {_timestamp_text(float(part['timestamp']))} {part['content']}")
            lines.append("")
    return "\n".join(lines).strip()


def _validate_outline_in_current_timeline(
    parsed: dict[str, Any], segments: list[dict[str, Any]] | None, *, require_subtitle_start: bool = False,
) -> None:
    """校验当前视频或分 P 的时间范围，新生成的分段还须选用字幕起点。"""
    ends: list[float] = []
    legal_starts: set[int] = set()
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        start = _segment_start(segment)
        if require_subtitle_start and start is not None and str(segment.get("text") or segment.get("content") or "").strip():
            legal_starts.add(int(start))
        try:
            ends.append(float(segment.get("end", segment.get("to", segment.get("start", segment.get("from", 0)))) or 0))
        except (TypeError, ValueError):
            continue
    if not ends:
        return
    max_second = max(ends)
    for chapter in parsed.get("outline") or []:
        points = [chapter.get("timestamp")] + [part.get("timestamp") for part in chapter.get("part_outline") or []]
        if any(float(point) > max_second for point in points):
            raise ParagraphSummaryFormatError("章节时间点超出当前视频/当前分 P 的字幕时间轴")
        invalid = next((point for point in points if legal_starts and point not in legal_starts), None)
        if invalid is not None:
            raise ParagraphSummaryFormatError(f"章节时间点 {_timestamp_text(invalid)} 不对应当前字幕的起点")


def _coverage_for(parsed: dict[str, Any], segments: list[dict[str, Any]] | None) -> dict[str, float]:
    starts: list[float] = []
    ends: list[float] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        try:
            starts.append(float(segment.get("start", segment.get("from", 0)) or 0))
            ends.append(float(segment.get("end", segment.get("to", segment.get("start", segment.get("from", 0)))) or 0))
        except (TypeError, ValueError):
            continue
    points = [float(chapter.get("timestamp") or 0) for chapter in parsed.get("outline") or []]
    points += [float(part.get("timestamp") or 0) for chapter in parsed.get("outline") or [] for part in chapter.get("part_outline") or []]
    last_start = max(starts) if starts else 0.0
    last_end = max(ends) if ends else last_start
    tolerance = max(90.0, min(300.0, last_end * 0.03))
    return {
        "source_last_start_second": last_start,
        "source_last_end_second": last_end,
        "input_last_second": last_start,
        "required_tail_second": max(0.0, last_start - tolerance),
        "output_last_second": max(points) if points else 0.0,
    }


def load_paragraph_source(db, video_id: int) -> dict[str, Any]:
    from app.api.shared import _merge_gate_check

    _merge_gate_check(db, video_id)
    row = db.execute("""
        SELECT v.*, c.name AS creator_name, t.content_text, t.segments_json
        FROM videos v
        LEFT JOIN creators c ON c.id=v.creator_id
        LEFT JOIN transcripts t ON t.id=(SELECT id FROM transcripts WHERE video_id=v.id ORDER BY id DESC LIMIT 1)
        WHERE v.id=?""", (video_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video not found")
    return row


def paragraph_subtitle(row: dict[str, Any]) -> str:
    text = row.get("content_text")
    if text is None:
        raise HTTPException(409, {"code": "no_subtitle", "message": "缺少字幕，暂时无法生成分段概要。"})
    if not text.strip():
        raise HTTPException(409, {"code": "empty_subtitle", "message": "字幕内容为空，暂时无法生成分段概要。"})
    return text


def require_paragraph_generation(db, row: dict[str, Any]) -> None:
    from app.api.shared import _is_non_knowledge_video
    from app.services.creator_blocks import require_video

    video_id = row["id"]
    require_video(db, video_id)
    paragraph_subtitle(row)
    if row.get("transcript_check_status") == "mismatch":
        raise HTTPException(409, "字幕校验未通过，暂时无法生成分段概要。")
    if _is_non_knowledge_video(video_id, db=db):
        raise HTTPException(409, "该内容为非知识类，不生成分段概要。")
    if "paragraph" in safety_refusal.pending_for_video(db, video_id):
        raise HTTPException(409, {"code": "safety_refusal", "message": safety_refusal.SUPPORT_MESSAGE})


def source_of(row: dict[str, Any] | None) -> str | None:
    if not row:
        return None
    return "bilibili" if row.get("model_provider") == "bilibili-official" else "project"


def get_official_quick_summary(video_id: int, *, db=None, job_id: str | None = None) -> dict[str, Any] | None:
    if db is None:
        with get_db() as conn:
            return get_official_quick_summary(video_id, db=conn, job_id=job_id)
    row = db.execute(
        """
        SELECT * FROM summaries
        WHERE video_id=? AND summary_type='quick'
          AND ((is_official=1 AND publication_status='published')
               OR (source_job_id=? AND publication_status='candidate'))
        ORDER BY is_official DESC, id DESC LIMIT 1
        """,
        (video_id, job_id),
    ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["source"] = source_of(result)
    return result


def _coverage_of(row: dict[str, Any] | None) -> dict[str, Any]:
    try:
        parsed = json.loads((row or {}).get("content_json") or "{}")
    except (TypeError, ValueError):
        parsed = {}
    value = parsed.get("coverage") if isinstance(parsed, dict) else {}
    return value if isinstance(value, dict) else {}


def has_complete_project_outline(row: dict[str, Any] | None) -> bool:
    if not has_usable_outline(row):
        return False
    coverage = _coverage_of(row)
    try:
        return float(coverage["input_last_second"]) >= float(coverage["source_last_start_second"]) and float(coverage["output_last_second"]) >= float(coverage["required_tail_second"])
    except (KeyError, TypeError, ValueError):
        return False


def get_project_paragraph_supplement(video_id: int, *, db=None, job_id: str | None = None) -> dict[str, Any] | None:
    """读取独立保存的项目章节补充；它不替代已有 quick 总体摘要。"""
    if db is None:
        with get_db() as conn:
            return get_project_paragraph_supplement(video_id, db=conn, job_id=job_id)
    rows = db.execute(
        """
        SELECT * FROM summaries
        WHERE video_id=? AND summary_type IN ('paragraph_complete', 'paragraph')
          AND ((is_official=1 AND publication_status='published')
               OR (source_job_id=? AND publication_status='candidate'))
        ORDER BY is_official DESC, id DESC
        """,
        (video_id, job_id),
    )
    for row in rows:
        if has_complete_project_outline(row):
            return {**row, "source": source_of(row)}
    return None


def outline_of(row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """旧产物可能没有 JSON 或 JSON 损坏；读取应安全降级，绝不影响已有正文展示。"""
    raw = (row or {}).get("content_json")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    outline = parsed.get("outline") if isinstance(parsed, dict) else None
    return outline if isinstance(outline, list) else []


def has_usable_outline(row: dict[str, Any] | None) -> bool:
    """可用段落梗概的最小形状：每个大/小章节都有非负时间点和正文。"""
    outline = outline_of(row)
    if not outline:
        return False
    previous = -1
    for chapter in outline:
        if not isinstance(chapter, dict):
            return False
        timestamp = chapter.get("timestamp")
        parts = chapter.get("part_outline")
        if not isinstance(timestamp, (int, float)) or timestamp < 0 or not str(chapter.get("title") or "").strip():
            return False
        if timestamp < previous or not isinstance(parts, list) or not parts:
            return False
        previous = timestamp
        for part in parts:
            if not isinstance(part, dict):
                return False
            part_timestamp = part.get("timestamp")
            if not isinstance(part_timestamp, (int, float)) or part_timestamp < previous:
                return False
            if not str(part.get("content") or "").strip():
                return False
            previous = part_timestamp
    return True


def get_paragraph_summary_bundle(video_id: int, *, db=None, job_id: str | None = None) -> dict[str, Any]:
    """组合总体概要与可跳转章节，并明确各自来源。

    优先级是：quick 自带完整 outline（B站或早期项目产物）→ 独立项目补充。
    只有一个 quick 行、但它没有有效 outline，不能被误报为“段落总结已完成”。
    """
    if db is None:
        with get_db() as conn:
            return get_paragraph_summary_bundle(video_id, db=conn, job_id=job_id)
    overview = get_official_quick_summary(video_id, db=db, job_id=job_id)
    supplement = get_project_paragraph_supplement(video_id, db=db, job_id=job_id)
    outline_record = overview if source_of(overview) == "bilibili" and has_usable_outline(overview) else None
    if outline_record is None and source_of(overview) == "project" and has_complete_project_outline(overview):
        outline_record = overview
    if outline_record is None and supplement:
        outline_record = supplement
    return {
        "overview": overview,
        "overview_source": (overview or {}).get("source"),
        "outline": outline_of(outline_record),
        "outline_source": (outline_record or {}).get("source"),
        "outline_summary": outline_record,
        "has_outline": bool(outline_record),
    }


def _parse_generated_markdown(markdown: str) -> dict[str, Any]:
    """把 Markdown 的章节变成与 B 站 outline 同形的可跳转结构。

    时间点是确定性规则，不能只寄望前端正则或模型自觉遵守。
    """
    lines = str(markdown or "").splitlines()
    in_overview = False
    in_chapters = False
    overview: list[str] = []
    outline: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_timestamp = -1

    for raw_line in lines:
        line = raw_line.strip()
        if line == "## 概要":
            in_overview, in_chapters = True, False
            continue
        if line == "## 章节":
            in_overview, in_chapters = False, True
            continue
        if line.startswith("## "):
            in_overview, in_chapters = False, False
            continue
        if in_overview and line:
            overview.append(line)
            continue
        if not in_chapters or not line:
            continue

        if line.startswith("### "):
            body = line[4:].strip()
            timestamp = _seconds(body)
            if timestamp is None:
                raise ParagraphSummaryFormatError("每个大章节必须以 MM:SS 或 HH:MM:SS 时间戳开头")
            title = _TIME_RE.sub("", body, count=1).strip(" ：:-")
            if not title:
                raise ParagraphSummaryFormatError("大章节缺少标题")
            # 新生成的下一大章必须在上一章最后一个小节之后；父章与自己的
            # 第一个小节可同秒，但不能让后一章从上一章覆盖区间中间重新开始。
            if outline and timestamp <= last_timestamp:
                raise ParagraphSummaryFormatError(
                    f"下一大章起点 {_timestamp_text(timestamp)} 必须晚于上一章最后一个时间点 "
                    f"{_timestamp_text(last_timestamp)}，不能相同"
                )
            last_timestamp = timestamp
            current = {"title": title, "timestamp": timestamp, "part_outline": []}
            outline.append(current)
            continue

        if line.startswith(("- ", "* ")):
            if current is None:
                raise ParagraphSummaryFormatError("小章节必须归属在一个大章节下")
            body = line[2:].strip()
            timestamp = _seconds(body)
            if timestamp is None:
                raise ParagraphSummaryFormatError("每个小章节必须以 MM:SS 或 HH:MM:SS 时间戳开头")
            content = _TIME_RE.sub("", body, count=1).strip(" ：:-")
            if not content:
                raise ParagraphSummaryFormatError("小章节缺少内容")
            if timestamp < last_timestamp:
                raise ParagraphSummaryFormatError("章节时间戳必须按视频时间顺序排列")
            last_timestamp = timestamp
            current["part_outline"].append({"timestamp": timestamp, "content": content})

    if not outline or not all(section["part_outline"] for section in outline):
        raise ParagraphSummaryFormatError("需要至少一个含小章节的可点击章节结构")
    return {
        "source": "project-generated",
        "has_conclusion": True,
        "summary": "\n".join(overview).strip(),
        "outline": outline,
    }


async def ensure_project_paragraph_summary(
    video_id: int,
    *,
    metadata: dict[str, Any],
    transcript: str,
    subtitle_segments: list[dict[str, Any]] | None = None,
    created_by: int | None = None,
) -> dict[str, Any]:
    """同一进程内的双击共用一次生成；跨进程仍由正式槽位原子写入兜底。"""
    lock = _GENERATION_LOCKS.setdefault(video_id, asyncio.Lock())
    async with lock:
        try:
            with official_model_policy():
                return await _ensure_project_paragraph_summary(
                    video_id,
                    metadata=metadata,
                    transcript=transcript,
                    subtitle_segments=subtitle_segments,
                    created_by=created_by,
                )
        except LLMSafetyEmpty as refusal:
            safety_refusal.record(video_id, "paragraph", refusal)
            raise


async def _ensure_project_paragraph_summary(
    video_id: int,
    *,
    metadata: dict[str, Any],
    transcript: str,
    subtitle_segments: list[dict[str, Any]] | None = None,
    created_by: int | None = None,
) -> dict[str, Any]:
    """仅在没有可用章节时补生成一次；已有总体摘要永远不覆盖。"""
    from app.services.jobs import active_job_id

    job_id = active_job_id()
    existing = get_paragraph_summary_bundle(video_id, job_id=job_id)
    if existing["has_outline"]:
        return {"status": "existing", "paragraph_summary": existing, "paths": None}
    if not transcript.strip():
        raise ValueError("no_subtitle")

    # 与其余官方生成链相同：发现错配字幕时拒绝，而不是生成一个看似正常的错误结果。
    assert_stored_transcript_safe(video_id)
    with get_db() as db:
        formal = db.execute(
            """SELECT content_markdown FROM summaries
               WHERE video_id=? AND summary_type='formal' AND is_official=1
               ORDER BY id DESC LIMIT 1""",
            (video_id,),
        ).fetchone()
    timeline = timestamped_subtitle(transcript, subtitle_segments)
    prompt_args = {
        "title": str(metadata.get("title") or ""),
        "creator": str((metadata.get("owner") or {}).get("name") or ""),
        "description": str(metadata.get("desc") or ""),
        "formal_summary": str((formal or {}).get("content_markdown") or ""),
    }
    content, provider = await _generate_paragraph_outline(timeline, subtitle_segments, prompt_args, video_id)
    parsed = _parse_generated_markdown(content)
    _validate_outline_in_current_timeline(parsed, subtitle_segments, require_subtitle_start=True)
    parsed["coverage"] = _coverage_for(parsed, subtitle_segments)
    if not has_complete_project_outline({"content_json": json.dumps(parsed, ensure_ascii=False)}):
        raise ParagraphSummaryFormatError("段落梗概没有覆盖到字幕尾部")
    # 模型返回到落库之间，B站或另一请求可能已补齐完整章节；再检查一次，
    # 这样不会在已有完整段落梗概旁边再添一份项目版本。
    winner = get_paragraph_summary_bundle(video_id, job_id=job_id)
    if winner["has_outline"]:
        return {"status": "existing", "paragraph_summary": winner, "paths": None}
    # 没有总体摘要时，保留历史 quick 行为：一份项目产物同时提供概要和章节。
    # 若已有总体摘要（包括 JSON 损坏/outline 为空），章节必须独立写 paragraph，
    # 以免修改或伪装原始 quick。
    summary_type = "paragraph_complete" if winner["overview"] else "quick"
    inserted = save_summary_if_absent(
        video_id,
        summary_type,
        provider.name,
        provider.model,
        content,
        content_json=json.dumps(parsed, ensure_ascii=False),
        created_by=created_by,
        origin="project-generated",
        source_transcript_hash=transcript_content_hash(transcript),
    )
    if not inserted:
        # 另一个请求已写入相同的独立槽位；永远读赢家，不覆盖。
        winner = get_paragraph_summary_bundle(video_id, job_id=job_id)
        if winner["has_outline"]:
            return {"status": "existing", "paragraph_summary": winner, "paths": None}
        raise RuntimeError("段落总结写入未成功，且未找到可用章节")
    saved = get_paragraph_summary_bundle(video_id, job_id=job_id)
    if not saved["has_outline"]:
        raise RuntimeError("段落总结已写入但未读到可用章节")
    # 普通申请先发布正式分段并结算，再导出。候选阶段不能注册公开导出件。
    paths = export_paragraph_artifacts(saved["outline_summary"]) if job_id is None else None
    return {"status": "generated", "paragraph_summary": saved, "paths": paths}


def export_paragraph_artifacts(summary: dict[str, Any]) -> dict[str, str] | None:
    return write_html_artifact(
        summary["video_id"],
        "paragraph_summary_complete" if summary["summary_type"] != "quick" else "quick_summary",
        summary["content_markdown"],
        title="项目生成段落总结",
        model_provider=summary["model_provider"],
        model_name=summary["model_name"],
        prompt_template_id="quick_summary:v1",
        created_by=summary["created_by"],
    )


async def _generate_paragraph_outline(
    timeline: str, segments: list[dict[str, Any]] | None, prompt_args: dict[str, str], video_id: int,
) -> tuple[str, Any]:
    async def generate(
        source: str, chunk: list[dict[str, Any]] | None, *, bounded: bool, stage: str,
    ) -> tuple[str, Any]:
        prompt = build_paragraph_summary_prompt(transcript=source, **prompt_args)
        if bounded:
            prompt += "\n\n只梳理本段提供的连续字幕，保留原始全局时间点。"
        if stage == "paragraph_tail":
            prompt += "\n这段是前文未覆盖的尾段，请单独生成这里的章节，并覆盖本段结尾。"
        return await _generate_parseable_paragraph_summary(
            prompt, chunk, bounded=bounded, stage=stage, video_id=video_id,
        )

    async def fill(
        source: str, chunk: list[dict[str, Any]] | None, *, bounded: bool, allow_smaller: bool,
    ) -> tuple[str, Any]:
        try:
            return await generate(source, chunk, bounded=bounded, stage="paragraph")
        except _ParagraphTailMissing as exc:
            # 已通过结构校验的前文可以保留。补充材料从最后一个已通过的时间点之后开始。
            remaining = [
                row for row in chunk or []
                if (start := _segment_start(row)) is not None and int(start) > exc.output_last_second
            ]
            if not remaining:
                raise
            parsed = [exc.parsed]
            for tail_chunk in _timeline_chunks(remaining, _REDUCED_TIMELINE_CHAR_LIMIT):
                tail_text, provider = await generate(
                    timestamped_subtitle("", tail_chunk), tail_chunk, bounded=True, stage="paragraph_tail",
                )
                parsed.append(_parse_generated_markdown(tail_text))
            return _markdown_from_parsed_chunks(parsed), provider
        except (ParagraphSummaryFormatError, LLMContextLengthError):
            smaller = _timeline_chunks(chunk or [], _REDUCED_TIMELINE_CHAR_LIMIT) if allow_smaller else []
            if len(smaller) < 2:
                raise
            parsed = []
            for part in smaller:
                part_text, provider = await fill(
                    timestamped_subtitle("", part), part, bounded=True, allow_smaller=False,
                )
                parsed.append(_parse_generated_markdown(part_text))
            return _markdown_from_parsed_chunks(parsed), provider

    if segments:
        segments = [row for row in segments if timestamped_subtitle("", [row])]
    if len(timeline) <= _FULL_TIMELINE_CHAR_LIMIT or not segments:
        return await fill(timeline, segments, bounded=False, allow_smaller=True)
    parsed = []
    for chunk in _timeline_chunks(segments, _FULL_TIMELINE_CHAR_LIMIT):
        content, provider = await fill(timestamped_subtitle("", chunk), chunk, bounded=True, allow_smaller=True)
        parsed.append(_parse_generated_markdown(content))
    return _markdown_from_parsed_chunks(parsed), provider


async def _generate_parseable_paragraph_summary(
    prompt: str, subtitle_segments: list[dict[str, Any]] | None, *,
    bounded: bool = False, stage: str = "paragraph", video_id: int | None = None,
) -> tuple[str, Any]:
    """校验范围、时间顺序与尾段覆盖。只对章节格式向同一模型校正一次。"""
    def validate(content: str) -> None:
        parsed = _parse_generated_markdown(content)
        if bounded:
            starts = [start for row in subtitle_segments or [] if (start := _segment_start(row)) is not None]
            if starts and parsed["outline"][0]["timestamp"] < int(min(starts)):
                raise ParagraphSummaryFormatError("章节时间点早于当前字幕块的实际起点")
        _validate_outline_in_current_timeline(parsed, subtitle_segments, require_subtitle_start=True)
        coverage = _coverage_for(parsed, subtitle_segments)
        if coverage["output_last_second"] < coverage["required_tail_second"]:
            raise _ParagraphTailMissing(parsed, coverage)

    content, provider = await chat_completion(prompt, task="quick_summary")
    outcome = "failed"
    try:
        try:
            validate(content)
        except _ParagraphTailMissing:
            raise
        except ParagraphSummaryFormatError as error:
            repair_prompt = (
                f"{prompt}\n\n校验错误：{error}。\n"
                "请只修复下方原输出的章节结构，只使用当前字幕范围及已有事实。"
                "按播放顺序划分连续时间区间，每个小节不得早于所属大章或跨到下一章。"
                "重新输出完整 Markdown。\n\n原输出：\n"
                f"{content}"
            )
            with same_model_correction(provider):
                content, _ = await chat_completion(repair_prompt, task="quick_summary")
            validate(content)
            outcome = "l2_recovered"
        else:
            outcome = "first_pass"
        return content, provider
    finally:
        record_output_validation(stage, provider, outcome, video_id=video_id)
