"""EA-19 发布维护闸门。

维护期间不再接收新的异步写任务；已经进入持久队列的任务仍由 worker 正常认领并
自然收尾。状态放在数据库之外的原子 JSON 文件中，避免 release 切换时被某一版
应用目录带走。发布脚本应为 web 与 worker 设置相同的
``BILIUP_MAINTENANCE_STATE_FILE`` 绝对路径。
"""
from __future__ import annotations

import datetime as _datetime
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from app.core.config import DATA_DIR


_STATE_ENV = "BILIUP_MAINTENANCE_STATE_FILE"
_DEFAULT_STATE_PATH = DATA_DIR / "runtime" / "maintenance.json"


class MaintenanceModeError(HTTPException):
    """新任务在维护窗口内被拒绝时使用的明确 HTTP 错误。"""

    def __init__(self, reason: str = "") -> None:
        super().__init__(
            status_code=503,
            detail=maintenance_rejection_detail(reason),
            headers={"Retry-After": "60"},
        )


def maintenance_rejection_detail(reason: str = "") -> str:
    """HTTP 与服务层共用的明确拒绝文案，避免两条闸门口径漂移。"""
    suffix = f"（{reason}）" if reason else ""
    return f"系统正在维护中，暂不接收新的分析或写任务{suffix}；请稍后重试"


def maintenance_state_path() -> Path:
    """返回当前进程实际使用的状态文件路径（每次读取环境，利于隔离演练）。"""
    configured = (os.environ.get(_STATE_ENV) or "").strip()
    return Path(configured).expanduser() if configured else _DEFAULT_STATE_PATH


def _now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normal_state(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("维护状态不是对象")
    if not isinstance(value.get("enabled"), bool):
        raise ValueError("维护状态缺少 enabled 布尔值")
    state: dict[str, Any] = {"enabled": value["enabled"]}
    for key in ("reason", "changed_at", "changed_by"):
        raw = value.get(key)
        if isinstance(raw, str) and raw:
            state[key] = raw
    return state


def get_maintenance_state() -> dict[str, Any]:
    """读取维护状态。

    文件不存在代表未维护；已有文件损坏时采取 fail-closed，防止发布中因状态文件
    损坏而悄悄重新放行写任务，并把错误原样暴露给管理员状态接口。
    """
    path = maintenance_state_path()
    if not path.exists():
        return {"enabled": False}
    try:
        with path.open("r", encoding="utf-8") as handle:
            return _normal_state(json.load(handle))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return {
            "enabled": True,
            "reason": "维护状态文件不可读，已安全关闭新任务",
            "state_error": str(exc),
        }


def set_maintenance_state(enabled: bool, *, reason: str = "", changed_by: str = "") -> dict[str, Any]:
    """原子地开/关维护闸门，返回持久化后的可读状态。"""
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是布尔值")
    clean_reason = str(reason or "").strip()[:500]
    clean_actor = str(changed_by or "").strip()[:200]
    state: dict[str, Any] = {"enabled": enabled, "changed_at": _now()}
    if clean_reason:
        state["reason"] = clean_reason
    if clean_actor:
        state["changed_by"] = clean_actor

    path = maintenance_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".maintenance-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
        # 尽力确保 rename 也落盘；部分文件系统不支持目录 fsync，不影响状态语义。
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return state


def require_new_work_allowed() -> None:
    """供统一入队服务调用；绝不在 worker 认领路径调用。"""
    state = get_maintenance_state()
    if state.get("enabled"):
        raise MaintenanceModeError(str(state.get("reason") or ""))
