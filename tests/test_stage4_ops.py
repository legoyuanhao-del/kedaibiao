import os,sys,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def test_ops(tmp_path):
    p=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env={**os.environ,'PYTHONPATH':str(ROOT/'server'),'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false'},capture_output=True,text=True,timeout=60)
    assert p.returncode==0,p.stdout+p.stderr

def run():
    import datetime as dt,concurrent.futures,json
    os.environ["BLIH_PHASE1_PRICES_JSON"]=json.dumps({"pricing_version":"stage4-test","A":1,"B":2,"MOTION":3,"non_knowledge":0})
    from unittest.mock import patch
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import get_db
    from app.services import runtime_ops as ops, motion_requests
    from app.services.account_identity import reserve_username,release_claim
    with TestClient(create_app()) as client:
        assert client.get('/api/ops-status').json()['motion_requests_enabled'] is True
        for method in ('get','put'):
            assert getattr(client,method)('/api/admin/ops-settings',**({'json':{}} if method=='put' else {})).status_code in (401,403)
        values={**ops.DEFAULTS,'daily_limits_enabled':True,'daily_register_limit':1,'daily_analysis_limit':1,'daily_motion_limit':1}
        ops.update(values,1)
        now=dt.datetime(2026,11,28,19,19,59,tzinfo=dt.timezone.utc);later=now+dt.timedelta(seconds=1)
        assert ops.day_key(now)=='2026-11-28' and ops.day_key(later)=='2026-11-29'
        assert ops.day_key(dt.datetime(2026,11,29,0,0,tzinfo=dt.timezone(dt.timedelta(hours=8))))=='2026-11-28'
        for kind in ('register','analysis','motion'):
            with get_db() as db:
                db.execute('BEGIN IMMEDIATE');ops.admit(db,kind,kind+'-1',now);ops.admit(db,kind,kind+'-1',now)
            try:
                with get_db() as db:db.execute('BEGIN IMMEDIATE');ops.admit(db,kind,kind+'-2',now)
            except HTTPException as e:assert e.status_code==429 and e.detail['used']==1 and '03:20' in e.detail['message']
            else:raise AssertionError('quota')
            with get_db() as db:db.execute('BEGIN IMMEDIATE');ops.admit(db,kind,kind+'-3',later)
        # Atomic contention: exactly one admission, losing paths do not debit the account.
        with get_db() as db:
            db.execute('DELETE FROM runtime_daily_admissions');db.execute("INSERT INTO users(id,username,credits) VALUES(100,'ops_user',50)")
        def attempt(i):
            try:
                with get_db() as db:
                    db.execute('BEGIN IMMEDIATE');ops.admit(db,'analysis',str(i));db.execute('UPDATE users SET credits=credits-1 WHERE id=100')
                return 200
            except HTTPException as e:return e.status_code
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:assert sorted(pool.map(attempt,range(6)))==[200]+[429]*5
        with get_db() as db:assert db.execute('SELECT credits FROM users WHERE id=100').fetchone()['credits']==49
        name,owner,_=reserve_username('signup_one','a@example.invalid',signup=True)
        try:reserve_username('signup_two','b@example.invalid',signup=True)
        except HTTPException as e:assert e.status_code==429
        else:raise AssertionError('register quota')
        release_claim(name,owner);reserve_username('signup_two','b@example.invalid',signup=True)
        ops.update({**values,'motion_requests_enabled':False},1)
        with patch.object(motion_requests,'_state',side_effect=AssertionError('must stop before state or hold')):
            try:motion_requests.request(99,{'id':100,'email_verified':1})
            except HTTPException as e:assert e.status_code==403 and e.detail['code']=='MOTION_REQUESTS_PAUSED'
        ops.update(values,1)
        with patch.object(motion_requests,'_state',return_value={'status':'queued'}):
            assert motion_requests.request(99,{'id':100,'email_verified':1})['reused'] is True
        with get_db() as db:assert db.execute("SELECT count(*) n FROM runtime_daily_admissions WHERE kind='motion'").fetchone()['n']==0
        # Real persistent queue + credit ledger: second distinct analysis request rolls back.
        from app.services import jobs
        from app.services.credit_ledger import reconcile_user
        with get_db() as db:
            db.execute("UPDATE users SET email_verified=1 WHERE id=100")
            db.execute("DELETE FROM runtime_daily_admissions WHERE kind='analysis'")
            db.execute("INSERT INTO videos(id,bvid,title,url) VALUES(200,'BV1234567890','test','x'),(201,'BV1234567891','test','x')")
        jobs.create_job('analysis_chain_standardize','BV1234567890',100,params={'video_id':200},identity={'user':{'id':100}},billing_segments=['A'])
        with get_db() as db:before=db.execute('SELECT credits FROM users WHERE id=100').fetchone()['credits']
        try:jobs.create_job('analysis_chain_standardize','BV1234567891',100,params={'video_id':201},identity={'user':{'id':100}},billing_segments=['A'])
        except HTTPException as error:assert error.status_code==429 and error.detail['code']=='DAILY_LIMIT_REACHED'
        else:raise AssertionError('second real analysis job admitted')
        with get_db() as db:
            assert db.execute('SELECT credits FROM users WHERE id=100').fetchone()['credits']==before
            assert db.execute("SELECT count(*) n FROM jobs WHERE target_bvid='BV1234567891'").fetchone()['n']==0
            assert reconcile_user(db,100)['ok']
        # Real SDK function override inside an ASGI boundary yields 429, not SDK 200/500.
        from types import SimpleNamespace
        from app.services.mature_auth import _emailpassword_function_override
        async def must_not_create(*a,**k):raise AssertionError('Core signup must not run after quota')
        implementation=_emailpassword_function_override(SimpleNamespace(sign_up=must_not_create))
        async def sdk(scope,receive,send):
            await implementation.sign_up('third@example.invalid','password','public',None,False,{'account_username':'signup_three'})
        bounded=TestClient(ops.SignupQuotaBoundary(sdk))
        if True:
            response=bounded.post('/api/auth/signup')
            assert response.status_code==429 and response.json()['detail']['code']=='DAILY_LIMIT_REACHED'
        # Budget is advisory, distinct completed video IDs only, and resetting never deletes jobs.
        boundary=dt.datetime(2026,11,29,4,0,tzinfo=dt.timezone.utc)
        with get_db() as db:
            for id,vid,state,stamp in [('old',900,'succeeded','2026-11-29 04:00:00'),('fail',901,'failed','2026-11-29 04:00:01'),('running',902,'running','2026-11-29 04:00:01')]:
                db.execute("INSERT INTO jobs(id,kind,status,video_id,updated_at) VALUES(?,'analysis_chain_typed',?,?,?)",(id,state,vid,stamp))
        budget=ops.update({**ops.DEFAULTS,'cycle_budget_articles':5,'restart_cycle':True},1,now=boundary)
        assert budget['cycle_usage']['completed_articles']==0
        with get_db() as db:
            for i in range(5):
                db.execute("INSERT INTO jobs(id,kind,status,video_id,updated_at) VALUES(?,'analysis_chain_typed','succeeded',?,'2026-11-29 04:00:00')",(f'done{i}',910+i%4))
        with get_db() as db:usage=ops.admin_status(db)['cycle_usage']
        assert usage=={'completed_articles':4,'percent':80.0,'alert':True,'message':'套餐已消耗 ≥80%，请及时续费/加购'}
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE');ops.admit(db,'analysis','over-budget-still-allowed')
        reset=ops.update({**ops.DEFAULTS,'cycle_budget_articles':5,'restart_cycle':True},1,now=boundary)
        assert reset['cycle_usage']['completed_articles']==0 and not reset['cycle_usage']['alert']
        assert 'cycle_budget_articles' not in client.get('/api/ops-status').json()
        from app.api.routes_stage4 import OpsSettings
        from pydantic import ValidationError
        for wrong in ({'cycle_budget_articles':-1},{'cycle_budget_articles':1.5},{'cycle_alert_ratio':1.01},{'cycle_alert_ratio':0}):
            try:OpsSettings(**wrong)
            except ValidationError:pass
            else:raise AssertionError('invalid budget accepted')
        # Pausing writes never enters any player middleware/path.
        assert client.get('/api/health').status_code==200
if __name__=='__main__':run()
