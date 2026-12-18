"""分析生成/重跑/分类/结构化路由 + 自动子类目管线（routes_analysis 子模块，最底层）。

端点：reanalyze-async / classify-async / restructure-async / generate-async/{artifact_type} /
probe-cross-section-chain；handler：reanalyze_video / classify_video / restructure_analysis /
generate_analysis|formal_summary|summary_and_points|quick_summary / cross_section_chain_probe /
generate_sub_category_prototype。另含自动子类目分类/预筛/元模板等私有 helper（供本模块与 admin 共用）。
"""
from __future__ import annotations

import hmac
import re
import time
from fastapi import Response

from ..shared import *
from app.core.config import CONFIG_DIR
from app.services import classifier_v2, classification_v2, llm, llm_meter, prompt_modules
from app.services.account_identity import identity_verified
from app.services.jobs import job_creation_response, register_handler
from app.services.prompts import SUB_CATEGORY_HINTS, build_meta_analysis_prompt, build_subcategory_classify_prompt, build_summary_field_extract_prompt, build_non_knowledge_blurb_prompt
from ..routes_video import _reanalyze_video_sync

router = APIRouter()


def _require_persistent_job_submitter() -> dict[str, Any]:
    """要求可持续识别的发起方，避免匿名 BYOK 入队后没有持有凭证。"""
    user = _current_user()
    if user.get("id") or _is_service_token_request():
        return user
    raise HTTPException(status_code=401, detail="该异步任务需登录后发起；匿名 BYOK 不会创建不可轮询的任务")

AUTO_SUBCATEGORY_CONFIDENCE_THRESHOLD = 0.6

AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS = 12000

AUTO_SUBCATEGORY_TEMPLATE_PREFIX = "official-auto:"

AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE = 3

# n=1 派生开关：True=自动启用并 approved；False=生成后 review_status='pending' 待审。
# 扩散半径最大的是“模板层”，默认必须待审，避免单条样本派生的框架直接污染后续同类视频。

AUTO_DERIVE_SUBCATEGORY_APPROVED = False

# B3：已验收、可自动转正的 7 个分析类型（骨架已打磨验收）。
# 未验收的 3 类（battle_narrative/data_interpretation/operations_documentary）不在内，
# 它们的分析不会自动成为正式版、也不会被批量切换。

APPROVED_SWITCH_TYPES = {
    "science_explanation",      # 科普讲解
    "event_analysis",           # 事件分析
    "argumentation",            # 观点论证
    "in_depth_interview",       # 深度访谈
    "portfolio_review",         # 持仓复盘
    "intellectual_synthesis",   # 思想梳理
    "practical_demo",           # 实操演示
}

def _maybe_auto_promote_official(video_id: int, analysis_id: int, job_id: str | None = None) -> bool:
    """B3：已验收类型的新分析（typed-writing）自动成为正式版。

    规则：该视频当前生效分类的 analysis_type_id ∈ APPROVED_SWITCH_TYPES，且
    analysis_id 是**用当前这个分析类型的骨架**跑出来的 typed-writing 新链产物 →
    若它还不是正式版，则降级现有官方、把它设为正式版
    （is_official 翻转可逆，旧版保留、对比页可见）。
    用户自制 prompt（非 typed-writing 前缀）与未验收 3 类不受影响。

    骨架类型必须与当前分类一致（2026-08-13 管理线程 review 补）：
    原来只校验 `typed-writing:` 前缀，于是"分析是旧分类的骨架跑的、视频后来被重判成
    另一个类型"这种视频也会被切成正式版——页面元信息显示 A 类、正文结构却是 B 类，
    自相矛盾。这正是 PRD §4.2 重跑范围里的 C 类（"有分析但骨架类型对不上 → 要重跑，
    只打标记盖不住"）。实测线上有 2 条这样的视频，其中 1 条会被本轮切正式版
    （BV1q6RzYnENi：现分类 science_explanation，正文骨架 intellectual_synthesis）。
    改法：要求 prompt_template_id == f"typed-writing:{当前分类类型}"，
    对不上就不切——它需要的是补跑，不是切换。
    """
    # ``analysis_chain_typed`` 的三个产物必须一起在 jobs 的收尾事务中公开。
    # 候选正文和组件在最终事务内统一发布，不能提前切掉旧 current。
    if job_id:
        from app.services.jobs import get_job
        active_job = get_job(job_id)
        if active_job and active_job.get("kind") == _CHAIN_TYPED_KIND:
            append_job_log(job_id, f"B 包候选 #{analysis_id} 等待整包原子发布，不提前转正")
            return False

    with get_db() as db:
        clf = db.execute(
            "SELECT analysis_type_id FROM video_classifications WHERE video_id = ? AND is_current = 1",
            (video_id,),
        ).fetchone()
        atype = str((clf or {}).get("analysis_type_id") or "")
        if not clf or atype not in APPROVED_SWITCH_TYPES:
            return False
        row = db.execute(
            "SELECT id, prompt_template_id, is_official FROM analyses WHERE id = ? AND video_id = ?",
            (analysis_id, video_id),
        ).fetchone()
        if not row or str(row.get("prompt_template_id") or "") != f"typed-writing:{atype}":
            return False
        if row["is_official"]:
            return True
        # 18B/E5-3：转正走版本链（新当前版 + 旧版/候选标记历史），不直接翻 is_official
        from app.services.version_chain import promote_to_current
        try:
            promote_to_current(db, video_id, analysis_id)
        except ValueError as exc:
            # 新正文在第二遍组件完成前只是候选；不动现有 current，等后半链补齐再尝试。
            if job_id:
                append_job_log(job_id, f"B3：候选 #{analysis_id} 尚未达到转正完整性，保留原当前版：{exc}")
            return False
    if job_id:
        append_job_log(job_id, f"B3：已验收类型新分析自动转正（#{analysis_id}）")
    return True

def _promote_analysis_if_approved(video_id: int, artifact: dict[str, Any] | None, job_id: str | None = None) -> None:
    """生成结果（_generate_video_artifact 的返回）里若带新分析 id，按 B3 规则尝试自动转正（幂等）。

    兼容两种形状：results.analysis（artifact 常规形态）与顶层 analysis。
    """
    if not isinstance(artifact, dict):
        return
    results = artifact.get("results") if isinstance(artifact.get("results"), dict) else {}
    analysis_result = results.get("analysis")
    if not isinstance(analysis_result, dict):
        analysis_result = artifact.get("analysis")
    if not isinstance(analysis_result, dict):
        return
    aid = analysis_result.get("analysis_id") or analysis_result.get("version_id")
    if aid:
        _maybe_auto_promote_official(video_id, int(aid), job_id)

def _promote_generated_analysis_to_current(video_id: int, artifact: dict[str, Any]) -> int:
    """管理员显式替换：新分析已完整落库后才切当前版，失败时保留旧当前版。"""
    analysis = ((artifact.get("results") or {}).get("analysis") or {}) if isinstance(artifact, dict) else {}
    if analysis.get("safety_empty"):
        raise RuntimeError(safety_refusal.REASON)
    analysis_id = analysis.get("analysis_id")
    if not analysis_id:
        raise RuntimeError("新分析未成功落库，已保留原当前正式版")
    from app.services.version_chain import promote_to_current
    with get_db() as db:
        promote_to_current(db, video_id, int(analysis_id))
    return int(analysis_id)

def _auto_subcategory_log(job_id: str | None, message: str) -> None:
    if job_id:
        append_job_log(job_id, message)

def _job_aware_formal_summary(
    video_id: int,
    job_id: str | None = None,
    *,
    db: Any | None = None,
) -> dict[str, Any] | None:
    """读取正式标准总结；worker 仅可优先读取自己尚未发布的候选。

    候选不是新的全局“最新版本”。只有正在执行该 ``job_id`` 的链内代码才能
    看到自己的 candidate；没有 job 上下文的公开/API 读取仍严格只见 published。
    同一视频已有旧 current 时，当前 job 的候选必须优先，避免后续分类继续
    使用旧正文而把新候选误判成 ``no_formal_summary`` 或旧内容。
    """
    if job_id is None:
        from app.services.jobs import active_job_id
        job_id = active_job_id()
    candidate_job_id = str(job_id) if job_id else None
    query = """
        SELECT * FROM summaries
        WHERE video_id=? AND summary_type='formal'
          AND (
            (is_official=1 AND COALESCE(publication_status, 'published')='published')
            OR (? IS NOT NULL AND source_job_id=? AND publication_status='candidate')
          )
        ORDER BY
          CASE WHEN source_job_id=? AND publication_status='candidate' THEN 0 ELSE 1 END,
          id DESC
        LIMIT 1
    """
    args = (video_id, candidate_job_id, candidate_job_id, candidate_job_id)
    if db is not None:
        return db.execute(query, args).fetchone()
    with get_db() as conn:
        return conn.execute(query, args).fetchone()


def _has_formal_summary(video_id: int, job_id: str | None = None) -> bool:
    row = _job_aware_formal_summary(video_id, job_id)
    return bool(row and str(row.get("content_markdown") or "").strip())

def _has_official_analysis(video_id: int) -> bool:
    """是否已有占据官方 typed 槽位的当前正式正文。

    这里不能复用 ``_latest_analysis``：它服务于历史/管理读取，只按
    ``is_official`` 取最新行。前向链的重复生成门禁则必须只认可已经
    发布、且仍是当前版本的官方正文；候选、撤回和 superseded 历史行都
    不能阻止一次完整重试。

    存储枚举使用 ``current``（产品描述中的“active”是自然语言语义，
    不是 analyses.version_status 的取值）。
    """
    with get_db() as db:
        row = db.execute(
            """
            SELECT 1 FROM analyses
            WHERE video_id=?
              AND is_official=1
              AND publication_status='published'
              AND version_status='current'
            LIMIT 1
            """,
            (video_id,),
        ).fetchone()
    return bool(row)


def _analysis_job_target(video: dict[str, Any]) -> str:
    """同 BV 的独立分 P 用各自 job 键；同一 P 重复提交仍由 J12 去重。"""
    return _job_target_key(video)


def _assert_m2_source(db, video_id: int) -> None:
    """只消费已转正、有字幕且没有错配标记的 M1 资产。"""
    from app.services.creator_blocks import require_video
    require_video(db,video_id)
    _merge_gate_check(db, video_id)
    row = db.execute("""SELECT v.transcript_check_status, t.content_text FROM videos v
        LEFT JOIN transcripts t ON t.id=(SELECT id FROM transcripts WHERE video_id=v.id ORDER BY id DESC LIMIT 1)
        WHERE v.id=?""", (video_id,)).fetchone()
    if not row or not str(row.get('content_text') or '').strip():
        raise HTTPException(409, "缺少有效字幕，不能发起全文梳理与分类")
    if row.get('transcript_check_status') == 'mismatch':
        raise HTTPException(409, "字幕校验未通过，不能发起全文梳理与分类")


def _assert_analysis_generation_gate(
    db,
    video_id: int,
    *,
    require_formal: bool = False,
    allow_reclassify: bool = False,
    require_knowledge: bool = False,
    analysis_id: int | None = None,
) -> dict[str, Any]:
    """EA-04 的执行前共同闸门；入口与 worker 都调用。"""
    _merge_gate_check(db, video_id)
    video = db.execute("SELECT id, bvid, page_number, source_type, duration FROM videos WHERE id=?", (video_id,)).fetchone()
    if not video:
        raise HTTPException(status_code=404, detail="video not found")
    _assert_m2_source(db, video_id)
    current = classification_v2.get_current(db, video_id)
    if _is_non_knowledge_video(video_id, db=db) and not allow_reclassify:
        raise HTTPException(status_code=409, detail="该视频已判为非知识类，不分析。")
    if require_formal:
        formal = _job_aware_formal_summary(video_id, db=db)
        if not formal or not str(formal.get('content_markdown') or '').strip():
            raise HTTPException(status_code=409, detail="缺少正式全文梳理，不能生成专题或组件。")
    if require_knowledge and not classification_v2.ready_for_typed_analysis(db, current):
        raise HTTPException(status_code=409, detail="尚未形成当前知识类分类，不能生成类型化分析或组件。")
    if analysis_id is not None:
        analysis = db.execute(
            "SELECT id, is_official, version_status, created_by FROM analyses WHERE id=? AND video_id=?", (int(analysis_id), video_id)
        ).fetchone()
        if not analysis:
            raise HTTPException(status_code=404, detail="analysis not found")
        if analysis.get("is_official"):
            if analysis.get("version_status") == "superseded":
                raise HTTPException(status_code=403, detail="历史官方分析只能由管理员追溯，不能重整组件。")
        else:
            # J15/J21：用户类型化文章可以整理自己的组件、抽取自己的非官方卡；
            # 不能因此开放他人的文章。匿名持有凭证仍待 EA03 落地，当前无创建者的一律拒绝。
            user = _current_user()
            if not user.get("id") or int(analysis.get("created_by") or 0) != int(user["id"]):
                raise HTTPException(status_code=403, detail="非官方分析只能由其创建者操作；匿名分析须持有凭证，当前尚未开放。")
    return dict(video)

# ===== 11A ④：非知识前置预筛（标题+简介，复用同一份已发布判定策略） =====

PRESCREEN_CONFIG_PATH = CONFIG_DIR / "prescreen.json"

DEFAULT_PRESCREEN_CONFIG: dict[str, Any] = {
    "enabled": True,                      # 总开关：False 则完全不预筛
    "non_knowledge_conf_threshold": 0.9,  # 仅高置信非知识才拦；低于阈值一律照常走完整流程
}

