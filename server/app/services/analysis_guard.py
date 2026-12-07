from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from app.core.database import get_db
from app.services.library import _is_rejection_content
from app.services.prompts import VIDEO_TYPES
from app.services.transcript_guard import CHECK_MISMATCH, transcript_content_hash


ANALYSIS_OK = "ok"
ANALYSIS_WARNING = "warning"
ANALYSIS_MISMATCH = "mismatch"
ANALYSIS_UNCHECKED = "unchecked"
ANALYSIS_OK_NO_CARDS = "ok_no_cards"
ANALYSIS_NEEDS_HUMAN = "needs_human"

SUMMARY_REQUIRED_FIELDS = ("主题", "视频结构", "逻辑来源", "核心论点")
CLASSIFICATION_CONFIDENCE_THRESHOLD = 0.6
logger = logging.getLogger(__name__)


class AnalysisChainError(ValueError):
    pass


def _compact_len(text: str) -> int:
    return len(re.sub(r"\s+", "", str(text or "")))


def _heading_count(markdown: str) -> int:
    return len(re.findall(r"(?m)^\s{0,3}#{1,3}\s+", str(markdown or "")))


def _safe_json_loads(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _is_empty_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def _make_fingerprint(
    *,
    transcript_hash: str,
    summary_id: int | str | None,
    analysis_id: int | str | None,
    template_id: str | None,
) -> str:
    raw = f"{transcript_hash}|{summary_id or 0}|{analysis_id or 0}|{template_id or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _reason(parts: list[str]) -> str:
    text = "；".join(part for part in parts if part)
    return text[:200]


def _pick_remediation(hints: list[str]) -> str:
    priority = ["retry_other_model", "regenerate_analysis", "regenerate_summary", "reclassify", "none"]
    for hint in priority:
        if hint in hints:
            return hint
    return "none"


def _update_status(video_id: int, result: dict[str, Any]) -> None:
    with get_db() as db:
        db.execute(
            """
            UPDATE videos
            SET analysis_check_status=?,
                analysis_check_reason=?,
                analysis_checked_at=CURRENT_TIMESTAMP,
                analysis_check_stage=?,
                analysis_check_model_provider=?,
                analysis_check_model_name=?,
                analysis_check_fingerprint=?,
                analysis_check_remediation=?
            WHERE id=?
            """,
            (
                result["status"],
                result.get("reason") or "",
                result.get("stage") or "mechanical",
                result.get("model_provider"),
                result.get("model_name"),
                result.get("fingerprint") or "",
                result.get("remediation") or "none",
                video_id,
            ),
        )


def _load_materials(video_id: int) -> dict[str, Any] | None:
    with get_db() as db:
        row = db.execute(
            """
            SELECT v.id, v.title, v.description, v.category, v.video_type_override,
                   v.sub_category, v.sub_category_status,
                   v.transcript_check_status, v.transcript_check_reason,
                   ctp.video_type AS creator_video_type,
                   ctp.confidence AS creator_confidence,
                   t.id AS transcript_id, t.content_text AS transcript_text,
                   s.id AS summary_id, s.content_markdown AS summary_markdown,
                   s.content_json AS summary_json, s.source_transcript_hash AS summary_source_hash,
                   a.id AS analysis_id, a.video_type AS analysis_video_type,
                   a.sub_category AS analysis_sub_category,
                   a.prompt_template_id AS analysis_template_id,
                   a.content_markdown AS analysis_markdown,
                   a.content_json AS analysis_json,
                   a.source_transcript_hash AS analysis_source_hash
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
            LEFT JOIN transcripts t ON t.id = (
                SELECT latest_t.id FROM transcripts latest_t
                WHERE latest_t.video_id = v.id
                ORDER BY latest_t.id DESC
                LIMIT 1
            )
            LEFT JOIN summaries s ON s.id = (
                SELECT latest_s.id FROM summaries latest_s
                WHERE latest_s.video_id = v.id
                  AND latest_s.summary_type='formal'
                  AND latest_s.is_official=1
                ORDER BY latest_s.id DESC
                LIMIT 1
            )
            LEFT JOIN analyses a ON a.id = (
                SELECT latest_a.id FROM analyses latest_a
                WHERE latest_a.video_id = v.id
                  AND latest_a.is_official=1
                ORDER BY latest_a.id DESC
                LIMIT 1
            )
            WHERE v.id=?
            """,
            (video_id,),
        ).fetchone()
    return dict(row) if row else None


def _has_approved_template(sub_category: str) -> bool:
    with get_db() as db:
        row = db.execute(
            """
            SELECT id FROM prompt_templates
            WHERE video_type=?
              AND enabled=1
              AND (review_status IS NULL OR review_status='approved')
            LIMIT 1
            """,
            (sub_category,),
        ).fetchone()
    return bool(row)


def current_analysis_fingerprint(video_id: int) -> str:
    material = _load_materials(video_id)
    if not material:
        return ""
    transcript_text = material.get("transcript_text") or ""
    transcript_hash = transcript_content_hash(transcript_text) if str(transcript_text).strip() else ""
    return _make_fingerprint(
        transcript_hash=transcript_hash,
        summary_id=material.get("summary_id"),
        analysis_id=material.get("analysis_id"),
        template_id=material.get("analysis_template_id"),
    )


def _has_official_analysis(video_id: int) -> bool:
    with get_db() as db:
        row = db.execute(
            """
            SELECT id FROM analyses
            WHERE video_id=? AND is_official=1 AND publication_status='published'
              AND version_status='current'
            ORDER BY id DESC LIMIT 1
            """,
            (video_id,),
        ).fetchone()
    return bool(row)


def _active_typed_candidate_analysis(video_id: int, job_id: str | None) -> dict[str, Any] | None:
    """只让正在执行的同一 B job 看到自己的候选类型化正文。

    ``job_id`` 本身不是通行证：必须同时和 worker 的 ContextVar 认领者一致，
    并且 jobs 表仍是 running 的 ``analysis_chain_typed``。这样 HTTP 调用、其它
    job、以及已经失败/撤回的 job 都只能走正式 published/current 读取路径。
    """
    if not job_id:
        return None
    from app.services.jobs import active_job_id

    if active_job_id() != str(job_id):
        return None
    with get_db() as db:
        job = db.execute(
            "SELECT id FROM jobs WHERE id=? AND video_id=? AND kind='analysis_chain_typed' AND status='running'",
            (str(job_id), int(video_id)),
        ).fetchone()
        if not job:
            return None
        row = db.execute(
            """
            SELECT id, content_markdown, content_json
            FROM analyses
            WHERE video_id=? AND source_job_id=? AND publication_status='candidate'
              AND is_official=0 AND prompt_template_id LIKE 'typed-writing:%'
            ORDER BY id DESC LIMIT 1
            """,
            (int(video_id), str(job_id)),
        ).fetchone()
    if not row or not str(row.get("content_markdown") or "").strip():
        return None
    try:
        content_json = json.loads(row.get("content_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    structure = content_json.get("structure") if isinstance(content_json, dict) else None
    if not isinstance(structure, dict) or structure.get("status") != "completed":
        return None
    return dict(row)


def _analysis_classification_confidence(material: dict[str, Any]) -> float | None:
    data = _safe_json_loads(material.get("analysis_json"))
    if data and data.get("confidence") is not None:
        try:
            return float(data.get("confidence"))
        except (TypeError, ValueError):
            return None
    confidence = material.get("creator_confidence")
    try:
        return float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        return None


def _run_mechanical_check_inner(video_id: int) -> dict[str, Any]:
    material = _load_materials(video_id)
    if not material:
        result = {
            "status": ANALYSIS_MISMATCH,
            "reason": "视频不存在",
            "stage": "mechanical",
            "fingerprint": "",
            "remediation": "none",
        }
        _update_status(video_id, result)
        return result

    transcript_text = str(material.get("transcript_text") or "")
    transcript_hash = transcript_content_hash(transcript_text) if transcript_text.strip() else ""
    fingerprint = _make_fingerprint(
        transcript_hash=transcript_hash,
        summary_id=material.get("summary_id"),
        analysis_id=material.get("analysis_id"),
        template_id=material.get("analysis_template_id"),
    )

    mismatches: list[str] = []
    warnings: list[str] = []
    hints: list[str] = []
    unknown_counts: dict[str, int] = {"summary_source_hash_unknown": 0, "analysis_source_hash_unknown": 0}

    if not transcript_text.strip():
        mismatches.append("字幕为空，分析链不能放行")
    if (material.get("transcript_check_status") or "") == CHECK_MISMATCH:
        mismatches.append(f"上游字幕未通过：{material.get('transcript_check_reason') or '疑似错配'}")

    from app.services.classification_v2 import is_non_knowledge
    with get_db() as db:
        non_knowledge = is_non_knowledge(db, video_id)
    if not mismatches and non_knowledge:
        result = {
            "status": ANALYSIS_OK_NO_CARDS,
            "reason": "已判定为非知识类，不继续专题生成",
            "stage": "mechanical",
            "fingerprint": fingerprint,
            "remediation": "none",
            "counts": unknown_counts,
        }
        _update_status(video_id, result)
        return result

    summary_text = str(material.get("summary_markdown") or "")
    analysis_text = str(material.get("analysis_markdown") or "")
    has_summary = bool(summary_text.strip())
    has_analysis = bool(analysis_text.strip())

    if has_summary:
        if _is_rejection_content(summary_text):
            mismatches.append("标准总结疑似模型拒答残留")
            hints.append("retry_other_model")
        summary_len = _compact_len(summary_text)
        if summary_len < 100:
            mismatches.append("标准总结过短")
            hints.append("regenerate_summary")
        elif summary_len < 300:
            warnings.append("标准总结偏短")
            hints.append("regenerate_summary")

        summary_json = _safe_json_loads(material.get("summary_json"))
        if not summary_json:
            warnings.append("标准总结结构字段缺失")
            hints.append("regenerate_summary")
        else:
            missing_fields = [field for field in SUMMARY_REQUIRED_FIELDS if _is_empty_value(summary_json.get(field))]
            if missing_fields:
                warnings.append("标准总结结构字段不完整")
                hints.append("regenerate_summary")

        summary_source_hash = str(material.get("summary_source_hash") or "").strip()
        if summary_source_hash and summary_source_hash != transcript_hash:
            warnings.append("标准总结基于旧字幕，建议重跑")
            hints.append("regenerate_summary")
        elif not summary_source_hash:
            unknown_counts["summary_source_hash_unknown"] = 1

    video_type = (
        material.get("video_type_override")
        or material.get("analysis_video_type")
        or material.get("creator_video_type")
        or ""
    )
    if video_type and video_type not in VIDEO_TYPES:
        warnings.append(f"大分类不在白名单：{video_type}")
        hints.append("reclassify")
    sub_category = material.get("sub_category") or material.get("analysis_sub_category") or ""
    if sub_category and not _has_approved_template(str(sub_category)):
        warnings.append(f"小分类「{sub_category}」暂无已审核模板，分析会回退父类框架")
        hints.append("reclassify")
    confidence_value = _analysis_classification_confidence(material)
    if confidence_value is not None and confidence_value < CLASSIFICATION_CONFIDENCE_THRESHOLD:
        warnings.append(f"最近自动分类置信度偏低：{confidence_value:.2f}")
        hints.append("none")

    if has_analysis:
        if _is_rejection_content(analysis_text):
            mismatches.append("类型化分析疑似模型拒答残留")
            hints.append("retry_other_model")
        analysis_len = _compact_len(analysis_text)
        if analysis_len < 150:
            mismatches.append("类型化分析过短")
            hints.append("regenerate_analysis")
        elif analysis_len < 300 or _heading_count(analysis_text) < 2:
            warnings.append("类型化分析结构薄弱")
            hints.append("regenerate_analysis")

        analysis_source_hash = str(material.get("analysis_source_hash") or "").strip()
        if analysis_source_hash and analysis_source_hash != transcript_hash:
            warnings.append("类型化分析基于旧字幕，建议重跑")
            hints.append("regenerate_analysis")
        elif not analysis_source_hash:
            unknown_counts["analysis_source_hash_unknown"] = 1

    if mismatches:
        status = ANALYSIS_MISMATCH
        reason = _reason(mismatches)
    elif warnings:
        status = ANALYSIS_WARNING
        reason = _reason(warnings)
    elif not has_summary and not has_analysis:
        status = ANALYSIS_UNCHECKED
        reason = "尚无官方标准总结和类型化分析"
    else:
        status = ANALYSIS_OK
        reason = "分析链机械检查通过"

    result = {
        "status": status,
        "reason": reason,
        "stage": "mechanical",
        "fingerprint": fingerprint,
        "remediation": _pick_remediation(hints),
        "counts": unknown_counts,
    }
    _update_status(video_id, result)
    return result


def run_mechanical_check(video_id: int) -> dict[str, Any]:
    try:
        return _run_mechanical_check_inner(video_id)
    except Exception as exc:
        logger.warning("analysis mechanical check failed for video %s: %s", video_id, exc, exc_info=True)
        try:
            fingerprint = current_analysis_fingerprint(video_id)
        except Exception:
            fingerprint = ""
        result = {
            "status": ANALYSIS_WARNING,
            "reason": "分析链机械检查故障，已放行并记录日志",
            "stage": "mechanical",
            "fingerprint": fingerprint,
            "remediation": "none",
            "check_error": str(exc)[:120],
        }
        try:
            _update_status(video_id, result)
        except Exception:
            logger.warning("analysis mechanical check status update failed for video %s", video_id, exc_info=True)
        return result


def assert_analysis_chain_safe(
    video_id: int,
    require_analysis: bool,
    *,
    job_id: str | None = None,
) -> dict[str, Any]:
    fingerprint = current_analysis_fingerprint(video_id)
    with get_db() as db:
        row = db.execute(
            """
            SELECT analysis_check_status, analysis_check_reason, analysis_check_fingerprint
            FROM videos
            WHERE id=?
            """,
            (video_id,),
        ).fetchone()
    status = (row or {}).get("analysis_check_status") if row else ANALYSIS_UNCHECKED
    stored_fingerprint = (row or {}).get("analysis_check_fingerprint") if row else ""
    if status in (None, "", ANALYSIS_UNCHECKED) or stored_fingerprint != fingerprint:
        result = run_mechanical_check(video_id)
    else:
        result = {
            "status": status,
            "reason": (row or {}).get("analysis_check_reason") or "",
            "fingerprint": stored_fingerprint,
        }

    if result["status"] == ANALYSIS_MISMATCH:
        raise AnalysisChainError(f"分析链机械检查未通过：{result.get('reason') or '原因未知'}")
    if result["status"] == ANALYSIS_OK_NO_CARDS:
        return {**result, "skip": True}
    candidate_analysis = _active_typed_candidate_analysis(video_id, job_id)
    if require_analysis and not candidate_analysis and (
        result["status"] == ANALYSIS_UNCHECKED or not _has_official_analysis(video_id)
    ):
        raise AnalysisChainError("分析链尚未完成：缺少类型化分析，不能抽取主要观点")
    return {
        **result,
        "skip": False,
        # 只把经过 active identity + 完整组件校验的候选 id 交给调用方；调用方
        # 仍须按这个精确 id 取材，不能再按视频最新一条猜测。
        "candidate_analysis_id": int(candidate_analysis["id"]) if candidate_analysis else None,
        "candidate_job_id": str(job_id) if candidate_analysis else None,
    }
