from typing import Literal
from fastapi import APIRouter, Request, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.database import get_db
from app.core.video_key import parse_video_key, make_video_key
from app.services import admin_auth, feedback
from app.api.shared import _require_admin

router=APIRouter()
class FeedbackInput(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    message: str=Field(min_length=1,max_length=500,strict=True)
    contact: str=Field(default='',max_length=100,strict=True)
    video_key: str=Field(default='',max_length=128,strict=True)
    source: Literal['extension','web']='extension'
    website: str=Field(default='',max_length=200,strict=True)
    @field_validator('video_key')
    @classmethod
    def canonical_video(cls,value):
        if not value:return ''
        bvid,page=parse_video_key(value)
        if page is None:raise ValueError('video_key requires exact BV+P')
        return make_video_key(bvid,page)

@router.post('/feedback')
def receive_feedback(payload:FeedbackInput,request:Request):
    # Trust only ASGI peer address (proxy handling belongs to the registered server), never arbitrary XFF.
    return feedback.submit(payload,request.client.host if request.client else 'unknown')

@router.get('/admin/feedback')
def list_feedback(request:Request, before:int|None=None, limit:int=Query(30,ge=1,le=100)):
    admin_auth.authenticate(request)
    _require_admin()
    with get_db() as db:
        rows=db.execute('SELECT id,created_at,message,contact,video_key,source,status FROM user_feedback WHERE (? IS NULL OR id<?) ORDER BY id DESC LIMIT ?', (before,before,limit)).fetchall()
    return {'items':[dict(r) for r in rows]}

@router.post('/admin/feedback/{feedback_id}/read')
def read_feedback(feedback_id:int, request:Request):
    admin_auth.authenticate(request)
    _require_admin()
    with get_db() as db:
        if not db.execute('SELECT 1 FROM user_feedback WHERE id=?',(feedback_id,)).fetchone():raise HTTPException(404,'feedback not found')
        db.execute("UPDATE user_feedback SET status='read' WHERE id=?",(feedback_id,))
    return {'ok':True,'status':'read'}