def _load_prescreen_config() -> dict[str, Any]:
    """每次实时读盘（同 load_batch_config 惯例），管理员改 config/prescreen.json 立即生效。"""
    config = dict(DEFAULT_PRESCREEN_CONFIG)
    if PRESCREEN_CONFIG_PATH.exists():
        try:
            with PRESCREEN_CONFIG_PATH.open("r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                for key in DEFAULT_PRESCREEN_CONFIG:
                    if key in stored:
                        config[key] = stored[key]
        except (json.JSONDecodeError, OSError):
            pass
    config["enabled"] = bool(config["enabled"])
    try:
        # 数值护栏：阈值限定 0.5–1.0，防手滑写成 0.09 把半库拦死
        config["non_knowledge_conf_threshold"] = max(0.5, min(1.0, float(config["non_knowledge_conf_threshold"])))
    except (TypeError, ValueError):
        config["non_knowledge_conf_threshold"] = 0.9
    return config

async def _prescreen_non_knowledge(video_id: int, job_id: str | None = None) -> dict[str, Any]:
    """11A ④ 前置预筛：花钱买标准总结之前，只用标题+简介跑一次 stage1。

    铁律配套（prd-v9 B15）：仅当高置信非知识（conf ≥ 阈值）才落库拦下、不再生成标准总结；
    其余一切情况——判 knowledge、低置信、校验失败、模型异常——一律返回 pass 放行，
    预筛绝不能把视频拦死，所以本函数不向上抛异常。
    判据复用：build_classifier_prompt_stage1 内部只认 classifier_policies 里 published 那条，
    与正式判定是同一份策略，不存在第二套 prompt（两套判据必漂，本项目老坑）。
    """
    cfg = _load_prescreen_config()
    if not cfg["enabled"]:
        return {"status": "disabled"}
    threshold = cfg["non_knowledge_conf_threshold"]
    try:
        with get_db() as db:
            video = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
            if not video:
                return {"status": "pass", "reason": "video_missing"}
            if not (video.get("title") or "").strip():
                return {"status": "pass", "reason": "no_title"}
            old_type = db.execute(
                "SELECT video_type FROM analyses WHERE video_id = ? AND is_official = 1 ORDER BY id DESC LIMIT 1",
                (video_id,),
            ).fetchone()
            weak_refs = {
                "bili_category": video.get("category"),
                "creator_old_type": old_type["video_type"] if old_type else None,
                "old_sub_category": video.get("sub_category"),
                "source_type": video.get("source_type"),
            }
            # formal_summary_text=None → 策略输入区自动落「（无 formal 总结）」降级模式
            composed = classifier_v2.build_classifier_prompt_stage1(db, video, None, weak_refs)
        try:
            raw, provider = await _request_classification(composed["final_prompt"])
            checked = await calibrate_structured_output(
                raw, provider, prompt=composed["final_prompt"], stage="classification_prescreen",
                request=_request_classification, validate=_validate_classification_output,
                job_id=job_id, video_id=video_id,
            )
            result1 = checked.value
        except Exception as exc:
            _auto_subcategory_log(job_id, f"预筛 stage1：模型调用失败，放行走完整流程：{exc}")
            return {"status": "pass", "reason": f"model_failed: {str(exc)[:200]}"}
        if not result1["ok"]:
            _auto_subcategory_log(job_id, f"预筛 stage1：结果校验失败，放行走完整流程：{result1['error']}")
            return {"status": "pass", "reason": f"validate_failed: {result1['error']}"}
        cleaned = result1["cleaned"]
        conf = cleaned.get("confidence")
        knowledge_status = cleaned.get("knowledge_status")
        if knowledge_status == "non_knowledge" and conf is not None and float(conf) >= threshold:
            reason = f"预筛（无 formal 总结，仅标题+简介）：{cleaned.get('reason') or ''}"
            with get_db() as db:
                new_id = classification_v2.set_classification(
                    db, video_id, "non_knowledge", None, None,
                    source="mimo_classification",
                    confidence=float(conf), reason=reason[:1200],
                )
            await _mark_non_knowledge(video_id, reason[:300], job_id)
            _auto_subcategory_log(
                job_id,
                f"预筛拦截：高置信非知识（置信 {conf} ≥ 阈值 {threshold}），不再生成标准总结",
            )
            return {
                "status": "blocked", "confidence": float(conf),
                "classification_id": new_id, "reason": reason[:1200],
                "model": getattr(provider, "model", None),
            }
        _auto_subcategory_log(
            job_id,
            f"预筛放行：knowledge_status={knowledge_status} 置信={conf}（阈值 {threshold}），照常走完整流程",
        )
        return {"status": "pass", "knowledge_status": knowledge_status, "confidence": conf}
    except Exception as exc:  # 兜底：预筛出任何意外都不得拦死视频
        _auto_subcategory_log(job_id, f"预筛异常，放行走完整流程：{exc}")
        return {"status": "pass", "reason": f"unexpected: {str(exc)[:200]}"}

async def _ensure_analysis_pipeline(
    video_id: int,
    job_id: str | None = None,
    force: bool = False,
    template_id: str | None = None,
    include_analysis: bool = True,
    force_classify: bool = False,
    for_typed: bool = False,
) -> dict[str, Any]:
    """按依赖顺序补齐：标准总结 → 新判定器分类（video_classifications）→ 类型化分析。

    用于用户直接点击后置步骤（类型化分析、抽卡 2.0、重跑分析）时自动补全前置。
    - include_analysis=False：只补齐到「类型化分析」之前（用于生成/重跑分析自身）。
    - include_analysis=True：补齐到类型化分析完成（用于抽卡 2.0 等再后置步骤）。
    - for_typed=True：为专题准备前置，可复用有效的一级分类，保留其待细分状态。
    - force_classify=True：显式重判分类（blueprint §2.12.4），绕过已有分类复用。
    - 第二环判定失败立即停止，失败候选由任务收尾撤回；不以旧模板掩盖失败。
    """
    result: dict[str, Any] = {"video_id": video_id}
    # 18A：未转正的多P原料不进依赖链（标准化/分类/分析一律零 LLM）。
    # 各入口端点另有 409 前置；走内部链路的调用（sweep、extract-v2、批量）在这里统一短路。
    with get_db() as db:
        _material_reason = _raw_material_reason(db, video_id)
    if _material_reason:
        result["classification_v2"] = {"status": "skipped", "reason": "raw_material"}
        _auto_subcategory_log(job_id, f"18A：多分P原料未转正，依赖链短路（{_material_reason}）")
        return result
    with get_db() as db:
        _assert_m2_source(db, video_id)
    if not _has_formal_summary(video_id, job_id):
        if not force_classify:
            with get_db() as db:
                _current = classification_v2.get_current(db, video_id)
            if _current is not None and _current["knowledge_status"] == "non_knowledge":
                # 11A：已判非知识是终态——不补标准总结（它只是判定依据的残留），避免为终态视频花钱。
                # reason 沿用 already_classified：与 _maybe_classify_v2 对"已有生效分类"的回答一致，
                # 批量链路把它识别为"目标态已满足"的完成态，不新增第三种说法。
                result["classification_v2"] = {"status": "skipped", "reason": "already_classified"}
                return result
            if _current is None:
                # 11A ④：首次进链路的视频，先跑标题+简介预筛；命中高置信非知识直接落库收工
                prescreen = await _prescreen_non_knowledge(video_id, job_id)
                result["prescreen"] = prescreen
                if prescreen.get("status") == "blocked":
                    result["classification_v2"] = {
                        "status": "done",
                        "knowledge_status": "non_knowledge",
                        "classification_id": prescreen.get("classification_id"),
                        "confidence": prescreen.get("confidence"),
                        "prescreen": True,
                    }
                    return result
        _auto_subcategory_log(job_id, "依赖链补全：需要先生成标准总结")
        result["formal_summary"] = await _generate_video_artifact(
            video_id, "formal_summary", force=False, job_id=job_id
        )
        if safety_refusal.artifact_refused(result["formal_summary"], "formal_summary"):
            raise safety_refusal.FormalSummaryRefused(safety_refusal.REASON)
    with get_db() as db:
        reuse = not force_classify and (for_typed or include_analysis) and (
            classification_v2.ready_for_typed_analysis(db, classification_v2.for_job(db, video_id, job_id))
        )
    if reuse:
        result["classification_v2"] = {"status": "skipped", "reason": "already_classified"}
    else:
        result["classification_v2"] = await _maybe_classify_v2(video_id, job_id, force=force_classify)
    if result['classification_v2'].get('status') == 'failed':
        raise RuntimeError(result['classification_v2'].get('error') or '分类失败')
    if not include_analysis:
        return result
    with get_db() as db:
        ready = classification_v2.ready_for_typed_analysis(db, classification_v2.for_job(db, video_id, job_id))
    if ready and not _has_official_analysis(video_id):
        _auto_subcategory_log(job_id, "依赖链补全：需要先生成类型化分析")
        result["analysis"] = await _generate_video_artifact(
            video_id, "analysis", force=force, job_id=job_id, template_id=template_id
        )
        # B3：已验收类型的新分析自动转正（幂等，白名单外不受影响）
        _promote_analysis_if_approved(video_id, result.get("analysis"), job_id)
    return result

def _auto_subcategory_candidates(parent_category: str | None = None) -> list[dict[str, Any]]:
    """读取已启用的小分类模板列表。只读模板元数据，不碰 prompt 内容。"""
    clauses = [
        "enabled=1",
        "(review_status IS NULL OR review_status = 'approved')",
        "parent_category IS NOT NULL",
        "parent_category != ''",
        "video_type IS NOT NULL",
        "video_type != ''",
    ]
    params: list[Any] = []
    if parent_category and parent_category.strip():
        clauses.append("parent_category = ?")
        params.append(parent_category.strip())
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT video_type, parent_category, name, version, is_default, updated_at
            FROM prompt_templates
            WHERE {" AND ".join(clauses)}
            ORDER BY parent_category, video_type, is_default DESC, updated_at DESC, id DESC
            """,
            tuple(params),
        ).fetchall()
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for row in rows:
        sub_category = str(row.get("video_type") or "").strip()
        if not sub_category or sub_category in seen:
            continue
        seen.add(sub_category)
        candidates.append(
            {
                "sub_category": sub_category,
                "parent_category": row.get("parent_category") or "",
                "hint": SUB_CATEGORY_HINTS.get(sub_category, ""),
                "template_name": row.get("name") or "",
                "version": row.get("version") or "",
                "is_default": bool(row.get("is_default")),
            }
        )
    return candidates

def _latest_formal_summary_payload(video_id: int, job_id: str | None = None) -> dict[str, Any] | None:
    summary = _job_aware_formal_summary(video_id, job_id)
    if not summary:
        return None
    content_json: Any = summary.get("content_json")
    if isinstance(content_json, str) and content_json.strip():
        try:
            content_json = json.loads(content_json)
        except json.JSONDecodeError:
            pass
    summary_fields = content_json
    if isinstance(summary_fields, dict) and isinstance(summary_fields.get("标准总结"), dict):
        summary_fields = summary_fields["标准总结"]
    if not isinstance(summary_fields, dict):
        summary_fields = {}
    return {
        "id": summary.get("id"),
        "model_provider": summary.get("model_provider"),
        "model_name": summary.get("model_name"),
        "summary_fields": summary_fields,
        "content_json": content_json,
        "content_markdown": (summary.get("content_markdown") or "")[:AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS],
    }

# 判定器/概览都读这 4 个结构化字段；空了会误判"内容缺失"→ 保守弃权。

_STRUCT_SUMMARY_FIELDS = ("主题", "视频结构", "逻辑来源", "核心论点")

def _extract_summary_fields_dict(content_json: Any) -> dict[str, Any]:
    """从 content_json 取结构化字段 dict（兼容嵌套在 '标准总结' 下的情况）。"""
    fields = content_json
    if isinstance(fields, dict) and isinstance(fields.get("标准总结"), dict):
        fields = fields["标准总结"]
    return fields if isinstance(fields, dict) else {}

def _has_struct_fields(fields: dict[str, Any]) -> bool:
    return any(str((fields or {}).get(k) or "").strip() for k in _STRUCT_SUMMARY_FIELDS)

def _best_classify_text(video_id: int, formal_markdown: str = "", job_id: str | None = None) -> str:
    """兜底链：可判定文本 = 标准总结 markdown → 段落/quick 总结 → 字幕原文。任一有实质内容即返回。"""
    md = (formal_markdown or "").strip()
    if len(md) >= 80:
        return md[:AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS]
    # quick 总结没有候选消费者，仍只读公开版本；formal_markdown 已由调用方按
    # 当前 job 选定，不能在这里重新回退到旧正式 formal。
    quick = _latest_summary(video_id, "quick")
    qmd = ((quick.get("content_markdown") if quick else "") or "").strip()
    if len(qmd) >= 80:
        return qmd[:AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS]
    with get_db() as db:
        trow = db.execute(
            "SELECT content_text FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
    ttext = ((trow.get("content_text") if trow else "") or "").strip()
    if len(ttext) >= 80:
        return ttext[:AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS]
    return md or qmd or ttext

async def _ensure_formal_summary_fields(video_id: int, job_id: str | None = None) -> bool:
    """A2 + 兜底链：标准总结结构化字段为空时，从可判定文本（markdown/段落/字幕）反抽 4 字段写回 content_json。

    返回 True = 判定器有可用输入（含反抽成功/原本就有）；
    返回 False = 各来源都没有实质内容 → 是真·数据缺失，调用方应标 pending（可重试），而非弃权。
    """
    summary = _job_aware_formal_summary(video_id, job_id)
    if not summary:
        return False
    content_json: Any = summary.get("content_json")
    if isinstance(content_json, str) and content_json.strip():
        try:
            content_json = json.loads(content_json)
        except json.JSONDecodeError:
            content_json = {}
    if not isinstance(content_json, dict):
        content_json = {}
    if _has_struct_fields(_extract_summary_fields_dict(content_json)):
        return True  # 已有结构化字段，无需反抽
    text = _best_classify_text(video_id, summary.get("content_markdown") or "", job_id)
    if len(text.strip()) < 80:
        return False  # markdown/段落/字幕 全无实质内容 → pending
    _auto_subcategory_log(job_id, "判定输入兜底：结构化字段为空，从正文反抽 主题/结构/逻辑来源/核心论点")
    def validate_existing_points(raw: str) -> OutputCheck:
        checked = check_parsed_json(raw, _parse_json_object)
        if checked.error is not None:
            return checked
        fields = _extract_summary_fields_dict(checked.value)
        if not _has_struct_fields(fields):
            return OutputCheck(error="旧全文反抽至少需要一个有内容的现役速览字段。")
        return OutputCheck(fields, cleaned=checked.cleaned)

    parsed: dict[str, Any] = {}
    try:
        prompt = build_summary_field_extract_prompt(text)
        raw, provider = await _request_classification(prompt)
        checked = await calibrate_structured_output(
            raw, provider, prompt=prompt, stage="summary_points_from_existing",
            request=_request_classification, validate=validate_existing_points,
            job_id=job_id, video_id=video_id,
        )
        if checked.error is None:
            parsed = checked.value
    except Exception as exc:
        _auto_subcategory_log(job_id, f"判定输入兜底：反抽失败（{exc}），改用正文原文兜底")
    extracted = {k: str(parsed.get(k) or "").strip() for k in _STRUCT_SUMMARY_FIELDS}
    if not any(extracted.values()):
        extracted = {"核心论点": text[:2000]}  # 反抽都失败，至少把正文塞进核心论点，别让判定器看空
    if isinstance(content_json.get("标准总结"), dict):
        content_json["标准总结"].update({k: v for k, v in extracted.items() if v})
    else:
        content_json.update({k: v for k, v in extracted.items() if v})
    try:
        with get_db() as db:
            db.execute(
                "UPDATE summaries SET content_json=? WHERE id=?",
                (json.dumps(content_json, ensure_ascii=False), summary.get("id")),
            )
    except Exception as exc:
        _auto_subcategory_log(job_id, f"判定输入兜底：写回 content_json 失败（{exc}）")
    return True

# blueprint §2.8.1：非知识类=终态小分类（不是 null+status）。小分类落"非知识类"作显示值，
# 同时保留 sub_category_status='not_recommended' 作"锁官方类型化/观点"的判据。用户自制 prompt 不受限。

NON_KNOWLEDGE_SUB_CATEGORY = "非知识类"

async def _write_non_knowledge_note(video_id: int, reason: str, job_id: str | None = None) -> None:
    """非知识类视频：给标准总结生成一两句"这是什么/大致内容"的简短说明，写进 content_json（非破坏性，
    保留原 markdown）。前端对非知识类视频显示 content_json['非知识类说明']。"""
    summary = _job_aware_formal_summary(video_id, job_id)
    if not summary:
        return
    src = _best_classify_text(video_id, summary.get("content_markdown") or "", job_id)
    blurb = ""
    if len(src.strip()) >= 40:
        try:
            raw, _provider = await chat_completion(
                build_non_knowledge_blurb_prompt(src), task="classification", temperature=0
            )
            blurb = str(_parse_json_object(raw).get("说明") or "").strip()
        except Exception:
            blurb = ""
    if not blurb:
        blurb = "本视频为娱乐/非知识类内容。"
    content_json: Any = summary.get("content_json")
    if isinstance(content_json, str) and content_json.strip():
        try:
            content_json = json.loads(content_json)
        except json.JSONDecodeError:
            content_json = {}
    if not isinstance(content_json, dict):
        content_json = {}
    content_json["非知识类"] = True
    content_json["非知识类说明"] = blurb
    content_json["非知识类原因"] = reason
    with get_db() as db:
        db.execute(
            "UPDATE summaries SET content_json=? WHERE id=?",
            (json.dumps(content_json, ensure_ascii=False), summary.get("id")),
        )

async def _mark_non_knowledge(video_id: int, reason: str, job_id: str | None = None) -> None:
    """记录非知识终态及简短说明；历史观点数据保持原样。"""
    with get_db() as db:
        current = classification_v2.for_job(db, video_id, job_id)
        if not current or current['knowledge_status'] != 'non_knowledge':
            classification_v2.set_classification(db, video_id, 'non_knowledge', None, None,
                                               source='mimo_classification', reason=reason)
    _auto_subcategory_log(job_id, f"非知识类，不分析：{reason}")

def _build_auto_subcategory_prompt(
    formal_summary: dict[str, Any],
    candidates: list[dict[str, Any]],
    video_type: str = "",
) -> str:
    prompt_candidates = [
        (item["sub_category"], item.get("hint") or item.get("template_name") or item["sub_category"])
        for item in candidates
    ]
    return build_subcategory_classify_prompt(
        formal_summary.get("summary_fields") or {},
        prompt_candidates,
        video_type=video_type,
        all_video_types=VIDEO_TYPES,
    )

def _parse_stage2_output(raw: str) -> dict[str, Any]:
    """解析 stage2 模型输出：先试 JSON，失败则兜底解析 'key: value' 行格式。

    背景（K3 实跑发现，边界外但直接阻塞 K3 验收）：_STAGE2_INSTRUCTION 未显式要求
    JSON 输出，模型在**只有 1 个簇候选**时会输出 YAML 风格（如 `chosen_node_id: 120` +
    `理由：…`），_extract_json 解析失败后 stage2 被误判为"都不合适"→ 新认可的簇永远用不上。
    多候选时模型输出 ```json 围栏（_extract_json 能处理）。这里做机械兜底
    （模型做语义、代码做机械），不改任何判定语义/prompt；_STAGE2_INSTRUCTION 补 JSON
    约束属管理线程域，已随交付报告。
    """
    data, _json_repair = analysis_protocol._extract_json(raw)
    if isinstance(data, dict) and data:
        return data
    text = (raw or "").strip()
    out: dict[str, Any] = {}
    m = re.search(r"chosen_node_id\s*[:：]\s*\"?(\d+)\"?", text)
    if m:
        out["chosen_node_id"] = int(m.group(1))
    m = re.search(r"confidence\s*[:：]\s*([0-9.]+)", text)
    if m:
        try:
            out["confidence"] = float(m.group(1))
        except ValueError:
            pass
    m = re.search(r"(?:reason|理由)\s*[:：]\s*(.+?)(?:\n|$)", text)
    if m:
        out["reason"] = m.group(1).strip().rstrip("，。")
    m = re.search(r"gap\s*[:：]\s*(\{.*\})", text, re.S)
    if m:
        try:
            out["gap"] = json.loads(m.group(1))
        except (json.JSONDecodeError, TypeError):
            out["gap"] = None
    return out

def _validate_classification_output(
    raw: str, candidate_node_ids: list[int] | None = None,
) -> OutputCheck:
    with get_db() as db:
        if candidate_node_ids is None:
            data, _ = analysis_protocol._extract_json(raw)
            if isinstance(data, dict) and not isinstance(data.get("knowledge_status"), (str, type(None))):
                result = {"ok": False, "cleaned": None, "warnings": [], "error": "knowledge_status 必须是文字枚举。"}
            else:
                result = classifier_v2.validate_stage1_result(db, data if isinstance(data, dict) else {})
        else:
            result = classifier_v2.validate_stage2_result(db, _parse_stage2_output(raw), candidate_node_ids)
    error = result.get("error")
    if result.get("signal") == "no_fit_no_gap":
        detail = "；".join(result["warnings"])
        error = f"未选择有效的候选内容簇，也没有明确弃选的缺口建议。{detail}"
    normalized = not raw_json_is_object(raw) or "node_id_from_limited_domain" in result.get("warnings", [])
    return OutputCheck(result, error, normalized)


async def _request_classification(prompt: str) -> tuple[str, Any]:
    return await chat_completion(prompt, task="classification", temperature=0)


async def _review_subdivision(
    video: dict[str, Any], formal: str, root_node_id: int, first_pass: dict[str, Any],
    *, primary: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """二审失败保留已确认的一级与分析类型，专题仍走原有门槛。"""
    try:
        with get_db() as db:
            prompt = classifier_v2.build_second_opinion_prompt(db, video, formal, root_node_id, first_pass)
        response = await llm.classification_second_opinion(prompt, primary=primary)
        if response is None:
            return {"decision": "keep_pending", "status": "unavailable", "reason": "未配置可用的独立二审模型"}
        raw, provider = response
        data, _ = analysis_protocol._extract_json(raw)
        with get_db() as db:
            verdict = classifier_v2.validate_second_opinion(db, root_node_id, data)
        return {**verdict, "status": "done", "provider": provider.name, "model": provider.model}
    except ValueError as exc:
        return {"decision": "keep_pending", "status": "failed", "reason": f"分类二审校验未过：{exc}"}
    except (LLMError, TimeoutError, OSError) as exc:
        return {"decision": "keep_pending", "status": "failed",
                "reason": f"分类二审未完成（{type(exc).__name__}）"}


async def _maybe_classify_v2(video_id: int, job_id: str | None = None, force: bool = False) -> dict[str, Any]:
    """依赖链第二环（新判定器链，blueprint §2.12.4）：两阶段判定 → video_classifications。

    第一阶段确认知识状态、一级与分析类型。第二阶段优先归现役子树。
    找不到或把握不足时交独立模型复核，仍未归类则留在一级待细分。
    force=True 允许显式重判已有分类。
    """
    # J13 链路调用这里时，前一环标准分析已经落库，现在才真正进入分类。
    # 旧 classify/reanalyze job 保持原有 stage，不给它们偷偷换状态语义。
    if job_id:
        try:
            active_job = get_job(job_id)
            if active_job and active_job.get("kind") in {
                "analysis_chain_standardize", "analysis_chain_typed"
            }:
                update_job(
                    job_id,
                    stage="chain_classification",
                    stage_label="前向链：现行分类",
                    progress=28,
                    video_id=video_id,
                )
        except Exception:
            # 进度显示不能影响真正的分类；worker 的执行/失败语义仍由下方逻辑决定。
            pass
    # 第一阶段：知识状态 + 一级学科 + 分析类型（候选=23 个 L1）
    # 注意：所有 await 都在 with get_db() 之外——避免跨 await 持有未提交写事务导致
    # 'database is locked'（get_db 退出时才提交，阶段 prompt 会写 prompt_compositions）。
    with get_db() as db:
        video = db.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            return {"status": "failed", "error": f"videos 不存在 id={video_id}"}
        current = classification_v2.get_current(db, video_id)
        if not force and current and classification_v2.completion_state(db, current) == 'completed':
            return {"status": "skipped", "reason": "already_classified"}
        if not force and current is None and _is_non_knowledge_video(video_id, db=db):
            return {"status": "skipped", "reason": "not_recommended"}
        if force:
            # K5：显式重判时，覆盖该视频此前仍 pending 的可疑 no_fit 候选（可被重判覆盖）
            superseded = classifier_v2.supersede_suspicious_no_fit(
                db, video_id, reason="重判覆盖（force 重判触发）"
            )
            if superseded:
                _auto_subcategory_log(job_id, f"K5：重判覆盖 {superseded} 条可疑 no_fit 候选")
        formal = _job_aware_formal_summary(video_id, job_id, db=db)
        if not formal or not (formal["content_markdown"] or "").strip():
            return {"status": "skipped", "reason": "no_formal_summary"}
        old_type = db.execute(
            "SELECT video_type FROM analyses WHERE video_id = ? AND is_official = 1 ORDER BY id DESC LIMIT 1",
            (video_id,),
        ).fetchone()
        weak_refs = {
            "bili_category": video.get("category"),
            "creator_old_type": old_type["video_type"] if old_type else None,
            "old_sub_category": video.get("sub_category"),
            "source_type": video.get("source_type"),
        }
        try:
            composed1 = classifier_v2.build_classifier_prompt_stage1(
                db, video, formal["content_markdown"], weak_refs
            )
        except Exception as exc:
            _auto_subcategory_log(job_id, f"新判定器 stage1：prompt 组合失败：{exc}")
            return {"status": "failed", "error": f"build_classifier_prompt_stage1: {exc}"}
    retry_warnings: list[str] = []

    def stage1_retry(error: str) -> None:
        retry_warnings.append("retried_once")
        _auto_subcategory_log(job_id, f"新判定器 stage1：结果校验失败，重试一次：{error}")

    try:
        raw1, provider = await _request_classification(composed1["final_prompt"])
        checked1 = await calibrate_structured_output(
            raw1, provider, prompt=composed1["final_prompt"], stage="classification_stage1",
            request=_request_classification, validate=_validate_classification_output,
            instruction="若判为 knowledge，node_id 必须从原候选一级学科取整数。若判非知识，按原协议填 null。",
            on_retry=stage1_retry, job_id=job_id, video_id=video_id,
        )
    except Exception as exc:
        _auto_subcategory_log(job_id, f"新判定器 stage1：模型调用失败：{exc}")
        return {"status": "failed", "error": str(exc)[:500], "warnings": retry_warnings}
    result1 = checked1.value
    if checked1.error is not None:
        _auto_subcategory_log(job_id, f"新判定器 stage1：重试后仍校验失败：{checked1.error}")
        return {"status": "failed", "error": checked1.error, "warnings": result1["warnings"] + retry_warnings}
    is_non_knowledge = False
    root_node_id: int | None = None
    stage2_composed: dict[str, Any] | None = None
    stage2_compose_error: str | None = None
    cleaned1 = result1["cleaned"]
    # 骨架「说不」：stage1 判定若给出现有分析类型覆盖不到的缺口（type_gap 非 null），
    # 作为观察记录落 type_gap_observations（此前 type_gap 在这里被直接丢弃）。
    # 单条不成候选；≥2 条同类由管理员走 confirm 端点确认成新骨架候选。
    # 注意：这是独立的 with get_db()，不跨 await 持写锁；无缺口（type_gap 为 null）不落任何行。
    stage1_type_gap = cleaned1.get("type_gap")
    if isinstance(stage1_type_gap, dict) and stage1_type_gap:
        try:
            with get_db() as db:
                classifier_v2.record_type_gap_observation(
                    db,
                    int(video_id),
                    structure=str(
                        stage1_type_gap.get("structure")
                        or stage1_type_gap.get("proposed_type")
                        or stage1_type_gap.get("suggested_type") or ""
                    ),
                    reason=str(
                        stage1_type_gap.get("reason") or stage1_type_gap.get("evidence") or ""
                    ),
                    analysis_type_id=cleaned1.get("analysis_type_id"),
                    classifier_policy_version=composed1.get("classifier_policy_version"),
                )
            _auto_subcategory_log(job_id, f"骨架说不：type_gap 观察已落库（video_id={video_id}）")
        except Exception as exc:
            _auto_subcategory_log(job_id, f"骨架说不：type_gap 观察落库失败：{exc}")
    if cleaned1["knowledge_status"] == "non_knowledge":
        is_non_knowledge = True
    else:
        root_node_id = cleaned1.get("node_id")
        if root_node_id is None:
            _auto_subcategory_log(job_id, "新判定器 stage1：判 knowledge 但未给一级 node_id")
            return {"status": "failed", "error": "stage1 判 knowledge 但 node_id 为空", "warnings": retry_warnings}
        # 阶段 2 prompt 组合（含 stage2 composition 写入并随 with 退出提交）
        try:
            with get_db() as db:
                stage2_composed = classifier_v2.build_classifier_prompt_stage2(
                    db, video, formal["content_markdown"], int(root_node_id), cleaned1.get("reason") or "",
                )
        except Exception as exc:
            stage2_composed = None
            stage2_compose_error = str(exc)
            _auto_subcategory_log(job_id, f"新判定器 stage2：prompt 组合失败，按待细分处理：{exc}")

    # 第二阶段：仅当 stage1 判 knowledge 且该学科有内容簇时调用模型
    stage2: dict[str, Any] = {
        "status": "not_run", "node_id": None, "gap": None,
        "confidence": None, "reason": "", "composition_id": None, "warnings": [],
    }
    if not is_non_knowledge:
        if stage2_composed is None:
            stage2 = {
                "status": "no_clusters", "node_id": None, "gap": None,
                "confidence": None,
                "reason": "该学科尚无内容簇（子树为空），按待细分处理（depth==1）"
                          + (f"（stage2 组合失败：{stage2_compose_error}）" if stage2_compose_error else ""),
                "composition_id": None, "warnings": [],
            }
        else:
            stage2_retried = False

            def stage2_retry(error: str) -> None:
                nonlocal stage2_retried
                stage2_retried = True
                _auto_subcategory_log(job_id, f"新判定器 stage2：{error}，重试一次（K5）")

            try:
                raw2, _provider2 = await _request_classification(stage2_composed["final_prompt"])
                checked2 = await calibrate_structured_output(
                    raw2, _provider2, prompt=stage2_composed["final_prompt"], stage="classification_stage2",
                    request=_request_classification,
                    validate=lambda text: _validate_classification_output(text, stage2_composed["candidate_node_ids"]),
                    instruction="从原有内容簇候选中选择；确实不匹配时保留空选择并给出原协议的缺口建议。",
                    on_retry=stage2_retry, job_id=job_id, video_id=video_id,
                )
            except Exception as exc:
                _auto_subcategory_log(job_id, f"新判定器 stage2：模型调用失败，停止分类：{exc}")
                stage2 = {
                    "status": "stage2_model_failed", "node_id": None, "gap": None,
                    "confidence": None,
                    "reason": f"阶段2模型调用失败，停止分类：{str(exc)[:200]}",
                    "composition_id": stage2_composed.get("composition_id"),
                    "warnings": ["retried_once"] if stage2_retried else [],
                }
            else:
                result2 = checked2.value
                raw2 = checked2.raw
                signal = str(result2.get("signal") or "no_fit")
                provider_name = getattr(_provider2, "name", "") or ""
                provider_model = getattr(_provider2, "model", "") or ""
                warn_extra = ["retried_once"] if stage2_retried else []
                if result2["chosen_node_id"] is not None:
                    stage2 = {
                        "status": "done", "node_id": result2["chosen_node_id"], "gap": None,
                        "confidence": result2.get("confidence"),
                        "reason": result2.get("reason") or "",
                        "composition_id": stage2_composed.get("composition_id"),
                        "warnings": (result2.get("warnings") or []) + warn_extra,
                        "signal": signal, "provider": provider_name, "model": provider_model,
                    }
                else:
                    # 4C/K5：把「读不懂」与「明确弃选」区分开。
                    #  unreadable（输出空/解析不出）与 no_fit_no_gap（空答、无建议簇名）
                    #  都是可疑信号，不能伪装成合法弃选；no_fit（有 gap）才是合法弃选。
                    suspicious = signal in ("unreadable", "no_fit_no_gap")
                    status_label = "no_fit" if signal == "no_fit" else signal
                    reason_txt = result2.get("reason") or ""
                    if suspicious:
                        marker = {
                            "unreadable": "阶段2输出无法解析（unreadable），分类失败（疑似格式漂移/空答）",
                            "no_fit_no_gap": "阶段2未选节点且未给建议簇名，记录可疑信号",
                        }[signal]
                        reason_txt = reason_txt or marker
                        _auto_subcategory_log(
                            job_id,
                            f"新判定器 stage2 [{signal}] provider={provider_name}/{provider_model} "
                            f"raw={str(raw2)[:140]!r} —— 保留一审信号",
                        )
                        # K5：可疑 no_fit（弃选却无理由 / 解析不出）落 classification_candidates，
                        # kind='suspicious_no_fit'（区别于正常 no_fit 的 model_gap），供管理员复核
                        try:
                            with get_db() as db:
                                classifier_v2.route_suspicious_no_fit(
                                    db, video_id, signal=signal,
                                    reason=reason_txt or marker,
                                    raw_snippet=str(raw2)[:400],
                                    gap=result2.get("gap"),
                                )
                            _auto_subcategory_log(
                                job_id, f"K5：可疑 no_fit（{signal}）已写入分类候选，待人工复核"
                            )
                        except Exception as exc:
                            _auto_subcategory_log(job_id, f"K5：可疑 no_fit 候选写入失败：{exc}")
                    stage2 = {
                        "status": status_label, "node_id": None, "gap": result2.get("gap"),
                        "confidence": result2.get("confidence"),
                        "reason": reason_txt,
                        "composition_id": stage2_composed.get("composition_id"),
                        "warnings": (result2.get("warnings") or []) + warn_extra,
                        "signal": signal, "provider": provider_name, "model": provider_model,
                        "raw_snippet": str(raw2)[:160] if suspicious else "",
                    }
    second_opinion = None
    if not is_non_knowledge:
        confidence = stage2.get("confidence")
        uncertain = stage2["status"] == "done" and (confidence is None or confidence < 0.7)
        if uncertain or stage2["status"] in {"no_fit", "no_fit_no_gap", "no_clusters"}:
            primary = (
                stage2.get("provider") or getattr(provider, "name", ""),
                stage2.get("model") or getattr(provider, "model", ""),
            )
            second_opinion = await _review_subdivision(
                video, formal["content_markdown"], root_node_id,
                {"stage1_reason": cleaned1.get("reason") or "",
                 "stage2_status": stage2["status"], "stage2_reason": stage2["reason"],
                 "candidate_node_id": stage2["node_id"], "confidence": confidence, "gap": stage2["gap"],
                 "warnings": stage2["warnings"], "raw_snippet": stage2.get("raw_snippet")},
                primary=primary,
            )
            if second_opinion["decision"] == "assign_existing":
                stage2.update(status="done", node_id=second_opinion["node_id"], confidence=None)
            else:
                stage2.update(status="pending", node_id=None)
        elif stage2["status"] in {"stage2_model_failed", "unreadable"}:
            return {"status": "failed", "error": stage2["reason"], "stages": {"stage2": stage2}}

    # 合并落库：node_id 二级优先，其余取 stage1（写操作在独立 with 内，退出即提交）
    final_node_id: int | None = None
    final_conf: float | None = None
    final_reason = ""
    new_id: int | None = None
    final_path_text = ""
    with get_db() as db:
        if second_opinion is not None:
            db.execute("BEGIN IMMEDIATE")
            latest = classification_v2.get_current(db, video_id)
            if (latest or {}).get("id") != (current or {}).get("id"):
                return {"status": "skipped", "reason": "classification_changed"}
        if is_non_knowledge:
            try:
                new_id = classification_v2.set_classification(
                    db, video_id, "non_knowledge", None, None,
                    source="mimo_classification",
                    confidence=cleaned1.get("confidence"), reason=cleaned1.get("reason") or "",
                )
            except ValueError as exc:
                _auto_subcategory_log(job_id, f"新判定器：落库失败：{exc}")
                return {"status": "failed", "error": str(exc)}
        else:
            final_node_id = int(stage2.get("node_id") or root_node_id)
            # 落库不再有叶子约束：待细分（depth==1）与带三级子节点的二级簇都是合法目标，
            # 判据见 classification_v2.set_classification 的说明。
            # 置信合成（木桶效应）：两阶段都有置信取较低者；阶段 2 无置信（待细分/未跑）用阶段 1
            if stage2.get("confidence") is not None and cleaned1.get("confidence") is not None:
                final_conf = min(cleaned1["confidence"], stage2["confidence"])
            else:
                final_conf = cleaned1.get("confidence")
            parts = [f"[一级] {cleaned1.get('reason') or ''}" + (f"（置信 {cleaned1.get('confidence')}）" if cleaned1.get("confidence") is not None else "")]
            if second_opinion:
                parts.append(f"[二审] {second_opinion['reason']}")
            elif stage2.get("status") == "done":
                parts.append(f"[二级] {stage2.get('reason') or ''}" + (f"（置信 {stage2.get('confidence')}）" if stage2.get("confidence") is not None else ""))
            else:
                parts.append(f"[二级] {stage2.get('reason') or ''}")
            final_reason = "；".join(p for p in parts if p and not p.endswith("[一级] ") and not p.endswith("[二级] "))[:1200]
            try:
                new_id = classification_v2.set_classification(
                    db, video_id, "knowledge", final_node_id, cleaned1["analysis_type_id"],
                    source="mimo_classification", confidence=final_conf, reason=final_reason,
                )
            except ValueError as exc:
                _auto_subcategory_log(job_id, f"新判定器：落库失败：{exc}")
                return {"status": "failed", "error": str(exc)}
            if second_opinion and second_opinion["decision"] == "propose_new":
                classifier_v2.record_second_opinion_proposal(db, video_id, new_id, second_opinion)
            elif second_opinion and second_opinion["decision"] == "assign_existing":
                classifier_v2.supersede_taxonomy_proposals(db, video_id)
                classifier_v2.supersede_suspicious_no_fit(db, video_id, reason="二审已归入现有分类")
            final_path_text = (classification_v2.for_job(db, video_id, job_id) or {}).get("path_text") or ""

    if is_non_knowledge:
        await _mark_non_knowledge(video_id, cleaned1.get("reason") or "判定器：非知识/无分析价值", job_id)
        _auto_subcategory_log(job_id, f"新判定器（stage1）：非知识类（置信 {cleaned1.get('confidence')}）")
        return {
            "status": "done",
            "classification_id": new_id,
            "knowledge_status": "non_knowledge",
            "path_text": None,
            "analysis_type_id": None,
            "confidence": cleaned1.get("confidence"),
            "model": getattr(provider, "model", None),
            "warnings": result1["warnings"] + retry_warnings,
            "stages": {
                "stage1": {"status": "done", "confidence": cleaned1.get("confidence"), "reason": cleaned1.get("reason") or "", "composition_id": composed1.get("composition_id")},
                "stage2": {"status": "not_run", "reason": "non_knowledge 不进第二阶段"},
            },
        }
    _auto_subcategory_log(
        job_id,
        f"新判定器（两阶段）：{final_path_text} · {cleaned1.get('analysis_type_id') or ''}"
        f"（置信 {final_conf}；stage2={stage2.get('status')}）",
    )
    return {
        "status": "done" if stage2.get("status") == "done" else "pending",
        "classification_id": new_id,
        "knowledge_status": "knowledge",
        "path_text": final_path_text,
        "analysis_type_id": cleaned1.get("analysis_type_id"),
        "confidence": final_conf,
        "model": getattr(provider, "model", None),
        "warnings": (result1["warnings"] + retry_warnings + (stage2.get("warnings") or [])),
        "second_opinion": second_opinion,
        "stages": {
            "stage1": {
                "status": "done", "node_id": root_node_id, "confidence": cleaned1.get("confidence"),
                "reason": cleaned1.get("reason") or "", "composition_id": composed1.get("composition_id"),
            },
            "stage2": {
                "status": stage2.get("status"), "node_id": stage2.get("node_id"),
                "gap": stage2.get("gap"), "confidence": stage2.get("confidence"),
                "reason": stage2.get("reason"), "composition_id": stage2.get("composition_id"),
                "signal": stage2.get("signal"), "provider": stage2.get("provider"),
                "model": stage2.get("model"), "raw_snippet": stage2.get("raw_snippet"),
            },
        },
    }

async def _maybe_auto_assign_sub_category(video_id: int, job_id: str | None = None) -> dict[str, Any]:
    """Phase 1：标准总结后自动判小分类。已有小分类视为手动/既有归类，不覆盖。"""
    with get_db() as db:
        current = classification_v2.get_current(db, video_id)
        if current is not None:
            return {'status': 'skipped', 'reason': 'current_classification_authoritative'}
    with get_db() as db:
        video = db.execute(
            f"""
            SELECT v.id, v.bvid, v.title, v.description, v.sub_category, v.sub_category_status,
                   v.creator_id,
                   c.name AS creator_name,
                   ctp.video_type AS creator_default_video_type,
                   {_video_type_expr('v')} AS video_type
            FROM videos v
            LEFT JOIN creators c ON c.id = v.creator_id
            LEFT JOIN creator_type_preferences ctp ON ctp.creator_id = c.id
            WHERE v.id = ?
            """,
            (video_id,),
        ).fetchone()
    if not video:
        return {"status": "skipped", "reason": "video_not_found"}
    if str(video.get("sub_category_status") or "").strip() == "not_recommended":
        return {"status": "skipped", "reason": "not_recommended", "sub_category_status": "not_recommended"}
    if str(video.get("sub_category") or "").strip():
        return {"status": "skipped", "reason": "existing_sub_category", "sub_category": video.get("sub_category")}

    formal_summary = _latest_formal_summary_payload(video_id, job_id)
    if not formal_summary:
        _auto_subcategory_log(job_id, "小分类自动判定：暂无标准总结，跳过")
        return {"status": "skipped", "reason": "no_formal_summary"}

    # A2 + 兜底链：判定器只认结构化 4 字段，空了会把"没抓到数据"误判成"内容缺失→保守弃权"。
    # 这里先反抽补齐（markdown/段落/字幕）；只有各来源都没实质内容，才是真·数据缺失 → 标 pending（可重试，非弃权）。
    has_content = await _ensure_formal_summary_fields(video_id, job_id)
    if not has_content:
        _auto_subcategory_log(job_id, "小分类自动判定：标准总结/段落/字幕均无实质内容 → 标记 pending 待重试（非弃权）")
        with get_db() as db:
            db.execute(
                """
                UPDATE videos
                SET sub_category_status='pending',
                    sub_category_status_reason='暂未取到可判定的标准总结内容，可稍后重新判定',
                    sub_category=NULL
                WHERE id=? AND (sub_category IS NULL OR sub_category='')
                """,
                (video_id,),
            )
        return {"status": "pending", "sub_category_status": "pending", "reason": "no_classify_content"}
    formal_summary = _latest_formal_summary_payload(video_id, job_id)  # 反抽写回后重取，拿到填好的结构化字段

    parent_category = str(video.get("video_type") or video.get("creator_default_video_type") or "").strip() or "通用类型"
    candidates = _auto_subcategory_candidates(parent_category)
    if not candidates:
        _auto_subcategory_log(job_id, f"小分类自动判定：大分类「{parent_category}」下暂无已启用的小分类模板，尝试 n=1 元技能派生")
        derive_result = await _derive_subcategory_for_single_video(
            video_id, parent_category, formal_summary, job_id
        )
        derived_sub_category = derive_result.get("sub_category")
        if derived_sub_category:
            return derive_result

        if derive_result.get("status") == "not_recommended":
            nr_reason = derive_result.get("reason") or "元技能判定不建议类型化分析"
            await _mark_non_knowledge(video_id, nr_reason, job_id)
            return {
                "status": "not_recommended",
                "sub_category_status": "not_recommended",
                "sub_category": NON_KNOWLEDGE_SUB_CATEGORY,
                "reason": nr_reason,
            }

        pending = _meta_pending_cluster(parent_category, limit=AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE)
        if len(pending) >= AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE:
            _auto_subcategory_log(job_id, f"小分类元分析：大分类「{parent_category}」待归类样本已达 {len(pending)} 条，可由管理员在对比台手动触发")
        return {
            "status": "no_candidates",
            "sub_category": None,
            "reason": f"大分类「{parent_category}」下暂无已启用模板且元技能派生未返回有效小分类",
        }

    prompt = _build_auto_subcategory_prompt(formal_summary, candidates, video_type=parent_category)
    _auto_subcategory_log(job_id, "小分类自动判定：调用系统模型判断分析框架")
    raw, provider = await _request_classification(prompt)
    try:
        checked = await calibrate_structured_output(
            raw, provider, prompt=prompt, stage="classification_legacy_subcategory",
            validate=lambda text: check_parsed_json(text, _parse_json_object), request=_request_classification,
            job_id=job_id, video_id=video_id,
        )
    except LLMError as error:
        _auto_subcategory_log(job_id, f"小分类自动判定：校正调用失败，已跳过（{error}）")
        return {"status": "skipped", "reason": "invalid_json", "raw": raw[:500]}
    if checked.error is not None:
        _auto_subcategory_log(job_id, f"小分类自动判定：模型返回不是合法 JSON，已跳过（{checked.error}）")
        return {"status": "skipped", "reason": "invalid_json", "raw": checked.raw[:500]}
    parsed = checked.value

    # B1: 解析大类偏离信号；失败语义倒向「不偏离」，不影响后续小分类判定
    record_domain_mismatch_review(
        video_id=video_id,
        parsed=parsed,
        current_video_type=parent_category,
        title=video.get("title"),
        creator_id=video.get("creator_id"),
    )

    candidate_names = {item["sub_category"] for item in candidates}
    sub_category = str(parsed.get("sub_category") or "").strip()
    try:
        confidence = float(parsed.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    reason = str(parsed.get("reason") or "").strip()

    # 判定器没命中或置信度低 → 先尝试 n=1 元技能派生（不再等攒够≥3簇）
    if (
        not sub_category
        or sub_category.lower() == "null"
        or confidence < AUTO_SUBCATEGORY_CONFIDENCE_THRESHOLD
    ):
        if not sub_category or sub_category.lower() == "null":
            _auto_subcategory_log(job_id, f"小分类自动判定：未命中已有小分类（{reason or '无理由'}），尝试 n=1 元技能派生")
            miss_status = "no_match"
        else:
            _auto_subcategory_log(job_id, f"小分类自动判定：置信度 {confidence:.2f} 低于阈值，尝试 n=1 元技能派生")
            miss_status = "low_confidence"

        derive_result = await _derive_subcategory_for_single_video(
            video_id, parent_category, formal_summary, job_id
        )
        derived_sub_category = derive_result.get("sub_category")
        if derived_sub_category:
            return {
                **derive_result,
                "confidence": confidence,
                "reason": reason,
            }

        if derive_result.get("status") == "not_recommended":
            nr_reason = derive_result.get("reason") or reason or "元技能判定不建议类型化分析"
            await _mark_non_knowledge(video_id, nr_reason, job_id)
            return {
                "status": "not_recommended",
                "sub_category_status": "not_recommended",
                "sub_category": NON_KNOWLEDGE_SUB_CATEGORY,
                "reason": nr_reason,
                "confidence": confidence,
            }

        # 派生也失败，才回退到旧的“攒簇待审”提示
        pending = _meta_pending_cluster(parent_category, limit=AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE)
        if len(pending) >= AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE:
            _auto_subcategory_log(job_id, f"小分类元分析：大分类「{parent_category}」待归类样本已达 {len(pending)} 条，可由管理员在对比台手动触发")
        return {
            "status": miss_status,
            "sub_category": sub_category if sub_category and sub_category.lower() != "null" else None,
            "confidence": confidence,
            "reason": reason,
        }

    if sub_category not in candidate_names:
        _auto_subcategory_log(job_id, f"小分类自动判定：返回了候选外小分类「{sub_category}」，已跳过")
        return {"status": "skipped", "reason": "unknown_sub_category", "sub_category": sub_category, "confidence": confidence}

    with get_db() as db:
        cursor = db.execute(
            """
            UPDATE videos
            SET sub_category = ?
            WHERE id = ?
              AND (sub_category IS NULL OR sub_category = '')
            """,
            (sub_category, video_id),
        )
    if cursor.rowcount:
        provider_name = getattr(provider, "name", "") or ""
        _auto_subcategory_log(job_id, f"小分类自动判定：已标记为「{sub_category}」（置信度 {confidence:.2f}）")
        return {
            "status": "assigned",
            "sub_category": sub_category,
            "confidence": confidence,
            "reason": reason,
            "provider": provider_name,
        }
    return {"status": "skipped", "reason": "existing_sub_category_race"}

async def _promote_subcategory_analysis_if_needed(video_id: int, job_id: str | None = None) -> bool:
    """小分类自动判定后，如果刚生成了框架版分析，就把它转正（降级旧的大类默认 auto 官方版）。

    保护：
    - 不碰 origin='system' 或 prompt_template_id 以 official-auto: 开头的官方版
      （那是 admin 官方 Prompt 生成/手动指定的版本）。
    - 如果当前官方版已经是小分类框架版，无需重复操作。
    """
    with get_db() as db:
        video = db.execute("SELECT sub_category FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video or not video["sub_category"]:
            return False
        sub_category = video["sub_category"]

        latest = db.execute(
            """
            SELECT id, prompt_template_id, sub_category, is_official
            FROM analyses
            WHERE video_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (video_id,),
        ).fetchone()
        official = db.execute(
            """
            SELECT id, prompt_template_id, origin
            FROM analyses
            WHERE video_id = ? AND is_official = 1
            ORDER BY id DESC LIMIT 1
            """,
            (video_id,),
        ).fetchone()

    if not latest:
        return False
    # 最新分析已经是小分类框架版吗？
    latest_is_framework = latest.get("sub_category") == sub_category
    if not latest_is_framework:
        # 兼容：prompt_template_id 指向小分类模板也算框架版
        latest_tpl = (latest.get("prompt_template_id") or "")
        latest_is_framework = latest_tpl.startswith("official-subcategory:")
    if not latest_is_framework:
        return False

    if official:
        official_tpl = (official.get("prompt_template_id") or "")
        # 保护 manual/system 官方版
        if official.get("origin") == "system" or official_tpl.startswith("official-auto:"):
            _auto_subcategory_log(job_id, "小分类框架分析已生成，但当前官方版为 manual/system，不自动替换")
            return False
        # 官方版已是框架版，无需替换
        if official.get("sub_category") == sub_category or official_tpl.startswith("official-subcategory:"):
            return False

    # 18B/E5-3：转正走版本链（新当前版 + 旧版标记历史），不直接翻 is_official
    from app.services.version_chain import promote_to_current
    with get_db() as db:
        promote_to_current(db, video_id, int(latest["id"]))
    _auto_subcategory_log(job_id, f"小分类框架分析已转正：{sub_category}")
    return True

def _extract_reuse_sub_category(source_text: str, all_candidates: list[dict[str, Any]]) -> str | None:
    """从元分析的'框架来源：复用「xxx」'里提取被复用的小分类名。"""
    if not source_text or not source_text.startswith("复用"):
        return None
    match = re.search(r"「([^」]+)」", source_text)
    if not match:
        return None
    name = match.group(1).strip()
    existing_names = {c["sub_category"] for c in all_candidates}
    return name if name in existing_names else None

async def _derive_subcategory_for_single_video(
    video_id: int,
    parent_category: str,
    formal_summary: dict[str, Any],
    job_id: str | None = None,
) -> dict[str, Any]:
    """判定器 null 时，对单条视频跑元技能派生小分类框架(n=1)。

    - existing_frameworks 跨所有大类全量，方便复用别大类的框架骨架。
    - "复用"不再直接回写别大类的现有模板；必须落地为当前大类下的新实例。
    - 纯娱乐/无分析价值 → 不建议类型化分析，不建框架、不派生小分类。
    - 派生出的模板 parent_category=该视频当前大类，video_type=新小分类名，自动启用 approved。
    - 派生前会幂等检查：若该大类已有同名 approved 模板，直接复用，不重复派生。
    """
    if not formal_summary:
        return {"status": "skipped", "reason": "no_formal_summary"}

    all_candidates = _auto_subcategory_candidates(None)

    summary_fields = dict(formal_summary.get("summary_fields") or {})
    with get_db() as db:
        row = db.execute("SELECT id, title FROM videos WHERE id=?", (video_id,)).fetchone()
    if row:
        summary_fields.setdefault("标题", row.get("title") or "")
        summary_fields.setdefault("video_id", row.get("id"))

    _auto_subcategory_log(job_id, f"小分类判定为 null，对单条视频启动元技能派生（大类：{parent_category}）")

    existing_frameworks = [
        (item["sub_category"], item.get("hint") or item.get("template_name") or item["sub_category"])
        for item in all_candidates
    ]
    prompt = build_meta_analysis_prompt(parent_category, [summary_fields], existing_frameworks)
    try:
        raw, provider = await chat_completion(prompt, task="prompts", temperature=0.2)
    except Exception as exc:
        _auto_subcategory_log(job_id, f"元技能派生调用失败：{exc}")
        return {"status": "failed", "reason": f"llm_error: {exc}"}

    # Q2: 先检查"不建议类型化分析"，避免再去拼接框架
    not_recommended = _parse_meta_not_recommended(raw)
    if not_recommended:
        _auto_subcategory_log(job_id, f"元技能判定：{not_recommended['reason']}")
        return {"status": "not_recommended", "reason": not_recommended["reason"]}

    try:
        parsed = _parse_meta_analysis_output(raw)
    except Exception as exc:
        _auto_subcategory_log(job_id, f"元技能派生返回无法解析：{exc}")
        return {"status": "failed", "reason": f"parse_error: {exc}"}

    if parsed.get("not_recommended"):
        nr_reason = parsed.get("reason") or "元技能判定不建议类型化分析"
        _auto_subcategory_log(job_id, f"元技能判定：{nr_reason}")
        return {"status": "not_recommended", "reason": nr_reason}

    sub_category = str(parsed.get("sub_category") or parsed.get("new_sub_category") or "").strip()
    framework = str(parsed.get("framework") or parsed.get("prompt") or parsed.get("prompt_text") or "").strip()
    if not sub_category or not framework:
        _auto_subcategory_log(job_id, "元技能派生未返回有效小分类名或框架正文")
        return {"status": "failed", "reason": "missing_sub_category_or_framework"}

    # Q1: "框架来源:复用「X」"只是来源标注，不等于直接套用 X。
    # 必须按元技能输出的新小分类名，在当前大类下落地新实例。
    source_note = parsed.get("source") or parsed.get("框架来源") or ""
    if source_note.startswith("复用"):
        _auto_subcategory_log(job_id, f"元技能建议在 {parent_category} 下落地新实例「{sub_category}」（来源：{source_note}）")

    # 幂等：当前大类下已有 approved 或 pending 模板都复用，避免待审对象被反复覆盖。
    with get_db() as db:
        existing_same = db.execute(
            """
            SELECT id, review_status
            FROM prompt_templates
            WHERE video_type=?
              AND parent_category=?
              AND enabled=1
              AND (review_status IS NULL OR review_status IN ('approved', 'pending'))
            LIMIT 1
            """,
            (sub_category, parent_category),
        ).fetchone()
    if existing_same:
        with get_db() as db:
            db.execute(
                """
                UPDATE videos
                SET sub_category=?, sub_category_status=NULL, sub_category_status_reason=NULL
                WHERE id=? AND (sub_category IS NULL OR sub_category='')
                """,
                (sub_category, video_id),
            )
        existing_status = existing_same.get("review_status") or "approved"
        _auto_subcategory_log(
            job_id,
            f"元技能派生命中已有{'待审' if existing_status == 'pending' else '正式'}模板「{sub_category}」，跳过重复派生",
        )
        return {"status": "reused_existing", "sub_category": sub_category, "review_status": existing_status}

    # 新建模板
    template_id = "official-subcategory:" + hashlib.sha256(
        f"{sub_category}:{parent_category}".encode("utf-8")
    ).hexdigest()[:16]
    review_status = "approved" if AUTO_DERIVE_SUBCATEGORY_APPROVED else "pending"
    is_default = 1 if AUTO_DERIVE_SUBCATEGORY_APPROVED else 0
    template_name = sub_category + ("（官方）" if AUTO_DERIVE_SUBCATEGORY_APPROVED else "（待审自动生成）")
    with get_db() as db:
        db.execute(
            """
            INSERT INTO prompt_templates
            (id, video_type, parent_category, name, version, prompt_text, enabled, is_default, review_status)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                video_type=excluded.video_type,
                parent_category=excluded.parent_category,
                name=excluded.name,
                version=excluded.version,
                prompt_text=excluded.prompt_text,
                enabled=1,
                is_default=excluded.is_default,
                review_status=excluded.review_status,
                updated_at=CURRENT_TIMESTAMP
            """,
            (template_id, sub_category, parent_category, template_name, "auto-derived-v1", framework, is_default, review_status),
        )
        db.execute(
            """
            UPDATE videos
            SET sub_category=?, sub_category_status=NULL, sub_category_status_reason=NULL
            WHERE id=? AND (sub_category IS NULL OR sub_category='')
            """,
            (sub_category, video_id),
        )
    _auto_subcategory_log(
        job_id,
        f"元技能派生已{'自动启用' if AUTO_DERIVE_SUBCATEGORY_APPROVED else '待审'}小分类「{sub_category}」",
    )
    return {
        "status": "derived",
        "sub_category": sub_category,
        "template_id": template_id,
        "review_status": review_status,
    }

def _meta_pending_cluster(parent_category: str, limit: int = 12) -> list[dict[str, Any]]:
    """同一大分类下，已有标准总结、尚无小分类的视频，作为 Phase2 待归类池。"""
    with get_db() as db:
        rows = db.execute(
            f"""
            SELECT v.id, v.title, v.bvid, {_video_type_expr('v')} AS video_type
            FROM videos v
            WHERE (v.sub_category IS NULL OR v.sub_category = '')
              AND {_visible_video_condition('v')}
              AND EXISTS(
                SELECT 1 FROM summaries s
                WHERE s.video_id = v.id AND s.summary_type='formal' AND s.is_official=1
              )
              AND {_video_type_expr('v')} = ?
            ORDER BY v.saved_at DESC
            LIMIT ?
            """,
            (parent_category, limit),
        ).fetchall()
    return rows

def _parse_meta_not_recommended(raw: str) -> dict[str, str] | None:
    """检测元技能输出的'不建议类型化分析'。"""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    # 它可能在第一行，后面跟着其他内容；只取第一行判断
    first_line = cleaned.splitlines()[0].strip()
    if first_line.startswith("不建议类型化分析"):
        reason = first_line.split("：", 1)[1].strip() if "：" in first_line else "纯娱乐/无分析价值内容"
        return {"reason": reason}
    return None

def _parse_meta_analysis_output(raw: str) -> dict[str, Any]:
    """解析汇总线程交付的 ===FRAMEWORK=== 格式；兼容 JSON 方便测试。"""
    cleaned = (raw or "").strip()
    if not cleaned:
        return {}
    not_recommended = _parse_meta_not_recommended(cleaned)
    if not_recommended:
        return {"not_recommended": True, "reason": not_recommended["reason"]}
    if cleaned.startswith("{"):
        parsed = _parse_json_object(cleaned)
        if parsed.get("not_recommended") or parsed.get("不建议类型化分析"):
            return {
                "not_recommended": True,
                "reason": parsed.get("reason") or parsed.get("设计依据") or "元技能判定不建议类型化分析",
            }
        return {
            "sub_category": parsed.get("sub_category") or parsed.get("new_sub_category"),
            "framework": parsed.get("framework") or parsed.get("prompt") or parsed.get("prompt_text"),
            "reason": parsed.get("reason") or parsed.get("设计依据") or "",
            "coverage": parsed.get("coverage") or parsed.get("覆盖样本") or "",
            "source": parsed.get("框架来源") or parsed.get("source") or "",
        }
    head, sep, framework = cleaned.partition("===FRAMEWORK===")
    result: dict[str, Any] = {"framework": framework.strip() if sep else ""}
    for line in head.splitlines():
        if "：" not in line:
            continue
        key, value = line.split("：", 1)
        key = key.strip()
        value = value.strip()
        if key == "小分类名":
            result["sub_category"] = value
        elif key == "覆盖样本":
            result["coverage"] = value
        elif key == "设计依据":
            result["reason"] = value
        elif key == "框架来源":
            result["source"] = value
    return result

def _coverage_video_ids(coverage: Any, cluster_rows: list[dict[str, Any]]) -> list[int]:
    text = str(coverage or "").strip()
    if not text:
        return [int(row["id"]) for row in cluster_rows]
    indexes = sorted({int(match) for match in re.findall(r"\d+", text)})
    selected: list[int] = []
    for index in indexes:
        if 1 <= index <= len(cluster_rows):
            selected.append(int(cluster_rows[index - 1]["id"]))
    return selected or [int(row["id"]) for row in cluster_rows]

def _meta_template_parent_category(sub_category: str, fallback: str) -> str:
    """按已落地的小分类映射取大分类；未知新类保留触发池的大分类。"""
    try:
        from app.api.routes_admin import _parent_category_for_sub_category

        mapped = _parent_category_for_sub_category(sub_category)
        return mapped if mapped and mapped != "通用类型" else fallback
    except Exception:
        return fallback

def _maybe_trigger_subcategory_meta_job(
    video_id: int,
    classifier_result: dict[str, Any],
    parent_job_id: str | None = None,
) -> dict[str, Any]:
    """Phase 2：同一大分类待归类池攒够阈值后，开异步待审模板 job。"""
    with get_db() as db:
        video = db.execute(
            f"SELECT bvid, {_video_type_expr('v')} AS video_type FROM videos v WHERE id=?",
            (video_id,),
        ).fetchone()
    if not video:
        return {"status": "skipped", "reason": "video_not_found"}
    parent_category = str(video.get("video_type") or "通用类型")
    return trigger_subcategory_meta_job_for_parent(parent_category, classifier_result, parent_job_id)

def trigger_subcategory_meta_job_for_parent(
    parent_category: str,
    classifier_result: dict[str, Any] | None = None,
    parent_job_id: str | None = None,
) -> dict[str, Any]:
    """Phase 2 v1：管理员按大分类手动触发待归类池元分析。"""
    parent_category = str(parent_category or "").strip()
    if not parent_category:
        raise HTTPException(status_code=400, detail="大分类不能为空")
    cluster_rows = _meta_pending_cluster(parent_category)
    if len(cluster_rows) < AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE:
        _auto_subcategory_log(
            parent_job_id,
            f"小分类元分析：大分类「{parent_category}」待归类样本 {len(cluster_rows)}/{AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE}，暂不触发",
        )
        return {"status": "skipped", "reason": "cluster_too_small", "count": len(cluster_rows), "parent_category": parent_category}

    target_key = f"auto-subcategory:{parent_category}"
    active_job = find_active_job_by_bvid(target_key)
    if active_job:
        _auto_subcategory_log(parent_job_id, "小分类元分析：已有待审生成任务在运行，跳过重复触发")
        return {"status": "deduped", "job_id": active_job["id"]}

    job_id = create_job(
        "generate_sub_category_prototype",
        target_bvid=target_key,
        user_id=_current_user().get("id"),
        params={
            "parent_category": parent_category,
            "classifier_result": classifier_result or {},
            "video_ids": [int(row["id"]) for row in cluster_rows],
            "parent_job_id": parent_job_id,
        },
    )

    _auto_subcategory_log(parent_job_id, f"小分类元分析：已创建待审模板生成任务 {job_id}")
    return {"status": "queued", "job_id": job_id}

@register_handler("generate_sub_category_prototype")
def _job_generate_sub_category_prototype(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    import asyncio

    return asyncio.run(
        _generate_pending_sub_category_template(
            str(params["parent_category"]),
            [int(v) for v in params.get("video_ids") or []],
            dict(params.get("classifier_result") or {}),
            job_id,
        )
    )

async def _generate_pending_sub_category_template(
    parent_category: str,
    cluster_video_ids: list[int],
    classifier_result: dict[str, Any],
    job_id: str,
) -> dict[str, Any]:
    update_job(job_id, stage="loading", stage_label="读取待归类视频簇和标准总结", progress=10, video_id=cluster_video_ids[0] if cluster_video_ids else None)
    cluster_rows: list[dict[str, Any]] = []
    cluster_summaries: list[dict[str, Any]] = []
    for vid in cluster_video_ids:
        summary = _latest_formal_summary_payload(int(vid))
        if not summary:
            continue
        with get_db() as db:
            row = db.execute("SELECT id, title, bvid FROM videos WHERE id=?", (int(vid),)).fetchone()
        if not row:
            continue
        cluster_rows.append(row)
        fields = dict(summary.get("summary_fields") or {})
        fields.setdefault("标题", row.get("title") or "")
        fields.setdefault("video_id", row.get("id"))
        cluster_summaries.append(fields)
    if len(cluster_summaries) < AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE:
        return {"status": "skipped", "reason": "cluster_too_small", "count": len(cluster_summaries)}
    existing_candidates = _auto_subcategory_candidates(parent_category)
    existing_frameworks = [
        (item["sub_category"], item.get("hint") or item.get("template_name") or item["sub_category"])
        for item in existing_candidates
    ]

    primary_video_id = int(cluster_video_ids[0])
    update_job(job_id, stage="meta_prompt", stage_label="调用元分析设计新小分类", progress=35, video_id=primary_video_id)
    prompt = build_meta_analysis_prompt(parent_category, cluster_summaries, existing_frameworks)
    raw, provider = await chat_completion(prompt, task="prompts", temperature=0.2)
    try:
        parsed = _parse_meta_analysis_output(raw)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"元分析返回无法解析：{exc}") from exc

    existing_names = {item["sub_category"] for item in existing_candidates}
    reuse_sub_category = str(parsed.get("reuse_sub_category") or parsed.get("reuse") or "").strip()
    if reuse_sub_category and reuse_sub_category in existing_names:
        with get_db() as db:
            db.execute(
                f"UPDATE videos SET sub_category=? WHERE id IN ({','.join('?' for _ in cluster_video_ids)}) AND (sub_category IS NULL OR sub_category='')",
                (reuse_sub_category, *cluster_video_ids),
            )
        append_job_log(job_id, f"元分析建议复用已有小分类「{reuse_sub_category}」，已回填视频")
        return {"status": "reused", "sub_category": reuse_sub_category}

    sub_category = str(parsed.get("sub_category") or parsed.get("new_sub_category") or "").strip()
    framework = str(parsed.get("framework") or parsed.get("prompt") or parsed.get("prompt_text") or "").strip()
    reason = str(parsed.get("reason") or "").strip()
    if not sub_category or not framework:
        raise HTTPException(status_code=502, detail="元分析缺少 sub_category 或 framework")
    if sub_category in existing_names:
        with get_db() as db:
            db.execute(
                f"UPDATE videos SET sub_category=? WHERE id IN ({','.join('?' for _ in cluster_video_ids)}) AND (sub_category IS NULL OR sub_category='')",
                (sub_category, *cluster_video_ids),
            )
        append_job_log(job_id, f"元分析命中已有同名小分类「{sub_category}」，未新建模板")
        return {"status": "reused_exact_name", "sub_category": sub_category}

    parent_for_template = _meta_template_parent_category(sub_category, parent_category)
    template_id = AUTO_SUBCATEGORY_TEMPLATE_PREFIX + hashlib.sha256(sub_category.encode("utf-8")).hexdigest()[:16]
    version = "pending-" + job_id[:12]
    update_job(job_id, stage="saving", stage_label="保存待审小分类模板", progress=75, video_id=primary_video_id)
    coverage_ids = _coverage_video_ids(parsed.get("coverage"), cluster_rows)
    with get_db() as db:
        exists = db.execute("SELECT id FROM prompt_templates WHERE id=?", (template_id,)).fetchone()
        if exists:
            db.execute(
                """
                UPDATE prompt_templates
                SET video_type=?, parent_category=?, name=?, version=?, prompt_text=?, enabled=1, is_default=0, review_status='pending', updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (sub_category, parent_for_template, sub_category + "（待审自动生成）", version, framework, template_id),
            )
        else:
            db.execute(
                """
                INSERT INTO prompt_templates (id, video_type, parent_category, name, version, prompt_text, enabled, is_default, review_status)
                VALUES (?, ?, ?, ?, ?, ?, 1, 0, 'pending')
                """,
                (template_id, sub_category, parent_for_template, sub_category + "（待审自动生成）", version, framework),
            )
        db.execute(
            f"UPDATE videos SET sub_category=? WHERE id IN ({','.join('?' for _ in coverage_ids)}) AND (sub_category IS NULL OR sub_category='')",
            (sub_category, *coverage_ids),
        )
    append_job_log(job_id, f"已生成待审小分类「{sub_category}」，默认不设为官方默认，需审核转正")
    update_job(job_id, stage="completed", stage_label="待审小分类已生成", progress=100, video_id=primary_video_id)
    return {
        "status": "pending_review",
        "template_id": template_id,
        "sub_category": sub_category,
        "parent_category": parent_for_template,
        "reason": reason,
        "provider": getattr(provider, "name", ""),
        "model": getattr(provider, "model", ""),
    }

@router.post("/videos/{video_key}/reanalyze-async")
async def reanalyze_video_async(video_key: str) -> dict[str, Any]:
    # C7：旧入口没有 A/B 计费计划，也会绕过“官方产物只生成一次”的前向链。
    # 不为管理员或服务令牌留例外，避免新旧两套官方写入规则长期并存。
    raise HTTPException(
        status_code=410,
        detail=(
            "旧重新分析入口已关闭，不会创建任务或扣费。"
            "请从标准化分析或类型化分析页使用新的 A/B 前向收费链。"
        ),
    )

@register_handler("reanalyze_video")
async def _job_reanalyze_video(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    video_id = int(params["video_id"])

    async def run_reanalysis_with_auto_subcategory() -> dict[str, Any]:
        with get_db() as db:
            _assert_analysis_generation_gate(db, video_id)
        pipeline = await _ensure_analysis_pipeline(video_id, job_id, force=False, include_analysis=False)
        result = await _reanalyze_video_sync(video_id, job_id=job_id)
        # B3：已验收类型的新分析自动转正（幂等，白名单外不受影响）
        _promote_analysis_if_approved(video_id, result, job_id)
        # 4D/B6：把判定结果带进 job 结果，批量脚本的完成判据要读 classification_v2.status
        # （判定失败 ≠ 成功：stage1/stage2 校验拦下时不得把旧分类当成本次结果）
        result["classification_v2"] = (pipeline or {}).get("classification_v2")
        return result

    return await run_reanalysis_with_auto_subcategory()

@router.post("/videos/{video_key}/classify-async")
async def classify_video_async(video_key: str, force: bool = False, page_number: int | None = None) -> dict[str, Any]:
    """只补齐到「分类完成」，不生成类型化分析。

    存在的理由：定义二级内容簇（blueprint §2.12.6）只需要分类覆盖率，
    而跑完整链路每条约 10 分钟、其中绝大部分耗在类型化分析上；只判分类约 3 分钟。
    覆盖全库时这个差别是十几小时 vs 几小时。

    路径刻意放在 `/videos/{key}/...` 而不是 `/admin/...`：分类判定本身就是
    _is_llm_operation 覆盖的 LLM 写操作，服务端令牌（K1.1）本来就该能用它。
    **不要为了跑批而把服务令牌放进 admin 端点**——那会破坏 K1.1"只放行、
    不授予身份、作用范围最小化"的设计。

    force=True 时显式重判（blueprint §2.12.4 废除"写入即锁死"）。
    """
    user = _require_admin()
    video_id = _resolve_chain_video_id(video_key, page_number)
    with get_db() as db:
        video = _assert_analysis_generation_gate(db, video_id, allow_reclassify=force)

    target = _analysis_job_target(video)
    active_job = find_active_job_by_bvid(target)
    if active_job:
        return {"job_id": active_job["id"], "status": active_job["status"], "deduped": True}

    job_id = create_job(
        "classify_video", target_bvid=target, user_id=user.get("id"),
        params={"video_id": video_id, "force": force},
    )

    return job_creation_response(job_id, status="queued")

@register_handler("classify_video")
async def _job_classify_video(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    # include_analysis=False：补齐到分类为止，不往下跑类型化分析
    with get_db() as db:
        _assert_analysis_generation_gate(db, int(params["video_id"]), allow_reclassify=bool(params.get("force")))
    return await _ensure_analysis_pipeline(
        int(params["video_id"]), job_id, force=False,
        include_analysis=False, force_classify=bool(params.get("force")),
    )


# ===== U12 / J13：详情页单 job 前向分析链 =====
#
# 旧接口（classify-async、generate-async/analysis、extract-v2）仍保留给既有调用方，
# 但详情页不能把它们串成多个 job 再假装是一条链。本组入口把四步放进同一个
# official_write job：J12 的同 BVID 原子去重因此仍然有效，且每一步都能读到上一步
# 已经落库的结果。
_CHAIN_STANDARDIZE_KIND = "analysis_chain_standardize"
_CHAIN_TYPED_KIND = "analysis_chain_typed"
_CHAIN_KINDS = {_CHAIN_STANDARDIZE_KIND, _CHAIN_TYPED_KIND}
_CHAIN_STEP_NAMES = ("formal_summary", "classification", "typed_analysis", "components")
_CHAIN_STAGE_TO_STEP = {"chain_formal_summary": "formal_summary", "chain_classification": "classification",
                        "chain_typed_analysis": "typed_analysis", "chain_components": "components"}
_CHAIN_FAILURE_STAGE_TO_STEP = {
    **_CHAIN_STAGE_TO_STEP,
    "formal_summary": "formal_summary",
    "probe": "formal_summary",
    "writing": "typed_analysis",
    "structuring": "components",
}
_CHAIN_UNFINISHED = {"failed", "partial", "cancelled"}
_CHAIN_TERMINAL_LABELS = {"partial": "部分完成", "failed": "处理未完成", "cancelled": "已取消"}
_CHAIN_FAILURE_REASONS = {
    "reading_board_incomplete": "生成的内容不完整，没能保存。请稍后重试。",
    "reading_board_invalid": "生成的速览与逻辑板书格式有误，请稍后重试。",
    "source_missing": "缺少有效字幕，请检查本集字幕后重试。",
    "source_mismatch": "本集字幕校验未通过，请核对分集和字幕。",
    "source_pending": "本集仍待确认合并方式，确认后才能分析。",
    "non_knowledge": "本集已归为非知识类，无需继续分析。",
    "classification_pending": "内容分类还需要进一步确认。",
    "classification_invalid": "未能确认合适的内容分类，请稍后重试。",
    "summary_missing": "没有生成可用的全文梳理，请稍后重试。",
    "analysis_missing": "没有生成可用的专题正文，请稍后重试。",
    "components_incomplete": "专题组件未能完整生成，请稍后重试。",
    "content_restricted": "内容安全限制使这一步无法继续。",
    "model_unavailable": "生成服务暂时无法完成请求，请稍后重试。",
    "timed_out": "处理超时，请稍后重试。",
    "interrupted": "后台处理多次中断，请稍后重试。",
    "cancelled": "本次处理已取消。若仍需分析，可重新发起。",
    "unknown": "暂不能确定具体原因，请稍后重试。",
}


def _chain_step(status: str, **detail: Any) -> dict[str, Any]:
    """构造四步的稳定返回形状；状态词由 J13 固定，不能由 UI 猜测。"""
    return {"status": status, **detail}


def _latest_formal_summary_id(video_id: int, job_id: str | None = None) -> int | None:
    """返回当前任务可读的正式总结 ID。"""
    row = _job_aware_formal_summary(video_id, job_id)
    return int(row["id"]) if row else None


def _chain_db_snapshot(video_id: int) -> dict[str, Any]:
    """只读当前落库事实，形成四步状态的基础快照。

    ``jobs.status='succeeded'`` 只代表 worker 已结束，不能代表组件或卡片已完整；
    组件以文章的 ``content_json.structure.status`` 判定，不依赖观点状态。
    """
    from app.services.jobs import active_job_id
    job_id = active_job_id()
    # 前向链内只可看本 job 的 candidate；其它 job 的 candidate 和已经撤回/过期
    # 的官方行绝不能把步骤伪装成完成。候选优先于旧 current，确保本 job 的
    # 组件关联到这篇将要发布的正文，不能混用历史正文。
    analysis_visibility = (
        "(is_official=1 AND publication_status='published' AND version_status='current')"
    )
    candidate = " OR (source_job_id=? AND publication_status='candidate')" if job_id else ""
    args = (video_id, job_id) if job_id else (video_id,)
    if job_id:
        analysis_visibility += " OR (source_job_id=? AND publication_status='candidate')"
    with get_db() as db:
        classification = classification_v2.for_job(db, video_id, job_id)
        classification_state = classification_v2.completion_state(db, classification)
        typed_ready = classification_v2.ready_for_typed_analysis(db, classification)
        analysis = db.execute(
            f"""
            SELECT id, content_markdown, content_json
            FROM analyses
            WHERE video_id=? AND ({analysis_visibility})
            ORDER BY CASE WHEN source_job_id=? AND publication_status='candidate' THEN 0 ELSE 1 END,
                     id DESC LIMIT 1
            """,
            (video_id, job_id, job_id) if job_id else (video_id, None),
        ).fetchone()
    non_knowledge = bool(classification and classification.get("knowledge_status") == "non_knowledge")
    steps: dict[str, dict[str, Any]] = {
        # 明确传入 active job：A+B 同 job 时，分类已经能读自己的
        # candidate，正式总结也必须走同一可见性边界；公开读取 job_id=None
        # 时仍严格只认已发布正式总结。
        "formal_summary": _chain_step("completed") if _has_formal_summary(video_id, job_id) else _chain_step("not_started"),
        "classification": _chain_step(classification_state,
            knowledge_status=(classification or {}).get('knowledge_status'),
            node_id=(classification or {}).get('node_id'),
            analysis_type_id=(classification or {}).get('analysis_type_id'),
            typed_ready=typed_ready),
        "typed_analysis": _chain_step("not_started"),
        "components": _chain_step("not_started", count=0),
    }
    if non_knowledge:
        if steps["formal_summary"]["status"] != "completed":
            steps["formal_summary"] = _chain_step("not_applicable", reason="non_knowledge_prescreen")
        # 非知识是正式分类结论，不是“什么也没发生”。官方卡片/类型化分析按铁律不适用，
        # 总链必须显示 partial，不能拿 worker 的 succeeded 伪装成四步完整。
        for name in ("typed_analysis", "components"):
            steps[name] = _chain_step("not_applicable", reason="non_knowledge")
    else:
        if analysis and str(analysis.get("content_markdown") or "").strip():
            steps["typed_analysis"] = _chain_step("completed", analysis_id=int(analysis["id"]))
            try:
                content_json = json.loads(analysis.get("content_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                content_json = {}
            structure = content_json.get("structure") if isinstance(content_json, dict) else {}
            structure = structure if isinstance(structure, dict) else {}
            raw_status = str(structure.get("status") or "").strip()
            component_count = len(structure.get("components") or [])
            if raw_status == "completed":
                steps["components"] = _chain_step("completed", count=component_count)
            elif raw_status == "partial":
                steps["components"] = _chain_step("partial", count=component_count)
            elif raw_status == "failed":
                steps["components"] = _chain_step("failed", count=component_count)
            elif raw_status:
                # 未知持久化值绝不乐观折算为完成，保守显示部分完成供人工处理。
                steps["components"] = _chain_step("partial", count=component_count, reason="unknown_structure_status")

    return {
        "video_id": video_id,
        "non_knowledge": non_knowledge,
        "steps": steps,
        "analysis": analysis,
    }


def _chain_overall_status(snapshot: dict[str, Any], scope: str) -> str:
    names = _CHAIN_STEP_NAMES[:2] if scope == "standardize" else _CHAIN_STEP_NAMES
    steps = snapshot["steps"]
    statuses = [
        "completed" if name == "classification" and scope != "standardize" and steps[name].get("typed_ready")
        else steps[name]["status"]
        for name in names
    ]
    if "failed" in statuses:
        return "failed"
    if "pending" in statuses:
        return "pending"
    if "invalid" in statuses:
        return "failed"
    if "partial" in statuses or "not_applicable" in statuses:
        return "partial"
    if all(status == "completed" for status in statuses):
        return "completed"
    if "running" in statuses:
        return "running"
    if "queued" in statuses:
        return "queued"
    return "not_started"


def _standard_segment_is_complete(video_id: int) -> bool:
    """全文项目包括总结和分类，完成后补专题不再预占全文积分。"""
    snapshot = _chain_db_snapshot(video_id)
    steps = snapshot.get("steps") or {}
    if snapshot.get("non_knowledge"):
        # 非知识分类是合法收尾，不继续专题。
        return steps.get("classification", {}).get("status") == "completed"
    return all(steps.get(name, {}).get("status") == "completed" for name in _CHAIN_STEP_NAMES[:2])


def _billing_segments_for_chain(kind: str, standard_complete: bool) -> list[str]:
    if kind == _CHAIN_STANDARDIZE_KIND:
        return ["A"]
    return ["B"] if standard_complete else ["A", "B"]


def _saved_chain_result(job: dict) -> dict:
    try:
        saved = job.get("result") or json.loads(job.get("result_json") or "{}")
    except (ValueError, TypeError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _failed_chain_step(job: dict) -> str | None:
    if job.get("status") not in _CHAIN_UNFINISHED:
        return None
    if _chain_failure_code(job) in {"reading_board_invalid", "reading_board_incomplete"}:
        return "formal_summary"
    saved = _saved_chain_result(job)
    chain = saved.get("chain")
    steps = chain.get("steps") if isinstance(chain, dict) else None
    if isinstance(steps, dict):
        for name in _CHAIN_STEP_NAMES:
            step = steps.get(name)
            if isinstance(step, dict) and step.get("status") in ("failed", "invalid"):
                return name
    stage = saved.get("failure_stage") or job.get("stage")
    if isinstance(stage, str) and stage in _CHAIN_FAILURE_STAGE_TO_STEP:
        return _CHAIN_FAILURE_STAGE_TO_STEP[stage]
    if job.get("stage") == "classification_pending":
        return "classification"
    if isinstance(steps, dict):
        components = steps.get("components")
        if isinstance(components, dict) and components.get("status") == "partial":
            return "components"
    return None


def _chain_failure_code(job: dict) -> str | None:
    if job.get("status") not in _CHAIN_UNFINISHED:
        return None
    if job.get("status") == "cancelled":
        return "cancelled"
    if job.get("stage") == "classification_pending":
        return "classification_pending"
    if job.get("stage_label") == "任务多次重试失败":
        return "interrupted"

    error = str(job.get("error") or "")
    # HTTPException 写入 jobs.error 时会带状态码。只匹配现役已知措辞，
    # 返回固定文案，完全不透出报错后面附带的模型输出、地址或凭据。
    prefix, sep, detail = error.partition(": ")
    if sep and prefix in {"400", "404", "409", "429", "500", "502", "503", "504"}:
        error = detail
    if error.startswith("速览与逻辑板书未通过校验："):
        if error.startswith("速览与逻辑板书未通过校验：Unterminated string"):
            return "reading_board_incomplete"
        return "reading_board_invalid"
    if error.startswith("这是待合并原料：") or error == "raw_material":
        return "source_pending"
    if error.startswith(("模型请求失败：", "阶段2模型调用失败，停止分类：")):
        return "model_unavailable"
    if error.startswith(("阶段2结果损坏", "build_classifier_prompt_stage1: ")):
        return "classification_invalid"
    known = {
        "缺少有效字幕，不能发起全文梳理与分类": "source_missing",
        "字幕校验未通过，不能发起全文梳理与分类": "source_mismatch",
        "该视频已判为非知识类，不分析。": "non_knowledge",
        "分类未完成": "classification_invalid",
        "分类失败": "classification_invalid",
        "缺少有效的专题分类和分析类型": "classification_invalid",
        "全文梳理尚未形成有效正文": "summary_missing",
        "全文梳理缺少正文，不能落库": "summary_missing",
        "未形成正式类型化分析": "analysis_missing",
        "专题写作返回空正文，拒绝发布和收费": "analysis_missing",
        "专题写作缺少正文，拒绝发布和收费": "analysis_missing",
        "专题写作只有总标题，缺少正文": "analysis_missing",
        "组件结构化失败，正文已保留": "components_incomplete",
        "组件结构化失败": "components_incomplete",
        "组件结构化不完整（partial）": "components_incomplete",
        safety_refusal.REASON: "content_restricted",
        "TimeoutError": "timed_out",
        "ReadTimeout": "timed_out",
        "ConnectTimeout": "timed_out",
    }
    if error in known:
        return known[error]
    saved = _saved_chain_result(job)
    chain = saved.get("chain")
    steps = chain.get("steps") if isinstance(chain, dict) else None
    components = steps.get("components") if isinstance(steps, dict) else None
    if isinstance(components, dict) and components.get("status") == "partial":
        return "components_incomplete"
    return "unknown"


def _chain_failure_fields(job: dict) -> dict[str, str | None]:
    code = _chain_failure_code(job)
    return {"failure_code": code, "failure_reason": _CHAIN_FAILURE_REASONS[code] if code else None}


def _chain_public_state(video_id: int, scope: str, job: dict[str, Any] | None = None) -> dict[str, Any]:
    """为 API/job result 输出无内部文章正文的四步状态。"""
    snapshot = _chain_db_snapshot(video_id)
    steps = snapshot["steps"]
    failure = _chain_failure_fields(job) if job else {}
    if job and job.get("status") in _CHAIN_UNFINISHED:
        step = _failed_chain_step(job)
        if step and steps[step]["status"] != "completed":
            steps[step] = _chain_step("failed", error=failure["failure_reason"])
    if job and str(job.get("status") or "") in ("queued", "running"):
        job_status = str(job.get("status"))
        active_step = _CHAIN_STAGE_TO_STEP.get(str(job.get("stage") or ""))
        if active_step:
            steps[active_step] = _chain_step("queued" if job_status == "queued" else "running")
        else:
            # 刚入队尚未写入细分 stage，展示第一项尚未落库的步骤正在排队。
            names = _CHAIN_STEP_NAMES[:2] if scope == "standardize" else _CHAIN_STEP_NAMES
            for name in names:
                if steps[name]["status"] == "not_started":
                    steps[name] = _chain_step("queued" if job_status == "queued" else "running")
                    break
    result = {
        "scope": scope,
        "overall_status": _chain_overall_status(snapshot, scope),
        "non_knowledge": snapshot["non_knowledge"],
        "steps": steps,
    }
    if job:
        # 只申请 B 时，全文与分类是已有内容。用申请时的分项判断，重开页面也不会误标本次新生成的 A。
        reused_summary = False
        if job.get("kind") == _CHAIN_TYPED_KIND and job.get("id"):
            with get_db() as db:
                holds = db.execute("SELECT segment FROM ledger_holds WHERE job_id=?", (job["id"],))
                reused_summary = {row["segment"] for row in holds} == {"B"}
        result["job"] = {
            "reused_summary": reused_summary,
            "id": job.get("id"),
            "kind": job.get("kind"),
            "status": job.get("status"),
            "stage": job.get("stage"),
            "stage_label": _CHAIN_TERMINAL_LABELS.get(job.get("status"), job.get("stage_label")),
            "progress": job.get("progress"),
            "error": failure["failure_reason"],
            **failure,
        }
    return result


def _chain_fail(job_id: str, video_id: int, scope: str, step: str, error: str) -> None:
    """先把诚实的四步结果存入 job，再抛异常让 worker 写 failed。"""
    state = _chain_public_state(video_id, scope, get_job(job_id))
    state["steps"][step] = _chain_step("failed", error=error[:500])
    state["overall_status"] = "failed"
    append_job_log(job_id, f"前向分析链在 {step} 失败：{error[:500]}")
    update_job(
        job_id,
        result={"video_id": video_id, "chain": state},
        video_id=video_id,
        stage="failed",
        stage_label=f"{step} 失败",
    )
    raise RuntimeError(error)


async def _ensure_chain_standardize_impl(video_id: int, job_id: str, scope: str) -> dict[str, Any]:
    """全文与分类共同构成一期前置，既有正文不重写。"""
    update_job(job_id, stage="chain_formal_summary", stage_label="补齐全文梳理与分类", progress=12, video_id=video_id)
    try:
        pipeline = await _ensure_analysis_pipeline(
            video_id, job_id, force=False, include_analysis=False, for_typed=scope == "typed",
        )
    except safety_refusal.FormalSummaryRefused:
        _chain_fail(job_id, video_id, scope, "formal_summary", safety_refusal.REASON)
    snapshot = _chain_db_snapshot(video_id)
    if snapshot["steps"]["classification"]["status"] == "pending" and snapshot["steps"]["formal_summary"]["status"] == "completed":
        return _chain_public_state(video_id, scope)
    if snapshot["steps"]["classification"]["status"] != "completed":
        result = (pipeline or {}).get("classification_v2") or {}
        _chain_fail(job_id, video_id, scope, "classification", str(result.get("error") or result.get("reason") or "分类未完成"))
    if snapshot["non_knowledge"]:
        # 高置信预筛允许在写全文前终止；分类是本次真实产物，不能因无正文撤回。
        return _chain_public_state(video_id, scope)
    if snapshot["steps"]["formal_summary"]["status"] != "completed":
        _chain_fail(job_id, video_id, scope, "formal_summary", "全文梳理尚未形成有效正文")
    return _chain_public_state(video_id, scope)


def _c4_stage_artifacts(video_id: int, job_id: str, segment: str) -> list[dict[str, Any]]:
    """读取本阶段可审计的阶段级产物；不把旧产物的成本摊入零调用阶段。"""
    artifacts: list[dict[str, Any]] = []
    with get_db() as db:
        # 正常启动会由 init_db() 的 C1 迁移补齐 source_job_id；但 C4 只是账本
        # 附件，不能因为旧库快照/轻量测试夹具尚未跑迁移而打断分析主链。缺列时
        # 无法可靠判定归属，保守记作 reused，绝不能臆测为本 job 产出。
        source_job_expr: dict[str, str] = {}
        for table in ("summaries", "video_classifications", "analyses"):
            columns = {str(row.get("name") or row.get("1") or "") for row in db.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()}
            source_job_expr[table] = "source_job_id" if "source_job_id" in columns else "NULL AS source_job_id"
        if segment == "standardize":
            summary = db.execute(
                f"SELECT id, {source_job_expr['summaries']} FROM summaries WHERE video_id=? AND summary_type='formal' "
                "ORDER BY id DESC LIMIT 1", (video_id,)
            ).fetchone()
            classification = db.execute(
                f"SELECT id, {source_job_expr['video_classifications']} FROM video_classifications WHERE video_id=? AND is_current=1 "
                "ORDER BY id DESC LIMIT 1", (video_id,)
            ).fetchone()
            rows = [("formal_summary", summary), ("classification", classification)]
        else:
            analysis = db.execute(
                f"SELECT id, {source_job_expr['analyses']}, content_json FROM analyses WHERE video_id=? "
                "ORDER BY is_official DESC, id DESC LIMIT 1", (video_id,)
            ).fetchone()
            rows = [("typed_analysis", analysis)]
            if analysis:
                try:
                    structure = json.loads(analysis.get("content_json") or "{}").get("structure") or {}
                except (TypeError, json.JSONDecodeError):
                    structure = {}
                if isinstance(structure, dict) and structure.get("status"):
                    rows.append(("components", {"id": analysis["id"], "source_job_id": analysis.get("source_job_id")}))
        for kind, row in rows:
            if not row:
                continue
            source_job_id = str(row.get("source_job_id") or "")
            artifacts.append({
                "artifact_kind": kind,
                "artifact_id": str(row["id"]),
                "relation": "produced" if source_job_id == str(job_id) else "reused",
            })
    return artifacts


async def _ensure_chain_standardize(video_id: int, job_id: str, scope: str) -> dict[str, Any]:
    """给标准化共同前置套 C4 分段上下文；typed 的前置也始终归 standardize。"""
    with llm_meter.stage_run(job_id=job_id, video_id=video_id, segment="standardize") as run_id:
        result = await _ensure_chain_standardize_impl(video_id, job_id, scope)
        chain = result.get("chain") if isinstance(result, dict) else None
        if isinstance(chain, dict) and chain.get("overall_status") == "failed":
            llm_meter.mark_stage_run_outcome("partial")
    snapshot = llm_meter.stage_run_snapshot(run_id)
    relation = "reused" if snapshot.get("status") == "reused" else "produced"
    artifacts = _c4_stage_artifacts(video_id, job_id, "standardize")
    for artifact in artifacts:
        artifact["relation"] = relation if relation == "reused" else artifact["relation"]
    llm_meter.link_stage_run_artifacts(run_id, artifacts)
    return result


async def _ensure_chain_typed_impl(video_id: int, job_id: str) -> dict[str, Any]:
    """专题严格依赖全文和分类，再处理正文与有效结构。"""
    standard_state = await _ensure_chain_standardize(video_id, job_id, "typed")
    classification = standard_state["steps"]["classification"]
    if classification["status"] == "pending" and not classification.get("typed_ready"):
        return standard_state
    if not standard_state["non_knowledge"] and not classification.get("typed_ready"):
        _chain_fail(job_id, video_id, "typed", "classification", "缺少有效的专题分类和分析类型")
    # 类型化入口可能替用户补做 A。A 一旦完整完成，立即固定为单独结算；
    # 后续 B 失败只释放 B，不能把已完成 A 也退回。
    from app.services.jobs import settle_job_segment
    settle_job_segment(job_id, "A", non_knowledge=bool(standard_state.get("non_knowledge")))
    if standard_state["non_knowledge"]:
        settle_job_segment(job_id, "B", non_knowledge=True)
        return standard_state

    snapshot = _chain_db_snapshot(video_id)
    if snapshot["steps"]["typed_analysis"]["status"] != "completed":
        update_job(job_id, stage="chain_typed_analysis", stage_label="前向链：生成类型化分析", progress=52, video_id=video_id)
        pipeline = await _ensure_analysis_pipeline(video_id, job_id, force=False, include_analysis=True)
        if safety_refusal.artifact_refused(pipeline.get("analysis") or {}, "analysis"):
            failed_step = "components" if pipeline["analysis"]["results"]["analysis"].get("analysis_id") else "typed_analysis"
            _chain_fail(job_id, video_id, "typed", failed_step, safety_refusal.REASON)
        snapshot = _chain_db_snapshot(video_id)
        if snapshot["steps"]["typed_analysis"]["status"] != "completed":
            analysis_result = (pipeline or {}).get("analysis") or {}
            detail = str(analysis_result.get("reason") or analysis_result.get("error") or "未形成正式类型化分析")
            _chain_fail(job_id, video_id, "typed", "typed_analysis", detail)

    snapshot = _chain_db_snapshot(video_id)
    component_state = snapshot["steps"]["components"]["status"]
    if component_state in ("not_started", "failed", "partial"):
        # 兼容历史“有正文、无结构化元数据”的官方分析：不重写正文，只补第二遍组件。
        analysis = snapshot.get("analysis") or {}
        update_job(job_id, stage="chain_components", stage_label="前向链：补齐结构化组件", progress=70, video_id=video_id)
        try:
            structuring = await run_structuring_pass_for_analysis(
                video_id, int(analysis["id"]), str(analysis.get("content_markdown") or ""), job_id=job_id,
                mode="full_pipeline",
            )
        except Exception as exc:
            _chain_fail(job_id, video_id, "typed", "components", str(exc))
        if structuring and structuring.get("safety_empty"):
            _chain_fail(job_id, video_id, "typed", "components", safety_refusal.REASON)
        snapshot = _chain_db_snapshot(video_id)
        component_state = snapshot["steps"]["components"]["status"]

    if component_state == "failed":
        _chain_fail(job_id, video_id, "typed", "components", "组件结构化失败，正文已保留")
    if component_state == "partial":
        # 组件残缺是可保留产物，但不能跨过去把整链写成“完成”。
        append_job_log(job_id, "前向链：组件为 partial，保留正文并停止，不把专题标为完成")
        return _chain_public_state(video_id, "typed")

    # 第二遍组件已完整后才可转正；此前候选可能已有正文，但不能挤掉旧 current。
    analysis = snapshot.get("analysis") or {}
    if analysis.get("id"):
        _maybe_auto_promote_official(video_id, int(analysis["id"]), job_id)

    return _chain_public_state(video_id, "typed")


async def _ensure_chain_typed(video_id: int, job_id: str) -> dict[str, Any]:
    """给类型化后半段套 typed 上下文；嵌套的前置两步由 standardize 单独记账。"""
    with llm_meter.stage_run(job_id=job_id, video_id=video_id, segment="typed") as run_id:
        result = await _ensure_chain_typed_impl(video_id, job_id)
        chain = result.get("chain") if isinstance(result, dict) else None
        if isinstance(chain, dict) and chain.get("overall_status") != "completed":
            llm_meter.mark_stage_run_outcome("partial")
    snapshot = llm_meter.stage_run_snapshot(run_id)
    relation = "reused" if snapshot.get("status") == "reused" else "produced"
    artifacts = _c4_stage_artifacts(video_id, job_id, "typed")
    for artifact in artifacts:
        artifact["relation"] = relation if relation == "reused" else artifact["relation"]
    llm_meter.link_stage_run_artifacts(run_id, artifacts)
    return result


def _resolve_chain_video_id(video_key: str, page_number: int | None = None) -> int:
    if page_number is None:
        return _resolve_video_id(video_key)
    with get_db() as db:
        if str(video_key).isdigit():
            row = db.execute("SELECT id FROM videos WHERE id=? AND page_number=?", (int(video_key), page_number)).fetchone()
        else:
            row = db.execute("SELECT id FROM videos WHERE bvid=? AND page_number=?", (video_key, page_number)).fetchone()
    if not row:
        raise HTTPException(404, "指定分P不存在")
    return int(row["id"])


def _analysis_quote(video_id: int, scope: str) -> dict[str, Any]:
    if scope not in ("standardize", "typed", "both"):
        raise HTTPException(400, "无效分析范围")
    with get_db() as db:
        _require_readable_video(db, video_id)
        video = db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(404, "video not found")
        _assert_m2_source(db, video_id)
        visible = db.execute(f"SELECT id FROM videos v WHERE id=? AND {_visible_video_condition('v')}", (video_id,)).fetchone()
        if not visible:
            raise HTTPException(404, "video not found")
    snapshot = _chain_db_snapshot(video_id)
    a_complete = _standard_segment_is_complete(video_id) or (
        scope != "standardize" and snapshot["steps"]["formal_summary"]["status"] == "completed"
        and snapshot["steps"]["classification"]["typed_ready"]
    )
    b_complete = all(snapshot["steps"][name]["status"] == "completed" for name in ("typed_analysis", "components"))
    missing = ([] if a_complete else ["A"]) + (["B"] if scope != "standardize" and not b_complete and not snapshot["non_knowledge"] else [])
    active = find_active_job_by_bvid(_analysis_job_target(video))
    user = _current_user()
    with get_db() as db:
        refused = safety_refusal.pending_for_video(db, video_id)
    blocked_by_refusal = user.get("role") != "admin" and (
        ("A" in missing and "formal_summary" in refused) or ("B" in missing and "analysis" in refused)
    )
    from app.services.credit_ledger import LedgerError, price_quote, stored_subtitle_chars
    with get_db() as db:
        account = db.execute("SELECT credits, email_verified, phone_masked, banned FROM users WHERE id=?", (user.get("id"),)).fetchone() if user.get("id") else None
        subtitle_chars = stored_subtitle_chars(db, video_id)
        from app.services.credit_ledger import available_credits
        balance = available_credits(db, user["id"]) if account else 0
    configured, quotes, reason = True, [], ""
    try:
        quotes = [price_quote(segment, video.get("duration"), subtitle_chars=subtitle_chars) for segment in missing
                  if segment != "A" or snapshot["steps"]["formal_summary"]["status"] != "completed"]
    except LedgerError as exc:
        configured, reason = False, str(exc)
    required = sum(item["amount"] for item in quotes) if configured else None
    if not missing:
        reason = "已有结果，直接阅读"
    elif snapshot["non_knowledge"]:
        reason = "该内容为非知识类，不生成后续分析"
    elif active:
        reason = "已有任务进行中，复用现有进度"
    elif blocked_by_refusal:
        reason = safety_refusal.SUPPORT_MESSAGE
    elif not account:
        reason = "请先登录"
    elif account.get("banned"):
        reason = "账号已封禁"
    elif not identity_verified(account):
        reason = "请先验证邮箱"
    elif configured and balance < required:
        reason = "积分不足"
    can_apply = bool(missing and configured and identity_verified(account) and not account.get("banned") and balance >= required and not active and not snapshot["non_knowledge"] and not blocked_by_refusal)
    quote_key = hashlib.sha256(json.dumps({"video_id": video_id, "scope": "standardize" if scope == "standardize" else "typed", "missing": missing, "segments": quotes}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"quote_key": quote_key, "video_id": video_id, "page_number": video.get("page_number"), "scope": scope,
            "configured": configured, "pricing_version": quotes[0]["pricing_version"] if quotes else None,
            "segments": quotes, "required_credits": required, "available_credits": balance,
            "missing": missing, "can_apply": can_apply, "reason": reason,
            "existing": not missing, "active_job_id": active["id"] if active else None}


@router.get("/videos/{video_key}/analysis-chain/quote")
def get_analysis_chain_quote(video_key: str, scope: str = "typed", page_number: int | None = None) -> dict[str, Any]:
    return _analysis_quote(_resolve_chain_video_id(video_key, page_number), scope)


def _enqueue_analysis_chain(video_key: str, kind: str, page_number: int | None = None,
                            confirmed_quote_key: str | None = None, *,
                            panel_guard: tuple[int, str | None] | None = None) -> dict[str, Any]:
    user = _current_user()
    if not user.get("id"):
        raise HTTPException(401, "所有分析申请必须登录")
    video_id = _resolve_chain_video_id(video_key, page_number)
    scope = "standardize" if kind == _CHAIN_STANDARDIZE_KIND else "typed"
    quote = _analysis_quote(video_id, scope)
    if quote["existing"]:
        return {"status": "completed", "existing": True, "deduped": True, "chain": _chain_public_state(video_id, scope)}
    if quote["active_job_id"]:
        job = get_job(quote["active_job_id"])
        return {"job_id": job["id"], "status": job["status"], "deduped": True, "chain": _chain_public_state(video_id, scope, job)}
    if not quote["can_apply"]:
        raise HTTPException(409, quote["reason"])
    if not confirmed_quote_key or confirmed_quote_key != quote["quote_key"]:
        raise HTTPException(409, "报价已变化或尚未确认，请重新查看所需积分后申请")
    with get_db() as db:
        video = _assert_analysis_generation_gate(db, video_id)
        duration = video.get("duration")
    try:
        job_id = create_job(kind, target_bvid=_analysis_job_target(video), user_id=user["id"],
            params={"video_id": video_id, "page_number": video.get("page_number")},
            billing_segments=[item["segment"] for item in quote["segments"]], billing_duration_seconds=duration, billing_price_snapshots=quote["segments"],
            **({"panel_guard": panel_guard} if panel_guard is not None else {}))
    except Exception as exc:
        from app.services.credit_ledger import LedgerError
        if isinstance(exc, LedgerError):
            refreshed = _analysis_quote(video_id, scope)
            if refreshed["existing"]:
                return {"status": "completed", "existing": True, "deduped": True, "chain": _chain_public_state(video_id, scope)}
            raise HTTPException(409, str(exc)) from exc
        raise
    job = get_job(job_id)
    return job_creation_response(job_id, status=job["status"], deduped=False, chain=_chain_public_state(video_id, scope, job))


@router.post("/videos/{video_key}/analysis-chain/standardize-async")
def start_standardize_analysis_chain(video_key: str, page_number: int | None = None, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return _enqueue_analysis_chain(video_key, _CHAIN_STANDARDIZE_KIND, page_number, (payload or {}).get("quote_key"))


@router.post("/videos/{video_key}/analysis-chain/typed-async")
@router.post("/videos/{video_key}/analysis-chain/both-async")
def start_typed_analysis_chain(video_key: str, page_number: int | None = None, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return _enqueue_analysis_chain(video_key, _CHAIN_TYPED_KIND, page_number, (payload or {}).get("quote_key"))


def _release_already_completed_segments(video_id: int, job_id: str) -> None:
    """排队期间若已有完整成品，释放对应预占，不能为复用成果收制作费。"""
    snapshot = _chain_db_snapshot(video_id)
    complete = {"A": snapshot["steps"]["formal_summary"]["status"] == "completed" or _standard_segment_is_complete(video_id),
                "B": all(snapshot["steps"][name]["status"] == "completed" for name in ("typed_analysis", "components"))}
    from app.services.credit_ledger import release_hold
    with get_db() as db:
        holds = db.execute("SELECT billing_key,segment FROM ledger_holds WHERE job_id=? AND status='reserved'", (job_id,)).fetchall()
        for hold in holds:
            if complete.get(hold["segment"]):
                release_hold(db, billing_key=hold["billing_key"], reason="执行前已有完整成品，复用不收费")


@register_handler(_CHAIN_STANDARDIZE_KIND)
async def _job_analysis_chain_standardize(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    video_id = int(params["video_id"])
    with get_db() as db:
        _assert_analysis_generation_gate(db, video_id)
    # 入口检查和 worker 实际执行之间可能已有其他官方流程写入结果；再次检查，
    # 不让延迟 job 因竞态再调用模型或尝试覆盖唯一的正式产物。
    _release_already_completed_segments(video_id, job_id)
    state = await _ensure_chain_standardize(video_id, job_id, "standardize")
    return {"video_id": video_id, "chain": state}


@register_handler(_CHAIN_TYPED_KIND)
async def _job_analysis_chain_typed(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    video_id = int(params["video_id"])
    with get_db() as db:
        _assert_analysis_generation_gate(db, video_id)
    _release_already_completed_segments(video_id, job_id)
    state = await _ensure_chain_typed(video_id, job_id)
    return {"video_id": video_id, "chain": state}


@router.get("/videos/{video_key}/analysis-chain")
def get_analysis_chain_status(video_key: str, page_number: int | None = None) -> dict[str, Any]:
    video_id = _resolve_chain_video_id(video_key, page_number)
    _analysis_quote(video_id, "typed")
    return _reader_chain_state(video_id)


def _reader_chain_state(video_id: int, job_id: str | None = None, *, panel: bool = False) -> dict:
    from app.services.extension_authorizations import utc_iso
    from app.services.jobs import last_chain_id
    user_id = _current_user().get("id")
    with get_db() as db:
        target = _analysis_job_target(db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone())
        wanted = job_id or last_chain_id(db, target)
        job = db.execute("""SELECT id,kind,user_id,status,stage,stage_label,progress,error,created_at,result_json
            FROM jobs WHERE id=? AND target_bvid=? AND kind IN (?,?)""",
            (wanted, target, _CHAIN_STANDARDIZE_KIND, _CHAIN_TYPED_KIND)).fetchone() if wanted else None
        if job_id and not job:
            raise HTTPException(404, "未找到本集分析")
        mine = bool(job and user_id and job.get("user_id") == user_id)
        released = None
        if mine and job["status"] in ("failed", "partial", "cancelled", "succeeded"):
            released = db.execute("""SELECT sum(released_amount) AS total FROM ledger_holds
                WHERE job_id=? AND user_id=? AND status IN ('released','settled')""", (job["id"],user_id)).fetchone()["total"]
    scope = "standardize" if panel and job and job["kind"] == _CHAIN_STANDARDIZE_KIND else "typed"
    state = _chain_public_state(video_id, scope, job)
    if job:
        current = state["job"]
        current.update(is_mine=mine, failed_step=_failed_chain_step(job), created_at=utc_iso(job["created_at"]))
        if released is not None:
            current["released_credits"] = released
        if panel:
            current.pop("error", None)
            current.pop("stage_label", None)
    if panel:
        state["steps"] = {k: {"status": v["status"]} for k, v in state["steps"].items()}
    return state


def _panel_grant():
    from app.services.extension_authorizations import PANEL_SCOPE
    grant = _extension_authorization_grant()
    if not grant or PANEL_SCOPE not in (_extension_authorization_scopes() or ()):
        raise HTTPException(403, "请在个人中心允许插件确认积分分析")
    return grant


def _panel_offer(video_key: str, page_number: int, scope: str, issued: int) -> tuple[dict, str, tuple]:
    """只用当前插件连接的身份。报价绑定分集、授权、实际缺项、价格和最近一次任务。"""
    from app.services.jobs import last_chain_id
    grant = _panel_grant()
    if page_number < 1 or scope not in ("standardize", "typed"):
        raise HTTPException(400, "请核对分集与分析范围")
    video_id = _resolve_chain_video_id(video_key, page_number)
    offer = _analysis_quote(video_id, scope)
    with get_db() as db:
        video = db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
        previous = last_chain_id(db, _analysis_job_target(video))
    guard = (grant["extension_grant_id"], previous)
    base_key = offer["quote_key"]
    binding = json.dumps([issued, grant["id"], guard, video_key, page_number, base_key], separators=(",", ":"))
    digest = hashlib.sha256(binding.encode()).hexdigest()
    offer.update(quote_key=f"{issued}.{digest}", previous_job_id=previous,
                 non_knowledge=_is_non_knowledge_video(video_id),
                 account_label=grant.get("nickname") or grant.get("phone_masked") or grant.get("username") or "已连接账号")
    return offer, base_key, guard


@router.get("/videos/{video_key}/panel-analysis/quote")
def panel_analysis_quote(video_key: str, page_number: int, response: Response, scope: str = "standardize"):
    response.headers["Cache-Control"] = "no-store"
    return _panel_offer(video_key, page_number, scope, int(time.time()))[0]


@router.get("/videos/{video_key}/panel-analysis/status")
def panel_analysis_status(video_key: str, page_number: int, response: Response, job_id: str | None = None):
    response.headers["Cache-Control"] = "no-store"
    _panel_grant()
    video_id = _resolve_chain_video_id(video_key, page_number)
    _analysis_quote(video_id, "typed")
    return _reader_chain_state(video_id, job_id, panel=True)


@router.post("/videos/{video_key}/panel-analysis/confirm")
def panel_analysis_confirm(video_key: str, page_number: int, payload: dict[str, Any]):
    _panel_grant()
    token = payload.get("quote_key")
    scope = payload.get("scope")
    if (set(payload) != {"scope", "quote_key"} or not isinstance(token, str)
            or not re.fullmatch(r"[0-9]{10}\.[a-f0-9]{64}", token)):
        raise HTTPException(409, "请先查看并确认报价")
    issued = int(token[:10])
    if not 0 <= int(time.time()) - issued <= 300:
        raise HTTPException(409, "报价已过期，请重新确认")
    offer, original, guard = _panel_offer(video_key, page_number, scope, issued)
    if not hmac.compare_digest(offer["quote_key"], token):
        raise HTTPException(409, "报价或任务已变化，请重新确认")
    if not offer["can_apply"] or offer["non_knowledge"]:
        raise HTTPException(409, offer["reason"] or "当前不能申请")
    kind = _CHAIN_STANDARDIZE_KIND if scope == "standardize" else _CHAIN_TYPED_KIND
    result = _enqueue_analysis_chain(video_key, kind, page_number, original, panel_guard=guard)
    # 只给插件显示进度所需字段，不转交网站任务凭据或内部日志。
    return {"job_id": result.get("job_id"), "status": result["status"],
            "chain": _reader_chain_state(offer["video_id"], result.get("job_id"), panel=True)}


@router.post("/videos/{video_key}/restructure-async")
async def restructure_video_async(video_key: str, analysis_id: int | None = None) -> dict[str, Any]:
    """只运行第二遍组件整理，保留现有正文，供组件回归测试和修复后批量回填使用。

    未指定 ``analysis_id`` 时沿用历史行为：选择当前官方版。指定时只能选择同一视频
    已存在的分析版本，方便对比页中的测试版本做无正文改写的定向验收。
    """
    user = _require_admin()
    video_id = _resolve_video_id(video_key)
    with get_db() as db:
        video = _assert_analysis_generation_gate(
            db, video_id, require_formal=True, require_knowledge=True, analysis_id=analysis_id
        )
        if analysis_id is None:
            analysis = db.execute(
                "SELECT id, content_markdown FROM analyses WHERE video_id=? AND is_official=1 ORDER BY id DESC LIMIT 1",
                (video_id,),
            ).fetchone()
        else:
            analysis = db.execute(
                "SELECT id, content_markdown FROM analyses WHERE id=? AND video_id=?",
                (int(analysis_id), video_id),
            ).fetchone()
        classification = db.execute(
            "SELECT id FROM video_classifications WHERE video_id=? AND is_current=1", (video_id,)
        ).fetchone()
    if not video:
        raise HTTPException(status_code=404, detail="video not found")
    if not analysis:
        raise HTTPException(status_code=409, detail="该视频还没有第一遍分析，不能只重跑组件")
    if not classification:
        raise HTTPException(status_code=409, detail="该视频缺少当前分类，不能只重跑组件")

    target = _analysis_job_target(video)
    active_job = find_active_job_by_bvid(target)
    if active_job:
        return {"job_id": active_job["id"], "status": active_job["status"], "deduped": True}

    job_id = create_job(
        "restructure_analysis", target_bvid=target, user_id=user.get("id"),
        params={
            "video_id": video_id,
            "analysis_id": int(analysis["id"]),
            "content_markdown": str(analysis["content_markdown"]),
        },
    )

    return job_creation_response(job_id, status="queued")

@register_handler("restructure_analysis")
async def _job_restructure_analysis(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    video_id = int(params["video_id"])
    with get_db() as db:
        _assert_analysis_generation_gate(
            db, video_id, require_formal=True, require_knowledge=True, analysis_id=int(params["analysis_id"])
        )
    result = await run_structuring_pass_for_analysis(
        video_id,
        int(params["analysis_id"]),
        str(params["content_markdown"]),
        job_id=job_id,
        # 重跑始终基于当前落库正文重新识别（前端另有 article_sha256 一致性红线），
        # 与完整两遍产出的结构同样可信，应按 full_pipeline 渲染（coverage 替换正文）。
        # 此前标 backfill 导致官方版重跑后前端只做插入、不替换正文（产品方 2026-07-31 实测发现）。
        mode="full_pipeline",
    )
    return {
        "video_id": video_id,
        "analysis_id": int(params["analysis_id"]),
        "structure_status": result.get("status"),
        "component_count": len(result.get("components") or []),
        "warnings": result.get("warnings") or [],
    }

@router.post("/admin/analyses/{analysis_id}/probe-cross-section-chain")
def probe_cross_section_chain(analysis_id: int) -> dict[str, Any]:
    """实验性 2D 入口：仅对 event_analysis 的指定分析触发跨章节长逻辑链探测。

    不改变现有 2A/2B/2C 行为、正文、coverage、组件渲染或历史数据；只把清洗后的结果
    写入该分析的 ``content_json.structure.cross_section_chain_probe``。
    """
    _require_admin()
    with get_db() as db:
        analysis = db.execute(
            """
            SELECT a.id, a.video_id, v.bvid
            FROM analyses a
            JOIN videos v ON v.id = a.video_id
            WHERE a.id = ?
            """,
            (analysis_id,),
        ).fetchone()
        if not analysis:
            raise HTTPException(status_code=404, detail="analysis not found")

    job_id = create_job(
        "cross_section_chain_probe", target_bvid=analysis["bvid"], user_id=_current_user().get("id"),
        params={"analysis_id": analysis_id},
    )

    return job_creation_response(job_id, status="queued")

@register_handler("cross_section_chain_probe")
async def _job_cross_section_chain_probe(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    return await run_cross_section_chain_probe(int(params["analysis_id"]), job_id=job_id)

@router.post("/videos/{video_key}/generate-async/{artifact_type}")
async def generate_video_artifact_async(video_key: str, artifact_type: str, force: bool = True, template_id: str | None = None) -> dict[str, Any]:
    user = _require_admin()
    video_id = _resolve_video_id(video_key)
    if artifact_type not in ARTIFACT_LABELS or artifact_type == "all":
        raise HTTPException(status_code=400, detail="unknown artifact type")

    with get_db() as db:
        video = _assert_analysis_generation_gate(
            db, video_id,
            require_formal=(artifact_type == "analysis"),
            require_knowledge=(artifact_type == "analysis"),
        )

    target = _analysis_job_target(video)
    active_job = find_active_job_by_bvid(target)
    if active_job:
        return {"job_id": active_job["id"], "status": active_job["status"], "deduped": True}

    job_id = create_job(
        f"generate_{artifact_type}", target_bvid=target, user_id=user.get("id"),
        params={"video_id": video_id, "artifact_type": artifact_type, "force": force, "template_id": template_id},
    )

    return job_creation_response(job_id, status="queued")

@register_handler("generate_analysis")
@register_handler("generate_formal_summary")
@register_handler("generate_summary_and_points")
@register_handler("generate_quick_summary")
async def _job_generate_artifact(job_id: str, params: dict[str, Any]) -> dict[str, Any]:
    # generate_* 系列共用同一执行体：artifact_type 由 params 决定（入队时 kind 与 artifact_type 一致）
    video_id = int(params["video_id"])
    artifact_type = str(params["artifact_type"])
    force = bool(params.get("force"))
    template_id = params.get("template_id")

    async def run_with_auto_subcategory() -> dict[str, Any]:
        with get_db() as db:
            _assert_analysis_generation_gate(
                db, video_id,
                require_formal=(artifact_type == "analysis"),
                require_knowledge=(artifact_type == "analysis"),
            )
        result = await _generate_video_artifact(
            video_id,
            artifact_type,
            force=force,
            job_id=job_id,
            template_id=template_id,
        )
        # B3：已验收类型的新分析自动转正（幂等，白名单外不受影响）
        if artifact_type == "analysis":
            _promote_analysis_if_approved(video_id, result, job_id)

        # 全文梳理拒答时，留待管理员补跑，避免继续执行依赖全文的分类。
        if (artifact_type in {"formal_summary", "summary_and_points"}
                and not safety_refusal.artifact_refused(result, "formal_summary")):
            result["auto_sub_category"] = await _maybe_auto_assign_sub_category(video_id, job_id)
        return result

    return await run_with_auto_subcategory()
