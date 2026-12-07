"""Main router: 聚合各域子 router + 重新导出 shared 里的内部 helper。

保持 `from app.api.routes import ...`(main.py / prompts.py 仍在用)的向后兼容：
_set_request_user / _current_user / _require_auth / _load_video_context /
_safe_display / _check_anon_rate_limit 等都从这里转出。"""
from .shared import *  # noqa: F401,F403 — 重新导出 shared 全部 helper（含下划线名）

from .routes_user import router as user_router
from .routes_admin import router as admin_router
from .routes_video import router as video_router
from .routes_analysis import router as analysis_router
from .routes_knowledge import router as knowledge_router

router = APIRouter()

from .routes_stage4 import router as stage4_router
router.include_router(stage4_router, tags=['stage4'])

router.include_router(user_router, tags=["user"])
router.include_router(admin_router, tags=["admin"])
router.include_router(video_router, tags=["video"])
router.include_router(analysis_router, tags=["analysis"])
router.include_router(knowledge_router, tags=["knowledge"])

from .routes_feedback import router as feedback_router
router.include_router(feedback_router, tags=['feedback'])
