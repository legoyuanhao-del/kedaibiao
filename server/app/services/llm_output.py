"""LLM 输出的公共机械处理层。

这里只负责解析和记录异常，不负责判断内容是否正确，也不负责拦截或降级业务结果。
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import DATA_DIR

logger = logging.getLogger(__name__)
BAD_OUTPUT_DIR = DATA_DIR / "reports" / "bad_llm_responses"
VALIDATION_EVENTS = DATA_DIR / "runtime" / "llm-output-validation.jsonl"


def record_output_validation(
    stage: str, provider: Any, outcome: str, *, video_id: int | None = None, job_id: str | None = None,
) -> None:
    """每个有输出的校验单元一行，只写状态与维度。"""
    try:
        event = json.dumps({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "stage": stage, "provider": getattr(provider, "name", None),
            "model": getattr(provider, "model", None), "outcome": outcome,
            "video_id": video_id, "job_id": job_id,
        }, ensure_ascii=False, separators=(",", ":"))
        VALIDATION_EVENTS.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(VALIDATION_EVENTS, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (event + "\n").encode())
        finally:
            os.close(fd)
    except (OSError, TypeError, ValueError):
        logger.warning("无法写入模型输出校验统计", exc_info=True)


@dataclass(frozen=True)
class OutputCheck:
    value: Any = None
    error: str | None = None
    cleaned: bool = False
    raw: str = ""


async def calibrate_structured_output(
    raw: str,
    provider: Any,
    *,
    prompt: str,
    stage: str,
    validate: Callable[[str], OutputCheck],
    request: Callable[[str], Awaitable[tuple[str, Any]]],
    instruction: str = "",
    on_retry: Callable[[str], None] | None = None,
    video_id: int | None = None,
    job_id: str | None = None,
) -> OutputCheck:
    """沿用调用处的硬校验，必要时只对同一模型做一次带反馈的校正。"""
    from app.services.llm import json_object_response, same_model_correction

    try:
        check = replace(validate(raw), raw=raw)
    except Exception:
        record_output_validation(stage, provider, "failed", video_id=video_id, job_id=job_id)
        raise
    outcome = "l1_recovered" if check.cleaned else "first_pass"
    if check.error is not None:
        outcome = "failed"
        try:
            if on_retry is not None:
                on_retry(check.error)
            correction = (
                f"{prompt}\n\n【服务端校验反馈】{check.error[:600]}\n"
                "请保持同一原始任务及事实范围，只返回合规的完整 JSON 对象。"
                f"{instruction}\n\n【上一轮原始输出】\n{raw}"
            )
            with json_object_response(), same_model_correction(provider):
                fixed, _ = await request(correction)
            check = replace(validate(fixed), raw=fixed)
            if check.error is None:
                outcome = "l2_recovered"
        finally:
            record_output_validation(stage, provider, outcome, video_id=video_id, job_id=job_id)
        return check
    record_output_validation(stage, provider, outcome, video_id=video_id, job_id=job_id)
    return check


def check_parsed_json(raw: str, parse: Callable[[str], Any]) -> OutputCheck:
    try:
        value = parse(raw)
    except ValueError as error:
        return OutputCheck(error=str(error))
    if not isinstance(value, dict):
        return OutputCheck(error="模型返回的不是 JSON 对象")
    return OutputCheck(value, cleaned=not raw_json_is_object(raw))


def raw_json_is_object(raw: str) -> bool:
    try:
        return isinstance(json.loads(raw), dict)
    except (TypeError, json.JSONDecodeError):
        return False


def archive_llm_output(raw: str | None, *, task: str = "unknown", reason: str = "") -> str | None:
    """保存坏输出或健全性异常的短档案；留档失败不影响主流程。"""
    text = str(raw or "")
    BAD_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safe_task = re.sub(r"[^\w\-]+", "_", task or "unknown")[:60]
    path = BAD_OUTPUT_DIR / f"bad_response-{safe_task}-{timestamp}.txt"
    payload = text[:12000]
    if reason:
        payload = f"reason: {reason}\n\nraw:\n{payload}"
    try:
        path.write_text(payload, encoding="utf-8")
        return str(path)
    except Exception as exc:
        logger.warning("无法保存 LLM 坏输出档案：%s", exc)
        return None


def _candidates(raw: str | None) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    cleaned = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"```\s*$", "", cleaned).strip()
    candidates: list[str] = [text]
    if cleaned != text:
        candidates.append(cleaned)

    starts = [(cleaned.find("{"), "}"), (cleaned.find("["), "]")]
    starts = [(pos, end_char) for pos, end_char in starts if pos >= 0]
    for start, end_char in sorted(starts, key=lambda item: item[0]):
        end = cleaned.rfind(end_char)
        if end > start:
            candidates.append(cleaned[start : end + 1])

    normalized = cleaned.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    if normalized != cleaned:
        candidates.append(normalized)

    expanded: list[str] = []
    for candidate in candidates:
        expanded.append(candidate)
        fixed = re.sub(r",(\s*[}\]])", r"\1", candidate)
        if fixed != candidate:
            expanded.append(fixed)
    return list(dict.fromkeys(expanded))


def _parse_once(raw: str | None) -> Any | None:
    for candidate in _candidates(raw):
        try:
            return json.loads(candidate)
        except (TypeError, json.JSONDecodeError):
            continue
    return None


def parse_llm_json_sync(
    raw: str | None,
    *,
    task: str | None = None,
    dump_on_fail: bool = True,
) -> dict[str, Any] | list[Any] | None:
    """同步解析入口：失败返回 None，并按要求留档，不抛异常。"""
    parsed = _parse_once(raw)
    if parsed is not None:
        return parsed
    if dump_on_fail:
        archive_llm_output(raw, task=task or "json_parse", reason="JSON 解析失败")
    return None


async def parse_llm_json(
    raw: str | None,
    *,
    retry_prompt: str | None = None,
    task: str | None = None,
    dump_on_fail: bool = True,
) -> dict[str, Any] | list[Any] | None:
    """异步解析入口；可选地调用一次原有模型修复链，仍失败才返回 None。"""
    parsed = _parse_once(raw)
    if parsed is not None:
        return parsed
    if retry_prompt:
        try:
            from app.services.llm import chat_completion

            fixed, _provider = await chat_completion(retry_prompt, task=task or "json_parse", temperature=0)
            parsed = _parse_once(fixed)
            if parsed is not None:
                return parsed
            raw = fixed
        except Exception as exc:
            logger.warning("LLM JSON 修复调用失败：%s", exc)
    if dump_on_fail:
        archive_llm_output(raw, task=task or "json_parse", reason="JSON 解析失败")
    return None


def check_free_text_sane(text: str | None, *, min_chars: int = 1) -> tuple[bool, str]:
    """返回自由文本是否具备最小可落库健全性，只给信号，不做处置。"""
    value = str(text or "").strip()
    if len(value) < max(0, int(min_chars)):
        return False, "文本为空或过短"
    try:
        from app.services.library import _is_rejection_content

        if _is_rejection_content(value):
            return False, "疑似模型拒答残留"
    except Exception as exc:
        logger.warning("自由文本拒答检查失败：%s", exc)
    if value.endswith(("…", "...", "：", ":")):
        return False, "文本疑似被截断"
    return True, "正常"
