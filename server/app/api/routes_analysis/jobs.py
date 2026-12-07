"""Job 查询路由（routes_analysis 子模块）。端点：GET /jobs、GET /jobs/{job_id}。"""
from __future__ import annotations

from ..shared import *
from app.services.jobs import is_job_access_authorized
from app.core.video_key import video_identity

router = APIRouter()

@router.get("/jobs/{job_id}")
def get_job_status(job_id: str, x_job_access_token: str = Header(default="")) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    if not is_job_access_authorized(job, _current_user(), x_job_access_token):
        # 对无权的匿名请求统一按不存在处理，不能借 job id 探测任务是否存在。
        raise HTTPException(status_code=404, detail="job not found")
    with get_db() as db:
        video = db.execute("SELECT bvid AS video_bvid, page_number FROM videos WHERE id=?", (job.get("video_id"),)).fetchone()
    job.update(video or {"video_bvid": None, "page_number": None})
    job.update(video_identity(job))
    # E10-B：payload 含用户快照/任务参数，只对内使用，不对外泄漏
    job.pop("payload_json", None)
    job.pop("payload", None)
    job.pop("access_token_hash", None)
    job.pop("worker_id", None)
    job.pop("lease_until", None)
    return job

@router.get("/jobs")
def list_jobs(limit: int = 30) -> list[dict[str, Any]]:
    # L2：列表只供唯一管理员排障；普通账号看 /me/jobs，匿名与服务令牌均不
    # 能用列表枚举任务。
    _require_admin()
    safe_limit = max(1, min(100, int(limit or 30)))
    with get_db() as db:
        rows = db.execute(
            """
            SELECT j.*, v.title AS video_title, v.bvid AS video_bvid, v.page_number
            FROM jobs j
            LEFT JOIN videos v ON v.id = j.video_id
            ORDER BY j.created_at DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    for row in rows:
        row.update(video_identity(row))
        if row.get("logs_json"):
            try:
                row["logs"] = json.loads(row["logs_json"])
            except json.JSONDecodeError:
                row["logs"] = []
        if row.get("result_json"):
            try:
                row["result"] = json.loads(row["result_json"])
            except json.JSONDecodeError:
                row["result"] = None
        # E10-B：payload/租约字段只对内使用，不对外泄漏
        row.pop("payload_json", None)
        row.pop("access_token_hash", None)
        row.pop("worker_id", None)
        row.pop("lease_until", None)
    return rows
