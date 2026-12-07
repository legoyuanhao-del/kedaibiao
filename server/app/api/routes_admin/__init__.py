"""Admin routes: user mgmt, config, templates, content governance"""

from ..shared import *
from app.core.config import load_batch_config
from app.services import taxonomy
from app.services.jobs import register_handler
from app.services import prompt_modules as _prompt_modules
from app.services.prompt_composer import BUILTIN_WRITING_MINDSETS as _BUILTIN_MINDSETS

from .batch import router as _batch_router
from .batch import (
    _batch_rejudge_candidates,
    _batch_submission_rows,
    _classification_record,
    _find_active_batch_job,
    _job_batch_analyze,
    _job_batch_rejudge,
    _mark_summary_origin_system,
    _run_batch_analyze,
    _run_batch_rejudge,
    _run_one_batch_item,
    _run_one_rejudge_item,
    batch_analyze,
    batch_analyze_candidates,
    batch_rejudge,
    batch_rejudge_candidates,
)

from .correction import router as _correction_router
from .correction import (
    _job_override_non_knowledge,
    _launch_rejudge_batch,
    _resolve_proposal_parent,
    approve_classification_candidate,
    list_classification_candidates,
    list_suspicious_no_fit_candidates,
    override_non_knowledge,
    reject_classification_candidate,
)

from .content import router as _content_router
from .content import (
    cleanup_garbage_summaries,
    delete_analyses,
    delete_summaries,
    delete_video_analysis_data,
    list_admin_review_items,
    list_content_issues,
    list_merge_duplicates,
    resolve_admin_review_item,
)

from .concepts import router as _concepts_router
from .concepts import AUTO_SUB_CATEGORY_DRAFT_PREFIXES, BackfillVideoCategoriesPayload, SUBCATEGORY_PARENT_CATEGORY, _is_auto_sub_category_draft_id, _parent_category_for_sub_category, _register_sub_category, backfill_video_categories, classify_video_sub_category, generate_auto_sub_category_from_pool, list_auto_sub_category_drafts, list_auto_sub_category_unclassified, promote_auto_sub_category_draft, reject_auto_sub_category_draft

from .compare import router as _compare_router
from .compare import (
    _compare_draft_row,
    _compare_run_row,
    _compare_schema_error,
    _job_compare_bench,
    _run_compare_bench,
    create_compare_annotation,
    create_compare_draft,
    create_compare_run,
    delete_compare_draft,
    get_compare_draft,
    get_compare_run,
    list_compare_annotations,
    list_compare_drafts,
    list_compare_runs,
    promote_compare_draft,
)

from .config import router as _config_router
from .config import get_llm_config, get_system_prompts, public_config, update_features, update_llm_config, update_system_prompts

from .misc import router as _misc_router
from .misc import (
    SkeletonMindsetDraftPayload,
    SkeletonMindsetPublishPayload,
    _mindset_lines,
    _skeleton_mindset_entry,
    adjust_credits,
    create_prompt_template,
    create_user,
    list_prompt_templates,
    list_skeleton_mindsets,
    list_users,
    publish_skeleton_mindset,
    save_skeleton_mindset_draft,
    set_default_prompt_template,
    update_prompt_template,
)

from .maintenance import router as _maintenance_router

import sys as _sys
_category_db = getattr(_sys.modules[__name__ + '.concepts'], '_category_db', None)
_category_row = getattr(_sys.modules[__name__ + '.concepts'], '_category_row', None)
del _sys

router = APIRouter()
router.include_router(_batch_router)
router.include_router(_correction_router)
router.include_router(_content_router)
router.include_router(_concepts_router)
router.include_router(_compare_router)
router.include_router(_config_router)
router.include_router(_misc_router)
router.include_router(_maintenance_router)

__all__ = [_n for _n in dir() if not _n.startswith("__")]

# 聚合层：子模块名与临时 router 别名不对外暴露，保证 dir() 顶层名集合与拆分前一致。
globals().pop("batch", None)
globals().pop("correction", None)
globals().pop("content", None)
globals().pop("concepts", None)
globals().pop("compare", None)
globals().pop("config", None)
globals().pop("misc", None)
globals().pop("maintenance", None)
del _batch_router
del _correction_router
del _content_router
del _concepts_router
del _compare_router
del _config_router
del _misc_router
del _maintenance_router
