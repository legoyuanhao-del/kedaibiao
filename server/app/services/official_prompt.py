from __future__ import annotations

import json
import re
from typing import Any, Callable

from app.services.article_format import strip_leading_article_title
from app.services.llm import chat_completion, json_object_response
from app.services.llm_output import parse_llm_json_sync
from app.services.prompts import VIDEO_TYPES, build_analysis_prompt


OFFICIAL_PROMPT_RESEARCH = """你是“视频分析原型设计器”。请先研究视频本身，再为这个视频设计一套专属的中文分析框架。

目标不是复述字幕，而是识别：这个视频最值得用什么分析原型、哪些结构最能保留其论证价值、哪些证据和前提必须被单独检查。框架要达到可直接交给另一个模型执行的程度。

请只输出合法 JSON，不要 Markdown 代码块，也不要补充说明：
{{
  "video_type": "只能从给定类型中选一个",
  "name": "清晰、消歧的专属分析名称，8-20个汉字",
  "reason": "为什么这个原型适合本视频，1-3句话",
  "prompt": "完整可执行的分析框架，必须规定输出结构、证据规则、事实与观点区分、禁止编造；使用 Markdown ## 作为顶层小节"
}}

可选类型：{video_types}

视频标题：{title}
UP主：{creator}
简介：{description}

字幕：
{transcript}
"""


def _parse_json_object(raw: str) -> dict[str, Any]:
    parsed = parse_llm_json_sync(raw, task="official_prompt")
    if parsed is None:
        raise ValueError("第一遍没有返回可解析的 JSON")
    if not isinstance(parsed, dict):
        raise ValueError("第一遍返回的不是 JSON 对象")
    return parsed


async def generate_official_prompt_and_analysis(
    metadata: dict[str, Any],
    transcript: str,
    progress: Callable[[str, str, int], None] | None = None,
) -> dict[str, Any]:
    """两遍反刍：先为单个视频研究专属 prompt，再执行该 prompt。"""

    if progress:
        progress("prompt_research", "第一遍：研究视频并设计专属 Prompt", 20)
    research_prompt = OFFICIAL_PROMPT_RESEARCH.format(
        video_types="、".join(VIDEO_TYPES),
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        transcript=transcript[:30000],
    )
    with json_object_response():
        raw_research, research_provider = await chat_completion(
            research_prompt, task="deep_analysis", temperature=0.2
        )
    design = _parse_json_object(raw_research)
    video_type = str(design.get("video_type") or "").strip()
    if video_type not in VIDEO_TYPES:
        video_type = "通用类型"
    name = re.sub(r"[\r\n\t]+", " ", str(design.get("name") or "").strip())[:40]
    if not name:
        name = f"{video_type}专属分析"
    framework = str(design.get("prompt") or "").strip()
    if len(framework) < 120:
        raise ValueError("第一遍生成的专属 Prompt 过短，未达到可执行要求")

    if progress:
        progress("analysis_generation", f"第二遍：执行「{name}」", 58)
    analysis_prompt = build_analysis_prompt(
        video_type=video_type,
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        transcript=transcript[:30000],
        framework=framework,
    )
    analysis, analysis_provider = await chat_completion(
        analysis_prompt, task="deep_analysis", temperature=0.2
    )
    analysis = strip_leading_article_title(analysis or "").strip("\r\n")
    if len(analysis.strip()) < 120:
        raise ValueError("第二遍生成的官方分析过短，未写入官方槽位")
    return {
        "video_type": video_type,
        "name": name,
        "reason": str(design.get("reason") or "").strip(),
        "prompt": framework,
        "analysis": analysis,
        "research_provider": research_provider,
        "analysis_provider": analysis_provider,
    }
