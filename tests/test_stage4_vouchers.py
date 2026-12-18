import os,sys,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def test_vouchers(tmp_path):
    p=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env={**os.environ,'PYTHONPATH':str(ROOT/'server'),'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','BLIH_TRUSTED_PROXY_PROOF':'synthetic-voucher-proof','BLIH_VOUCHER_HMAC_KEY':'test-voucher-secret-'*3},capture_output=True,text=True,timeout=60)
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
        simulated_store_order(client)

def simulated_store_order(admin_client):
    """Use real issuance, HTTP redemption, and the wallet with synthetic identities and inventory."""
    import re
    import time
    from types import SimpleNamespace
    from unittest.mock import patch
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import routes_stage4, routes_user
    from app.core.database import get_db
    from app.services import admin_auth, redemption

    with get_db() as db:
        db.execute("INSERT INTO users(id,username,credits,role) VALUES(200,'voucher_admin',0,'admin'),(201,'voucher_buyer',0,'user')")
        db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('voucher-test',200,'stable-private-ip',1)")
    token, _ = admin_auth.issue(200)
    headers = {'Authorization': 'Bearer ' + token, 'X-BLIH-Proxy-Proof': 'synthetic-voucher-proof', 'X-BLIH-Verified-Source': 'voucher-test'}
    batches_url = '/api/admin/redemption/batches'
    expires = time.time() + 120
    stock_by_sku = {}
    for credits in (500, 2000):
        response = admin_client.post(batches_url, headers=headers, json={
            'name': f'合成库存 {credits}', 'credits_amount': credits, 'quantity': 2, 'expires_at': expires,
        })
        assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
        batch = response.json()
        pasted_stock = '\n'.join(batch['codes'])
        assert re.fullmatch(r'(?:[A-Z2-9]{4}-){3}[A-Z2-9]{4}(?:\n(?:[A-Z2-9]{4}-){3}[A-Z2-9]{4})', pasted_stock)
        stock_by_sku[credits] = pasted_stock.splitlines()
        status = admin_client.get(f"{batches_url}/{batch['batch_id']}", headers=headers)
        assert status.status_code == 200 and all(code not in status.text for code in batch['codes'])
        assert all(row['credits_amount'] == credits for row in status.json()['items'])

    # Emulate the platform delivering one code per purchase from the selected specification.
    delivered = stock_by_sku[2000].pop(0)
    soon_expired = stock_by_sku[500].pop(0)
    assert delivered not in stock_by_sku[500] + stock_by_sku[2000]

    buyer_app = FastAPI()
    buyer_app.include_router(routes_stage4.router, prefix='/api')
    buyer_app.include_router(routes_user.router, prefix='/api')
    buyer = {'id': 201, 'phone_masked': '139****9999', 'email_verified': False}
    redeem_url = '/api/me/redemption'
    with patch.object(routes_stage4, '_require_auth', return_value=buyer), patch.object(routes_user, '_require_auth', return_value=buyer), TestClient(buyer_app) as client:
        malformed = client.post(redeem_url, json={'code': delivered, 'extra': delivered})
        assert malformed.status_code == 422 and delivered not in malformed.text
        assert 'no-store' in malformed.headers['cache-control']

        phone_mask = buyer.pop('phone_masked')
        unverified = client.post(redeem_url, json={'code': delivered})
        assert unverified.status_code == 403 and unverified.json()['detail']['code'] == 'VOUCHER_VERIFICATION_REQUIRED'
        buyer['phone_masked'] = phone_mask
        changed = client.post(redeem_url, json={'code': delivered, 'expected_user_id': 202})
        assert changed.status_code == 409 and changed.json()['detail']['code'] == 'VOUCHER_ACCOUNT_CHANGED'
        paid = client.post(redeem_url, json={'code': delivered, 'expected_user_id': 201})
        assert paid.status_code == 200 and delivered not in paid.text
        assert paid.json()['amount'] == paid.json()['available_credits'] == 2000
        ledger = client.get('/api/me/ledger').json()
        assert ledger['balance'] == 2000 and len(ledger['entries']) == 1
        assert ledger['entries'][0]['amount'] == 2000 and delivered not in ledger['entries'][0]['note']

        for invalid in (delivered, '0000-0000-0000-0000'):
            denied = client.post(redeem_url, json={'code': invalid})
            assert denied.status_code == 400 and denied.json()['detail'] == redemption.INVALID
        with patch.object(redemption, 'time', SimpleNamespace(time=lambda: expires + 1)):
            denied = client.post(redeem_url, json={'code': soon_expired})
        assert denied.status_code == 400 and denied.json()['detail'] == redemption.INVALID
        assert client.get('/api/me/ledger').json() == ledger
if __name__=='__main__':run()
