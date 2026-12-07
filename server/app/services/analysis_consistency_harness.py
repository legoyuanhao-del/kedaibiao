from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.services.llm import chat_completion
from app.services.llm_output import calibrate_structured_output, check_parsed_json, parse_llm_json_sync
from app.services.prompts import build_analysis_consistency_audit_prompt, get_system_prompt_temperature
from app.services.transcript_consistency_harness import first_three_minutes
from app.services.transcript_guard import transcript_content_hash


VERDICT_NORMAL = "正常"
VERDICT_MISMATCH = "疑似跑题"
VERDICT_UNCERTAIN = "无法确定"
DEFAULT_CONFIDENCE_THRESHOLD = 0.8

Reviewer = Callable[[str, str], Awaitable[tuple[str, Any]]]


def parse_analysis_review_result(raw: str) -> dict[str, Any]:
    data = parse_llm_json_sync(raw, task="analysis_consistency_review")
    if data is None:
        raise json.JSONDecodeError("模型返回的 JSON 无法解析", str(raw or ""), 0)
    if not isinstance(data, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    verdict = str(data.get("verdict") or "").strip()
    aliases = {
        "匹配": VERDICT_NORMAL,
        "一致": VERDICT_NORMAL,
        "错配": VERDICT_MISMATCH,
        "疑似错配": VERDICT_MISMATCH,
        "不匹配": VERDICT_MISMATCH,
        "跑题": VERDICT_MISMATCH,
        "偏题": VERDICT_MISMATCH,
        "不确定": VERDICT_UNCERTAIN,
    }
    verdict = aliases.get(verdict, verdict)
    if verdict not in {VERDICT_NORMAL, VERDICT_MISMATCH, VERDICT_UNCERTAIN}:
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


def analysis_target(video: dict[str, Any]) -> dict[str, str]:
    analysis_text = str(video.get("analysis_text") or "").strip()
    if analysis_text:
        return {"kind": "analysis", "text": analysis_text}
    return {"kind": "summary", "text": str(video.get("summary") or "").strip()}


def build_analysis_review_stages(video: dict[str, Any]) -> list[dict[str, str]]:
    stages: list[dict[str, str]] = []
    target = analysis_target(video)
    transcript = str(video.get("transcript") or "").strip()
    current_hash = str(video.get("transcript_hash") or "").strip() or transcript_content_hash(transcript)
    summary = str(video.get("summary") or "").strip()
    summary_source_hash = str(video.get("summary_source_transcript_hash") or "").strip()

    # 检类型化分析时，A 层可用“同源标准总结”；检总结本身时禁用 A 层，避免自证。
    if target["kind"] == "analysis" and summary and summary_source_hash and summary_source_hash == current_hash:
        stages.append({"stage": "A", "source": "同源标准总结", "material": summary})

    first_three, first_three_source = first_three_minutes(video.get("segments_json"), transcript)
    if first_three:
        stages.append({"stage": "B", "source": first_three_source, "material": first_three})
    if transcript:
        stages.append({"stage": "C", "source": "完整字幕", "material": transcript})
    return stages


async def _default_reviewer(prompt: str, _stage: str) -> tuple[str, Any]:
    temperature = get_system_prompt_temperature("analysis_consistency_audit", 0)
    return await chat_completion(prompt, task="analysis_consistency", temperature=temperature)


async def review_analysis_hierarchically(
    video: dict[str, Any],
    *,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    reviewer: Reviewer | None = None,
) -> dict[str, Any]:
    reviewer = reviewer or _default_reviewer
    stages = build_analysis_review_stages(video)
    target = analysis_target(video)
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
        prompt = build_analysis_consistency_audit_prompt(
            str(video.get("title") or ""),
            str(video.get("description") or ""),
            f"{stage['stage']} · {stage['source']}",
            stage["material"],
            target["text"],
        )
        try:
            raw, provider = await reviewer(prompt, stage["stage"])
            async def repair(text: str) -> tuple[str, Any]:
                nonlocal correction_calls
                correction_calls += 1
                return await reviewer(text, stage["stage"])

            checked = await calibrate_structured_output(
                raw, provider, prompt=prompt, stage="analysis_consistency",
                validate=lambda text: check_parsed_json(text, parse_analysis_review_result),
                request=repair, video_id=video.get("id"),
            )
            if checked.error is not None:
                raise ValueError(checked.error)
            parsed = checked.value
            attempt = {
                **parsed,
                "stage": stage["stage"],
                "source": stage["source"],
                "provider": getattr(provider, "name", None) if provider is not None else None,
                "model": getattr(provider, "model", None) if provider is not None else None,
            }
        except Exception as exc:
            attempt = {
                "stage": stage["stage"],
                "source": stage["source"],
                "verdict": VERDICT_UNCERTAIN,
                "confidence": 0.0,
                "reason": f"复核失败：{str(exc)[:60]}",
                "evidence": "",
                "provider": None,
                "model": None,
            }
        attempts.append(attempt)

        verdict = attempt["verdict"]
        confidence = float(attempt["confidence"])
        can_stop = verdict == VERDICT_NORMAL or (verdict == VERDICT_MISMATCH and stage["stage"] == "C")
        if can_stop and confidence >= confidence_threshold:
            final = {
                "verdict": verdict,
                "confidence": confidence,
                "reason": attempt["reason"],
                "evidence": attempt["evidence"],
                "stopped_at": stage["stage"],
            }
            break

    return {
        **final,
        "attempts": attempts,
        "available_stages": [stage["stage"] for stage in stages],
        "target_kind": target["kind"],
        "target_length": len(target["text"]),
        "llm_calls": len(attempts) + correction_calls,
    }


def review_payload_to_json(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, indent=2)
