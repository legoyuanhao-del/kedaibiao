"""Narrow public/admin endpoints for phase-four independent modules."""
from fastapi import APIRouter, Request, Response, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from app.core.database import get_db
from app.services import link_resolver

def _no_store(response: Response):
    response.headers['Cache-Control'] = 'private, no-store'

router = APIRouter(dependencies=[Depends(_no_store)])
class ResolveLink(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(min_length=1, max_length=4096, strict=True)

@router.post('/videos/resolve-link')
async def resolve_link(payload: ResolveLink, request: Request):
    link_resolver.rate_limit(request.client.host if request.client else 'unknown')
    value = await link_resolver.resolve(payload.text)
    if isinstance(value, dict):
        return value
    with get_db() as db:
        return link_resolver.lookup(db, *value)

from app.services import runtime_ops, admin_auth
from app.api.shared import _require_admin

class OpsSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    motion_requests_enabled: bool = True
    motion_pause_notice: str = Field(default='',max_length=200)
    daily_limits_enabled: bool = False
    daily_register_limit: int = Field(default=0,ge=0,le=1000000)
    daily_analysis_limit: int = Field(default=0,ge=0,le=1000000)
    daily_motion_limit: int = Field(default=0,ge=0,le=1000000)
    cycle_budget_articles: int = Field(default=0,ge=0,le=10000000)
    cycle_alert_ratio: float = Field(default=0.8,gt=0,le=1,allow_inf_nan=False)
    cycle_started_at: str | None = Field(default=None,max_length=30)
    restart_cycle: bool = False

@router.get('/ops-status')
def ops_status():
    return runtime_ops.status()

@router.get('/admin/ops-settings')
def get_ops_settings(request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    with get_db() as db:
        return runtime_ops.admin_status(db)

@router.put('/admin/ops-settings')
def put_ops_settings(payload: OpsSettings, request: Request):
    admin_auth.authenticate(request)
    user = _require_admin()
    return runtime_ops.update(payload.model_dump(), user['id'])

from app.services import redemption
from app.api.shared import _require_auth
from app.services.account_identity import identity_verified

class VoucherBatch(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True,str_strip_whitespace=True)
    name: str = Field(min_length=1,max_length=100)
    note: str = Field(default='',max_length=500)
    credits_amount: int = Field(gt=0,le=1000000)
    quantity: int = Field(ge=1,le=500)
    expires_at: float | None = Field(default=None,gt=0,allow_inf_nan=False)
class VoucherCode(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=1,max_length=100,strict=True)
    expected_user_id: int | None = Field(default=None, gt=0, strict=True)

class VoucherRedemptionRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def redeem_without_echo(request: Request):
            try:
                return await handle(request)
            except RequestValidationError:
                # FastAPI's default validation details include the submitted input.
                raise HTTPException(422, redemption.INVALID, headers={'Cache-Control': 'private, no-store'}) from None

        return redeem_without_echo

@router.post('/admin/redemption/batches')
def create_vouchers(payload: VoucherBatch, request: Request):
    admin_auth.authenticate(request)
    user = _require_admin()
    return redemption.create_batch(payload.name,payload.note,payload.credits_amount,payload.quantity,payload.expires_at,user['id'])

@router.get('/admin/redemption/batches')
def list_vouchers(request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    return redemption.batches()

@router.get('/admin/redemption/batches/{batch_id}')
def get_vouchers(batch_id: str, request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    return redemption.batch_codes(batch_id)

@router.post('/admin/redemption/batches/{batch_id}/void')
def void_vouchers(batch_id: str, request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    return redemption.void(batch_id)

@router.post('/admin/redemption/batches/{batch_id}/codes/{code_id}/void')
def void_voucher(batch_id: str, code_id: str, request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    return redemption.void(batch_id,code_id)

def redeem_voucher(payload: VoucherCode, request: Request):
    user = _require_auth()
    # 买家从外部店铺返回时，其他标签页可能已经切换身份。该值只能阻止误兑，不能指定收款人。
    if payload.expected_user_id is not None and payload.expected_user_id != user['id']:
        raise HTTPException(409, {'code': 'VOUCHER_ACCOUNT_CHANGED', 'message': '登录账号已切换，请刷新页面核对后再兑换。'})
    if not identity_verified(user):
        raise HTTPException(403, {'code': 'VOUCHER_VERIFICATION_REQUIRED', 'message': '请先完成账号验证，再兑换卡密。'})
    return redemption.redeem(payload.code,user['id'],request.client.host if request.client else 'unknown')

router.add_api_route('/me/redemption', redeem_voucher, methods=['POST'], route_class_override=VoucherRedemptionRoute)

from typing import Literal
from app.services import creator_blocks
class CreatorBlockInput(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True,str_strip_whitespace=True)
    status: Literal['pending_hidden','blocked','withdrawn']
    reason: str = Field(default='',max_length=500)
    evidence_note: str = Field(default='',max_length=1000)

@router.get('/admin/creator-blocks/{mid}')
def get_creator_block(mid: str, request: Request):
    admin_auth.authenticate(request)
    _require_admin()
    return creator_blocks.status(mid)

@router.put('/admin/creator-blocks/{mid}')
def put_creator_block(mid: str, payload: CreatorBlockInput, request: Request):
    admin_auth.authenticate(request)
    user = _require_admin()
    return creator_blocks.update(mid,payload.status,payload.reason,payload.evidence_note,user['id'])
