from __future__ import annotations

import asyncio
import contextvars
import hashlib
import math
import io
import json
import logging
import os
import re
import secrets
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.core.config import CONFIG_DIR, LIBRARY_DIR, ROOT_DIR, load_llm_config
from app.services import safety_refusal
from ..services import subject_correction_notes

EXTENSION_DIR = ROOT_DIR / "extension"
STRUCTURING_WALL_TIMEOUT_SECONDS = 240
# 2B / 2C 均为独立的小批次。上限既避免把第三方模型服务瞬间打满，也把原先 7 分钟的
# 串行等待缩短为多个批次并行的最长路径；可按服务商额度在部署环境中再调。
STRUCTURING_MAX_CONCURRENCY = 3
# C9：结构化批次内重试——批次 LLM 调用失败（空响应/截断/瞬时失败）自动重试并可选换 model，
# 重试耗尽才记 failed/partial 并显式告警（各次尝试的 model + 失败原因写入 metric/warnings）。
STRUCTURING_BATCH_MAX_ATTEMPTS = 3
# 退避与 llm._retry_delay 同口径：2s → 4s → 6s → 封顶 8s
_STRUCTURING_BATCH_BACKOFF = lambda attempt: min(2.0 * attempt, 8.0)


# =====================================================================
# C10：关键人物节写后机械校验（语义定义锁定，见 task-c10-key-person-mechanical-check.md）
#   1) 「应有该节」= 该视频正式标准总结中「人名+表述动词」共现 ≥ 2 次；
#   2) 「有该节」= 文章顶层/次层标题命中 /关键人物/；
#   3) 应有却无 → key_people_missing=True 写 provenance + job warnings；
#      默认只告警不自动重跑；重跑开关（环境变量，默认关）开启时换 fallback 模型重写一次。
# =====================================================================
# 人名模式：2-4 个汉字后紧邻表述动词（任务书锁定正则，不得自行改写）
KEY_PEOPLE_NAME_VERB_ZH = r"[\u4e00-\u9fa5]{2,4}(?:指出|认为|表示|强调|宣布|提出|声称|主张|判断)"
# 英文大写专名后接同样动词（指出/认为/表示/强调/宣布/提出/声称/主张/判断 的英文对应）
_KEY_PEOPLE_VERB_EN = (
    r"pointed out|noted|believes?|argues?|thought|said|says|expressed|"
    r"stresses?|emphasiz(?:ed|es)|announced|proposed|suggested|claims?|"
    r"maintained|judged|assessed"
)
KEY_PEOPLE_NAME_VERB_EN = rf"[A-Z][A-Za-z]{{2,40}}\s+(?:{_KEY_PEOPLE_VERB_EN})\b"
# 关键人物节标题（顶层/次层）：标题行命中 /关键人物/
KEY_PEOPLE_SECTION_RE = r"(?m)^\s*#{1,2}\s+[^\n]*关键人物"
# 应有该节的最小「人名+表述动词」共现次数（任务书锁定阈值）
KEY_PEOPLE_MIN_CO_OCCURRENCES = 2
# 可配置重跑：默认关（避免成本）；开启时换 fallback 模型重写整篇一次，仍缺则告警不再循环
# 运行时读环境变量（BLIH_KEY_PEOPLE_RERUN=1），可在同一进程内开关
KEY_PEOPLE_RERUN_ENABLED = os.environ.get("BLIH_KEY_PEOPLE_RERUN", "0") == "1"


def _key_people_rerun_enabled() -> bool:
    """C10：重跑开关（运行时读取，默认关）。"""
    return os.environ.get("BLIH_KEY_PEOPLE_RERUN", "0") == "1"


# C10：provenance 幂等补列（不动 database.py 地基，写法校验时按需调用）
def _ensure_provenance_columns() -> None:
    with get_db() as db:
        existing = {str(row.get("name") or "") for row in db.execute("PRAGMA table_info(analysis_provenance)")}
        if "key_people_missing" not in existing:
            db.execute("ALTER TABLE analysis_provenance ADD COLUMN key_people_missing INTEGER")


def _key_people_co_occurrences(text: str) -> int:
    """C10：人名+表述动词共现次数（中文模式 + 英文大写专名模式，去重计次）。"""
    zh = len(re.findall(KEY_PEOPLE_NAME_VERB_ZH, text))
    en = len(re.findall(KEY_PEOPLE_NAME_VERB_EN, text))
    return zh + en


def _key_people_section_present(article_md: str) -> bool:
    """C10：文章顶层/次层标题是否命中 /关键人物/。"""
    return bool(re.search(KEY_PEOPLE_SECTION_RE, article_md or ""))


def _key_people_check(video_id: int, article_md: str, job_id: str | None = None) -> dict[str, Any]:
    """C10：写后机械校验。返回 {should_have, has_section, co_occurrences, missing}。

    应有该节（总结含 ≥2 人名+动词共现）却无该节 → missing=True，并写 job 报告 warnings
    （默认只告警；重跑由调用方按 KEY_PEOPLE_RERUN_ENABLED 决定）。
    """
    detail = {"should_have": False, "has_section": False, "co_occurrences": 0, "missing": False}
    summary = _latest_summary(video_id, "formal")
    summary_text = ""
    if summary:
        summary_text = str(summary.get("content_markdown") or "")
        if not summary_text.strip():
            try:
                cj = json.loads(summary.get("content_json") or "{}")
                if isinstance(cj, dict):
                    fields = cj.get("标准总结") or {}
                    if isinstance(fields, dict):
                        summary_text = "\n".join(str(v) for v in fields.values() if str(v).strip())
            except (TypeError, json.JSONDecodeError):
                pass
    detail["co_occurrences"] = _key_people_co_occurrences(summary_text)
    detail["should_have"] = detail["co_occurrences"] >= KEY_PEOPLE_MIN_CO_OCCURRENCES
    detail["has_section"] = _key_people_section_present(article_md)
    detail["missing"] = detail["should_have"] and not detail["has_section"]
    if detail["missing"]:
        warn = (
            f"C10：该视频正式标准总结含 {detail['co_occurrences']} 处「人名+表述动词」共现"
            f"（阈值 {KEY_PEOPLE_MIN_CO_OCCURRENCES}），但文章缺少「关键人物」节"
            f"（顶层/次层标题未命中 /关键人物/）——模型跟随失败。"
        )
        logger.warning("C10 key_people_missing: video_id=%s detail=%s", video_id, detail)
        if job_id:
            append_job_log(job_id, warn)
    return detail


# =====================================================================
# C8 · 写作后多轮拆分：② 机械轮 + ③ 检核补全轮
# ---------------------------------------------------------------------
# ② 机械轮（代码，不调 LLM）：正则抽取关键数字/具名人物 + 检出文章缺失项，
#    只做“找出缺什么”，不做“补写”（补写是语义，归③）。
# ③ 检核补全轮（LLM）：把②检出的缺失 + 自己的理解，补进正文（只补字幕里有的事实）。
# =====================================================================

_KEY_NUMBER_RE = re.compile(
    r"\d+(?:\.\d+)?(?:万亿|亿|万|千|百)?(?:人|名|元|美元|欧元|吨|公里|千米|米|年|岁|%|％|倍|架|艘|辆|枚|个|次|天|小时)"
)


def _extract_key_numbers(text: str) -> list[str]:
    """②：正则抽取带单位的关键数字（去重、保序、截断上限）。"""
    seen: list[str] = []
    for m in _KEY_NUMBER_RE.finditer(text or ""):
        s = m.group(0)
        if s not in seen:
            seen.append(s)
        if len(seen) >= 40:
            break
    return seen


def _extract_key_people(text: str) -> list[str]:
    """②：正则抽取「人名+表述动词」共现的具名人物（复用 C10 判据，去重保序）。"""
    seen: list[str] = []
    for m in re.finditer(KEY_PEOPLE_NAME_VERB_ZH, text or ""):
        name = m.group(0)
        # 去掉末尾的表述动词，只留人名段
        head = re.sub(r"(?:指出|认为|表示|强调|宣布|提出|声称|主张|判断)$", "", name)
        if head and head not in seen:
            seen.append(head)
        if len(seen) >= 20:
            break
    return seen


