"""Analysis routes: jobs, artifacts, generation, versions, comparisons"""

import hashlib
import json

from ..shared import *
from app.core.config import CONFIG_DIR
from app.services import classifier_v2, classification_v2, prompt_modules
from app.services.jobs import register_handler
from app.services.prompts import SUB_CATEGORY_HINTS, build_meta_analysis_prompt, build_subcategory_classify_prompt, build_summary_field_extract_prompt, build_non_knowledge_blurb_prompt
from app.services.official_prompt import generate_official_prompt_and_analysis
from ..routes_video import _reanalyze_video_sync
from app.services.backfill import pause_backfill, reset_backfill_queue, resume_backfill, scan_backfill_targets, start_backfill_job

from .analysis import router as _analysis_router
from .analysis import (
    APPROVED_SWITCH_TYPES,
    AUTO_DERIVE_SUBCATEGORY_APPROVED,
    AUTO_SUBCATEGORY_CONFIDENCE_THRESHOLD,
    AUTO_SUBCATEGORY_MAX_MARKDOWN_CHARS,
    AUTO_SUBCATEGORY_META_MIN_CLUSTER_SIZE,
    AUTO_SUBCATEGORY_TEMPLATE_PREFIX,
    DEFAULT_PRESCREEN_CONFIG,
    NON_KNOWLEDGE_SUB_CATEGORY,
    PRESCREEN_CONFIG_PATH,
    _STRUCT_SUMMARY_FIELDS,
    _auto_subcategory_candidates,
    _auto_subcategory_log,
    _best_classify_text,
    _build_auto_subcategory_prompt,
    _coverage_video_ids,
    _derive_subcategory_for_single_video,
    _ensure_analysis_pipeline,
    _ensure_formal_summary_fields,
    _extract_reuse_sub_category,
    _extract_summary_fields_dict,
    _generate_pending_sub_category_template,
    _has_formal_summary,
    _has_official_analysis,
    _has_struct_fields,
    _job_classify_video,
    _job_cross_section_chain_probe,
    _job_generate_artifact,
    _job_generate_sub_category_prototype,
    _job_reanalyze_video,
    _job_restructure_analysis,
    _latest_formal_summary_payload,
    _load_prescreen_config,
    _mark_non_knowledge,
    _maybe_auto_assign_sub_category,
    _maybe_auto_promote_official,
    _maybe_classify_v2,
    _maybe_trigger_subcategory_meta_job,
    _meta_pending_cluster,
    _meta_template_parent_category,
    _parse_meta_analysis_output,
    _parse_meta_not_recommended,
    _parse_stage2_output,
    _prescreen_non_knowledge,
    _promote_analysis_if_approved,
    _promote_generated_analysis_to_current,
    _promote_subcategory_analysis_if_needed,
    _write_non_knowledge_note,
    classify_video_async,
    generate_video_artifact_async,
    probe_cross_section_chain,
    reanalyze_video_async,
    restructure_video_async,
    trigger_subcategory_meta_job_for_parent,
)

from .jobs import router as _jobs_router
from .jobs import (
    get_job_status,
    list_jobs,
)

from .artifacts import router as _artifacts_router
from .artifacts import (
    download_video_transcript,
    get_artifact_file,
)


from .versioning import router as _versioning_router
from .versioning import (
    _switch_one_official,
    get_official_version_chain,
    get_video_versions,
    list_analysis_provenance,
    list_analysis_versions,
    set_default_version,
    switch_official_analyses,
)

from .admin import router as _admin_router
from .admin import (
    VALID_BACKFILL_CATEGORIES,
    _classification_snapshot,
    _generate_official_prompt_sync,
    _job_admin_generate_analysis,
    _job_generate_official_prompt,
    _job_reanalyze_mismatched_sweep,
    _job_rejudge_subcategory,
    _job_rejudge_sweep,
    _parse_backfill_filters,
    backfill_pause,
    backfill_run,
    backfill_scan,
    backfill_status,
    generate_official_prompt_async,
    rejudge_video_subcategory,
    set_video_type_override,
    trigger_reanalyze_mismatched,
    trigger_rejudge_sweep,
)


router = APIRouter()
router.include_router(_analysis_router)
router.include_router(_jobs_router)
router.include_router(_artifacts_router)
router.include_router(_versioning_router)
router.include_router(_admin_router)

__all__ = [_n for _n in dir() if not _n.startswith("__")]

# 聚合层：子模块名与临时 router 别名不对外暴露，保证 dir() 顶层名集合与拆分前一致。
globals().pop("analysis", None)
globals().pop("jobs", None)
globals().pop("artifacts", None)
globals().pop("comparison", None)
globals().pop("versioning", None)
globals().pop("admin", None)
globals().pop("custom", None)
del _analysis_router
del _jobs_router
del _artifacts_router
del _versioning_router
del _admin_router
