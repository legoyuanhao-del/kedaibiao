"""EA-19 维护闸门管理接口。"""
from __future__ import annotations

import hmac
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.jobs import count_active_write_jobs
from app.services.maintenance import get_maintenance_state, set_maintenance_state

router = APIRouter()


class MaintenancePayload(BaseModel):
    enabled: bool
    reason: str = Field(default="", max_length=500)


def is_maintenance_token_request(request: Request) -> bool:
    """只在配置了非空令牌且恒定时间比对成功时承认发布调用。"""
    configured = (os.environ.get("BILI_MAINTENANCE_TOKEN") or "").strip()
    supplied = (request.headers.get("X-Maintenance-Token") or "").strip()
    return bool(configured and supplied and hmac.compare_digest(configured, supplied))


def _operator(request: Request) -> str:
    if is_maintenance_token_request(request):
        return "maintenance-token"
    # 这里不能因为已有浏览器 admin session 就降级放行：发布闸门是部署控制面，
    # 未配置或不匹配 BILI_MAINTENANCE_TOKEN 时必须 fail-closed。
    raise HTTPException(status_code=401, detail="维护控制令牌无效或未配置")


def _response() -> dict[str, Any]:
    return {**get_maintenance_state(), "active_write_jobs": count_active_write_jobs()}


@router.get("/admin/maintenance")
def get_maintenance(request: Request) -> dict[str, Any]:
    _operator(request)
    return _response()


@router.post("/admin/maintenance")
def update_maintenance(payload: MaintenancePayload, request: Request) -> dict[str, Any]:
    actor = _operator(request)
    set_maintenance_state(payload.enabled, reason=payload.reason, changed_by=actor)
    return _response()
