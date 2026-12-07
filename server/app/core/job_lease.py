"""worker 写业务产物时的租约提交护栏。

任务执行期间，任何通过 ``get_db`` 落库的业务结果都必须在提交前再次确认：
这个 job 仍由同一个 worker 持有，且租约尚未到期。这样旧 worker 即使已经跑完
模型，也不能在被接管后发布文章、总结、卡片等产物。
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any


_ACTIVE_JOB_LEASE: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "active_job_lease", default=None,
)
_SUSPEND_LEASE_GUARD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "suspend_job_lease_guard", default=False,
)


class JobLeaseLostError(RuntimeError):
    """业务事务准备提交时，执行者已不再持有有效任务租约。"""


def bind_active_job_lease(job_id: str, worker_id: str | None) -> contextvars.Token:
    return _ACTIVE_JOB_LEASE.set((job_id, worker_id) if worker_id else None)


def reset_active_job_lease(token: contextvars.Token) -> None:
    _ACTIVE_JOB_LEASE.reset(token)


def current_active_job_lease() -> tuple[str, str] | None:
    return _ACTIVE_JOB_LEASE.get()


@contextmanager
def suspend_active_job_lease_guard():
    """仅供 jobs 自己更新队列元数据时临时跳过业务产物提交护栏。"""
    token = _SUSPEND_LEASE_GUARD.set(True)
    try:
        yield
    finally:
        _SUSPEND_LEASE_GUARD.reset(token)


def assert_active_job_lease(db: Any) -> None:
    """在同一事务内检查 lease，失败时抛错让 ``get_db`` 回滚而非提交。

    没有 worker 执行上下文的普通 Web 写入不受影响。这里故意使用调用方已有的
    SQLite 连接：检查后紧接着 commit，写锁会阻止“检查通过后又被接管”的竞态。
    """
    if _SUSPEND_LEASE_GUARD.get():
        return
    active = current_active_job_lease()
    if not active:
        return
    job_id, worker_id = active
    row = db.execute(
        """
        SELECT 1 FROM jobs
        WHERE id=? AND worker_id=? AND status='running'
          AND julianday(lease_until) >= julianday('now')
        """,
        (job_id, worker_id),
    ).fetchone()
    if not row:
        raise JobLeaseLostError(f"任务 {job_id} 的租约已丢失，业务产物已回滚")
