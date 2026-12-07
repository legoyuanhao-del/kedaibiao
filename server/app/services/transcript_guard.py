from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from typing import Any

from app.core.database import get_db


CHECK_OK = "ok"
CHECK_WARNING = "warning"
CHECK_MISMATCH = "mismatch"
CHECK_UNCHECKED = "unchecked"


class TranscriptMismatchError(ValueError):
    pass


def transcript_content_hash(transcript_text: str) -> str:
    """Stable fingerprint for the exact transcript text that was checked."""
    normalized = str(transcript_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


_DOMAIN_TERMS: dict[str, tuple[str, ...]] = {
    "politics": (
        "外交", "大国外交", "外交枢纽", "国际政治", "国际关系", "中美", "美伊", "伊朗", "美国", "中国", "台湾",
        "政府", "总统", "峰会", "会晤", "谈判", "战争", "军事", "主权", "地缘", "国家",
    ),
    "food": (
        "美食", "街头小吃", "小吃", "餐厅", "菜市场", "火锅", "烧烤", "炒菜", "烹饪",
        "锅巴", "糍粑", "豆豉", "米粉", "面条", "食材", "厨师", "好吃", "味道", "点菜",
    ),
    "finance": (
        "股票", "股市", "基金", "投资", "行情", "大盘", "个股", "收益率", "亏损", "盈利",
        "估值", "资产", "交易", "美股", "A股", "市场下跌", "仓位",
    ),
    "technology": (
        "人工智能", "AI", "模型", "编程", "代码", "算法", "软件", "芯片", "架构", "开发",
        "DeepSeek", "大模型", "机器人", "互联网", "数据集",
    ),
    "history": (
        "历史", "战争史", "二战", "会战", "帝国", "王朝", "皇帝", "古代", "公元前", "抗战",
        "军队", "将军", "战役", "朝代",
    ),
    "science": (
        "科普", "演化", "进化", "生物", "动物", "植物", "化石", "物种", "生态", "基因",
        "实验", "研究", "科学", "气候", "海洋",
    ),
    "travel": (
        "旅行", "旅游", "自驾", "酒店", "景点", "古城", "城市漫步", "探店", "当地人",
        "机场", "火车站", "行程", "民宿",
    ),
}

_GENERIC_TERMS = {
    "视频", "今天", "我们", "大家", "怎么", "为什么", "如何", "什么", "一个", "这个", "那个",
    "真的", "还是", "已经", "开始", "最后", "全盘", "解析", "深度", "内容", "分享", "直播回放",
    "一起来", "来看", "看看", "到底", "可能", "问题", "事情", "世界",
}


def _normalized(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(text or "").lower())


def extract_title_keywords(title: str, desc: str = "", part_title: str = "") -> list[str]:
    """抽取适合做弱相关提示的词，不把机械切出的碎片当作强证据。"""
    source = " ".join([title or "", part_title or "", desc or ""])
    chunks = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9._+-]{2,}|\d{3,}", source)
    result: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        candidates = [chunk]
        if re.fullmatch(r"[\u4e00-\u9fff]+", chunk) and len(chunk) > 8:
            candidates.extend(term for terms in _DOMAIN_TERMS.values() for term in terms if term in chunk)
        for candidate in candidates:
            normalized = candidate.lower()
            if candidate in _GENERIC_TERMS or normalized in seen or len(candidate) < 2:
                continue
            seen.add(normalized)
            result.append(candidate)
    return result[:32]