def _mechanical_refine(
    analysis: str,
    transcript: str,
    job_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """② 机械轮：关键信息缺失检测。

    返回 (analysis, missing_info)。missing_info 是给③的“线索”，只标候选，不判定补不补。
    """
    nums = _extract_key_numbers(transcript)
    people = _extract_key_people(transcript)
    missing_nums = [n for n in nums if n not in analysis]
    missing_people = [p for p in people if p not in analysis]
    missing_info = {
        "missing_numbers": missing_nums[:20],
        "missing_people": missing_people[:10],
        "candidate_numbers": nums[:30],
        "candidate_people": people[:15],
    }
    if (missing_nums or missing_people) and job_id:
        append_job_log(
            job_id,
            f"C8②机械轮：检出可能缺失——数字 {len(missing_nums)} 个、人物 {len(missing_people)} 个（交③判定）",
        )
    return analysis, missing_info


_CHECK_SUPPLEMENT_PROMPT = (
    "你收到一篇已经写好的视频分析文章，以及视频的字幕原文。\n"
    "任务：只做「补充」，不做任何删减、改写、总结或重排。\n"
    "输出的文章 = 原文逐字保留 + 你在缺失处插入的补充内容。\n\n"
    "只补这三类（且必须是字幕里明确有的，不编造、不推测、不补背景）：\n"
    "1. 关键数字：规模、人数、金额、比例、时间跨度、产量等带单位的硬数字；\n"
    "2. 具名人物：谁、做了什么、起了什么作用；\n"
    "3. 因果与对比：明确的前因后果、前后对比；\n"
    "4. 意义与主题：作者明确点出的意义、精神主题或长期影响；\n"
    "5. 案例与限定条件：长视频的多组案例、关键限定条件、作者澄清的误解（不得只留一个代表）。\n\n"
    "补充时的结构提示（重要，但不要做成硬表格/硬条目）：\n"
    "- 若字幕里多个对象在同一维度有数字（如双方伤亡、各行业涨跌、多标的估值），用自然的并列或对比句式呈现，\n"
    "  让这些数字形成可横向比较的关系（例如“甲方伤亡 X 万，乙方伤亡 Y 万”“A 行业利润 +a%，B 行业 +b%”）；\n"
    "- 若多个具名人物各自做了不同的事，用自然的并列句式（“谁做了什么”）；\n"
    "- 这些只是让信息可被识别为并列/对比关系，仍要保持自然叙述，不要写成列表或“一行一条”。\n\n"
    "规则：\n"
    "- 把补的内容自然融入原文相应章节，不要另开一个大杂烩章节；\n"
    "- 不得删掉原文的任何段落、句子、数字或判断；不得改写、总结、重排；\n"
    "- 不改变文章原有的章节结构、判断与措辞；\n"
    "- 不要写“模型补充”这类标注，你补的就是字幕事实；\n"
    "- 如果文章已经完整，逐字原样返回原文，一个字都不要改。\n\n"
    "以下是机器预检到的可能缺失线索（仅参考，以你自己的判断为准）：\n"
    "可能缺的数字：{missing_numbers}\n"
    "可能缺的人物：{missing_people}\n\n"
    "【文章】\n{article}\n\n"
    "【字幕】\n{transcript}\n\n"
    "直接输出补全后的完整文章（Markdown），不要输出任何解释。"
)


async def _check_and_supplement(
    analysis: str,
    missing_info: dict[str, Any],
    transcript: str,
    job_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """③ 检核补全轮（LLM）：把②检出的缺失 + 自己的理解，补进正文。

    只补字幕里有的事实；模型判断“已完整”时原样返回（不强制改）。
    """
    missing_numbers = missing_info.get("missing_numbers") or []
    missing_people = missing_info.get("missing_people") or []
    # ③ 每次都跑：②只提供正则线索（数字/人物），因果/意义/案例/找错只能靠 LLM 判定；
    # 不因 ② 无线索就跳过（否则补全永远不查其余类别）。
    prompt = _CHECK_SUPPLEMENT_PROMPT.format(
        missing_numbers="、".join(missing_numbers) or "（无）",
        missing_people="、".join(missing_people) or "（无）",
        article=analysis,
        transcript=transcript[:30000],
    )
    if job_id:
        append_job_log(job_id, "C8③检核补全：调用 LLM 补全缺失信息")
    started = time.perf_counter()
    refined, provider = await chat_completion(prompt, task="deep_analysis")
    duration_ms = round((time.perf_counter() - started) * 1000)
    ok, reason = check_free_text_sane(refined)
    if not ok:
        logger.warning("C8③检核补全输出不健全，回退原文：%s", reason)
        return analysis, {"supplemented": False, "reason": f"sanity_failed:{reason}", "duration_ms": duration_ms}
    # 长度保护：③只增不删。输出明显短于原文（<80%）说明模型在重写/精简，拒绝采用。
    if len(refined.strip()) < 0.8 * len(analysis.strip()):
        logger.warning("C8③检核补全输出短于原文（%d<%d），判为重写/精简，回退原文", len(refined), len(analysis))
        return analysis, {"supplemented": False, "reason": "too_short", "duration_ms": duration_ms}
    changed = refined.strip() != analysis.strip()
    return refined, {
        "supplemented": changed, "reason": "ok", "duration_ms": duration_ms, "model": provider.model,
        "input_prompt_chars": len(prompt), "output_article_chars": len(refined),
    }


def _structuring_retry_models() -> list[str | None]:
    """C9：批次重试时依次尝试的候选 model 列表（None=走默认主/备链）。

    顺序：默认链 → 配置的 fallback_model → 其它已配置厂商模型 → 默认链兜底。
    只读 llm 配置，不改任何模型/回退语义。
    """
    if official_model_enabled():
        return [None]
    try:
        cfg = load_llm_config()
    except Exception:
        cfg = {}
    models: list[str | None] = [None]
    seen: set[str] = set()
    for key in ("fallback_model",):
        m = str(cfg.get(key) or "").strip()
        if m and m not in seen:
            seen.add(m)
            models.append(m)
    for pc in (cfg.get("providers") or {}).values():
        m = str((pc or {}).get("model") or "").strip()
        # 排除生图/非文本模型（gpt-image/dall-e 等）——它们不能做文本结构化
        if any(tag in m.lower() for tag in ("image", "dall")):
            continue
        if m and not m.startswith("YOUR_") and m not in seen:
            seen.add(m)
            models.append(m)
    models.append(None)
    return models


async def _run_bounded_structuring_batches(
    batch_specs: list[dict[str, Any]],
    worker: Any,
    *,
    max_concurrency: int = STRUCTURING_MAX_CONCURRENCY,
) -> list[Any]:
    """有上限并行执行结构化小批，并按输入顺序返回结果。

    ``asyncio.gather`` 保证结果位置和输入一致；业务层再按 stage/batch_index 合并，
    因而网络先后、单批失败都不会改变正文替换或组件展示顺序。该函数不吞异常，具体
    worker 必须将单批异常转为可落库的失败结果，以保留 partial 退化。
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency 必须至少为 1")
    semaphore = asyncio.Semaphore(max_concurrency)

    async def guarded(spec: dict[str, Any]) -> Any:
        async with semaphore:
            return await worker(spec)

    return list(await asyncio.gather(*(guarded(spec) for spec in batch_specs)))

# B5: UP主 视频有效大类偏离占比超过该阈值时，生成 domain_mismatch_creator 复核项。
# 可通过环境变量覆盖，例如 CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD=0.5
CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD = float(
    os.environ.get("CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD", "0.4")
)
from app.core.config import LLM_CONFIG_PATH
from app.core.database import get_db
from app.services.article_format import readable_char_count, strip_leading_article_title
from app.services.bilibili import extract_bvid, fetch_video_subtitle, fetch_video_view, normalize_segments
from app.services.bilibili_conclusion import _GARBAGE_PATTERNS, fetch_video_conclusion
from app.services.library import export_markdown, export_transcript_files, get_prompt_template, list_artifacts, save_analysis, save_summary, save_summary_if_absent, upsert_video, write_html_artifact
from app.services.llm import LLMError, LLMSafetyEmpty, chat_completion, json_object_response, official_model_enabled, planned_provider
from app.services.prompts import CLASSIFY_PROMPT, FORMAL_SUMMARY_JSON_PROMPT, FORMAL_SUMMARY_PROMPT, PARAGRAPH_SUMMARY_FALLBACK_PROMPT, STANDARD_SUMMARY_FULL_PROMPT, VIDEO_TYPES, build_analysis_prompt, build_paragraph_summary_prompt, get_system_prompt, partition_category_prior
from app.services.llm_output import (
    OutputCheck, archive_llm_output, calibrate_structured_output, check_free_text_sane, check_parsed_json,
    parse_llm_json_sync, raw_json_is_object,
)
from app.services.jobs import append_job_log, create_job, find_active_job_by_bvid, get_job, run_job, update_job
from app.services.analysis_guard import run_mechanical_check
from app.services import prompt_composer
from app.services import analysis_protocol
from app.services.transcript_guard import (
    TranscriptMismatchError,
    assert_stored_transcript_safe,
    check_transcript_match as _check_transcript_match,
    transcript_content_hash,
    update_transcript_check_status as _update_transcript_check_status,
)

# D9: 匿名写入限速（滑动窗口，正常使用无感）
_anon_rate_map: dict[str, list[float]] = {}  # ip → [timestamps]
_ANON_RATE_MAX = 150   # 每小时最多 150 次匿名 LLM 写入（拆分时漏搬常量，已补回）
_ANON_RATE_WINDOW = 3600  # 窗口 1 小时

def _check_anon_rate_limit(request: Request) -> None:
    """匿名用户写入限速。登录用户不限。"""
    user = _current_user()
    if user.get("id"):
        return  # 登录用户不限
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    window_start = now - _ANON_RATE_WINDOW
    timestamps = _anon_rate_map.get(ip, [])
    # 清理过期记录
    timestamps = [t for t in timestamps if t > window_start]
    if len(timestamps) >= _ANON_RATE_MAX:
        raise HTTPException(status_code=429, detail="匿名操作太频繁，请稍后再试或登录后使用")
    timestamps.append(now)
    _anon_rate_map[ip] = timestamps


# ── 拆分时漏搬的一批模块级常量，从 e63d442 原 routes.py 恢复 ──────────────
# （这些被 routes_*.py / shared.py 多处引用，缺失会在对应代码路径运行时 NameError）
SERVER_VERSION = "20260715.holderLogical1"
SYSTEM_PROMPTS_PATH = CONFIG_DIR / "system_prompts.json"
_TS_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)")
ARTIFACT_LABELS = {
    "quick_summary": "段落总结",
    "formal_summary": "正式总结",
    "analysis": "深度分析",
    "all": "全部分析",
    "summary_and_points": "全文梳理（兼容旧任务名）",
}
CONTENT_TYPES = {
    "html": "text/html; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "lrc": "text/plain; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "png": "image/png",
}
SUMMARY_REQUIRED_FIELDS = {"主题", "背景", "视频结构", "逻辑来源", "核心论点", "例子细节", "视频关键论点"}
SERIES_MERGE_SUGGEST_PROMPT = """你在帮用户把一门被「按时长均等切分」成多个分P 的长课程，按真正的**主题**重新归类。
下面是各分P 的分段总结（含时间轴）。请判断哪些**连续**的分P 属于同一个主题，
把它们归成若干主题段（每个主题尽量 >20 分钟、<2 小时，这是软约束）。

要求：
1. 只做**连续**分P 的归并，保持原顺序，不要打乱。
2. 给每个主题起一个能概括内容的简洁标题。
3. 严格输出 JSON，不要任何额外文字：
{{"topics":[{{"title":"主题标题","pages":[1,2,3]}},{{"title":"...","pages":[4,5]}}]}}

各分P 分段总结：
{parts}
"""

logger = logging.getLogger(__name__)

router = APIRouter()

def _video_type_expr(alias: str = "v") -> str:
    valid_types = ", ".join(f"'{item}'" for item in VIDEO_TYPES)
    raw = f"""
        COALESCE(
          NULLIF({alias}.video_type_override, ''),
          (SELECT ctp.video_type FROM creator_type_preferences ctp WHERE ctp.creator_id = {alias}.creator_id),
          (SELECT a.video_type FROM analyses a WHERE a.video_id = {alias}.id AND a.is_official=1 ORDER BY a.id DESC LIMIT 1),
          '通用类型'
        )
    """
    return f"""
        CASE WHEN ({raw}) IN ({valid_types}) THEN ({raw}) ELSE '通用类型' END
    """

def _part_promoted_condition(alias: str = "v") -> str:
    """18A：分P「已独立转正」判据（SQL 片段）。

    新版按分P 归宿表 video_part_dispositions（disposition='standalone'）；
    该 BV 没有任何归宿行时退回旧语义 bv_merge_state.decision='declined'（整组独立）。
    """
    return f"""(
        EXISTS (
            SELECT 1 FROM video_part_dispositions d
            WHERE d.bvid = {alias}.bvid AND d.page_number = {alias}.page_number
              AND d.disposition = 'standalone'
        )
        OR (
            NOT EXISTS (SELECT 1 FROM video_part_dispositions d2 WHERE d2.bvid = {alias}.bvid)
            AND EXISTS (
                SELECT 1 FROM bv_merge_state ms
                WHERE ms.bvid = {alias}.bvid AND ms.decision = 'declined'
            )
        )
    )"""


def _known_multipart_condition(alias: str = "v") -> str:
    """SQL 片段：这条分 P 所属 BV 是否已知为多 P。

    ``bv_merge_state`` 的 pending 行由导入首 P 时的 metadata.pages 建立，解决
    “P2 尚未上传时 P1 被当单 P”的窗口；旧数据仍以已经入库的 page_number>1
    兄弟兼容识别。
    """
    return f"""(
        EXISTS (SELECT 1 FROM bv_merge_state ms WHERE ms.bvid = {alias}.bvid)
        OR EXISTS (
            SELECT 1 FROM videos multi
            WHERE multi.bvid = {alias}.bvid
              AND multi.source_type != 'merged'
              AND multi.page_number > 1
        )
    )"""


def _non_knowledge_condition(alias: str = "v") -> str:
    """P7：SQL 片段——视频行是否被判非知识（新体系权威 + 旧字段兜底）。

    与 _is_non_knowledge_video 同源（消费端唯一入口），供公共读路径在 SQL 层
    排除非知识内容的衍生物（卡片/分析/概念/碰撞等）；视频行本身仍可带状态出现。
    """
    from app.services.classification_v2 import non_knowledge_sql
    return non_knowledge_sql(alias)


def is_row_non_knowledge(row: dict[str, Any]) -> bool:
    from app.services.classification_v2 import row_non_knowledge
    return row_non_knowledge(row)


def strip_non_knowledge_content(row: dict[str, Any]) -> None:
    """P7：原地剥离非知识视频行的内容字段——普通用户只见状态（信息最小化）。

    允许保留：id/bvid/title/cover/creator/published_at/classification(status) 等身份字段；
    清零/置空：正文（summary/transcript）、分析/总结存在性标志、卡片数、artifacts。
    """
    for key in ("summary", "transcript", "quick_summary", "formal_summary"):
        if key in row:
            row[key] = None
    for key in ("has_quick_summary", "has_formal_summary", "has_analysis", "has_transcript"):
        if key in row:
            row[key] = False
    for key in ("analysis_count", "kp_count"):
        if key in row:
            row[key] = 0
    if "analysis" in row:
        row["analysis"] = None
    if "analyses" in row:
        row["analyses"] = []
    if "artifacts" in row:
        row["artifacts"] = []
    if "merged_map" in row:
        row["merged_map"] = []


def _creator_allowed_condition(alias: str = "v") -> str:
    # Merged units inherit the original owner's block even if their creator_id is absent.
    return (f"NOT EXISTS (SELECT 1 FROM creator_blocks cb JOIN creators bc "
            f"ON LTRIM(TRIM(bc.mid),'0')=cb.mid WHERE cb.status IN ('pending_hidden','blocked') "
            f"AND bc.id IN (SELECT {alias}.creator_id UNION ALL SELECT bv.creator_id "
            f"FROM videos bv WHERE bv.bvid={alias}.parent_bvid))")


def _visible_video_condition(alias: str = "v") -> str:
    """7A/18A：前台可见性（全部列表端点的统一判据）。

    产品语义（2026-08-15 K8-A 拍板）：同一 BV 有多个原始分P 且尚未人工决定归宿的
    记录是**临时原料**，不是项目资产，不进任何公开读取（UP主主页管理界面例外，
    走 include_parts/管理权限路径，不走本条件）。转正分支：
    选"合并" → 仅 merged 主题单元是资产；选"独立"（含合并提交时显式 standalone）→
    该分P 转正为正常视频，可见可分析。

    - merged 单元：可见；
    - 单P 视频（无 page_number>1 兄弟）：可见（普通视频，source_type='part' 只是存储名）；
    - 多P 系列的分P：仅当已独立转正（_part_promoted_condition）时可见；
      未决定 / 已并入主题单元 / 显式废弃的分P 一律不可见。
    """
    return (
        f"({_creator_allowed_condition(alias)} AND (\n        {alias}.source_type = 'merged'"
        """
        OR NOT """ + _known_multipart_condition(alias) + """
        OR """ + _part_promoted_condition(alias) + "\n    ))"
    )


def _raw_material_reason(db, video_id: int) -> str | None:
    hidden = db.execute(
        f"SELECT 1 FROM videos v WHERE v.id=? AND NOT {_visible_video_condition('v')}",
        (video_id,),
    ).fetchone()
    if hidden:
        return "这是待合并原料：请先由导入者或管理员在 UP主主页确认合并/不合并，转正后才能分析。"
    return None


def _readable_video_condition(alias: str = "v") -> str:
    """绑定两个参数：是否管理员、导入者用户 ID。NULL 不匹配匿名原料。"""
    return f"({_visible_video_condition(alias)} OR ? OR ({alias}.imported_by=? AND {_creator_allowed_condition(alias)}))"


def _require_readable_video(db, video_id: int) -> None:
    if not db.execute(
        f"SELECT 1 FROM videos v WHERE v.id=? AND {_readable_video_condition('v')}",
        (video_id, *_video_viewer_params(_current_user())),
    ).fetchone():
        raise HTTPException(status_code=404, detail="video not found")


def _video_viewer_params(viewer: dict[str, Any] | None) -> tuple[bool, int | None]:
    viewer = viewer or {}
    # 插件授权码可读取正式资产。它不是进入私人原料或后台的网页会话。
    if _extension_authorization_scopes() is not None:
        return False, None
    return viewer.get("role") == "admin", viewer.get("id")


def _pending_merge_part_condition(alias: str = "v") -> str:
    """没有逐项归宿的旧裁决视作已决定，新导入前由收录服务补齐旧记录。"""
    return f"""(
        {alias}.source_type != 'merged'
        AND NOT EXISTS (
            SELECT 1 FROM video_part_dispositions d
            WHERE d.bvid={alias}.bvid AND d.page_number={alias}.page_number
        )
        AND (
            NOT EXISTS (SELECT 1 FROM bv_merge_state m WHERE m.bvid={alias}.bvid AND m.decision!='pending')
            OR EXISTS (SELECT 1 FROM video_part_dispositions d WHERE d.bvid={alias}.bvid)
        )
    )"""


def _can_manage_multipart(parts: list[dict[str, Any]], user: dict[str, Any] | None) -> bool:
    """决定涉及的原料必须都属于该用户，管理员可处理不同导入者的原料。"""
    admin, uid = _video_viewer_params(user)
    return admin or bool(uid is not None and parts and all(part["imported_by"] == uid for part in parts))


def _require_multipart_manager() -> dict[str, Any]:
    from app.services.admin_auth import current_user as independent_admin
    if _extension_authorization_scopes() is not None:
        raise HTTPException(status_code=403, detail="插件授权码不能决定分P归宿")
    return independent_admin() or _require_auth()


def _transcript_fingerprint(row: dict[str, Any] | None) -> str | None:
    from app.services.transcript_guard import transcript_content_hash
    if not row or not row.get("content_text"):
        return None
    return row.get("content_hash") or transcript_content_hash(row["content_text"])


# 使用 contextvars 存储当前请求用户（线程/协程安全，不会串号）
_current_request_user: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("current_user", default=None)
# E2: 服务端令牌（X-Service-Token）只放行不授予身份；单独标记请求来源，
# 供落库函数把产物 origin 记为 'system'，署名显示"系统"而非"匿名"。
_current_request_service_token: contextvars.ContextVar[bool] = contextvars.ContextVar("service_token_request", default=False)
_current_request_auth_unavailable: contextvars.ContextVar[bool] = contextvars.ContextVar("auth_unavailable", default=False)
# 插件授权码和网页 Cookie 会话不是一回事。这里保存的是已经在 token_auth
# 中查库验证过的插件 scope；None 表示本请求不是有效的插件授权码。
_current_request_extension_scopes: contextvars.ContextVar[frozenset[str] | None] = contextvars.ContextVar(
    "extension_authorization_scopes", default=None
)
_current_request_extension_grant: contextvars.ContextVar[dict | None] = contextvars.ContextVar("extension_grant", default=None)
_current_request_invalid_bearer: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "invalid_extension_bearer", default=False
)

ANON_USER: dict[str, Any] = {"id": None, "phone": None, "credits": 0, "role": "anon", "created_at": None}

def _set_request_user(user: dict[str, Any] | None) -> None:
    _current_request_user.set(user)

def _set_request_service_token(flag: bool) -> None:
    _current_request_service_token.set(bool(flag))

def _set_request_auth_unavailable(flag: bool) -> None:
    _current_request_auth_unavailable.set(bool(flag))


def _set_request_extension_authorization(
    scopes: set[str] | frozenset[str] | None,
    *,
    invalid_bearer: bool = False,
    grant: dict | None = None,
) -> None:
    """写入请求级插件授权状态。

    只能由 main.py 在哈希查到未撤销、未过期授权码后调用。业务路由只通过
    ``_extension_scope_for_request`` 之外的普通登录判断拿用户，不能把授权码
    当作没有边界的网页登录态。
    """
    _current_request_extension_scopes.set(frozenset(scopes) if scopes is not None else None)
    _current_request_invalid_bearer.set(bool(invalid_bearer))
    _current_request_extension_grant.set(grant)


def _extension_authorization_scopes() -> frozenset[str] | None:
    return _current_request_extension_scopes.get()


def _has_invalid_extension_bearer() -> bool:
    return bool(_current_request_invalid_bearer.get())


def _extension_scope_for_request(method: str, path: str) -> str | None:
    """返回插件可访问端点所需 scope；未列出的任意路径一律不属于插件权限。

    ``extension:read`` 仅供插件显示自身账号和读取当前 B 站视频的项目状态/素材；
    ``extension:write`` 仅允许把用户在 B 站页面已取得的字幕和官方摘要写入项目。
    两者都不包含账本、其他授权码管理、管理员、prompt编辑或模型生成；仅可撤销当前码。
    """
    from app.services.extension_authorizations import scope_for_request
    return scope_for_request(method, path)


def _extension_authorization_grant() -> dict | None:
    return _current_request_extension_grant.get()


def _enforce_extension_read_object(method: str, path: str) -> None:
    """新增有限读路径复用既有资产判据；仅校验插件请求，不改网页原行为。"""
    if method.upper() != "GET":
        return
    from app.services.extension_authorizations import VIDEO_RESULT_PATH
    result = VIDEO_RESULT_PATH.fullmatch(path)
    if not result:
        return
    video_id = _resolve_video_id(result[1])
    with get_db() as db:
        if not db.execute(f"SELECT 1 FROM videos v WHERE v.id=? AND {_visible_video_condition('v')}", (video_id,)).fetchone() or _is_non_knowledge_video(video_id):
            raise HTTPException(status_code=404, detail="video not found")

def _is_service_token_request() -> bool:
    return bool(_current_request_service_token.get())

def _artifact_origin() -> str:
    """产物归属：服务端令牌发起的请求 → 'system'（署名显示"系统"），其余保持默认 'user'。"""
    return "system" if _is_service_token_request() else "user"

def _current_user() -> dict[str, Any]:
    """返回当前请求用户，并在最终授权点复核账号仍可用。

    token 中间件只负责把 session 对应用户放入请求上下文；这里每次需要身份时
    重新确认该账号未被封禁。这样管理员刚封禁用户后，即便旧 session 尚未过期，
    也不能从任一路由绕过封禁继续操作。
    """
    user = _current_request_user.get()
    if not user:
        from app.services.admin_auth import current_user as independent_admin
        user = independent_admin()
    if not (user and user.get("id")):
        return ANON_USER
    with get_db() as db:
        fresh = db.execute(
            """
            SELECT id, phone, email, email_verified, auth_user_id, username, credits, role, banned, bili_uid, bili_name, nickname,
                   display_pref, created_at
            FROM users WHERE id = ? AND banned = 0
            """,
            (user["id"],),
        ).fetchone()
    if fresh and _extension_authorization_scopes() is not None:
        # 管理员本人领取的码也只有普通用户有效权限；重新查库不能恢复admin绕过。
        fresh = dict(fresh)
        fresh["role"] = "user"
    return fresh if fresh else ANON_USER

def _require_auth() -> dict[str, Any]:
    """要求已登录。匿名用户 → 401。"""
    from app.services.public_account_mode import require_enabled
    require_enabled()
    if _current_request_auth_unavailable.get():
        raise HTTPException(status_code=503, detail="账号服务暂不可用，请稍后重试")
    user = _current_user()
    if not user.get("id"):
        raise HTTPException(status_code=401, detail="请先登录")
    return user

def _require_admin() -> dict[str, Any]:
    """要求管理员。独立后台会话优先，其次沿用公众账号管理员会话。"""
    from app.services.admin_auth import current_user as independent_admin
    user = independent_admin()
    if user:
        return user
    user = _require_auth()
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="admin only")
    return user


def _is_admin() -> bool:
    """当前请求是否管理员（不抛错；匿名/普通用户 False）。18B 消费端可见性判断用。"""
    user = _current_user()
    return bool(user.get("id") and user.get("role") == "admin")

def _verify_password(password: str, password_hash: str) -> bool:
    try:
        salt_hex, dk_hex = password_hash.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 100000)
        return dk.hex() == dk_hex
    except Exception:
        return False

# --- 登录 / 认证 ---

class VideoPayload(BaseModel):
    url: str | None = None
    bvid: str | None = None
    page_number: int | None = Field(default=None, strict=True, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    subtitle_segments: list[dict[str, Any]] = Field(default_factory=list)
    subtitle_text: str | None = None
    official_conclusion: dict[str, Any] = Field(default_factory=dict)
    bili_uid: str | None = None
    bili_name: str | None = None

class PromptTemplatePayload(BaseModel):
    video_type: str
    name: str
    version: str = "v1"
    prompt_text: str
    enabled: bool = True

class LLMConfigPayload(BaseModel):
    config: dict[str, Any]


class CreatorTypePayload(BaseModel):
    video_type: str





def _resolve_bvid(payload: VideoPayload) -> str:
    url_bvid = extract_bvid(payload.url or "")
    metadata_bvid = payload.metadata.get("bvid")
    bvid = payload.bvid or url_bvid or metadata_bvid
    if not isinstance(bvid, str) or not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
        raise HTTPException(status_code=400, detail="无效或缺少 BV 号")
    if any(value is not None and value != bvid for value in (url_bvid, metadata_bvid)):
        raise HTTPException(status_code=400, detail="提交的 BV 号与来源不一致")
    return bvid


def _positive_source_number(value: Any, label: str) -> int:
    if type(value) is int and 0 < value <= 2**63 - 1:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        return _positive_source_number(int(value), label)
    raise HTTPException(status_code=400, detail=f"{label}必须为正整数")


def _get_saved_video_by_bvid(bvid: str) -> dict[str, Any] | None:
    with get_db() as db:
        # M26.1：多分P 下同一 bvid 有多行，确定性返回 P1(BV 代表行)。
        return db.execute(
            """
            SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.bvid = ?
            ORDER BY v.page_number
            LIMIT 1
            """,
            (bvid,),
        ).fetchone()

_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$", re.IGNORECASE)


def _looks_like_bvid(key: str) -> bool:
    return bool(_BVID_RE.match(key.strip()))


def _resolve_video_id(key: str) -> int:
    from app.core.video_key import parse_video_key
    key = str(key).strip()
    with get_db() as db:
        if re.fullmatch(r'[0-9]+', key):
            if len(key) > 19 or int(key) > 9223372036854775807:
                raise HTTPException(status_code=404, detail="video not found")
            row = db.execute("SELECT id FROM videos WHERE id=?", (int(key),)).fetchone()
        else:
            try:
                bvid, page = parse_video_key(key)
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid video key") from None
            if page is not None:
                row = db.execute("SELECT id FROM videos WHERE bvid=? AND page_number=?", (bvid, page)).fetchone()
            else:
                rows = db.execute(f"SELECT id FROM videos v WHERE bvid=? AND NOT {_known_multipart_condition('v')}", (bvid,)).fetchall()
                row = rows[0] if len(rows) == 1 else None
        if not row:
            raise HTTPException(status_code=404, detail="video not found or BV requires explicit part")
        return int(row['id'])


def _resolve_creator_id(key: str) -> int:
    key = key.strip()
    with get_db() as db:
        row = db.execute("SELECT id FROM creators WHERE mid = ?", (key,)).fetchone()
        if row:
            return int(row["id"])
        if key.isdigit():
            row = db.execute("SELECT id FROM creators WHERE id = ?", (int(key),)).fetchone()
            if row:
                return int(row["id"])
    raise HTTPException(status_code=404, detail="creator not found")

def _merge_guidance(video_id: int) -> dict[str, Any]:
    with get_db() as db:
        video = db.execute("SELECT v.*, c.name AS creator_name FROM videos v LEFT JOIN creators c ON c.id=v.creator_id WHERE v.id=?", (video_id,)).fetchone()
        if not video:
            return {"merge_required": False}
        part_count = db.execute(
            f"SELECT COUNT(*) AS count FROM videos v WHERE v.bvid=? AND v.source_type!='merged' AND {_readable_video_condition('v')}",
            (video["bvid"], *_video_viewer_params(_current_user())),
        ).fetchone()["count"]
        raw_reason = _raw_material_reason(db, video_id)
    return {
        "merge_required": bool(raw_reason),
        "creator_id": video.get("creator_id"),
        "creator_name": video.get("creator_name"),
        "part_count": part_count,
    }


def _merge_source_map(video_id: int) -> list[dict[str, Any]]:
    """读取合并视频到源分P 的映射，供前端做时间戳偏移与源链接。"""
    with get_db() as db:
        rows = db.execute(
            """
            SELECT m.*, v.bvid AS source_bvid
            FROM video_merge_map m
            JOIN videos v ON v.id = m.source_video_id
            WHERE m.merged_video_id = ?
            ORDER BY m.order_index
            """,
            (video_id,),
        ).fetchall()
    return [
        {
            "order_index": r["order_index"],
            "source_video_id": r["source_video_id"],
            "source_bvid": r["source_bvid"],
            "page_number": r["source_page_number"],
            "part_title": r["source_part_title"],
            "src_from_sec": r["src_from_sec"],
            "src_to_sec": r["src_to_sec"],
            "time_offset_sec": r["time_offset_sec"],
        }
        for r in rows
    ]


def _merge_quick_structured(
    map_rows: list[tuple], synthetic_bvid: str, db=None, *, source_ends: dict[int, float] | None = None,
) -> dict[str, Any]:
    """7A：合并单元段落总结的结构化 content_json（不再退化成纯文本）。

    每个源分P 的官方结论（summary + outline，时间戳为分P 本地秒）按
    merge_map 的 time_offset_sec 平移，拼成与合并字幕同一条时间轴的结构化数据；
    下游/前端可拿到 {summary, outline[].part_outline[].timestamp, source_parts}。

    map_rows: (order, from_sec, to_sec, offset_sec, page_number, part_title, source_video_id)
    与 merge_commit 内的 map_rows 同形状。db 可选：不传则用默认库连接。
    """
    if db is None:
        from app.core.database import get_db
        with get_db() as _db:
            return _merge_quick_structured(map_rows, synthetic_bvid, _db, source_ends=source_ends)
    merged_summary: list[str] = []
    merged_outline: list[dict[str, Any]] = []
    source_parts: list[dict[str, Any]] = []
    for (order, fr, to, off, pgn, ptitle, svid) in map_rows:
        qs = db.execute(
            "SELECT content_json FROM summaries WHERE video_id=? AND summary_type='quick' AND is_official=1 ORDER BY id DESC LIMIT 1",
            (svid,),
        ).fetchone()
        parsed: dict[str, Any] = {}
        if qs and qs["content_json"]:
            try:
                parsed = json.loads(qs["content_json"])
            except (TypeError, ValueError):
                parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}
        source_parts.append({
            "page_number": pgn,
            "part_title": ptitle,
            "src_from_sec": round(fr, 2),
            "src_to_sec": round(to, 2),
            "time_offset_sec": round(off, 2),
        })
        s = parsed.get("summary")
        if s and str(s).strip() and (source_ends is None or (fr == 0 and to >= source_ends[svid])):
            merged_summary.append(str(s).strip())
        for chapter in parsed.get("outline") or []:
            if not isinstance(chapter, dict):
                continue
            title = str(chapter.get("title") or "").strip()
            items = []
            for it in chapter.get("part_outline") or []:
                if not isinstance(it, dict):
                    continue
                ts = it.get("timestamp")
                try:
                    ts_sec = float(ts) if ts is not None else None
                except (TypeError, ValueError):
                    ts_sec = None
                if ts_sec is None or not fr <= ts_sec < to:
                    continue
                items.append({
                    "timestamp": round(ts_sec - fr + off, 2),
                    "content": str(it.get("content") or "").strip(),
                })
            if items:
                merged_outline.append({
                    "title": title or f"原 P{pgn}",
                    "part_outline": items,
                })
    return {
        "merged": True,
        "bvid": synthetic_bvid,
        "source": "series-merge",
        "has_conclusion": True,
        "summary": "\n\n".join(merged_summary),
        "outline": merged_outline,
        "source_parts": source_parts,
    }


async def _metadata(payload: VideoPayload) -> dict[str, Any]:
    bvid = _resolve_bvid(payload)
    metadata = dict(payload.metadata)
    try:
        url_pages = parse_qs(urlsplit(payload.url or "").query, keep_blank_values=True).get("p", [])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="视频地址无效") from exc
    claimed_pages = [payload.page_number, metadata.get("page_number"), *url_pages]
    requested_pages = {_positive_source_number(value, "分 P 编号") for value in claimed_pages if value is not None}
    if len(requested_pages) > 1:
        raise HTTPException(status_code=400, detail="提交的分 P 编号与来源不一致")
    if metadata.get("owner") is not None and not isinstance(metadata["owner"], dict):
        raise HTTPException(status_code=400, detail="UP 主资料格式错误")
    if not metadata.get("title") or not metadata.get("owner"):
        fetched = await fetch_video_view(bvid)
        metadata = {**fetched, **metadata}
        # view 的 cid、duration 对应整个视频或首 P，不能拿来给其它分 P。
        if "cid" not in payload.metadata:
            metadata.pop("cid", None)
        if fetched.get("pages") and "pages" not in payload.metadata:
            metadata["pages"] = fetched["pages"]
    pages = metadata.get("pages", [])
    if not isinstance(pages, list) or any(not isinstance(item, dict) for item in pages):
        raise HTTPException(status_code=400, detail="分 P 清单格式错误")
    source_pages = {
        _positive_source_number(item.get("page", item.get("page_number", position)), "来源分 P 编号"): item
        for position, item in enumerate(pages, 1)
    }
    if len(source_pages) != len(pages):
        raise HTTPException(status_code=400, detail="来源分 P 清单有重复编号")
    source_count = metadata.get("total_pages", metadata.get("videos"))
    page_count = _positive_source_number(source_count, "来源分 P 总数") if source_count is not None else max(source_pages, default=0)
    if source_pages and max(source_pages) > page_count:
        raise HTTPException(status_code=400, detail="来源分 P 清单与总数不一致")
    if page_count != 1 and not requested_pages:
        raise HTTPException(status_code=400, detail="请明确提供当前分 P 编号")
    page_number = next(iter(requested_pages), 1)
    if (page_count and page_number > page_count) or (source_pages and page_number not in source_pages):
        raise HTTPException(status_code=400, detail="当前分 P 不在来源清单中")
    metadata.update(bvid=bvid, page_number=page_number, total_pages=page_count)
    selected = source_pages.get(page_number, {})
    if selected.get("cid") is not None:
        cid = _positive_source_number(selected["cid"], "字幕 CID")
        supplied_cid = metadata.get("cid")
        if supplied_cid is not None and _positive_source_number(supplied_cid, "字幕 CID") != cid:
            raise HTTPException(status_code=400, detail="字幕 CID 与当前分 P 不一致")
        metadata["cid"] = cid
    elif metadata.get("cid") is not None:
        metadata["cid"] = _positive_source_number(metadata["cid"], "字幕 CID")
    metadata["page_title"] = metadata.get("page_title") or selected.get("part")
    metadata["page_duration"] = metadata.get("page_duration") or selected.get("duration")
    from app.services.creator_blocks import require_metadata
    with get_db() as db:
        require_metadata(db, metadata)
    return metadata

def _transcript(payload: VideoPayload) -> tuple[str, list[dict[str, Any]]]:
    if payload.subtitle_text:
        return payload.subtitle_text, payload.subtitle_segments
    return normalize_segments(payload.subtitle_segments)

def _preview_text(text: str, limit: int = 240) -> str:
    return text.replace("\n", " ").strip()[:limit]

def _format_seconds(seconds: Any) -> str:
    try:
        value = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        value = 0
    hours, remainder = divmod(value, 3600)
    minutes, sec = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"

def _official_conclusion_to_markdown(conclusion: dict[str, Any]) -> str:
    summary = str(conclusion.get("summary") or "").strip()
    outline = conclusion.get("outline") or []
    if not summary and not outline:
        return ""

    lines = ["# B站官方摘要", ""]
    if summary:
        lines += ["## 概要", "", summary, ""]
    if outline:
        lines += ["## 章节", ""]
        for section in outline:
            title = str(section.get("title") or "未命名章节").strip()
            timestamp = _format_seconds(section.get("timestamp"))
            lines.append(f"### {timestamp} {title}")
            for part in section.get("part_outline") or []:
                part_time = _format_seconds(part.get("timestamp"))
                content = str(part.get("content") or "").strip()
                if content:
                    lines.append(f"- {part_time}: {content}")
            lines.append("")
    return "\n".join(lines).strip()

def _parse_json_object(value: str) -> dict[str, Any]:
    parsed = parse_llm_json_sync(value, task="shared_json_object")
    if parsed is None:
        raise json.JSONDecodeError("JSON 解析失败", str(value or ""), 0)
    return parsed


def _load_video_context(video_id: int) -> tuple[dict[str, Any], str]:
    with get_db() as db:
        row = db.execute(
            """
            SELECT v.*, c.name AS creator_name
            FROM videos v LEFT JOIN creators c ON c.id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
        transcript = db.execute(
            "SELECT content_text FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="video not found")
    if not transcript or not transcript.get("content_text", "").strip():
        raise HTTPException(status_code=400, detail="video has no transcript")
    metadata = {
        "bvid": row["bvid"],
        "title": row["title"],
        "desc": row.get("description") or "",
        "owner": {"name": row.get("creator_name") or ""},
    }
    return metadata, transcript["content_text"]


def _assert_transcript_check_ok(video_id: int) -> dict[str, Any]:
    try:
        return assert_stored_transcript_safe(video_id)
    except TranscriptMismatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _latest_summary(video_id: int, summary_type: str) -> dict[str, Any] | None:
    with get_db() as db:
        row = db.execute(
            """
            SELECT s.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref
            FROM summaries s LEFT JOIN users u ON u.id = s.created_by
            WHERE s.video_id = ? AND s.summary_type = ? AND s.is_official=1
              AND (s.summary_type<>'formal' OR (s.publication_status='published' AND TRIM(s.content_markdown)<>''))
            ORDER BY s.id DESC LIMIT 1
            """,
            (video_id, summary_type),
        ).fetchone()
        return _attributed_row(row)

def _latest_analysis(video_id: int) -> dict[str, Any] | None:
    from app.services.version_chain import current_official_sql
    with get_db() as db:
        row = db.execute(
            f"SELECT a.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref FROM analyses a LEFT JOIN users u ON u.id = a.created_by WHERE a.video_id = ? AND {current_official_sql('a')} ORDER BY a.id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
        return _attributed_row(row)


def _is_non_knowledge_video(video_id: int, *, db=None) -> bool:
    """5A 级联判据（消费端唯一入口）：视频是否非知识类。

    权威 = 新模型结论：video_classifications.is_current=1 且 knowledge_status='non_knowledge'
    （判定逻辑本身在 classifier_v2，这里只消费它的结论）；
    兼容期兜底 = 旧字段 sub_category='非知识类' 且 sub_category_status='not_recommended'
    （routes_analysis.NON_KNOWLEDGE_SUB_CATEGORY，存量老判定走这条）。
    尚未判定（unclassified / 无记录）→ False，绝不当成非知识。
    """
    if db is None:
        with get_db() as connection:
            return _is_non_knowledge_video(video_id, db=connection)
    from app.services.classification_v2 import is_non_knowledge
    return is_non_knowledge(db, video_id)


def _is_official_version(table: str, version_id: int) -> bool:
    if table not in {"summaries", "analyses"}:
        return False
    with get_db() as db:
        row = db.execute(f"SELECT is_official FROM {table} WHERE id=?", (version_id,)).fetchone()
    return bool(row and row.get("is_official"))

def _creator_type_preference(video_id: int) -> dict[str, Any] | None:
    with get_db() as db:
        return db.execute(
            """
            SELECT ctp.*
            FROM videos v
            JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()

def _save_creator_type_preference(video_id: int, video_type: str, *, source: str, confidence: float | None = None) -> None:
    if video_type not in VIDEO_TYPES:
        return
    with get_db() as db:
        video = db.execute("SELECT creator_id FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video or not video.get("creator_id"):
            return
        db.execute(
            """
            INSERT INTO creator_type_preferences (creator_id, video_type, source, confidence)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(creator_id) DO UPDATE SET
              video_type = excluded.video_type,
              source = excluded.source,
              confidence = excluded.confidence,
              updated_at = CURRENT_TIMESTAMP
            """,
            (video["creator_id"], video_type, source, confidence),
        )


def _upsert_admin_review_item(
    *,
    kind: str,
    target_type: str,
    target_id: int,
    creator_id: int | None = None,
    video_id: int | None = None,
    current_video_type: str | None = None,
    suggested_video_type: str | None = None,
    confidence: float | None = None,
    title: str | None = None,
    reason: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    with get_db() as db:
        db.execute(
            """
            INSERT INTO admin_review_items (
              kind, status, target_type, target_id, creator_id, video_id,
              current_video_type, suggested_video_type, confidence,
              title, reason, payload_json
            )
            VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kind, target_type, target_id) DO UPDATE SET
              status='pending',
              creator_id=excluded.creator_id,
              video_id=excluded.video_id,
              current_video_type=excluded.current_video_type,
              suggested_video_type=excluded.suggested_video_type,
              confidence=excluded.confidence,
              title=excluded.title,
              reason=excluded.reason,
              payload_json=excluded.payload_json,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                kind,
                target_type,
                int(target_id),
                creator_id,
                video_id,
                current_video_type,
                suggested_video_type,
                confidence,
                title,
                reason,
                json.dumps(payload or {}, ensure_ascii=False),
            ),
        )
        return db.execute(
            "SELECT * FROM admin_review_items WHERE kind=? AND target_type=? AND target_id=?",
            (kind, target_type, int(target_id)),
        ).fetchone()


def record_domain_mismatch_review(
    *,
    video_id: int,
    parsed: dict[str, Any],
    current_video_type: str,
    title: str | None = None,
    creator_id: int | None = None,
) -> dict[str, Any] | None:
    """解析小分类判定器返回的 domain_mismatch 信号，写入 admin_review_items。

    失败语义：任何解析/校验异常都视为「不偏离」，不阻断主流程。
    """
    try:
        if not isinstance(parsed, dict):
            return None
        domain_mismatch = parsed.get("domain_mismatch")
        if not isinstance(domain_mismatch, dict):
            return None
        # 兼容模型可能输出的字符串 "true"/"false"
        suspect_raw = domain_mismatch.get("suspect")
        if isinstance(suspect_raw, str):
            suspect = suspect_raw.strip().lower() in ("true", "1", "yes")
        else:
            suspect = bool(suspect_raw)
        if not suspect:
            return None
        suggested = str(domain_mismatch.get("suggested_type") or "").strip()
        if suggested not in VIDEO_TYPES:
            return None
        current = str(current_video_type or "").strip()
        if suggested == current:
            return None
        reason = str(domain_mismatch.get("reason") or "").strip() or "视频内容疑似偏离当前大类"
        return _upsert_admin_review_item(
            kind="domain_mismatch",
            target_type="video",
            target_id=video_id,
            creator_id=creator_id,
            video_id=video_id,
            current_video_type=current or None,
            suggested_video_type=suggested,
            confidence=_optional_float(domain_mismatch.get("confidence")),
            title=title or "未知视频",
            reason=reason,
            payload={"raw_domain_mismatch": domain_mismatch, "current_video_type": current},
        )
    except Exception:
        return None


def _resolve_admin_review_item(kind: str, target_type: str, target_id: int) -> None:
    with get_db() as db:
        db.execute(
            """
            UPDATE admin_review_items
            SET status='resolved', updated_at=CURRENT_TIMESTAMP
            WHERE kind=? AND target_type=? AND target_id=? AND status='pending'
            """,
            (kind, target_type, int(target_id)),
        )


def _optional_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def record_political_misclass_review(
    *,
    video_id: int,
    signal: dict[str, Any] | None = None,
    current_video_type: str | None = None,
    reason: str | None = None,
) -> dict[str, Any] | None:
    """T2b 接线壳：标准总结判定出“疑似时政但归历史/社会”时写一条 admin 提醒。"""
    signal = signal or {}
    with get_db() as db:
        row = db.execute(
            """
            SELECT v.id AS video_id, v.title AS video_title, v.creator_id, c.name AS creator_name,
                   COALESCE(?, ctp.video_type, a.video_type, '通用类型') AS current_video_type
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            LEFT JOIN analyses a ON a.video_id = v.id AND a.is_official = 1
            WHERE v.id = ?
            ORDER BY a.id DESC
            LIMIT 1
            """,
            (current_video_type, video_id),
        ).fetchone()
    if not row:
        return None
    current = str(row.get("current_video_type") or "").strip()
    if current not in {"历史文明研究", "社会分析"}:
        return None
    return _upsert_admin_review_item(
        kind="political_misclass",
        target_type="video",
        target_id=video_id,
        creator_id=row.get("creator_id"),
        video_id=video_id,
        current_video_type=current,
        suggested_video_type="时政分析",
        confidence=_optional_float(signal.get("confidence") if isinstance(signal, dict) else None),
        title=row.get("video_title") or "疑似时政视频",
        reason=reason or str(signal.get("reason") or "疑似时政内容落在历史/社会大类，请人工复核。"),
        payload=signal,
    )


async def _maybe_record_political_review_from_summary(video_id: int, content_json: str | None) -> None:
    """T2b Path B：标准总结后，若内容疑似时政但落历史/社会，则落 admin 待复核。"""
    if not content_json:
        return
    try:
        data = json.loads(content_json)
    except (TypeError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return

    signal = None
    for key in (
        "political_misclass_review",
        "political_misclass_signal",
        "suspected_political_misclass",
        "疑似时政漏判",
        "时政漏判提醒",
    ):
        value = data.get(key)
        if isinstance(value, dict):
            signal = value
            break
        if value is True:
            signal = {"hit": True, "field": key}
            break

    # 标准总结里没有信号时，显式跑 Path B 判定器
    if not signal:
        with get_db() as db:
            # videos 表无 video_type 列；用 _video_type_expr 从 creator 偏好/分析推算当前大类
            row = db.execute(
                f"SELECT ({_video_type_expr('videos')}) AS video_type, title FROM videos WHERE id=?",
                (video_id,),
            ).fetchone()
        if not row:
            return
        current = row["video_type"]
        if current not in {"历史文明研究", "社会分析"}:
            return
        from app.services.prompts import build_political_misclassify_prompt
        prompt = build_political_misclassify_prompt(data, row["title"] or "", current)
        try:
            raw, _provider = await chat_completion(prompt, task="political_review", temperature=0)
            parsed = _parse_json_object(raw)
            if parsed.get("suggest_review") or parsed.get("is_political_suspect"):
                signal = {
                    "hit": True,
                    "current_video_type": current,
                    "当前大类": current,
                    "suggested_video_type": "时政分析",
                    "confidence": parsed.get("confidence"),
                    "reason": parsed.get("reason") or "标准总结判定疑似时政内容落在历史/社会大类。",
                }
        except Exception:
            return

    if not signal:
        return
    hit = signal.get("hit")
    if hit is False or signal.get("is_political") is False:
        return
    current = signal.get("current_video_type") or signal.get("current_type") or signal.get("当前大类")
    reason = signal.get("reason") or signal.get("理由") or "标准总结判定疑似时政内容落在历史/社会大类。"
    record_political_misclass_review(
        video_id=video_id,
        signal=signal,
        current_video_type=str(current).strip() if current else None,
        reason=str(reason),
    )

async def _partition_prior_for_video(video_id: int) -> dict[str, Any] | None:
    """Phase B：无 UP主偏好时，用 B站分区给新 UP主一个粗默认类型。"""
    import asyncio

    with get_db() as db:
        row = db.execute(
            """
            SELECT c.id AS creator_id, c.mid
            FROM videos v
            JOIN creators c ON c.id = v.creator_id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
    if not row or not row.get("creator_id") or not row.get("mid"):
        return None
    try:
        from app.services.creator_tags import get_creator_tags

        partitions = await asyncio.wait_for(
            get_creator_tags(int(row["creator_id"]), int(row["mid"])),
            timeout=15,
        )
        filtered = [str(item).strip() for item in partitions if str(item).strip() and str(item).strip() != "未分类"]
        prior = partition_category_prior(filtered)
        prior["partitions"] = filtered
        return prior
    except Exception as exc:
        logger.warning("partition prior failed for video %d: %s", video_id, exc)
        return None

def _check_creator_domain_exception_ratio(
    creator_id: int,
    current_video_type: str,
    creator_name: str | None = None,
) -> dict[str, Any] | None:
    """B5：当 UP主 名下官方分析视频的有效大类偏离占比超过阈值时，
    生成/更新一条 domain_mismatch_creator 复核项（幂等）。
    """
    try:
        with get_db() as db:
            rows = db.execute(
                f"""
                SELECT v.id, {_video_type_expr('v')} AS video_type
                FROM videos v
                WHERE v.creator_id = ?
                  AND EXISTS (
                    SELECT 1 FROM analyses a
                    WHERE a.video_id = v.id AND a.is_official = 1
                  )
                """,
                (creator_id,),
            ).fetchall()
        if not rows:
            return None
        counts: dict[str, int] = {}
        for row in rows:
            vt = str(row["video_type"] or "未分类").strip()
            counts[vt] = counts.get(vt, 0) + 1
        total = len(rows)
        current = str(current_video_type or "未分类").strip()
        exception_count = total - counts.get(current, 0)
        ratio = exception_count / total if total else 0.0
        if ratio <= CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD:
            return {
                "status": "below_threshold",
                "current_video_type": current,
                "exception_count": exception_count,
                "exception_ratio": ratio,
                "threshold": CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD,
            }
        non_current_counts = {vt: c for vt, c in counts.items() if vt != current}
        if not non_current_counts:
            return {
                "status": "below_threshold",
                "current_video_type": current,
                "exception_count": exception_count,
                "exception_ratio": ratio,
                "threshold": CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD,
            }
        suggested_video_type = max(non_current_counts, key=non_current_counts.get)
        if suggested_video_type not in VIDEO_TYPES:
            return None
        review_item = _upsert_admin_review_item(
            kind="domain_mismatch_creator",
            target_type="creator",
            target_id=creator_id,
            creator_id=creator_id,
            current_video_type=current_video_type,
            suggested_video_type=suggested_video_type,
            confidence=round(ratio, 4),
            title=creator_name or f"UP主 {creator_id}",
            reason=f"该 UP主 {total} 条官方分析视频中，{exception_count} 条({ratio:.0%})有效大类偏离当前「{current_video_type}」；主域疑似为「{suggested_video_type}」，建议复核默认大类。",
            payload={
                "suggested_video_type": suggested_video_type,
                "current_video_type": current,
                "exception_count": exception_count,
                "exception_ratio": ratio,
                "total": total,
                "video_type_distribution": counts,
                "threshold": CREATOR_DOMAIN_EXCEPTION_RATIO_THRESHOLD,
            },
        )
        return {
            "status": "review_pending",
            "suggested_video_type": suggested_video_type,
            "exception_count": exception_count,
            "exception_ratio": ratio,
            "review_item": review_item,
        }
    except Exception:
        return None


def _apply_creator_aggregate_preference(creator_id: int) -> dict[str, Any]:
    """Phase C：官方分析满 3 条后，用每条视频自己的 B站分区信号做 60% 多数票。

    注意：这里不能再用 analyses.video_type 投票。那些分析可能继承了 UP主默认类型，
    会形成“用自己的结论证明自己”的循环。videos.category 存的是 B站给单条视频的分区，
    再经 partition_category_prior 映射为大类，是独立于 creator preference 的信号。
    """
    with get_db() as db:
        creator = db.execute("SELECT * FROM creators WHERE id = ?", (creator_id,)).fetchone()
        if not creator:
            return {"status": "skipped", "reason": "creator_not_found"}
        preference = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
        current_row = db.execute(
            """
            SELECT COALESCE(
              (SELECT ctp.video_type FROM creator_type_preferences ctp WHERE ctp.creator_id = ?),
              (SELECT a.video_type
               FROM analyses a
               JOIN videos av ON av.id = a.video_id
               WHERE av.creator_id = ? AND a.is_official = 1
               ORDER BY a.id DESC LIMIT 1),
              '未分类'
            ) AS current_video_type
            """,
            (creator_id, creator_id),
        ).fetchone()
        current_video_type = str((current_row or {}).get("current_video_type") or "未分类").strip()
        rows = db.execute(
            """
            SELECT v.id, v.category
            FROM videos v
            WHERE v.creator_id = ?
              AND EXISTS (
                SELECT 1 FROM analyses a
                WHERE a.video_id = v.id
                  AND a.is_official = 1
              )
            ORDER BY v.saved_at DESC, v.id DESC
            """,
            (creator_id,),
        ).fetchall()
        counts: dict[str, int] = {}
        signal_samples: list[dict[str, Any]] = []
        missing = 0
        for row in rows:
            partition = str(row["category"] or "").strip()
            if not partition:
                missing += 1
                continue
            prior = partition_category_prior([partition])
            video_type = str(prior.get("video_type") or "").strip()
            signal = {
                "video_id": int(row["id"]),
                "partition": partition,
                "video_type": video_type or None,
                "confidence": prior.get("confidence"),
                "reason": prior.get("reason") or "",
            }
            if len(signal_samples) < 20:
                signal_samples.append(signal)
            if video_type in VIDEO_TYPES:
                counts[video_type] = counts.get(video_type, 0) + 1
        total = sum(counts.values())
        if total < 3 or not counts:
            return {
                "status": "skipped",
                "reason": "not_enough_partition_signals",
                "official_total": len(rows),
                "total": total,
                "counts": counts,
                "missing_category": missing,
                "signal_samples": signal_samples,
            }
        video_type, count = max(counts.items(), key=lambda item: item[1])
        confidence = round(count / total, 4)
        if confidence < 0.6:
            return {
                "status": "skipped",
                "reason": "no_majority",
                "official_total": len(rows),
                "total": total,
                "counts": counts,
                "confidence": confidence,
                "missing_category": missing,
                "signal_samples": signal_samples,
            }
        review_item = None
        if video_type != current_video_type:
            review_item = _upsert_admin_review_item(
                kind="creator_aggregate_mismatch",
                target_type="creator",
                target_id=creator_id,
                creator_id=creator_id,
                current_video_type=current_video_type,
                suggested_video_type=video_type,
                confidence=confidence,
                title=creator.get("name") or f"UP主 {creator_id}",
                reason=f"聚合建议「{video_type}」({confidence:.0%})，但当前大类是「{current_video_type}」；请人工复核。",
                payload={
                    "official_total": len(rows),
                    "total": total,
                    "counts": counts,
                    "missing_category": missing,
                    "signal_samples": signal_samples,
                    "preference_source": preference.get("source") if preference else None,
                },
            )
            status = "review_pending"
        else:
            _resolve_admin_review_item("creator_aggregate_mismatch", "creator", creator_id)
            status = "confirmed"
        updated = db.execute("SELECT * FROM creator_type_preferences WHERE creator_id = ?", (creator_id,)).fetchone()
        # B5：在聚合任务里顺带检查 UP主 例外占比治理信号
        domain_exception_signal = _check_creator_domain_exception_ratio(
            creator_id,
            current_video_type,
            creator_name=creator.get("name"),
        )
        return {
            "status": status,
            "creator_id": creator_id,
            "video_type": current_video_type,
            "suggested_video_type": video_type,
            "confidence": confidence,
            "official_total": len(rows),
            "total": total,
            "counts": counts,
            "missing_category": missing,
            "signal_samples": signal_samples,
            "preference": updated,
            "review_item": review_item,
            "domain_exception_signal": domain_exception_signal,
        }

def _apply_creator_aggregate_preference_for_video(video_id: int) -> dict[str, Any]:
    with get_db() as db:
        row = db.execute("SELECT creator_id FROM videos WHERE id = ?", (video_id,)).fetchone()
    if not row or not row.get("creator_id"):
        return {"status": "skipped", "reason": "video_not_found"}
    return _apply_creator_aggregate_preference(int(row["creator_id"]))

def _get_artifact_or_404(artifact_id: int) -> dict[str, Any]:
    with get_db() as db:
        artifact = db.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    if not artifact:
        raise HTTPException(status_code=404, detail="artifact not found")

    library_root = LIBRARY_DIR.resolve()
    artifact_path = Path(artifact["path"]).expanduser().resolve()
    if not artifact_path.is_file() or library_root not in artifact_path.parents:
        raise HTTPException(status_code=404, detail="artifact file not found")
    artifact["resolved_path"] = str(artifact_path)
    return artifact

def _safe_library_file(path: str | None) -> Path | None:
    if not path:
        return None
    library_root = LIBRARY_DIR.resolve()
    candidate = Path(path).expanduser().resolve()
    if candidate.is_file() and library_root in candidate.parents:
        return candidate
    return None

def _delete_video_record(video_id: int) -> dict[str, Any]:
    with get_db() as db:
        video = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="video not found")
        # J18：只要已经进入项目就默认永久留档，引用数为 0 也不能物理删除。
        # 来源失效以后用独立状态呈现；法律/隐私清理须另立可审计流程，不能复用本端点。
        raise HTTPException(
            status_code=409,
            detail="项目内容默认永久留档，当前不提供物理删除；请使用来源失效/撤下流程，法律或隐私清理须另立审计流程。",
        )

# M7.4.B.7: 扣点骨架（本期 no-op，只记 0 点流水）

def _save_official_summary(video_id: int, conclusion: dict[str, Any]) -> dict[str, Any]:
    markdown = _official_conclusion_to_markdown(conclusion)
    if not markdown:
        return {"saved": False, "content": "", "paths": None, "provider": "bilibili-official", "model": "conclusion"}
    saved = save_summary_if_absent(
        video_id,
        "quick",
        "bilibili-official",
        "conclusion",
        markdown,
        json.dumps(conclusion, ensure_ascii=False),
    )
    if not saved:
        return {"saved": False, "content": "", "paths": None, "provider": "bilibili-official", "model": "conclusion"}
    paths = write_html_artifact(
        video_id,
        "quick_summary",
        markdown,
        title="B站AI总结",
        model_provider="bilibili-official",
        model_name="conclusion",
        prompt_template_id="bilibili:conclusion",
    )
    return {"saved": True, "content": markdown, "paths": paths, "provider": "bilibili-official", "model": "conclusion"}

async def _classify_and_save(video_id: int, metadata: dict[str, Any], context: str, *, note: str = "") -> dict[str, Any]:
    preference = _creator_type_preference(video_id)
    if preference and preference.get("video_type") in VIDEO_TYPES:
        video_type = preference["video_type"]
        content = note or "使用该 UP 主已绑定的视频类型完成分类。"
        content += f"\n\n分类：{video_type}"
        content += f"\n\n来源：UP主默认类型"
        parsed = {
            "type": video_type,
            "confidence": preference.get("confidence"),
            "reason": "使用该 UP 主已绑定的视频类型。",
            "source": "creator_type_preference",
        }
        version_id = save_analysis(video_id, video_type, "local-rule", "creator_type_preference", content, json.dumps(parsed, ensure_ascii=False), created_by=_current_user().get("id"))
        aggregate_result = _apply_creator_aggregate_preference_for_video(video_id) if _is_official_version("analyses", version_id) else {"status": "skipped", "reason": "not_official"}
        return {"content": content, "video_type": video_type, "provider": "local-rule", "model": "creator_type_preference", "creator_aggregate": aggregate_result}

    prior = await _partition_prior_for_video(video_id)
    if prior and prior.get("video_type") in VIDEO_TYPES:
        video_type = prior["video_type"]
        reason = str(prior.get("reason") or "B站分区先验命中。")
        content = note or "基于该 UP 主的 B站投稿分区完成初步分类。"
        content += f"\n\n分类：{video_type}"
        content += f"\n\n理由：{reason}"
        parsed = {
            "type": video_type,
            "confidence": prior.get("confidence"),
            "reason": reason,
            "source": "auto_partition",
            "partitions": prior.get("partitions") or [],
        }
        version_id = save_analysis(video_id, video_type, "local-rule", "partition_prior", content, json.dumps(parsed, ensure_ascii=False), created_by=_current_user().get("id"))
        confidence = prior.get("confidence")
        try:
            confidence_value = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            confidence_value = None
        _save_creator_type_preference(video_id, video_type, source="auto_partition", confidence=confidence_value)
        aggregate_result = _apply_creator_aggregate_preference_for_video(video_id) if _is_official_version("analyses", version_id) else {"status": "skipped", "reason": "not_official"}
        return {"content": content, "video_type": video_type, "provider": "local-rule", "model": "partition_prior", "creator_aggregate": aggregate_result}

    video_type, parsed, provider = await _classify_video(metadata, context)
    reason = parsed.get("reason") if isinstance(parsed, dict) else ""
    content = note or "基于当前已保存内容完成初步分类。"
    content += f"\n\n分类：{video_type}"
    if reason:
        content += f"\n\n理由：{reason}"
    version_id = save_analysis(video_id, video_type, provider.name, provider.model, content, json.dumps(parsed, ensure_ascii=False), created_by=_current_user().get("id"))
    confidence = parsed.get("confidence") if isinstance(parsed, dict) else None
    try:
        confidence_value = float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        confidence_value = None
    _save_creator_type_preference(video_id, video_type, source="auto_classification", confidence=confidence_value)
    aggregate_result = _apply_creator_aggregate_preference_for_video(video_id) if _is_official_version("analyses", version_id) else {"status": "skipped", "reason": "not_official"}
    return {"content": content, "video_type": video_type, "provider": provider.name, "model": provider.model, "creator_aggregate": aggregate_result}

async def _generate_formal_summary(video_id: int, metadata: dict[str, Any], transcript: str) -> dict[str, Any]:
    # 注意：模板里含字面量 JSON 大括号（如 {"主题":"..."}），不能用 str.format（会当成占位符报
    # KeyError: '"主题"'）。改为只精确替换这 4 个占位符，保留模板中所有字面量大括号。
    prompt = (
        FORMAL_SUMMARY_JSON_PROMPT
        .replace("{title}", str(metadata.get("title", "")))
        .replace("{creator}", str((metadata.get("owner") or {}).get("name", "")))
        .replace("{description}", str(metadata.get("desc", "")))
        .replace("{transcript}", transcript[:40000])
    )
    with json_object_response():
        summary, provider = await chat_completion(prompt, task="formal_summary")
    summary = strip_leading_article_title(summary or "")
    if not summary.strip():
        raise LLMError("全文梳理缺少正文，不能落库")

    # P2.5: 尝试解析 LLM 输出的 JSON，提取结构化字段
    content_json = None
    try:
        raw = summary.strip()
        # 去掉可能的 markdown 代码块包裹
        if raw.startswith("```"):
            lines_json = raw.split("\n")
            if lines_json[0].startswith("```"):
                lines_json = lines_json[1:]
            if lines_json and lines_json[-1].strip() == "```":
                lines_json = lines_json[:-1]
            raw = "\n".join(lines_json)
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            content_json = json.dumps(parsed, ensure_ascii=False)
    except (json.JSONDecodeError, Exception) as e:
        logger.warning("formal_summary JSON parse failed for video %d: %s, using raw markdown", video_id, e)

    version_id = save_summary(
        video_id,
        "formal",
        provider.name,
        provider.model,
        summary,
        content_json=content_json,
        created_by=_current_user().get("id"),
        source_transcript_hash=transcript_content_hash(transcript),
    )
    run_mechanical_check(video_id)
    await _maybe_record_political_review_from_summary(video_id, content_json)
    paths = None
    if _is_official_version("summaries", version_id):
        paths = write_html_artifact(
            video_id,
            "formal_summary",
            summary,
            title="正式总结",
            model_provider=provider.name,
            model_name=provider.model,
            prompt_template_id="formal_summary:v2",
        )
    return {"content": summary, "content_json": content_json, "paths": paths, "provider": provider.name, "model": provider.model}

async def _classify_video(metadata: dict[str, Any], transcript: str) -> tuple[str, dict[str, Any], Any]:
    classify_prompt = CLASSIFY_PROMPT.format(
        video_types="、".join(VIDEO_TYPES),
        title=metadata.get("title", ""),
        description=metadata.get("desc", ""),
        transcript=transcript[:8000],
    )
    async def request(text: str) -> tuple[str, Any]:
        return await chat_completion(text, task="classification", temperature=0)

    def validate(raw: str) -> OutputCheck:
        data = parse_llm_json_sync(raw, dump_on_fail=False)
        if not isinstance(data, dict) or not isinstance(data.get("type"), str) or data["type"] not in VIDEO_TYPES:
            return OutputCheck(error="type 必须是原候选中的视频类型。")
        return OutputCheck(data, cleaned=not raw_json_is_object(raw))

    classification, provider = await request(classify_prompt)
    try:
        checked = await calibrate_structured_output(
            classification, provider, prompt=classify_prompt, stage="classification_video_type",
            validate=validate, request=request,
        )
    except LLMError:
        return "通用类型", {"type": "通用类型", "raw": classification}, provider
    if checked.error is not None:
        return "通用类型", {"type": "通用类型", "raw": checked.raw}, provider
    return checked.value["type"], checked.value, provider

async def _generate_analysis(
    video_id: int,
    metadata: dict[str, Any],
    transcript: str,
    template_id: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    # M34.5: template_id 指定=用户在右栏下拉显式选了某 prompt 变体生成
    chosen_template = None
    if template_id:
        with get_db() as db:
            chosen_template = db.execute("SELECT * FROM prompt_templates WHERE id=? AND enabled=1", (template_id,)).fetchone()
    video_sub_category = None
    if chosen_template:
        video_sub_category = chosen_template.get("video_type") if chosen_template.get("parent_category") else None
        video_type = chosen_template.get("parent_category") or chosen_template["video_type"]
        parsed = {"type": video_type, "sub_category": video_sub_category, "source": "selected_prompt_template", "template_id": template_id}
        framework = chosen_template.get("prompt_text")
        # M34: 只有官方默认模板生成的分析才有资格占对外"第一格"；用户选的命名变体一律非官方
        official_eligible = bool(chosen_template.get("is_default"))
        used_template_id = template_id
    else:
        # R4（2026-08-12 产品方拍板）：关闭迁移期降级——官方类型化分析必须以当前知识分类为
        # 硬前置（blueprint 总纲第 6 条依赖链铁律）。无当前分类（判定失败/尚未分类）或非知识类
        # → 直接跳过：不跑旧分类器、不生成旧模板链分析。用户自制 prompt（chosen_template）
        # 不受影响；depth==1（待细分）有分类记录，走新链用一级镜头兜底，不受影响。
        with get_db() as db:
            current_classification = db.execute(
                "SELECT * FROM video_classifications WHERE video_id=? AND is_current=1", (video_id,)
            ).fetchone()
        if not current_classification:
            append_job_log(job_id, "R4：无当前知识分类（判定失败或尚未分类），跳过官方类型化分析（不再回退旧模板链）")
            return {
                "skipped": True,
                "reason": "no_current_classification",
                "video_type": "",
                "content": "",
                "note": "无当前知识分类（判定失败或尚未分类），按依赖链硬前置不生成官方类型化分析",
            }
        if str(current_classification.get("knowledge_status") or "") == "non_knowledge":
            # 双保险：外层 _generate_video_artifact 已按 not_recommended 锁死，这里再兜底
            append_job_log(job_id, "R4：系统判定为非知识类，跳过官方类型化分析")
            return {
                "skipped": True,
                "reason": "not_recommended",
                "video_type": "",
                "content": "",
                "note": "系统判定该视频为非知识类，不生成官方类型化分析",
            }
        official_eligible = True
    writing_composition: dict[str, Any] | None = None
    # 默认写作仅用当前分类组合。组合前重新校验，前置失效必须停止。
    if not chosen_template:
        with get_db() as db:
            current_classification = db.execute(
                "SELECT id FROM video_classifications WHERE video_id=? AND is_current=1", (video_id,)
            ).fetchone()
            if not current_classification:
                append_job_log(job_id, "R4：写作前当前分类已失效，停止官方类型化分析")
                return {
                    "skipped": True,
                    "reason": "no_current_classification",
                    "video_type": "",
                    "content": "",
                    "note": "写作前当前知识分类已失效，请先补齐分类",
                }
            try:
                writing_composition = prompt_composer.compose_typed_writing(
                    db, int(current_classification["id"]), save=True,
                )
            except ValueError as exc:
                append_job_log(job_id, f"R4：新分类地基不全，跳过类型化分析：{exc}")
                logger.warning("写作 pass 组合失败，跳过类型化分析：video_id=%s reason=%s", video_id, exc)
                return {
                    "skipped": True,
                    "reason": "classification_ground_missing",
                    "video_type": "",
                    "content": "",
                    "note": f"新分类地基不全，跳过类型化分析：{exc}",
                }
    if writing_composition:
        analysis_prompt = writing_composition["final_prompt"]
        video_type = writing_composition["analysis_type_name"]
        parsed = {
            "pipeline_version": "writing-pass-v1",
            "writing": {
                "composition_id": writing_composition["composition_id"],
                "final_hash": writing_composition["final_hash"],
                "analysis_type_id": writing_composition["analysis_type_id"],
                "protocol_version": prompt_composer.WRITING_PROTOCOL_VERSION,
            },
            "structure": {
                "status": "pending",
                "anchor_schema_version": "article-anchor-v1",
                "components": [],
            },
        }
        used_template_id = f"typed-writing:{writing_composition['analysis_type_id']}"
        video_sub_category = None
    else:
        analysis_prompt = build_analysis_prompt(
            video_type=video_type,
            title=metadata.get("title", ""),
            creator=(metadata.get("owner") or {}).get("name", ""),
            description=metadata.get("desc", ""),
            transcript=transcript[:30000],
            framework=framework,
        )
    if job_id and writing_composition:
        update_job(job_id, stage="writing", stage_label="第一遍：正在写分析文章", progress=76, video_id=video_id)
        append_job_log(job_id, "第一遍写作调用开始")
    writing_started = time.perf_counter()
    try:
        analysis, provider = await chat_completion(analysis_prompt, task="deep_analysis")
    except LLMSafetyEmpty as exc:
        if official_eligible:
            return {**_safety_refusal_result(video_id, "analysis", exc, job_id), "video_type": ""}
        raise LLMSafetyEmpty(safety_refusal.REASON) from None
    if not isinstance(analysis, str) or not analysis.strip():
        raise LLMError("专题写作返回空正文，拒绝发布和收费")
    # 原始第一遍底稿不可被机械排版/补全/第二遍结构化覆盖。
    parsed.setdefault("writing", {})["draft_markdown"] = analysis
    notes = []
    if writing_composition:
        source_sentences = writing_composition.get("transcript", transcript).splitlines()
        analysis, notes = subject_correction_notes.split(analysis, source_sentences)
        if not subject_correction_notes.has_article(analysis):
            raise LLMError("专题写作缺少正文，拒绝发布和收费")
    analysis = strip_leading_article_title(analysis)
    if not analysis.strip():
        raise LLMError("专题写作只有总标题，缺少正文")
    writing_duration_ms = round((time.perf_counter() - writing_started) * 1000)
    # C7：回退可见性——记下「本次是否发生回退、最终用谁、原计划是谁」。
    # 只读比较（实际 provider vs resolve_provider 的主 provider），不改回退策略。
    _planned_name, _planned_model = planned_provider("deep_analysis")
    parsed["model_meta"] = {
        "provider": provider.name,
        "model": provider.model,
        "planned_provider": _planned_name,
        "planned_model": _planned_model,
        "fallback_used": bool(provider.name != _planned_name or provider.model != _planned_model),
    }
    if writing_composition:
        parsed["writing"]["metrics"] = {
            "input_prompt_chars": len(analysis_prompt),
            "output_article_chars": len(analysis),
            "duration_ms": writing_duration_ms,
        }
        if job_id:
            append_job_log(job_id, f"第一遍写作完成：{writing_duration_ms}ms，正文 {len(analysis)} 字")
    analysis_ok, analysis_reason = check_free_text_sane(analysis)
    if not analysis_ok:
        logger.warning("类型化分析自由文本健全检查：video_id=%s reason=%s", video_id, analysis_reason)
        archive_llm_output(analysis, task="analysis_free_text_sanity", reason=analysis_reason)
    if not writing_composition:
        analysis, disclaimer_fixed = analysis_protocol.normalize_disclaimer_section(analysis)
        if disclaimer_fixed and job_id:
            append_job_log(job_id, "已机械修正文末「存疑与需核验」格式（粗体行 → 编号 ## 章节）")

    # C10：写后机械校验——应有「关键人物」节却没有 → 显式告警（默认不自动重跑）。
    # 重跑开关开启时用同一写作组合重写一次；官方链仍按主模型路由。
    kp = _key_people_check(video_id, analysis, job_id)
    if kp["missing"] and _key_people_rerun_enabled() and writing_composition:
        try:
            rerun_model = None
            if not official_model_enabled():
                rerun_model = str(load_llm_config().get("fallback_model") or "").strip() or None
            if job_id:
                append_job_log(job_id, f"C10 重跑开关开启：以 {rerun_model or '默认主模型'} 重写一次关键人物缺失的文章")
            new_article, rerun_provider = await chat_completion(
                writing_composition["final_prompt"], task="deep_analysis", model=rerun_model,
            )
            new_article, new_notes = subject_correction_notes.split(new_article, source_sentences)
            new_article = strip_leading_article_title(new_article)
            kp_after = _key_people_check(video_id, new_article, job_id)
            if subject_correction_notes.has_article(new_article) and not kp_after["missing"]:
                analysis = new_article
                notes = new_notes
                kp = kp_after
                if job_id:
                    append_job_log(
                        job_id,
                        f"C10 重跑成功：模型（{rerun_provider.name}/{rerun_provider.model}）补齐「关键人物」节，采用重写正文",
                    )
            else:
                if job_id:
                    append_job_log(
                        job_id,
                        f"C10 重跑后仍缺「关键人物」节（{rerun_provider.name}/{rerun_provider.model}）——保留原正文，不再循环重试",
                    )
        except Exception as rerun_exc:
            if job_id:
                append_job_log(job_id, f"C10 重跑失败（{rerun_exc.__class__.__name__}），保留原正文：{str(rerun_exc)[:200]}")
    # 校验结果写入 parsed（_record_analysis_provenance 读取落 provenance.key_people_missing）
    parsed.setdefault("mechanical_checks", {})["key_people_missing"] = bool(kp.get("missing"))
    parsed["mechanical_checks"]["key_people_detail"] = kp

    # C8：写作后多轮拆分——② 机械轮（检出缺失）+ ③ 检核补全轮（LLM 补全）。
    # 只在走新写作 pass（writing_composition）时执行；旧模板链不动。失败不阻断，保留原正文。
    if writing_composition:
        try:
            analysis, missing_info = _mechanical_refine(analysis, transcript, job_id)
            parsed["mechanical_checks"]["c8_mechanical"] = missing_info
            refined, refine_result = await _check_and_supplement(analysis, missing_info, transcript, job_id)
            parsed["mechanical_checks"]["c8_refine"] = refine_result
            if refine_result.get("supplemented"):
                refined, _ = subject_correction_notes.split(refined, ())
                refined = strip_leading_article_title(refined)
                if subject_correction_notes.has_article(refined):
                    analysis = refined
            if job_id:
                append_job_log(
                    job_id,
                    f"C8③检核补全：{refine_result.get('duration_ms')}ms，输入 {refine_result.get('input_prompt_chars', 0)} 字，"
                    f"输出 {refine_result.get('output_article_chars', 0)} 字，补全={refine_result.get('supplemented')}（{refine_result.get('reason')}）",
                )
        except Exception as refine_exc:
            if job_id:
                append_job_log(job_id, f"C8②③失败（{refine_exc.__class__.__name__}），保留原正文：{str(refine_exc)[:200]}")

    if notes:
        parsed["structure"]["correction_notes"] = notes
    version_id = save_analysis(
        video_id, video_type, provider.name, provider.model, analysis,
        json.dumps(parsed, ensure_ascii=False),
        created_by=_current_user().get("id"),
        origin=_artifact_origin(),  # E2: 服务令牌批次产物归属 system，署名显示"系统"
        is_official=(None if official_eligible else False),
        prompt_template_id=used_template_id,
        sub_category=video_sub_category,
        source_transcript_hash=transcript_content_hash(transcript),
        # 记下产出它的组合：组合里存着 taxonomy_version_id 与各模块版本快照，
        # 这是"这篇分析写于哪套知识坐标"的唯一可靠依据（走旧模板链时为 None）。
        composition_id=(writing_composition or {}).get("composition_id"),
    )
    # 第二次调用只处理已落库的自然文章；失败不影响文章本身的展示与后续抽卡。
    structure_result: dict[str, Any] | None = None
    if writing_composition:
        structure_result = await run_structuring_pass_for_analysis(
            video_id, version_id, analysis, parsed=parsed, job_id=job_id,
        )
    run_mechanical_check(video_id)
    paths = None
    aggregate_result = {"status": "skipped", "reason": "not_official"}
    if _is_official_version("analyses", version_id):
        aggregate_result = _apply_creator_aggregate_preference_for_video(video_id)
        paths = write_html_artifact(
            video_id,
            "analysis",
            analysis,
            title=f"{video_type}深度分析",
            model_provider=provider.name,
            model_name=provider.model,
            prompt_template_id=used_template_id,
        )
    return {
        "content": analysis,
        "video_type": video_type,
        "paths": paths,
        "provider": provider.name,
        "model": provider.model,
        "creator_aggregate": aggregate_result,
        "structure_status": structure_result.get("status") if structure_result else None,
        "analysis_id": version_id,
        **({"safety_empty": True, "reason": safety_refusal.REASON}
           if structure_result and structure_result.get("safety_empty") else {}),
    }


def _record_analysis_provenance(video_id: int, analysis_id: int, parsed: dict[str, Any]) -> None:
    """把一次新分析的关键条件写成可查询的数据库记录。

    正文 JSON 仍保留完整细节；本表只做索引，供后续批量挑样、去重和跨 Agent 交接。
    历史版本不回填，避免把旧链路误标为新框架。
    """
    if str(parsed.get("pipeline_version") or "") != "writing-pass-v1":
        return
    writing = parsed.get("writing") if isinstance(parsed.get("writing"), dict) else {}
    structure = parsed.get("structure") if isinstance(parsed.get("structure"), dict) else {}
    # C10：写后机械校验结果（由 _generate_analysis 写入 parsed.mechanical_checks）
    kp_missing = (parsed.get("mechanical_checks") or {}).get("key_people_missing")
    _ensure_provenance_columns()
    with get_db() as db:
        row = db.execute(
            "SELECT model_provider, model_name, source_transcript_hash FROM analyses WHERE id=? AND video_id=?",
            (analysis_id, video_id),
        ).fetchone()
        if not row:
            return
        db.execute(
            """
            INSERT INTO analysis_provenance (
              analysis_id, video_id, pipeline_version, analysis_type_id,
              writing_protocol_version, writing_composition_id, writing_prompt_hash,
              structuring_protocol_version, structuring_composition_ids_json,
              model_provider, model_name, source_transcript_hash, structure_status,
              component_count, warning_count, key_people_missing, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(analysis_id) DO UPDATE SET
              analysis_type_id=excluded.analysis_type_id,
              writing_protocol_version=excluded.writing_protocol_version,
              writing_composition_id=excluded.writing_composition_id,
              writing_prompt_hash=excluded.writing_prompt_hash,
              structuring_protocol_version=excluded.structuring_protocol_version,
              structuring_composition_ids_json=excluded.structuring_composition_ids_json,
              model_provider=excluded.model_provider,
              model_name=excluded.model_name,
              source_transcript_hash=excluded.source_transcript_hash,
              structure_status=excluded.structure_status,
              component_count=excluded.component_count,
              warning_count=excluded.warning_count,
              key_people_missing=COALESCE(excluded.key_people_missing, analysis_provenance.key_people_missing),
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                analysis_id,
                video_id,
                "writing-pass-v1",
                writing.get("analysis_type_id"),
                writing.get("protocol_version"),
                writing.get("composition_id"),
                writing.get("final_hash"),
                structure.get("protocol_version"),
                json.dumps(structure.get("composition_ids") or {}, ensure_ascii=False),
                row.get("model_provider"),
                row.get("model_name"),
                row.get("source_transcript_hash"),
                structure.get("status"),
                len(structure.get("components") or []),
                len(structure.get("warnings") or []),
                (1 if kp_missing else 0) if kp_missing is not None else None,
            ),
        )


def _preserve_insight_card_if_lost(
    deduped_components: list[dict[str, Any]],
    previous_components: list[dict[str, Any]],
    warnings: list[str],
) -> None:
    """核心洞见“重跑不丢失”保护。

    同一篇正文只重跑第二遍时，若旧版已有合法核心洞见、新调用却返回空，
    保留旧洞见并记录 warning；不修改洞见语义，也不凭空生成新洞见。
    """
    if any(component.get("type") == "insight_card" for component in deduped_components):
        return
    existing_component_ids = {
        str(component.get("component_id") or "")
        for component in deduped_components
    }
    new_coverage_ranges = [
        (int(cov["start_offset"]), int(cov["end_offset"]))
        for component in deduped_components
        if isinstance((cov := component.get("coverage")), dict)
        and isinstance(cov.get("start_offset"), int)
        and isinstance(cov.get("end_offset"), int)
    ]
    for old_component in previous_components:
        if old_component.get("type") != "insight_card":
            continue
        items = old_component.get("items")
        if not isinstance(items, list) or not items:
            continue
        statements = [
            str(item.get("statement") or "").strip()
            for item in items
            if isinstance(item, dict)
        ]
        if not any(statements):
            continue
        preserved = dict(old_component)
        old_cid = str(preserved.get("component_id") or "insight_card")
        cid = old_cid
        if cid in existing_component_ids:
            cid = f"preserved_{old_cid}"
            preserved["component_id"] = cid
        preserved_cov = preserved.get("coverage")
        if isinstance(preserved_cov, dict):
            cs = preserved_cov.get("start_offset")
            ce = preserved_cov.get("end_offset")
            if (
                isinstance(cs, int)
                and isinstance(ce, int)
                and any(
                    cs < prev_end and prev_start < ce
                    for prev_start, prev_end in new_coverage_ranges
                )
            ):
                preserved.pop("coverage", None)
                warnings.append(f"insight_card_preserved_coverage_dropped:{cid}")
        deduped_components.append(preserved)
        existing_component_ids.add(cid)
        stmt_preview = next((s for s in statements if s), "")[:30]
        warnings.append(f"insight_card_preserved_from_previous_run:{cid}:{stmt_preview}")
        break  # 只保护一张核心洞见


async def run_structuring_pass_for_analysis(
    video_id: int,
    analysis_id: int,
    article_markdown: str,
    *,
    parsed: dict[str, Any] | None = None,
    job_id: str | None = None,
    mode: str = "full_pipeline",
) -> dict[str, Any]:
    """只重跑组件整理，不改第一遍已经落库的文章正文。

    供完整生成链和小范围回归测试共用。结构化失败也会保存失败状态，
    但不会清空或改写 ``content_markdown``。
    """
    if not isinstance(parsed, dict):
        with get_db() as db:
            row = db.execute("SELECT content_json FROM analyses WHERE id=? AND video_id=?", (analysis_id, video_id)).fetchone()
        try:
            parsed = json.loads(row.get("content_json") or "{}") if row else {}
        except (TypeError, json.JSONDecodeError):
            parsed = {}
    structure_meta = parsed.setdefault("structure", {})
    if not isinstance(structure_meta, dict):
        structure_meta = {}
        parsed["structure"] = structure_meta
    structure_meta.setdefault("anchor_schema_version", "article-anchor-v1")
    # 完整两遍分析与“只补第二遍”的回填，页面对比语义不同；回填不能冒充重写过正文的新版。
    structure_meta["mode"] = mode
    structure_meta["protocol_version"] = prompt_composer.STRUCTURING_PROTOCOL_VERSION
    structure_meta["source_analysis_id"] = analysis_id
    structure_meta["status"] = "running"
    # 稳定性保护：记录本次覆盖前的旧组件，以便在“只重跑第二遍且新结果丢失核心洞见”时恢复。
    previous_structure = parsed.get("structure") if isinstance(parsed, dict) else None
    previous_components = (
        list((previous_structure or {}).get("components") or [])
        if isinstance(previous_structure, dict)
        else []
    )
    structure_meta["components"] = []
    refusal = None
    staged: dict[str, Any] | None = None
    structuring_started: float | None = None
    if job_id:
        append_job_log(job_id, "仅重跑组件：复用已保存正文，开始识别结构")
        update_job(job_id, stage="structuring", stage_label="正在识别文章组件", progress=20)
    try:
        structuring_started = time.perf_counter()
        with get_db() as db:
            current = db.execute(
                "SELECT id, analysis_type_id FROM video_classifications WHERE video_id=? AND is_current=1", (video_id,)
            ).fetchone()
            if not current:
                raise ValueError("该视频缺少当前分类，无法只重跑组件")
            type_id = str(current["analysis_type_id"] or "")
            staged = prompt_composer.compose_staged_structuring_passes(
                db, int(current["id"]), article_markdown, save=True,
            )
        stage_2a_duration_ms = round((time.perf_counter() - structuring_started) * 1000)
        # C8：role_relation（关键人物）改由 2C 从全文识别人物，2B 不再出它（避免被因果/时间线吸收）。
        relation_types = (set(analysis_protocol.RELATION_COMPONENT_TYPES) | set(analysis_protocol.GENERIC_RELATION_TYPES)) - {"role_relation"}
        all_components: list[dict[str, Any]] = []
        all_quotes: list[dict[str, Any]] = []
        all_decisions: list[dict[str, Any]] = []
        all_warnings: list[str] = []
        stage_metrics: dict[str, Any] = {
            "2a": {
                "relation_candidate_count": len(staged["relation_candidates"]),
                "semantic_candidate_count": len(staged["semantic_candidates"]),
                "duration_ms": stage_2a_duration_ms,
            },
            "2b": {
                "batch_count": len(staged["relation_batches"]),
                "concurrency_limit": STRUCTURING_MAX_CONCURRENCY,
                "coverage_assignment": "anchor_mechanical",
                "batches": [],
            },
            "2c": {"batch_count": len(staged["semantic_batches"]), "concurrency_limit": STRUCTURING_MAX_CONCURRENCY, "batches": []},
            "2p": {"batch_count": len(staged.get("stock_summary_batches") or []), "concurrency_limit": STRUCTURING_MAX_CONCURRENCY, "batches": []},
        }
        relation_batch_total = len(staged["relation_batches"])
        semantic_batch_total = len(staged["semantic_batches"])
        stock_summary_batch_total = len(staged.get("stock_summary_batches") or [])

        async def request_components(prompt: str, model: str | None = None) -> tuple[str, Any]:
            with json_object_response():
                return await asyncio.wait_for(
                    chat_completion(prompt, task="deep_analysis", temperature=0, model=model),
                    timeout=STRUCTURING_WALL_TIMEOUT_SECONDS,
                )

        async def run_batch(spec: dict[str, Any]) -> dict[str, Any]:
            batch = spec["batch"]
            stage = str(spec["stage"])
            stage_total = int(spec["stage_total"])
            started = time.perf_counter()
            metric: dict[str, Any] = {
                "batch_index": batch["batch_index"],
                "candidate_count": len(batch["candidates"]),
                "input_prompt_chars": len(batch["final_prompt"]),
                "composition_id": batch.get("composition_id"),
                "concurrency_limit": STRUCTURING_MAX_CONCURRENCY,
            }
            result: dict[str, Any] = {
                "stage": stage, "batch_index": batch["batch_index"], "metric": metric,
                "components": [], "inline_quotes": [], "candidate_decisions": [], "warnings": [],
            }
            if job_id:
                label = f"正在识别组件 {stage} 第 {batch['batch_index']}/{stage_total} 批（最多并发 {STRUCTURING_MAX_CONCURRENCY}）"
                append_job_log(job_id, label)
                update_job(job_id, stage="structuring", stage_label=label, progress=20)
            allowed_types = set(spec["allowed_types"])
            prompt = batch["final_prompt"]
            attempt_log: list[str] = []
            retry_models = _structuring_retry_models()
            last: dict[str, Any] | None = None
            metric["validation_corrections"] = 0
            transport_retries = 0

            def component_check(raw: str) -> OutputCheck:
                namespaced = analysis_protocol.namespace_structuring_component_ids(
                    raw, f"{stage.lower()}_{batch['batch_index']:02d}_",
                )
                cleaned = analysis_protocol.clean_structuring_output(
                    namespaced, article_markdown, candidates=batch.get("candidates"),
                    allowed_types=allowed_types, derive_candidate_coverage=(stage == "2B"),
                    require_candidate_decisions=(stage == "2B"), analysis_type_id=type_id,
                )
                warnings = cleaned.get("warnings") or []
                error = None if cleaned.get("ok") else "；".join(warnings) or "组件字段或锚点未通过校验。"
                normalized = not raw_json_is_object(raw) or any(
                    marker in warning for warning in warnings for marker in ("_coerced", "_derived", "_recovered")
                )
                return OutputCheck(cleaned, error, normalized)

            def on_correction(error: str) -> None:
                metric["validation_corrections"] = 1
                attempt_log.append(f"原输出未通过：{error[:160]}")
                if job_id:
                    append_job_log(job_id, f"{stage} 批 {batch['batch_index']} 按校验反馈要求模型纠正输出")

            # 原调用按既有规则处理空响应和瞬时错误。一旦收到可校验的输出，
            # 只进一次统一校正，不再走外层模型轮换或再次生成。
            try:
                for attempt in range(1, STRUCTURING_BATCH_MAX_ATTEMPTS + 1):
                    model = retry_models[(attempt - 1) % len(retry_models)]
                    if attempt > 1:
                        transport_retries += 1
                        if job_id:
                            append_job_log(
                                job_id,
                                f"{stage} 批 {batch['batch_index']} 第 {attempt}/{STRUCTURING_BATCH_MAX_ATTEMPTS} 次重试（model={model or '默认链'}）",
                            )
                    try:
                        raw, provider = await request_components(prompt, model)
                    except (LLMError, asyncio.TimeoutError) as exc:
                        error = (
                            f"组件调用超过 {STRUCTURING_WALL_TIMEOUT_SECONDS:g} 秒（含进程内排队）"
                            if isinstance(exc, asyncio.TimeoutError)
                            else safety_refusal.REASON if isinstance(exc, LLMSafetyEmpty)
                            else (str(exc).strip() or exc.__class__.__name__)[:300]
                        )
                        last = {"ok": False, "error": error}
                        if isinstance(exc, LLMSafetyEmpty):
                            result["refusal"] = exc
                        attempt_log.append(f"第{attempt}次[model={model or '默认链'}]调用失败：{error[:160]}")
                        if attempt >= STRUCTURING_BATCH_MAX_ATTEMPTS or isinstance(exc, LLMSafetyEmpty):
                            break
                        await asyncio.sleep(_STRUCTURING_BATCH_BACKOFF(attempt))
                    else:
                        last = {"ok": False, "raw": raw, "provider_name": provider.name, "provider_model": provider.model}
                        instruction = "组件必须用原文章和候选，锚点必须逐字来自原文。"
                        if stage == "2P":
                            instruction += (
                                "有实质讨论的资产时，每个资产必须是一条 components[0].items 对象。"
                                "fallback_markdown 只写一句短文字；确实没有可收录资产才返回空 components。"
                            )
                        checked = await calibrate_structured_output(
                            raw, provider, prompt=prompt, stage=f"structuring_{stage.lower()}",
                            validate=component_check, request=request_components, instruction=instruction,
                            on_retry=on_correction, video_id=video_id, job_id=job_id,
                        )
                        last.update(ok=checked.error is None, raw=checked.raw, cleaned=checked.value, error=checked.error)
                        if checked.error:
                            attempt_log.append(f"校正后未通过：{checked.error[:160]}")
                        break
            except Exception as batch_exc:
                if isinstance(batch_exc, LLMSafetyEmpty):
                    result["refusal"] = batch_exc
                error = (safety_refusal.REASON if isinstance(batch_exc, LLMSafetyEmpty)
                         else (str(batch_exc).strip() or batch_exc.__class__.__name__)[:300])
                attempt_log.append(f"批次执行异常：{error[:160]}")
                last = {**(last or {}), "ok": False, "error": error}
            metric["retries"] = transport_retries + metric["validation_corrections"]
            metric["retry_attempts"] = attempt_log
            metric["duration_ms"] = round((time.perf_counter() - started) * 1000)
            if last and last.get("ok"):
                cleaned = last.get("cleaned") or {}
                metric.update({
                    "output_json_chars": len(last.get("raw") or ""),
                    "provider": last.get("provider_name"),
                    "model": last.get("provider_model"),
                })
                result["warnings"].extend([f"{stage.lower()}_batch_{batch['batch_index']:02d}:{warning}" for warning in cleaned.get("warnings", [])])
                metric["status"] = "completed"
                result["components"] = cleaned.get("components") or []
                result["inline_quotes"] = cleaned.get("inline_quotes") or []
                if stage == "2B":
                    result["candidate_decisions"] = cleaned.get("candidate_decisions") or []
            else:
                # C9 显式告警：写明重试次数、各次 model、失败原因——不再只有一句 batch_XX_failed
                reason = (last or {}).get("error") or "批次执行失败"
                metric["status"] = "failed"
                metric["output_json_chars"] = len((last or {}).get("raw") or "")
                retry_count = metric["retries"]
                detail = (
                    f"{stage}批{batch['batch_index']} 尝试 {len(attempt_log) or 1} 次（重试 {retry_count} 次）仍失败："
                    + ("；".join(attempt_log) if attempt_log else reason[:300])
                )
                result["warnings"].append(f"{stage.lower()}_batch_{batch['batch_index']:02d}_failed:{detail[:400]}")
                if (last or {}).get("raw"):
                    archive_llm_output(
                        last.get("raw"),
                        task=f"structuring_pass_{stage.lower()}",
                        reason=reason[:200] or "structuring_failed",
                    )
            return result

        batch_specs: list[dict[str, Any]] = [
            {"stage": "2B", "batch": batch, "allowed_types": relation_types, "stage_total": relation_batch_total}
            for batch in staged["relation_batches"]
        ]
        for batch in staged["semantic_batches"]:
            allowed = {"insight_card"} if batch.get("kind") == "insight" else {"concept_collection", "evidence_check", "role_relation"}
            batch_specs.append({"stage": "2C", "batch": batch, "allowed_types": allowed, "stage_total": semantic_batch_total})
        for batch in staged.get("stock_summary_batches") or []:
            batch_specs.append({"stage": "2P", "batch": batch, "allowed_types": {"stock_holdings_summary"}, "stage_total": stock_summary_batch_total})
        batch_results = await _run_bounded_structuring_batches(batch_specs, run_batch)
        # 并发完成顺序不能决定读者看到的顺序：统一按 2B→2C→2P、批次号合并。
        batch_results.sort(key=lambda item: (
            0 if item["stage"] == "2B" else (1 if item["stage"] == "2C" else 2),
            int(item["batch_index"]),
        ))
        for result in batch_results:
            refusal = refusal or result.get("refusal")
            stage = str(result["stage"])
            stage_metrics[stage.lower()]["batches"].append(result["metric"])
            all_components.extend(result["components"])
            all_quotes.extend(result["inline_quotes"])
            all_decisions.extend(result["candidate_decisions"])
            all_warnings.extend(result["warnings"])
        # 无人认领的连续列表候选统一审计（2026-08-03 保守修复）。
        # 代码不再替模型猜语义、不再强制生成 generic_parallel；只保留正文并记录 warning。
        # 必须在跨批合并之后（概念集豁免要看 2C 结果、模型 keep_text 标注已在清洗时写好）。
        analysis_protocol.audit_unclaimed_continuous_list_candidates(
            all_components, all_decisions, staged["relation_candidates"], article_markdown, all_warnings,
        )
        failed_batches = sum(1 for result in batch_results if result["metric"].get("status") == "failed")
        successful_batches = sum(1 for result in batch_results if result["metric"].get("status") == "completed")

        # 跨批次再做一次机械去重和同级 coverage 互斥。concept/evidence/金句没有 coverage，
        # 因此无论 2B 成败都不会被正文替换规则吞掉。
        deduped_components: list[dict[str, Any]] = []
        seen_component_ids: set[str] = set()
        occupied: list[tuple[int, int]] = []
        for component in all_components:
            component_id = str(component.get("component_id") or "")
            if not component_id or component_id in seen_component_ids:
                all_warnings.append(f"cross_batch_component_duplicate:{component_id or '?'}")
                continue
            seen_component_ids.add(component_id)
            coverage = component.get("coverage")
            if isinstance(coverage, dict):
                start, end = coverage.get("start_offset"), coverage.get("end_offset")
                if not isinstance(start, int) or not isinstance(end, int) or any(start < prev_end and prev_start < end for prev_start, prev_end in occupied):
                    component.pop("coverage", None)
                    all_warnings.append(f"cross_batch_coverage_overlap:{component_id}")
                else:
                    occupied.append((start, end))
            deduped_components.append(component)
        deduped_components, concept_merge_warnings = analysis_protocol.merge_concept_collections(
            deduped_components,
        )
        all_warnings.extend(concept_merge_warnings)

        deduped_quotes: list[dict[str, Any]] = []
        seen_quote_ranges: set[tuple[int, int]] = set()
        for quote_item in all_quotes:
            key = (int(quote_item.get("start_offset", -1)), int(quote_item.get("end_offset", -1)))
            if key in seen_quote_ranges:
                all_warnings.append("cross_batch_inline_quote_duplicate")
                continue
            seen_quote_ranges.add(key)
            deduped_quotes.append(quote_item)
        # 关系组件没有全局数量上限：只要文章确有结构就应展示。金句和证据属于
        # 附加阅读层，必须在跨批合并后机械限密，避免引言被圈满或一张证据卡塞十几项。
        deduped_components, deduped_quotes, additive_density_warnings = analysis_protocol.limit_additive_component_density(
            deduped_components, deduped_quotes, article_markdown,
        )
        all_warnings.extend(additive_density_warnings)

        # ── 持仓复盘股票汇总组件：全文只保留一张并固定到文末 ──
        # 这是 v11 持仓骨架的文末索引节，不依赖运行时 JSON 是否恰好保存了 sections。
        # 这样专属汇总卡总能稳定落在文章正文之后，而不是悬空或被放到随机章节。
        last_section_id = "stock_information_summary" if type_id == "portfolio_review" else None
        deduped_components = analysis_protocol.normalize_stock_holdings_summary(
            deduped_components, last_section_id, all_warnings, article_markdown,
        )

        # ── 核心洞见“重跑不丢失”保护 ──
        _preserve_insight_card_if_lost(deduped_components, previous_components, all_warnings)

        structuring_duration_ms = round((time.perf_counter() - structuring_started) * 1000)
        coverage_completion: dict[str, Any] = {
            "attempted": 0,
            "completed": sum(1 for component in deduped_components if component.get("coverage")),
            "status": "mechanical",
        }
        total_batches = len(staged["relation_batches"]) + len(staged["semantic_batches"]) + len(staged.get("stock_summary_batches") or [])
        status = "completed" if failed_batches == 0 else ("partial" if successful_batches else "failed")
        writing_meta = parsed.get("writing")
        if not isinstance(writing_meta, dict) or writing_meta.get("protocol_version") != prompt_composer.WRITING_PROTOCOL_VERSION:
            disclaimer_reason = analysis_protocol.check_disclaimer_section_malformed(article_markdown)
            if disclaimer_reason:
                all_warnings.append(f"disclaimer_section_malformed:{disclaimer_reason}")
        structure_meta.update({
            "status": status,
            "composition_ids": {
                "2b": [batch.get("composition_id") for batch in staged["relation_batches"] if batch.get("composition_id")],
                "2c": [batch.get("composition_id") for batch in staged["semantic_batches"] if batch.get("composition_id")],
                "2p": [batch.get("composition_id") for batch in staged.get("stock_summary_batches") or [] if batch.get("composition_id")],
            },
            "components": deduped_components,
            "inline_quotes": deduped_quotes,
            "candidate_decisions": all_decisions,
            "metrics": {
                "input_prompt_chars": sum(item.get("input_prompt_chars", 0) for stage in ("2b", "2c", "2p") for item in stage_metrics[stage]["batches"]),
                "output_json_chars": sum(item.get("output_json_chars", 0) for stage in ("2b", "2c", "2p") for item in stage_metrics[stage]["batches"]),
                "duration_ms": structuring_duration_ms,
                "candidate_count": len(staged["relation_candidates"]) + len(staged["semantic_candidates"]),
                "concurrency_limit": STRUCTURING_MAX_CONCURRENCY,
                "stages": stage_metrics,
                "total_batch_count": total_batches,
            },
            "warnings": all_warnings,
            "coverage_completion": coverage_completion,
        })
        if job_id:
            append_job_log(
                job_id,
                f"组件识别完成：{structuring_duration_ms}ms，2B {len(staged['relation_batches'])} 批、2C {len(staged['semantic_batches'])} 批、2D {len(staged.get('stock_summary_batches') or [])} 批，状态 {status}",
            )
    except Exception as exc:
        if isinstance(exc, LLMSafetyEmpty):
            refusal = exc
        readable_reason = safety_refusal.REASON if isinstance(exc, LLMSafetyEmpty) else str(exc).strip() or exc.__class__.__name__
        failure_meta: dict[str, Any] = {
            "status": "failed",
            "components": [],
            "warnings": [readable_reason[:300]],
        }
        if staged is not None and structuring_started is not None:
            failure_meta["metrics"] = {
                "input_prompt_chars": sum(len(batch["final_prompt"]) for batch in staged["relation_batches"] + staged["semantic_batches"] + list(staged.get("stock_summary_batches") or [])),
                "output_json_chars": 0,
                "duration_ms": round((time.perf_counter() - structuring_started) * 1000),
                "candidate_count": len(staged["relation_candidates"]) + len(staged["semantic_candidates"]),
            }
        structure_meta.update(failure_meta)
        logger.warning("结构化 pass 失败，保留自然文章：video_id=%s reason=%s", video_id, readable_reason)
    with get_db() as db:
        db.execute("UPDATE analyses SET content_json=? WHERE id=?", (json.dumps(parsed, ensure_ascii=False), analysis_id))
    _record_analysis_provenance(video_id, analysis_id, parsed)
    if job_id:
        count = len(structure_meta.get("components") or [])
        append_job_log(job_id, f"仅重跑组件结束：{structure_meta['status']}，保留 {count} 个组件")
        update_job(job_id, stage="structuring", stage_label="组件整理完成", progress=90)
    if refusal and structure_meta.get("status") != "completed":
        from app.services.version_chain import is_official_line
        with get_db() as db:
            owner = db.execute("SELECT prompt_template_id FROM analyses WHERE id=? AND video_id=?", (analysis_id, video_id)).fetchone()
        if owner and is_official_line(owner["prompt_template_id"]):
            safety_refusal.record(video_id, "analysis", refusal)
        return {**structure_meta, "safety_empty": True}
    return structure_meta


# ---- 实验性 2D：跨章节长逻辑链探测（显式测试入口，不改动现有 2A/2B/2C）----

async def run_cross_section_chain_probe(
    analysis_id: int,
    job_id: str | None = None,
) -> dict[str, Any]:
    """仅对 event_analysis 分析触发一次跨章节长逻辑链探测。

    输入为第一遍已落库的 ``content_markdown``；本轮不生成组件、不生成 coverage、不改文章。
    清洗后的结果写入 ``content_json.structure.cross_section_chain_probe``，并记录模型/耗时/Prompt composition。
    """
    started_at = time.time()
    started_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at))

    def log(message: str) -> None:
        if job_id:
            append_job_log(job_id, message)

    with get_db() as db:
        analysis = db.execute(
            "SELECT id, video_id, content_markdown, content_json FROM analyses WHERE id = ?",
            (analysis_id,),
        ).fetchone()
        if not analysis:
            raise HTTPException(status_code=404, detail="analysis not found")

        provenance = db.execute(
            "SELECT analysis_type_id FROM analysis_provenance WHERE analysis_id = ?",
            (analysis_id,),
        ).fetchone()
        analysis_type_id = (provenance or {}).get("analysis_type_id")
        if analysis_type_id != "event_analysis":
            raise HTTPException(
                status_code=400,
                detail=f"cross_section_chain_probe only supports event_analysis, got {analysis_type_id!r}",
            )

        video = db.execute("SELECT bvid FROM videos WHERE id = ?", (analysis["video_id"],)).fetchone()
        bvid = video["bvid"] if video else None

        classification = db.execute(
            "SELECT id FROM video_classifications WHERE video_id = ? AND is_current = 1",
            (analysis["video_id"],),
        ).fetchone()
        classification_id = classification["id"] if classification else None
        if classification_id is None:
            raise HTTPException(status_code=400, detail="video has no current classification")

    log("构建跨章节长逻辑链探测 Prompt")
    prompt = prompt_composer.build_cross_section_chain_probe_prompt(analysis["content_markdown"])

    with get_db() as db:
        modules = [{
            "module_id": 0,
            "layer": "probe",
            "module_key": "cross_section_chain_probe",
            "version": 1,
            "stage": "probe",
            "batch_index": 1,
        }]
        composition_id = prompt_composer.insert_composition(
            db,
            {
                "video_id": int(analysis["video_id"]),
                "purpose": "cross_section_chain_probe",
                "final_hash": prompt_composer.compute_final_hash(
                    modules, prompt, "cross-section-chain-probe-v1"
                ),
                "modules_json": json.dumps(modules, ensure_ascii=False),
                "final_prompt": prompt,
                "composer_version": prompt_composer.COMPOSER_VERSION,
                "protocol_version": "cross-section-chain-probe-v1",
                "classification_id": int(classification_id),
                "classification_snapshot_json": json.dumps(
                    {"analysis_type_id": analysis_type_id, "analysis_id": analysis_id},
                    ensure_ascii=False,
                ),
                "taxonomy_version_id": None,
                "analysis_types_version": None,
                "candidate_tree_hash": None,
                "classifier_policy_version": None,
            },
            prompt_composer.TYPED_COMPOSITION_REQUIRED,
        )

    log(f"调用模型进行跨章节长逻辑链探测（composition_id={composition_id}）")
    raw_output, provider = await chat_completion(prompt, task="cross_section_chain_probe")
    cleaned = analysis_protocol.clean_cross_section_chain_probe(raw_output, analysis["content_markdown"])

    elapsed_ms = int((time.time() - started_at) * 1000)
    finished_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    probe_meta = {
        "has_cross_section_chain": cleaned.get("has_cross_section_chain", False),
        "ring_count": len(cleaned.get("rings") or []),
        "reason": cleaned.get("reason", ""),
        "warnings": cleaned.get("warnings") or [],
        "model": {"provider": provider.name, "model_name": provider.model},
        "elapsed_ms": elapsed_ms,
        "composition_id": composition_id,
        "started_at": started_iso,
        "finished_at": finished_iso,
        "raw_output": raw_output,
        "cleaned": cleaned,
    }

    with get_db() as db:
        content = json.loads(analysis["content_json"] or "{}")
        if not isinstance(content, dict):
            content = {}
        structure = content.setdefault("structure", {})
        structure["cross_section_chain_probe"] = probe_meta
        db.execute(
            "UPDATE analyses SET content_json = ? WHERE id = ?",
            (json.dumps(content, ensure_ascii=False), analysis_id),
        )

    log(
        f"跨章节长逻辑链探测完成：has_chain={probe_meta['has_cross_section_chain']}, "
        f"rings={probe_meta['ring_count']}, elapsed_ms={elapsed_ms}"
    )
    if job_id:
        update_job(
            job_id,
            stage="probe",
            stage_label="跨章节长逻辑链探测完成",
            progress=100,
            result=probe_meta,
        )
    return probe_meta


def _validate_summary_points(raw: str) -> OutputCheck:
    data = parse_llm_json_sync(raw, dump_on_fail=False)
    fields = data.get("标准总结", data) if isinstance(data, dict) else None
    if not isinstance(fields, dict):
        return OutputCheck(error="速览需要可解析的 JSON 对象。")
    required_fields = ("主题", "视频结构", "逻辑来源", "核心论点")
    missing = [field for field in required_fields if not isinstance(fields.get(field), str) or not fields[field].strip()]
    if missing:
        return OutputCheck(error=f"下列速览字段必须是非空文字：{'、'.join(missing)}。")
    return OutputCheck(fields, cleaned=not raw_json_is_object(raw))


# M15.2: 标准总结 + 观点提取 合并为一次 LLM 调用
async def _generate_formal_summary_with_fields(video_id: int, metadata: dict[str, Any], transcript: str, job_id: str | None = None, first_wins: bool = False, skip_points: bool = False) -> dict[str, Any]:
    """一次 LLM 调用产出：标准总结(7段JSON) + 观点卡片

    skip_points=True（5A）：视频已是非知识类时调用方传入——总结照常生成（判定依据），
    但观点不落库（官方不为非知识类生成观点）。"""
    if job_id:
        update_job(job_id, stage="formal_summary", stage_label="生成全文梳理", progress=50)
    # Pass1 的预算按原字幕计数，后续仍由 Pass2 提取四字段速览。
    source_chars = readable_char_count(transcript)
    target_chars = max(1, round(source_chars * 0.37))
    min_chars = max(1, (source_chars + 3) // 4)
    max_chars = max(1, source_chars // 2)
    p1_sys = get_system_prompt("standard_summary_full")
    p1_base = p1_sys if p1_sys else STANDARD_SUMMARY_FULL_PROMPT
    p1_prompt = p1_base.format(
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        transcript=transcript[:24000],
        target_chars=target_chars,
        min_chars=min_chars,
        max_chars=max_chars,
    )
    full_md, _p1_provider = await chat_completion(p1_prompt, task="formal_summary")
    full_md = strip_leading_article_title(full_md or "").strip("\r\n")
    summary_chars = readable_char_count(full_md)
    if not summary_chars:
        raise LLMError("全文梳理缺少可读正文，不能落库")
    if not p1_sys and not min_chars <= summary_chars <= max_chars:
        if summary_chars < min_chars:
            direction = (
                f"从原字幕提取规模约 {max(1, round(target_chars / 70))} 条互不重复的事实或推理要点，每条约 70 字。"
                "先按出现顺序覆盖各段实质话题，每段给出事实细节、观点与理由，再用短标题归并。"
            )
        else:
            direction = (
                f"选最关键的 {max(1, round(target_chars / 65))} 条要点，各用一两句短句。"
                "只保留支撑核心结论的细节，省掉例子展开及重复说明。"
            )
        correction = (
            f"{p1_prompt}\n【字数校正】程序计数为 {summary_chars} 字，要求 {min_chars}–{max_chars} 字，"
            f"目标约 {target_chars} 字。结合原字幕重新写一整篇。{direction}只交 Markdown 正文。"
        )
        revised = ""
        revised_chars = 0
        try:
            revised, revised_provider = await chat_completion(correction, task="formal_summary")
            revised = strip_leading_article_title(revised or "").strip("\r\n")
            revised_chars = readable_char_count(revised)
            if summary_chars < min_chars and revised_chars > max_chars:
                # 上一轮补回了素材，但超出上限。仅压缩已有草稿，避免再传整份字幕。
                compress = (
                    f"把下方全文梳理压到 {min_chars}–{max_chars} 个汉字、字母和数字，目标约 {target_chars} 字。"
                    "删重复和次要展开，保留各阶段主线、核心证据和限制。不要增补新内容。"
                    f"正文以 ## 二级章节开始，保留标题、留白、要点与加粗。只返回 Markdown 正文。\n\n{revised}"
                )
                shorter, shorter_provider = await chat_completion(compress, task="formal_summary")
                shorter = strip_leading_article_title(shorter or "").strip("\r\n")
                shorter_chars = readable_char_count(shorter)
                if min_chars <= shorter_chars <= max_chars:
                    revised, revised_provider, revised_chars = shorter, shorter_provider, shorter_chars
        except LLMError:
            if job_id:
                append_job_log(job_id, "全文梳理字数校正请求失败，以现有正文继续检查")
        if 0 < revised_chars <= source_chars and (
            min_chars <= revised_chars <= max_chars
            or abs(revised_chars - target_chars) < abs(summary_chars - target_chars)
        ):
            full_md, _p1_provider, summary_chars = revised, revised_provider, revised_chars
        if job_id:
            append_job_log(job_id, f"全文梳理字数校正后采用 {summary_chars} 字，目标 {min_chars}–{max_chars} 字")
    if summary_chars > source_chars:
        raise LLMError(f"全文梳理 {summary_chars} 字超过原字幕 {source_chars} 字，不能落库")

    # 速览只消费全文；不读取或生成休眠观点资产。
    from app.services.prompts import build_summary_field_extract_prompt
    prompt = build_summary_field_extract_prompt(full_md)
    async def request_points(text: str) -> tuple[str, Any]:
        with json_object_response():
            return await chat_completion(text, task="formal_summary")

    raw, provider = await request_points(prompt)
    checked = await calibrate_structured_output(
        raw, provider, prompt=prompt, stage="summary_points", validate=_validate_summary_points,
        request=request_points, job_id=job_id, video_id=video_id,
        instruction="四项都必须来自已有全文，每项填写非空文字。",
    )
    if checked.error is not None:
        archive_llm_output(checked.raw, task="summary_points", reason=checked.error)
        raise LLMError(f"Pass2 结构化速览缺少有效必填字段，video_id={video_id}：{checked.error}")
    summary_data = checked.value

    # 保存标准总结：content_markdown = Pass1 完整分析（真身）；content_json = Pass2 结构字段（速览）
    summary_json_str = json.dumps(summary_data, ensure_ascii=False)
    published = False
    if first_wins:
        saved = save_summary_if_absent(
            video_id, "formal", provider.name, provider.model,
            full_md, summary_json_str,
            created_by=_current_user().get("id"),
            origin=_artifact_origin(),  # E2: 服务令牌批次产物归属 system，署名显示"系统"
            source_transcript_hash=transcript_content_hash(transcript),
        )
        if not saved:
            existing = _latest_summary(video_id, "formal") or {}
            return {
                "formal_summary": {"skipped": True, "content": existing.get("content_markdown", ""), "content_json": existing.get("content_json")},
                "knowledge_points": {"count": 0, "skipped": True},
                "provider": existing.get("model_provider"),
                "model": existing.get("model_name"),
            }
        published = True
    else:
        version_id = save_summary(
            video_id, "formal", provider.name, provider.model,
            full_md, summary_json_str,
            created_by=_current_user().get("id"),
            origin=_artifact_origin(),  # E2: 服务令牌批次产物归属 system，署名显示"系统"
            source_transcript_hash=transcript_content_hash(transcript),
        )
        published = _is_official_version("summaries", version_id)
    run_mechanical_check(video_id)
    await _maybe_record_political_review_from_summary(video_id, summary_json_str)
    if published:
        write_html_artifact(
            video_id, "formal_summary", full_md,
            title="标准总结（完整分析）",
            model_provider=provider.name, model_name=provider.model,
            prompt_template_id="standard_summary_2pass:v1",
            created_by=_current_user().get("id"),
        )
    
    return {
        "formal_summary": {"content": full_md, "content_json": summary_data},
        "knowledge_points": {"count": 0, "skipped": True},
        "provider": provider.name,
        "model": provider.model,
    }

def _structured_summary_to_markdown(data: dict) -> str:
    """将标准总结 JSON 转为可读 Markdown"""
    if not isinstance(data, dict):
        return ""
    fields = [
        ("主题", "主题"),
        ("背景", "背景"),
        ("视频结构", "视频结构"),
        ("逻辑来源", "逻辑来源"),
        ("核心论点", "核心论点"),
        ("例子细节", "例子细节"),
        ("视频关键论点", "视频关键论点"),
    ]
    lines = []
    for key, label in fields:
        raw_value = data.get(key)
        if isinstance(raw_value, str):
            val = raw_value.strip()
        elif isinstance(raw_value, list):
            val = "\n".join(f"- {item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)}" for item in raw_value)
        elif isinstance(raw_value, dict):
            val = "\n".join(f"- **{item_key}**：{item_value if isinstance(item_value, str) else json.dumps(item_value, ensure_ascii=False)}" for item_key, item_value in raw_value.items())
        else:
            val = str(raw_value or "").strip()
        if not val or val == "暂无":
            lines.append(f"## {label}\n\n暂无\n")
        else:
            lines.append(f"## {label}\n\n{val}\n")
    return "\n".join(lines)

def _safety_refusal_result(video_id: int, stage: str, exc: LLMSafetyEmpty, job_id: str | None) -> dict:
    safety_refusal.record(video_id, stage, exc)
    if job_id:
        append_job_log(job_id, f"{stage}：{safety_refusal.REASON}")
    return {"content": "", "empty": True, "safety_empty": True, "reason": safety_refusal.REASON}


async def _generate_video_artifact(
    video_id: int,
    artifact_type: str,
    *,
    force: bool = False,
    job_id: str | None = None,
    template_id: str | None = None,
) -> dict[str, Any]:
    if artifact_type not in ARTIFACT_LABELS:
        raise HTTPException(status_code=400, detail="unknown artifact type")

    def progress(stage: str, label: str, value: int) -> None:
        if job_id:
            update_job(job_id, stage=stage, stage_label=label, progress=value, video_id=video_id)
            append_job_log(job_id, label)

    metadata, transcript = _load_video_context(video_id)
    # H7: 分析前二次保险，mismatch 字幕禁止进入分析
    if artifact_type in {"quick_summary", "formal_summary", "summary_and_points", "analysis", "all"}:
        _assert_transcript_check_ok(video_id)
    # 18A：未转正的多P原料零 LLM 调用——quick（段落）放行是因为合并建议要用它做素材；
    # 标准化/总结+观点/类型化分析一律硬挡（入口端点另有 409 前置，这里是兜底）。
    if artifact_type in {"formal_summary", "summary_and_points", "analysis", "all"}:
        with get_db() as db:
            _merge_gate_check(db, video_id)
    # Q2：analysis/all 的 pending 门禁只需要旧字段状态。此前这里直接读取未定义的
    # vstatus，真实 typed 链会在生成类型化分析前 NameError 并正确落 failed。
    # 只补齐查询，不改变 pending / 非知识类等既有判据。
    vstatus = None
    if artifact_type in {"analysis", "all"}:
        with get_db() as db:
            vstatus = db.execute(
                "SELECT sub_category_status, EXISTS(SELECT 1 FROM video_classifications vc WHERE vc.video_id=videos.id AND vc.is_current=1) AS has_current FROM videos WHERE id = ?", (video_id,)
            ).fetchone()
    results: dict[str, Any] = {}

    try:
        if artifact_type in {"quick_summary", "all"}:
            existing = _latest_summary(video_id, "quick")
            if existing and not force:
                results["quick_summary"] = {"skipped": True, "content": existing["content_markdown"]}
            else:
                # M15.1: B站官方摘要优先；已有B站官方摘要时不再默认跑LLM兜底
                if existing and existing.get("model_provider") == "bilibili-official" and not force:
                    results["quick_summary"] = {"skipped": True, "content": existing["content_markdown"]}
                else:
                    progress("quick_summary", "生成LLM段落总结(兜底)", 25)
                    try:
                        results["quick_summary"] = await _generate_quick_summary(video_id, metadata, transcript)
                    except LLMSafetyEmpty as exc:
                        results["quick_summary"] = _safety_refusal_result(video_id, "paragraph", exc, job_id)

        if artifact_type in {"formal_summary", "all"}:
            existing = _latest_summary(video_id, "formal")
            if existing and not force:
                results["formal_summary"] = {"skipped": True, "content": existing.get("content_markdown", ""), "content_json": existing.get("content_json")}
            else:
                progress("formal_summary", "生成标准总结+观点(合并)", 50)
                try:
                    # 5A：已是非知识类的视频，重跑总结时观点不落库（总结是判定依据照常存）
                    skip_points = _is_non_knowledge_video(video_id)
                    combined = await _generate_formal_summary_with_fields(video_id, metadata, transcript, job_id, first_wins=not force, skip_points=skip_points)
                    if "error" not in combined:
                        results["formal_summary"] = combined["formal_summary"]
                        results["knowledge_points"] = combined["knowledge_points"]
                    else:
                        # 回退到旧版单独生成
                        progress("formal_summary", "回退：单独生成标准总结", 50)
                        results["formal_summary"] = await _generate_formal_summary(video_id, metadata, transcript)
                except LLMSafetyEmpty as exc:
                    results["formal_summary"] = {
                        **_safety_refusal_result(video_id, "formal_summary", exc, job_id), "content_json": {},
                    }
                    results["knowledge_points"] = {"count": 0, "skipped": True, "empty": True}

        if artifact_type in {"summary_and_points"}:
            progress("summary_and_points", "生成标准总结+观点", 50)
            try:
                combined = await _generate_formal_summary_with_fields(video_id, metadata, transcript, job_id, skip_points=_is_non_knowledge_video(video_id))
                results["formal_summary"] = combined.get("formal_summary", {})
                results["knowledge_points"] = combined.get("knowledge_points", {})
            except LLMSafetyEmpty as exc:
                results["formal_summary"] = {
                    **_safety_refusal_result(video_id, "formal_summary", exc, job_id), "content_json": {},
                }
                results["knowledge_points"] = {"count": 0, "skipped": True, "empty": True}

        if artifact_type in {"analysis", "all"} and not results.get("formal_summary", {}).get("safety_empty"):
            is_not_recommended = _is_non_knowledge_video(video_id)
            is_user_template = False
            if is_not_recommended and template_id:
                with get_db() as db:
                    tpl = db.execute("SELECT is_default FROM prompt_templates WHERE id=? AND enabled=1", (template_id,)).fetchone()
                is_user_template = bool(tpl and not tpl["is_default"])

            if is_not_recommended and not is_user_template:
                results["analysis"] = {
                    "skipped": True, "reason": "not_recommended",
                    "content": "系统判定该视频为非知识类，不建议进行官方类型化分析。",
                }
            elif not force and vstatus and not vstatus.get("has_current") and vstatus["sub_category_status"] == "pending":
                results["analysis"] = {"skipped": True, "reason": "pending"}
            elif (existing := None if force else _latest_analysis(video_id)):
                results["analysis"] = {"skipped": True, "content": existing["content_markdown"], "video_type": existing["video_type"]}
            else:
                progress("analysis", "生成深度分析", 75)
                results["analysis"] = await _generate_analysis(
                    video_id, metadata, transcript, template_id=template_id, job_id=job_id,
                )
            if artifact_type == "analysis" and results["analysis"].get("skipped"):
                return {"video_id": video_id, "bvid": metadata["bvid"], "artifact_type": artifact_type, "results": results}

        progress("exporting", "刷新本地文件索引", 92)
        md_path = export_markdown(video_id)
        results["markdown_path"] = str(md_path) if md_path else None
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    # M7.4.B.7: 扣点骨架（no-op，仅记 0 点流水）
    consume_credits("generate_" + artifact_type, video_id)

    return {
        "video_id": video_id,
        "bvid": metadata["bvid"],
        "artifact_type": artifact_type,
        "results": results,
    }

def _run_async_safely(coro):
    """在后台线程中安全运行异步函数"""
    import asyncio
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                return pool.submit(asyncio.run, coro).result()
        else:
            return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)

def _batch_candidates(video_type: str = "", creator_id: int | None = None) -> list[dict[str, Any]]:
    params: list[Any] = []
    type_expr = _video_type_expr("v")
    where = [
        "NOT EXISTS(SELECT 1 FROM summaries s WHERE s.video_id = v.id AND s.summary_type = 'formal' AND s.is_official=1)",
        _visible_video_condition("v"),
    ]
    if video_type:
        where.append(f"{type_expr} = ?")
        params.append(video_type)
    if creator_id:
        where.append("v.creator_id = ?")
        params.append(int(creator_id))
    with get_db() as db:
        return db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.part_title, v.source_type, v.creator_id,
                   c.name AS creator_name, {type_expr} AS video_type, v.saved_at
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = v.creator_id
            WHERE {' AND '.join(where)}
            ORDER BY v.saved_at DESC
            LIMIT 500
            """,
            params,
        ).fetchall()

def _stored_official_conclusion(video_id: int) -> dict[str, Any] | None:
    """只读复用库里唯一的正式 quick 总结。

    B 站抓取与项目生成共用 ``quick`` 正式槽位；插件的 cache_only 探测必须
    同时认两者，但绝不能在这里触发抓取、生成或覆盖。``source`` 仍明确区分
    B 站缓存和项目产物，供消费端标注来源。
    """
    summary_row = _latest_summary(video_id, "quick")
    if not summary_row:
        return None
    raw = summary_row.get("content_json")
    if not raw:
        return None
    try:
        conclusion = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if isinstance(conclusion, dict) and conclusion.get("has_conclusion"):
        conclusion = dict(conclusion)
        if summary_row.get("model_provider") == "bilibili-official":
            conclusion["source"] = "library-cache"  # 兼容插件既有的 B 站缓存标记
            conclusion["summary_source"] = "bilibili"
        else:
            conclusion["source"] = "library-project"
            conclusion["summary_source"] = "project"
        return conclusion
    return None

def _segments_to_srt(segments: list[dict]) -> str:
    lines = []
    for i, seg in enumerate(segments, 1):
        # 兼容两种字幕段格式：B站原始 {from,to,content} 与规范化 {start,end,text}
        start_sec = float(seg.get("from", seg.get("start", 0)) or 0)
        end_sec = float(seg.get("to", seg.get("end", 0)) or 0)
        start_ts = _seconds_to_srt_time(start_sec)
        end_ts = _seconds_to_srt_time(end_sec)
        text = str(seg.get("content") or seg.get("text") or "").strip()
        lines.append(f"{i}\n{start_ts} --> {end_ts}\n{text}\n")
    return "\n".join(lines)

def _safe_display(phone: str | None, role: str | None, user_id: int | None, origin: str | None = None, bili_uid: str | None = None, bili_name: str | None = None, display_pref: str | None = None) -> str:
    """安全署名：绝不暴露完整手机号"""
    if origin == "system":
        return "系统"
    if user_id is not None and display_pref == "bili" and bili_name:
        return str(bili_name).strip()
    if user_id is None:
        identity = str(bili_name or bili_uid or "").strip()
        return f"B站用户{identity}" if identity else "匿名"
    if role == "admin" and origin != "byok":
        return "管理员"
    if phone and str(phone).strip():
        s = str(phone).strip()
        if len(s) == 11 and s.isdigit():
            return s[:3] + "****" + s[-2:]
        return s[:4] + "****" if len(s) > 4 else s + "****"
    return "用户" + str(user_id)

def _remember_bili_identity(bili_uid: str | None, bili_name: str | None) -> None:
    user = _current_user()
    if not user.get("id") or not (bili_uid or bili_name):
        return
    with get_db() as db:
        db.execute(
            "UPDATE users SET bili_uid = COALESCE(NULLIF(?, ''), bili_uid), bili_name = COALESCE(NULLIF(?, ''), bili_name) WHERE id = ?",
            ((bili_uid or "").strip(), (bili_name or "").strip(), user["id"]),
        )

def _attributed_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    item = dict(row)
    display = _safe_display(
        item.pop("_phone", None), item.pop("_role", None), item.get("created_by"), item.get("origin"),
        item.get("bili_uid"), item.pop("_user_bili_name", None) or item.get("bili_name"), item.pop("_display_pref", None),
    )
    item.pop("bili_uid", None)
    item.pop("bili_name", None)
    item["created_by_display"] = display
    # C7：回退可见化——分析行透出「实际 provider/model + 是否回退 + 原计划」，
    # 数据来自写作 pass 落库的 content_json.model_meta（旧数据无则不给，绝不误报）。
    _meta = item.get("content_json")
    if isinstance(_meta, str) and _meta:
        try:
            _parsed = json.loads(_meta)
            if isinstance(_parsed, dict):
                _meta = _parsed.get("model_meta")
            else:
                _meta = None
        except (TypeError, json.JSONDecodeError):
            _meta = None
    if isinstance(_meta, dict) and _meta.get("fallback_used") is not None:
        item["fallback_used"] = bool(_meta.get("fallback_used"))
        item["planned_provider"] = _meta.get("planned_provider")
        item["planned_model"] = _meta.get("planned_model")
    return item

def _seconds_to_srt_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def _segments_to_markdown(title: str, bvid: str, segments: list[dict]) -> str:
    lines = [f"# {title}\n", f"**BV号**: {bvid}\n", "---\n"]
    for seg in segments:
        # 兼容 B站原始 {from,to,content} 与规范化 {start,end,text} 两种格式，
        # 与 _segments_to_srt 保持一致，避免 Markdown 导出出现 00:00 空行。
        start_sec = float(seg.get("from", seg.get("start", 0)) or 0)
        m = int(start_sec // 60)
        s = int(start_sec % 60)
        ts = f"{m:02d}:{s:02d}"
        text = str(seg.get("content") or seg.get("text") or "").strip()
        lines.append(f"[{ts}] {text}\n")
    return "\n".join(lines)

def _merge_gate_check(db, video_id: int) -> None:
    """M29/18A 闸门：未转正的多P原料永不被分析，只有转正资产（单P、已独立分P、
    merged 单元）才能进入分析流程。

    18A：判据与 _visible_video_condition 同源（page_number>1 兄弟 + 分P归宿表），
    修掉旧版"按 source_type='part' 计数"与可见性条件口径不一致的边缘差异。
    """
    reason = _raw_material_reason(db, video_id)
    if reason:
        raise HTTPException(status_code=409, detail=reason)


def _job_target_key(video: dict[str, Any]) -> str:
    """J12 的同一资产键：同 BV 的不同独立分 P 不能互相去重。"""
    bvid = str(video.get("bvid") or "")
    if video.get("source_type") == "merged":
        return bvid
    return f"{bvid}::p{int(video.get('page_number') or 1)}"

class MergeDeclinePayload(BaseModel):
    bvid: str

class MergeSuggestPayload(BaseModel):
    bvid: str
    page_numbers: list[int] = Field(default_factory=list)

class MergeTopicSegment(BaseModel):
    video_id: int
    from_sec: float = 0
    to_sec: float | None = None

class MergeTopic(BaseModel):
    title: str
    segments: list[MergeTopicSegment] = Field(default_factory=list)

class MergeCommitPayload(BaseModel):
    bvid: str
    title_prefix: str | None = None
    topics: list[MergeTopic] = Field(default_factory=list)
    # 没纳入任何主题的待处理分P需明确指定 discard，归宿保持私有。
    unselected_action: str | None = None

def _part_segments(db, video_id: int) -> list[dict[str, Any]]:
    """读某个分P 的字幕段，统一成 {start,end,text}（兼容 B站 from/to/content 和 start/end/text）。"""
    row = db.execute(
        "SELECT segments_json FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
        (video_id,),
    ).fetchone()
    if not row or not row["segments_json"]:
        return []
    try:
        raw = json.loads(row["segments_json"])
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict):
            continue
        start = s.get("from", s.get("start", 0)) or 0
        end = s.get("to", s.get("end", start)) or start
        text = str(s.get("content") or s.get("text") or "").strip()
        try:
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            continue
        if text and 0 <= start < end and math.isfinite(end):
            out.append({"start": start, "end": end, "text": text})
    return out

def _parse_merge_topics(content: str, parts) -> list[dict[str, Any]]:
    """从 LLM 输出解析 {topics:[{title,pages:[]}]}，映射成带 video_id/时长 的可编辑结构。"""
    page_to_part = {p["page_number"]: p for p in parts}
    data = None
    try:
        m = re.search(r"\{.*\}", content, re.S)
        data = json.loads(m.group(0)) if m else None
    except Exception:
        data = None
    raw_topics = (data or {}).get("topics") if isinstance(data, dict) else None
    if not raw_topics:
        # 兜底：所有分P 合成一个主题
        raw_topics = [{"title": "全部内容", "pages": [p["page_number"] for p in parts]}]
    out = []
    for t in raw_topics:
        seg_pages = [int(x) for x in (t.get("pages") or []) if int(x) in page_to_part]
        if not seg_pages:
            continue
        segments = []
        for pg in seg_pages:
            p = page_to_part[pg]
            segments.append({
                "video_id": p["id"],
                "page_number": pg,
                "part_title": p["part_title"],
                "from_sec": 0,
                "to_sec": float(p["duration"] or 0) or None,
            })
        out.append({"title": str(t.get("title") or f"主题{len(out)+1}"), "segments": segments})
    return out

def _ts_to_sec(m) -> int:
    a, b, c = m.group(1), m.group(2), m.group(3)
    if c is not None:
        return int(a) * 3600 + int(b) * 60 + int(c)
    return int(a) * 60 + int(b)

def _fmt_ts(sec: float) -> str:
    sec = max(0, int(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

def _shift_summary_timestamps(
    markdown: str, from_sec: float, to_sec: float | None, offset: float, *, include_untimed: bool = True,
) -> str:
    """M26 #2：把一个分P 段落总结里的时间戳，按它在主题单元里的偏移平移
    (new = orig - from + offset)，并丢掉超出选段[from,to)的行。这样段落里的
    时间点才和合并后的字幕时序一致、点击能跳到对应字幕。"""
    out: list[str] = []
    for line in (markdown or "").splitlines():
        st = line.strip()
        if st in ("# B站官方摘要", "# 分析站模拟段落摘要", "## 章节"):
            continue  # 去掉重复的结构性标题，合并后更干净
        first = _TS_RE.search(line)
        if first:
            t = _ts_to_sec(first)
            if t < from_sec or (to_sec is not None and t >= to_sec):
                continue
            out.append(_TS_RE.sub(lambda mm: _fmt_ts(_ts_to_sec(mm) - from_sec + offset), line))
        elif include_untimed:
            out.append(line)
    res: list[str] = []
    for l in out:
        if l == "" and res and res[-1] == "":
            continue
        res.append(l)
    return "\n".join(res).strip()

def _version_rows(video_id: int, kind: str) -> list[dict[str, Any]]:
    with get_db() as db:
        if kind == "formal":
            rows = db.execute(
                """
                SELECT s.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref
                FROM summaries s LEFT JOIN users u ON u.id=s.created_by
                WHERE s.video_id=? AND s.summary_type='formal'
                ORDER BY s.is_official DESC, s.id DESC
                """,
                (video_id,),
            ).fetchall()
        elif kind == "analysis":
            rows = db.execute(
                """
                SELECT a.*, u.phone AS _phone, u.role AS _role, u.bili_name AS _user_bili_name, u.display_pref AS _display_pref
                FROM analyses a LEFT JOIN users u ON u.id=a.created_by
                WHERE a.video_id=?
                ORDER BY a.is_official DESC, a.id DESC
                """,
                (video_id,),
            ).fetchall()
        else:
            raise HTTPException(status_code=400, detail="kind must be formal or analysis")
    return [_attributed_row(row) for row in rows]



def _summary_preview(text: str, limit: int = 120) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:limit]

def _formal_summary_issue(content_json: str | None) -> str | None:
    if not content_json:
        return "content_json 为空"
    try:
        data = json.loads(content_json)
    except Exception:
        return "content_json 不是合法 JSON"
    if not isinstance(data, dict):
        return "content_json 不是对象"
    missing = [field for field in SUMMARY_REQUIRED_FIELDS if field not in data]
    if missing:
        return "缺少 7 字段：" + "、".join(missing)
    return None

def _analysis_issue(row: Any) -> str | None:
    reasons: list[str] = []
    video_type = (row["video_type"] or "").strip()
    text = row["content_markdown"] or ""
    provider = (row["model_provider"] or "").strip()
    model = (row["model_name"] or "").strip()
    if video_type not in VIDEO_TYPES:
        reasons.append("旧分类名：" + (video_type or "空"))
    if len(re.sub(r"\s+", "", text)) < 300:
        reasons.append("疑似占位 stub（少于 300 字）")
    if provider == "local-rule" or model == "creator_type_preference":
        reasons.append("local-rule 分类占位")
    return "；".join(reasons) if reasons else None


def consume_credits(
    task: str,
    ref_id: int | None = None,
    *,
    charged_user_id: int | None = None,
) -> None:
    """扣点（本期 no-op）。匿名/BYOK 用户不记；登录用户记 0 点流水。

    注：拆分 routes.py 时该 helper 被遗漏（routes_analysis/video/shared 仍在调用），
    汇总线程移植 Stage D 时一并补回，并采用 Stage D 的 charged_user_id 增强签名。"""
    user_id = charged_user_id or _current_user().get("id")
    if not user_id:
        return
    try:
        with get_db() as db:
            db.execute(
                "INSERT INTO credit_transactions (user_id, action_type, cost, balance_after, ref_id) VALUES (?, ?, 0, (SELECT credits FROM users WHERE id = ?), ?)",
                (user_id, task, user_id, ref_id),
            )
            db.commit()
    except Exception:
        pass  # 扣点失败不阻塞主流程


async def _generate_quick_summary(video_id: int, metadata: dict[str, Any], transcript: str) -> dict[str, Any]:
    """B站无官方段落总结时，调用系统模型兜底生成段落总结。

    注：拆分 routes.py 时该函数被遗漏（shared.py 仍在 _generate_video_artifact 里调用），
    汇总线程从 e63d442 原始 routes.py 恢复，修复"本地LLM生成段落总结报错"。"""
    formal_summary = _latest_summary(video_id, "formal")
    prompt = build_paragraph_summary_prompt(
        title=metadata.get("title", ""),
        creator=(metadata.get("owner") or {}).get("name", ""),
        description=metadata.get("desc", ""),
        formal_summary=(formal_summary or {}).get("content_markdown", "") if formal_summary else "",
        transcript=transcript,
    )
    summary, provider = await chat_completion(prompt, task="quick_summary")
    save_summary(
        video_id,
        "quick",
        provider.name,
        provider.model,
        summary,
        created_by=_current_user().get("id"),
        source_transcript_hash=transcript_content_hash(transcript),
    )
    paths = write_html_artifact(
        video_id,
        "quick_summary",
        summary,
        title="系统模型段落总结",
        model_provider=provider.name,
        model_name=provider.model,
        prompt_template_id="quick_summary:v1",
        created_by=_current_user().get("id"),
    )
    return {"content": summary, "paths": paths, "provider": provider.name, "model": provider.model}


# ── 让 `from .shared import *` 也带上下划线开头的内部 helper ──────────────
# Python 默认 import * 会跳过 _ 开头的名字；但各子 router(routes_*.py)与 routes.py
# 都依赖 _current_user / _require_auth / _load_video_context 等内部 helper，
# 故显式把所有非 dunder 的顶层名字纳入 __all__。
# （列表推导在 Py3 有独立作用域，_n 不会泄漏到模块命名空间）
__all__ = [_n for _n in dir() if not _n.startswith("__")]
