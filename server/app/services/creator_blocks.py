"""Reversible visibility and write gate keyed only by Bilibili numeric mid."""
import json,re
from fastapi import HTTPException
from app.core.database import get_db
from app.core.video_key import parse_video_key
MESSAGE='该 UP 主已选择不被收录'
DETAIL={'code':'CREATOR_BLOCKED','message':MESSAGE,'creator_blocked':True}

def normalize_mid(value):
    value=str(value or '').strip()
    if not re.fullmatch(r'[0-9]{1,20}',value) or int(value)==0:raise HTTPException(422,'请输入有效的 B 站数字 mid')
    return str(int(value))

def blocked_mid(db, mid):
    if not mid:return False
    try:mid=normalize_mid(mid)
    except HTTPException:return False
    return db.execute("SELECT 1 FROM creator_blocks WHERE mid=? AND status IN ('pending_hidden','blocked')",(mid,)).fetchone() is not None

def blocked_video(db, video_id=None, bvid=None):
    from app.api.shared import _creator_allowed_condition
    if video_id is None and not bvid:return False
    return db.execute(f"SELECT 1 FROM videos v WHERE (v.id=? OR v.bvid=? OR v.parent_bvid=?) AND NOT {_creator_allowed_condition('v')} LIMIT 1",(video_id,bvid,bvid)).fetchone() is not None

def require_video(db, video_id=None, bvid=None):
    if blocked_video(db,video_id,bvid):raise HTTPException(403,DETAIL)

def require_metadata(db, metadata):
    require_video(db,bvid=metadata.get('bvid'))
    if blocked_mid(db,(metadata.get('owner') or {}).get('mid')):raise HTTPException(403,DETAIL)

def status(mid):
    mid=normalize_mid(mid)
    with get_db() as db:
        row=db.execute('SELECT * FROM creator_blocks WHERE mid=?',(mid,)).fetchone()
        creator=db.execute("SELECT id,name FROM creators WHERE LTRIM(TRIM(mid),'0')=?",(mid,)).fetchone()
        count=db.execute("SELECT count(*) AS n FROM videos v JOIN creators c ON c.id=v.creator_id WHERE LTRIM(TRIM(c.mid),'0')=?",(mid,)).fetchone()['n']
        audit=db.execute('SELECT * FROM creator_block_audit WHERE mid=? ORDER BY id DESC LIMIT 30',(mid,)).fetchall()
    return {'mid':mid,'creator':creator,'video_count':count,'block':row,'audit':audit}

def update(mid, state, reason, evidence, actor):
    mid=normalize_mid(mid)
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        before=db.execute('SELECT * FROM creator_blocks WHERE mid=?',(mid,)).fetchone()
        creator=db.execute("SELECT name FROM creators WHERE LTRIM(TRIM(mid),'0')=?",(mid,)).fetchone()
        db.execute('''INSERT INTO creator_blocks(mid,creator_name_snapshot,status,reason,evidence_note,updated_by,withdrawn_at)
          VALUES(?,?,?,?,?,?,CASE WHEN ?='withdrawn' THEN CURRENT_TIMESTAMP END)
          ON CONFLICT(mid) DO UPDATE SET creator_name_snapshot=excluded.creator_name_snapshot,status=excluded.status,reason=excluded.reason,
          evidence_note=excluded.evidence_note,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP,withdrawn_at=excluded.withdrawn_at''',
          (mid,creator['name'] if creator else '',state,reason,evidence,actor,state))
        after=db.execute('SELECT * FROM creator_blocks WHERE mid=?',(mid,)).fetchone()
        db.execute('INSERT INTO creator_block_audit(mid,actor_id,before_json,after_json) VALUES(?,?,?,?)',(mid,actor,json.dumps(before,ensure_ascii=False),json.dumps(after,ensure_ascii=False)))
    return status(mid)

async def check_write_request(request):
    """Before auth/credit gates, reject already-known blocked owners with the same clear code."""
    if request.method not in ('POST','PUT'):return
    path=request.url.path
    if path in ('/api/videos/capture','/api/videos/transcript','/api/videos/save','/api/videos/save-async','/api/videos/summary'):
        try:body=await request.json()
        except (ValueError,TypeError):return
        if not isinstance(body,dict):return
        meta=body.get('metadata') or {}
        if not isinstance(meta,dict):return
        bvid=body.get('bvid') or meta.get('bvid')
        if not bvid:
            m=re.search(r'BV[0-9A-Za-z]{10}',str(body.get('url') or ''));bvid=m[0] if m else None
        # Pydantic still owns payload validation; never trust a nickname as identity.
        owner=meta.get('owner') if isinstance(meta.get('owner'),dict) else {}
        with get_db() as db:require_metadata(db,{'bvid':bvid,'owner':owner})
    else:
        m=re.match(r'^/api/videos/([^/]+)/',path)
        if not m:return
        value=m[1];vid=None;bvid=None
        if value.isdigit():vid=int(value)
        else:
            try:bvid,_=parse_video_key(value)
            except ValueError:return
        with get_db() as db:require_video(db,vid,bvid)

def check_read_request(request):
    if request.method not in ('GET','HEAD'):return
    from app.api.shared import _current_user, _resolve_creator_id
    from app.services.admin_auth import current_user
    if current_user() or _current_user().get('role')=='admin':return
    if re.fullmatch(r'/api/videos/by-bvid/[^/]+/status',request.url.path):return
    p=request.path_params
    with get_db() as db:
        value=p.get('video_key',p.get('video_id'));bvid=p.get('bvid') or request.query_params.get('bvid');vid=None
        if value is not None:
            if str(value).isdigit():vid=int(value)
            else:
                try:bvid,_=parse_video_key(value)
                except ValueError:pass
        hidden=blocked_video(db,vid,bvid)
        for param,table in (('analysis_id','analyses'),('summary_id','summaries'),('artifact_id','artifacts')):
            if str(p.get(param,'')).isdigit():
                row=db.execute(f'SELECT video_id FROM {table} WHERE id=?',(int(p[param]),)).fetchone()
                hidden=hidden or bool(row and blocked_video(db,row['video_id']))
        if 'creator_key' in p:
            cid=_resolve_creator_id(p['creator_key']);row=db.execute('SELECT mid FROM creators WHERE id=?',(cid,)).fetchone()
            hidden=hidden or bool(row and blocked_mid(db,row['mid']))
        if 'mid' in p:hidden=hidden or blocked_mid(db,p['mid'])
        if hidden:raise HTTPException(404,DETAIL)