def _sample_transcript(text: str, max_chars: int = 8000) -> str:
    text = str(text or "").strip()
    if len(text) <= max_chars:
        return text
    # 长视频兼顾开头、中段和结尾，避免只看开场寒暄。
    head = max_chars * 3 // 8
    middle = max_chars // 4
    tail = max_chars - head - middle
    mid_start = max(0, len(text) // 2 - middle // 2)
    return f"{text[:head]} {text[mid_start:mid_start + middle]} {text[-tail:]}"


def _domain_scores(text: str) -> Counter[str]:
    normalized = _normalized(text)
    scores: Counter[str] = Counter()
    for domain, terms in _DOMAIN_TERMS.items():
        scores[domain] = sum(1 for term in terms if _normalized(term) in normalized)
    return scores


def _dominant_domain(scores: Counter[str], minimum: int) -> tuple[str | None, int]:
    ranked = scores.most_common(2)
    if not ranked or ranked[0][1] < minimum:
        return None, 0
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None, ranked[0][1]
    return ranked[0]


def check_transcript_match(metadata: dict[str, Any], transcript_text: str) -> dict[str, Any]:
    """做低误杀的文字初检。

    没有字面命中只会 warning；只有标题和字幕分别稳定落在两个冲突主题时才 mismatch。
    """
    title = str(metadata.get("title") or "").strip()
    desc = str(metadata.get("desc") or metadata.get("description") or "").strip()
    part_title = str(metadata.get("page_title") or metadata.get("part_title") or "").strip()
    transcript = str(transcript_text or "").strip()
    keywords = extract_title_keywords(title, desc, part_title)
    sample = _sample_transcript(transcript)

    if not transcript:
        return {
            "status": CHECK_UNCHECKED,
            "reason": "无字幕文本",
            "hits": [],
            "keywords": keywords,
            "sample_length": 0,
        }

    normalized_sample = _normalized(sample)
    hits = [keyword for keyword in keywords if _normalized(keyword) in normalized_sample]
    title_scores = _domain_scores(f"{title} {part_title}")
    transcript_scores = _domain_scores(sample)
    # 标题至少要有两个同主题证据，避免“互联网小丑”这类抽象标题被硬拦。
    title_domain, title_score = _dominant_domain(title_scores, minimum=2)
    transcript_domain, transcript_score = _dominant_domain(transcript_scores, minimum=3)

    if (
        not hits
        and title_domain
        and transcript_domain
        and title_domain != transcript_domain
    ):
        return {
            "status": CHECK_MISMATCH,
            "reason": (
                f"标题主题偏向 {title_domain}（{title_score} 项），字幕主题偏向 "
                f"{transcript_domain}（{transcript_score} 项），且没有标题关键词命中"
            ),
            "hits": [],
            "keywords": keywords,
            "sample_length": len(sample),
            "title_domain": title_domain,
            "transcript_domain": transcript_domain,
        }

    if not hits:
        return {
            "status": CHECK_WARNING,
            "reason": "字幕与标题没有明显字面重合，暂不能确定错配，建议人工复核",
            "hits": [],
            "keywords": keywords,
            "sample_length": len(sample),
            "title_domain": title_domain,
            "transcript_domain": transcript_domain,
        }

    return {
        "status": CHECK_OK,
        "reason": f"字幕命中 {len(hits)} 个标题/简介关键词",
        "hits": hits,
        "keywords": keywords,
        "sample_length": len(sample),
        "title_domain": title_domain,
        "transcript_domain": transcript_domain,
    }


def update_transcript_check_status(
    video_id: int,
    result: dict[str, Any],
    db: sqlite3.Connection | None = None,
    *,
    transcript_text: str | None = None,
) -> None:
    content_hash = result.get("content_hash") or (
        transcript_content_hash(transcript_text) if transcript_text is not None else None
    )
    params = (
        result["status"],
        result["reason"],
        content_hash,
        result.get("stage") or result.get("stopped_at") or result.get("resolution"),
        result.get("model_provider") or result.get("provider"),
        result.get("model_name") or result.get("model"),
        video_id,
    )
    if db is not None:
        db.execute(
            """
            UPDATE videos
            SET transcript_check_status = ?,
                transcript_check_reason = ?,
                transcript_checked_at = CURRENT_TIMESTAMP,
                transcript_check_content_hash = COALESCE(?, transcript_check_content_hash),
                transcript_check_stage = ?,
                transcript_check_model_provider = ?,
                transcript_check_model_name = ?
            WHERE id = ?
            """,
            params,
        )
        return
    with get_db() as connection:
        connection.execute(
            """
            UPDATE videos
            SET transcript_check_status = ?,
                transcript_check_reason = ?,
                transcript_checked_at = CURRENT_TIMESTAMP,
                transcript_check_content_hash = COALESCE(?, transcript_check_content_hash),
                transcript_check_stage = ?,
                transcript_check_model_provider = ?,
                transcript_check_model_name = ?
            WHERE id = ?
            """,
            params,
        )


def assert_stored_transcript_safe(video_id: int) -> dict[str, Any]:
    with get_db() as db:
        row = db.execute(
            """
            SELECT v.transcript_check_status, v.transcript_check_reason,
                   v.transcript_check_content_hash,
                   v.title, v.description, v.part_title, t.content_text
            FROM videos v
            LEFT JOIN transcripts t ON t.video_id = v.id
            WHERE v.id = ?
            ORDER BY t.id DESC
            LIMIT 1
            """,
            (video_id,),
        ).fetchone()
        if not row:
            raise ValueError("视频不存在")
        status = row.get("transcript_check_status") or CHECK_UNCHECKED
        transcript_text = row.get("content_text") or ""
        stored_hash = row.get("transcript_check_content_hash") or ""
        current_hash = transcript_content_hash(transcript_text) if transcript_text.strip() else ""
        needs_recheck = status == CHECK_UNCHECKED or (current_hash and stored_hash != current_hash)
        if needs_recheck:
            result = check_transcript_match(
                {
                    "title": row.get("title") or "",
                    "desc": row.get("description") or "",
                    "part_title": row.get("part_title") or "",
                },
                transcript_text,
            )
            result["stage"] = "mechanical"
            update_transcript_check_status(video_id, result, db=db, transcript_text=transcript_text)
        else:
            result = {
                "status": status,
                "reason": row.get("transcript_check_reason") or "",
            }

    if result["status"] == CHECK_MISMATCH:
        raise TranscriptMismatchError(
            f"字幕被标记为疑似错配（{result['reason']}），请先复核或清理后再分析"
        )
    return result
