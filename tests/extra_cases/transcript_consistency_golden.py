#!/usr/bin/env python3
"""字幕归属 Harness golden set：固定已知正常/错配/G0 血缘案例。

本脚本默认不调用真实模型，只验证机械规则、分层证据选择和停止规则。
它的目标是防止以后改词表、prompt 或 A/B/C 流程时，把已知边界改坏。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

_CWD = Path.cwd()
if (_CWD / "app").exists() and (_CWD.parent / "data" / "app.db").exists():
    _PROJECT_ROOT = _CWD.parent
    sys.path.insert(0, str(_CWD))
else:
    _PROJECT_ROOT = _CWD
    sys.path.insert(0, str(_CWD / "server"))

from app.services.transcript_consistency_harness import (  # noqa: E402
    VERDICT_MISMATCH,
    VERDICT_NORMAL,
    VERDICT_UNCERTAIN,
    review_video_hierarchically,
)
from app.services.transcript_guard import (  # noqa: E402
    CHECK_MISMATCH,
    CHECK_OK,
    CHECK_WARNING,
    check_transcript_match,
    transcript_content_hash,
)


def _provider() -> Any:
    return type("Provider", (), {"name": "golden-mock", "model": "golden"})()


def _reviewer(sequence: dict[str, tuple[str, float]]):
    async def reviewer(_prompt: str, stage: str) -> tuple[str, Any]:
        verdict, confidence = sequence.get(stage, (VERDICT_UNCERTAIN, 0.5))
        payload = {
            "verdict": verdict,
            "confidence": confidence,
            "reason": f"{stage}层golden",
            "evidence": "golden证据",
        }
        return json.dumps(payload, ensure_ascii=False), _provider()

    return reviewer


def _mechanical_cases() -> list[str]:
    failures: list[str] = []
    cases = [
        (
            "明显跨主题错配",
            {
                "title": "洞悉大国外交，世界需要新的外交枢纽？",
                "description": "中美、外交、国际关系",
                "part_title": "",
            },
            "米粉 火锅 菜市场 厨师 好吃 味道 豆豉 糍粑 烧烤 小吃",
            CHECK_MISMATCH,
        ),
        (
            "同主题字面命中",
            {"title": "人工智能模型如何改变编程", "description": "", "part_title": ""},
            "人工智能 模型 编程 算法 数据 大模型 软件 开发",
            CHECK_OK,
        ),
        (
            "抽象标题保守 warning",
            {"title": "这件事终于有答案了", "description": "", "part_title": ""},
            "国际关系 外交 谈判 峰会 中美 政府 战争",
            CHECK_WARNING,
        ),
    ]
    for name, metadata, transcript, expected in cases:
        actual = check_transcript_match(metadata, transcript).get("status")
        if actual != expected:
            failures.append(f"{name}：预期 {expected}，实际 {actual}")
    return failures


async def _hierarchy_cases() -> list[str]:
    failures: list[str] = []
    transcript = "人工智能 模型 编程 算法 数据 大模型 软件 开发"
    transcript_hash = transcript_content_hash(transcript)
    base = {
        "title": "人工智能模型如何改变编程",
        "description": "",
        "segments_json": json.dumps([{"start": 0, "text": "人工智能 模型 编程"}], ensure_ascii=False),
        "transcript": transcript,
        "transcript_hash": transcript_hash,
    }

    cases = [
        (
            "平台总结血缘一致，A层可停",
            {
                **base,
                "quick_summary": "本视频讨论人工智能模型与编程。",
                "quick_summary_provider": "local-llm",
                "quick_summary_source_transcript_hash": transcript_hash,
            },
            {"A": (VERDICT_NORMAL, 0.92)},
            "A",
            ["A", "B", "C"],
        ),
        (
            "B站官方总结不得进入A层",
            {
                **base,
                "quick_summary": "本视频讨论人工智能模型与编程。",
                "quick_summary_provider": "bilibili-official",
                "quick_summary_source_transcript_hash": "",
            },
            {"B": (VERDICT_NORMAL, 0.92)},
            "B",
            ["B", "C"],
        ),
        (
            "平台总结血缘过期不得进入A层",
            {
                **base,
                "quick_summary": "本视频讨论人工智能模型与编程。",
                "quick_summary_provider": "local-llm",
                "quick_summary_source_transcript_hash": "stale",
            },
            {"B": (VERDICT_NORMAL, 0.92)},
            "B",
            ["B", "C"],
        ),
        (
            "疑似错配必须C层全文确认",
            {
                **base,
                "quick_summary": "本视频讨论人工智能模型与编程。",
                "quick_summary_provider": "local-llm",
                "quick_summary_source_transcript_hash": transcript_hash,
            },
            {
                "A": (VERDICT_MISMATCH, 0.95),
                "B": (VERDICT_MISMATCH, 0.95),
                "C": (VERDICT_MISMATCH, 0.95),
            },
            "C",
            ["A", "B", "C"],
        ),
    ]
    for name, video, sequence, expected_stop, expected_stages in cases:
        result = await review_video_hierarchically(video, reviewer=_reviewer(sequence))
        actual_stop = result.get("stopped_at")
        actual_stages = result.get("available_stages") or []
        if actual_stop != expected_stop:
            failures.append(f"{name}：预期停在 {expected_stop}，实际 {actual_stop}")
        if actual_stages != expected_stages:
            failures.append(f"{name}：预期层级 {expected_stages}，实际 {actual_stages}")
    return failures


async def main() -> int:
    failures = _mechanical_cases()
    failures.extend(await _hierarchy_cases())
    if failures:
        print("字幕归属 golden set FAIL")
        for item in failures:
            print(f"- {item}")
        return 1
    print("字幕归属 golden set PASS：机械错配/正常/warning、A层血缘、C层错配确认均符合预期")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
