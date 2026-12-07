import os,sys,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def test_vouchers(tmp_path):
    p=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env={**os.environ,'PYTHONPATH':str(ROOT/'server'),'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','BLIH_VOUCHER_HMAC_KEY':'test-voucher-secret-'*3},capture_output=True,text=True,timeout=60)
    assert p.returncode==0,p.stdout+p.stderr

def run():
    import concurrent.futures,time,csv,io,json
    from unittest.mock import patch
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import get_db
    from app.services import redemption as v
    from app.services.credit_ledger import reconcile_user
    with TestClient(create_app()) as client:
        assert client.post('/api/me/redemption',json={'code':'x'}).status_code==403
        assert client.get('/api/admin/redemption/batches').status_code in (401,403)
        with get_db() as db:
            schema=db.execute("SELECT sql FROM sqlite_master WHERE name='ledger_entries'").fetchone()['sql']
            db.execute("INSERT INTO users(id,username,credits) VALUES(100,'voucher_one',0),(101,'voucher_two',0)")
        batch=v.create_batch('test','note',50,5,None,1)
        assert len(list(csv.reader(io.StringIO(batch['csv']))))==6
        assert all(len(c)==19 for c in batch['codes'])
        with get_db() as db:
            dump=json.dumps(db.execute('SELECT * FROM redemption_codes').fetchall());assert all(v.normalize(c) not in dump and c not in dump for c in batch['codes'])
        def attempt(uid):
            try:return v.redeem(batch['codes'][0].lower().replace('-',' '),uid,'same-ip')['ok']
            except HTTPException:return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:assert sum(pool.map(attempt,[100,101]))==1
        with get_db() as db:
            for uid in (100,101):assert reconcile_user(db,uid)['ok']
            assert db.execute("SELECT count(*) n FROM ledger_entries WHERE billing_key LIKE 'voucher:%'").fetchone()['n']==1
        try:v.redeem(batch['codes'][0],100,'duplicate')
        except HTTPException as e:assert e.status_code==400
        else:raise AssertionError('reused')
        # Ledger failure must roll back the card claim.
        with patch.object(v,'adjust_credits',side_effect=RuntimeError('ledger unavailable')):
            try:v.redeem(batch['codes'][1],100,'ledger')
            except RuntimeError:pass
        assert v.redeem(batch['codes'][1],100,'ledger')['ok']
        rows=v.batch_codes(batch['batch_id'])['items'];active=next(r for r in rows if r['status']=='active');assert v.void(batch['batch_id'],active['id'])['voided']==1
        v.void(batch['batch_id']);assert all(r['status']!='active' for r in v.batch_codes(batch['batch_id'])['items'])
        exp=v.create_batch('exp','',1,1,time.time()+100,1)
        try:v.redeem(exp['codes'][0],101,'expiry',now=time.time()+101)
        except HTTPException as e:assert e.detail==v.INVALID
        with get_db() as db:db.execute('DELETE FROM redemption_failures')
        # Persisted failures and both dimensions; distinct users cannot bypass IP throttle.
        for i in range(5):
            try:v.redeem('bad',100 if i%2 else 101,'attack',now=1000+i)
            except HTTPException as e:assert e.status_code==(429 if i==4 else 400)
        try:v.redeem(exp['codes'][0],100,'attack',now=1010)
        except HTTPException as e:assert e.status_code==429
        with get_db() as db:
            assert db.execute("SELECT count(*) n FROM redemption_failures WHERE dimension='ip' AND locked_until>1000").fetchone()['n']>=1
            assert db.execute("SELECT sql FROM sqlite_master WHERE name='ledger_entries'").fetchone()['sql']==schema
        # independent user dimension despite changing source IP
        for i in range(5):
            try:v.redeem('bad',100,'rotating-'+str(i),now=3000+i)
            except HTTPException as e:assert e.status_code==(429 if i==4 else 400)
        assert v.redeem(exp['codes'][0],100,'fresh',now=5000)['ok']
if __name__=='__main__':run()
