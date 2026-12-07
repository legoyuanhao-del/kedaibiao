"""Daily admission counters share the caller's transaction, before any credit hold."""
import datetime as dt
import json
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from app.core.database import get_db

DEFAULTS = dict(motion_requests_enabled=True, motion_pause_notice='', daily_limits_enabled=False,
                daily_register_limit=0, daily_analysis_limit=0, daily_motion_limit=0,
                cycle_budget_articles=0, cycle_alert_ratio=0.8, cycle_started_at=None)

def day_key(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now.astimezone(ZoneInfo('Asia/Shanghai')) - dt.timedelta(hours=3, minutes=20)).date().isoformat()

def settings(db):
    row = db.execute('SELECT settings_json FROM runtime_ops_settings WHERE id=1').fetchone()
    return {**DEFAULTS, **(json.loads(row['settings_json']) if row else {})}

def cycle_usage(db, config):
    budget = config['cycle_budget_articles']
    started = config.get('cycle_started_at')
    completed = 0
    if started:
        excluded = set(config.get('_cycle_boundary_jobs', []))
        rows = db.execute("""SELECT id,video_id FROM jobs
            WHERE status='succeeded' AND kind IN ('analysis_chain_standardize','analysis_chain_typed')
            AND video_id IS NOT NULL AND updated_at >= ?""", (started,)).fetchall()
        completed = len({r['video_id'] for r in rows if r['id'] not in excluded})
    ratio = completed / budget if budget else 0
    alert = bool(budget and ratio >= config['cycle_alert_ratio'])
    return {'completed_articles':completed, 'percent':round(ratio * 100, 1), 'alert':alert,
            'message':f"套餐已消耗 ≥{config['cycle_alert_ratio'] * 100:g}%，请及时续费/加购" if alert else ''}


def admin_status(db):
    config = settings(db)
    return {**{k:v for k,v in config.items() if not k.startswith('_')}, 'cycle_usage':cycle_usage(db, config)}


def update(value, actor, now=None):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        before = settings(db)
        value = dict(value)
        restart = value.pop('restart_cycle', False)
        if not restart and value.get('cycle_started_at') != before.get('cycle_started_at'):
            raise HTTPException(422, '请用开启新周期按钮重置周期')
        value = {**before, **value}
        if restart or (value['cycle_budget_articles'] and not value.get('cycle_started_at')):
            # jobs completion timestamps have second precision. Exclude already-completed
            # rows at this boundary, so resetting then completing within one second is exact.
            value['cycle_started_at'] = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            value['_cycle_boundary_jobs'] = [r['id'] for r in db.execute("SELECT id FROM jobs WHERE status='succeeded' AND kind IN ('analysis_chain_standardize','analysis_chain_typed') AND updated_at >= ?", (value['cycle_started_at'],)).fetchall()]
        db.execute('INSERT INTO runtime_ops_settings VALUES(1,?) ON CONFLICT(id) DO UPDATE SET settings_json=excluded.settings_json', (json.dumps(value,ensure_ascii=False),))
        db.execute('INSERT INTO runtime_ops_audit(actor_id,before_json,after_json) VALUES(?,?,?)',(actor,json.dumps(before,ensure_ascii=False),json.dumps(value,ensure_ascii=False)))
        result = admin_status(db)
    return result

def require_motion_open(db):
    s = settings(db)
    if not s['motion_requests_enabled']:
        raise HTTPException(403, {'code':'MOTION_REQUESTS_PAUSED','message':s['motion_pause_notice'] or '动画申请暂时暂停，已有动画仍可正常播放。'})

def admit(db, kind, key, now=None):
    if not db.in_transaction:
        raise RuntimeError('admission requires caller transaction')
    if db.execute('SELECT 1 FROM runtime_daily_admissions WHERE kind=? AND admission_key=?',(kind,key)).fetchone():
        return
    s=settings(db);day=day_key(now)
    used=db.execute('SELECT count(*) AS n FROM runtime_daily_admissions WHERE kind=? AND day=?',(kind,day)).fetchone()['n']
    limit=s[f'daily_{kind}_limit'] if s['daily_limits_enabled'] else 0
    if limit and used >= limit:
        raise HTTPException(429, {'code':'DAILY_LIMIT_REACHED','kind':kind,'limit':limit,'used':used,'remaining':0,'message':'今日名额已用完，北京时间次日 03:20 刷新'})
    db.execute('INSERT INTO runtime_daily_admissions(kind,admission_key,day) VALUES(?,?,?)',(kind,key,day))

def status(now=None):
    with get_db() as db:
        db.execute('BEGIN')
        s=settings(db);out={**{k:v for k,v in s.items() if not k.startswith('_') and not k.startswith('cycle_')},'day':day_key(now),'limits':{},'queues':{}}
        if s['daily_limits_enabled']:
            for k in ('register','analysis','motion'):
                used=db.execute('SELECT count(*) AS n FROM runtime_daily_admissions WHERE kind=? AND day=?',(k,out['day'])).fetchone()['n'];limit=s[f'daily_{k}_limit']
                out['limits'][k]={'limit':limit,'used':used,'remaining':max(0,limit-used) if limit else None}
        for name,table,owner,where,queued,running in (
            ('analysis','jobs','user_id',"kind IN ('analysis_chain_standardize','analysis_chain_typed','paragraph_summary')",('queued',),('running',)),
            ('motion','motion_tasks','created_by','1=1',('queued','retry_wait'),('leased','producing','produced','uploaded','validating','execution_unknown'))):
            q={}
            for label,states in (('queued',queued),('processing',running)):
                sql=f"SELECT count(DISTINCT COALESCE(CAST({owner} AS TEXT),'task:'||id)) AS n FROM {table} WHERE {where} AND status IN ({','.join('?' for _ in states)})"
                q[label]=db.execute(sql,states).fetchone()['n']
            out['queues'][name]=q
        url = os.environ.get('BLIH_VOUCHER_PURCHASE_URL', '').strip()
        parsed = urlsplit(url)
        out['voucher_purchase_url'] = url if parsed.scheme in ('https','http') and parsed.hostname and not parsed.username and not parsed.password else ''
        return out


class SignupQuotaBoundary:
    """The identity SDK sits outside FastAPI's exception router; preserve a real 429."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        try:
            await self.app(scope, receive, send)
        except HTTPException as error:
            if (scope.get('type') != 'http' or scope.get('path') != '/api/auth/signup'
                    or error.status_code != 429 or not isinstance(error.detail, dict)
                    or error.detail.get('code') != 'DAILY_LIMIT_REACHED'):
                raise
            from starlette.responses import JSONResponse
            await JSONResponse({'detail': error.detail}, status_code=429,
                               headers={'Cache-Control':'no-store'})(scope, receive, send)
