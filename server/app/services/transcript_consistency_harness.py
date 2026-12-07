from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.services.llm import chat_completion
from app.services.llm_output import calibrate_structured_output, check_parsed_json, parse_llm_json_sync
from app.services.prompts import (
    build_transcript_consistency_audit_prompt,
    get_system_prompt_temperature,
)
from app.services.transcript_guard import transcript_content_hash


VERDICT_NORMAL = "正常"
VERDICT_MISMATCH = "疑似错配"
VERDICT_UNCERTAIN = "无法确定"
ALLOWED_VERDICTS = {VERDICT_NORMAL, VERDICT_MISMATCH, VERDICT_UNCERTAIN}
DEFAULT_CONFIDENCE_THRESHOLD = 0.8

Reviewer = Callable[[str, str], Awaitable[tuple[str, Any]]]


def parse_review_result(raw: str) -> dict[str, Any]:
    data = parse_llm_json_sync(raw, task="transcript_consistency_review")
    if data is None:
        raise json.JSONDecodeError("模型返回的 JSON 无法解析", str(raw or ""), 0)
    if not isinstance(data, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    verdict = str(data.get("verdict") or "").strip()
    aliases = {
        "匹配": VERDICT_NORMAL,
        "一致": VERDICT_NORMAL,
        "错配": VERDICT_MISMATCH,
        "不匹配": VERDICT_MISMATCH,
        "不确定": VERDICT_UNCERTAIN,
    }
    verdict = aliases.get(verdict, verdict)
    if verdict not in ALLOWED_VERDICTS:
        raise ValueError(f"模型 verdict 不合法：{verdict or '空'}")
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "verdict": verdict,
        "confidence": max(0.0, min(1.0, confidence)),
        "reason": str(data.get("reason") or "").strip()[:60],
        "evidence": str(data.get("evidence") or "").strip()[:100],
    }


def first_three_minutes(segments_json: str | None, transcript: str) -> tuple[str, str]:
    try:
        segments = json.loads(segments_json or "[]")
    except json.JSONDecodeError:
        segments = []
    selected: list[str] = []
    if isinstance(segments, list):
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            try:
                start = float(segment.get("start", segment.get("from", segment.get("from_sec", 0))) or 0)
            except (TypeError, ValueError):
                start = 0
            if start > 180:
                continue
            content = str(segment.get("text") or segment.get("content") or "").strip()
            if content:
                selected.append(content)
    if selected:
        return "\n".join(selected), "字幕 0-3 分钟（按时间戳）"
    # 旧字幕没有时间戳时保守估算，只用于 B 层；C 层仍会读取完整原文。
    estimated = str(transcript or "").strip()[:3000]
    return estimated, "字幕开头约 3 分钟（无时间戳，按前 3000 字估算）"


def build_review_stages(video: dict[str, Any]) -> list[dict[str, str]]:
    stages: list[dict[str, str]] = []
    quick_summary = str(video.get("quick_summary") or "").strip()
    provider = str(video.get("quick_summary_provider") or "").strip()
    source_hash = str(video.get("quick_summary_source_transcript_hash") or "").strip()
    current_hash = str(video.get("transcript_hash") or "").strip() or transcript_content_hash(video.get("transcript") or "")
    # A 层只能使用“由当前这份字幕派生”的平台段落总结。
    # B 站官方总结来自视频本身，不证明抓到的字幕归属正确；旧总结无哈希也不做 A 层证据。
    if quick_summary and provider != "bilibili-official" and source_hash and source_hash == current_hash:
        stages.append({"stage": "A", "source": "平台段落总结（当前字幕派生）", "material": quick_summary})

    transcript = str(video.get("transcript") or "").strip()
    first_three, first_three_source = first_three_minutes(video.get("segments_json"), transcript)
    if first_three:
        stages.append({"stage": "B", "source": first_three_source, "material": first_three})
    if transcript:
        stages.append({"stage": "C", "source": "完整字幕", "material": transcript})
    return stages


async def _default_reviewer(prompt: str, _stage: str) -> tuple[str, Any]:
    temperature = get_system_prompt_temperature("transcript_consistency_audit", 0)
    return await chat_completion(prompt, task="transcript_consistency", temperature=temperature)


async def review_video_hierarchically(
    video: dict[str, Any],
    *,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    reviewer: Reviewer | None = None,
) -> dict[str, Any]:
    reviewer = reviewer or _default_reviewer
    stages = build_review_stages(video)
    attempts: list[dict[str, Any]] = []
    correction_calls = 0
    final = {
        "verdict": VERDICT_UNCERTAIN,
        "confidence": 0.0,
        "reason": "A/B/C 均未得到足够明确的判断",
        "evidence": "",
        "stopped_at": None,
    }

    for stage in stages:
        prompt = build_transcript_consistency_audit_prompt(
            str(video.get("title") or ""),
            str(video.get("description") or ""),
            f"{stage['stage']} · {stage['source']}",
            stage["material"],
        )
        try:
            raw, provider = await reviewer(prompt, stage["stage"])
            async def repair(text: str) -> tuple[str, Any]:
                nonlocal correction_calls
                correction_calls += 1
                return await reviewer(text, stage["stage"])

            checked = await calibrate_structured_output(
                raw, provider, prompt=prompt, stage="transcript_consistency",
                validate=lambda text: check_parsed_json(text, parse_review_result),
                request=repair, video_id=video.get("id"),
            )
            if checked.error is not None:
                raise ValueError(checked.error)
            parsed = checked.value
            attempt = {
                "stage": stage["stage"],
                "source": stage["source"],
                "material_chars": len(stage["material"]),
                **parsed,
                "provider": getattr(provider, "name", "unknown"),
                "model": getattr(provider, "model", "unknown"),
            }
        except Exception as exc:
            attempt = {
                "stage": stage["stage"],
                "source": stage["source"],
                "material_chars": len(stage["material"]),
                "verdict": VERDICT_UNCERTAIN,
                "confidence": 0.0,
                "reason": f"模型调用或解析失败：{exc}",
                "evidence": "",
                "provider": "",
                "model": "",
            }
        attempts.append(attempt)

        # A/B 足以提前确认“正常”，但错配必须由 C 全文确认：摘要可能压缩语境，
        # 前三分钟可能只在铺背景，抽象标题也可能省略真正讨论对象。
        verdict_can_stop = (
            attempt["verdict"] == VERDICT_NORMAL
            or (
                attempt["verdict"] == VERDICT_MISMATCH
                and stage["stage"] == "C"
            )
        )
        is_decisive = verdict_can_stop and float(attempt["confidence"]) >= confidence_threshold
        if is_decisive:
            final = {
                "verdict": attempt["verdict"],
                "confidence": attempt["confidence"],
                "reason": attempt["reason"],
                "evidence": attempt["evidence"],
                "stopped_at": stage["stage"],
            }
            break

        final = {
            "verdict": VERDICT_UNCERTAIN,
            "confidence": attempt["confidence"],
            "reason": attempt["reason"] or "该层证据不足",
            "evidence": attempt["evidence"],
            "stopped_at": stage["stage"],
        }

    return {
        **final,
        "attempts": attempts,
        "llm_calls": len(attempts) + correction_calls,
        "available_stages": [stage["stage"] for stage in stages],
    }
