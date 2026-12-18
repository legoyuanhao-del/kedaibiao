"""Job 查询路由（routes_analysis 子模块）。端点：GET /jobs、GET /jobs/{job_id}。"""
from __future__ import annotations

from ..shared import *
from app.services.jobs import is_job_access_authorized
from app.core.video_key import video_identity

router = APIRouter()


def apply_analysis_job_visibility(job: dict, user: dict) -> None:
    from .analysis import (
        _CHAIN_KINDS, _CHAIN_STEP_NAMES, _CHAIN_TERMINAL_LABELS, _chain_failure_fields,
    )
    if job.get("kind") not in _CHAIN_KINDS:
        return
    failure = _chain_failure_fields(job)
    job.update(failure)
    if user.get("role") == "admin":
        return
    job["error"] = failure["failure_reason"]
    job["stage_label"] = _CHAIN_TERMINAL_LABELS.get(job.get("status"), job.get("stage_label"))
    job.pop("logs", None)
    job.pop("logs_json", None)
    job.pop("access_token_hash", None)
    result = job.pop("result", None)
    job.pop("result_json", None)
    chain = result.get("chain") if isinstance(result, dict) else None
    if isinstance(chain, dict):
        steps = chain.get("steps") or {}
        states = ("not_started", "not_applicable", "queued", "running", "completed", "failed", "partial", "pending", "invalid")
        safe_result = {"video_id": job.get("video_id"), "chain": {
            "scope": "standardize" if chain.get("scope") == "standardize" else "typed",
            "overall_status": chain.get("overall_status") if chain.get("overall_status") in states else "not_started",
            "non_knowledge": chain.get("non_knowledge") is True,
            "steps": {
                step: {"status": steps[step]["status"]}
                for step in _CHAIN_STEP_NAMES
                if isinstance(steps, dict) and isinstance(steps.get(step), dict) and steps[step].get("status") in states
            },
        }}
        job["result"] = safe_result
        job["result_json"] = json.dumps(safe_result, ensure_ascii=False)


@router.get("/jobs/{job_id}")
def get_job_status(job_id: str, x_job_access_token: str = Header(default="")) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    user = _current_user()
    if not is_job_access_authorized(job, user, x_job_access_token):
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
    apply_analysis_job_visibility(job, user)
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
