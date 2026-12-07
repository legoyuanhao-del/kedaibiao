"""Video routes: CRUD, plugin, creator, merge, relevance, knowledge"""

from ..shared import *
from app.services import classification_v2, taxonomy
from app.services.jobs import register_handler

from .dashboard import router as _dashboard_router
from .dashboard import (
    _attach_new_classification,
    dashboard,
)

from .list_detail import router as _list_detail_router
from .list_detail import (
    _bybvid_row_for_viewer,
    _taxonomy_descendant_ids,
    _video_detail_payload,
    get_video,
    get_video_by_bvid,
    get_video_detail_by_bvid,
    get_video_status_by_bvid,
    list_sub_categories,
    list_videos,
)

from .upload import router as _upload_router
from .upload import (
    _job_save_video,
    _reanalyze_video_sync,
    _save_video_sync,
    batch_check_videos,
    capture_video_assets,
    delete_video,
    generate_paragraph_summary,
    parts_status,
    save_transcript_only,
    save_video,
    save_video_async,
    summarize_video,
)


from .creator import router as _creator_router
from .creator import (
    _creator_home_payload,
    creator_home,
    creator_home_by_mid,
    list_creators,
    reclassify_creator_type_preference,
    update_creator_type_preference,
)

from .misc import router as _misc_router
from .misc import get_bilibili_conclusion, get_bilibili_subtitle, get_model_summary_by_bvid, merge_commit, merge_decline, merge_suggest, reset_video_sub_category

router = APIRouter()
router.include_router(_dashboard_router)
# 静态 /videos/parts-status 必须在动态 /videos/{video_key} 之前注册，否则前者会被
# 当作 video_key 并返回 400；仅调整这个既有静态路由的匹配先后。
router.include_router(_upload_router)
router.include_router(_list_detail_router)
router.include_router(_creator_router)
router.include_router(_misc_router)

__all__ = [_n for _n in dir() if not _n.startswith("__")]

# 聚合层：子模块名与临时 router 别名不对外暴露，保证 dir() 顶层名集合与拆分前一致。
globals().pop("list_detail", None)
globals().pop("upload", None)
globals().pop("extract", None)
globals().pop("creator", None)
globals().pop("misc", None)
del _dashboard_router
del _list_detail_router
del _upload_router
del _creator_router
del _misc_router
