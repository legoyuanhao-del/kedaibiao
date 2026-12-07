"""Full app tests, only a subprocess-owned synthetic DB/config."""
import os,sys,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def test_feedback_boundaries(tmp_path):
    env={**os.environ,'BLIH_DATA_DIR':str(tmp_path/'data'),'PYTHONPATH':str(ROOT/'server'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','FEEDBACK_IP_HASH_KEY':'synthetic-feedback-key-'*3,'BLIH_TRUSTED_PROXY_PROOF':'synthetic-feedback-proof','CONTACT_EMAIL':'contact@example.invalid'}
    p=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env=env,text=True,capture_output=True,timeout=60)
    assert p.returncode==0,p.stdout+p.stderr

def run():
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import get_db
    import hashlib,time,concurrent.futures
    with TestClient(create_app()) as client:
        assert client.get('/api/auth-status').json()['contact_email']=='contact@example.invalid'
        value={'message':'<script>alert(1)</script> 留言','contact':'微信：example','source':'extension','video_key':'BV1AsNC6CELD_p1'}
        for body in ({**value,'message':''},{**value,'message':'文'*501},{**value,'contact':'字'*101},{**value,'video_key':'BVbad_p2'},{**value,'message':3},{**value,'extra':'secret'}):
            r=client.post('/api/feedback',json=body);assert r.status_code==422,r.text
        assert client.post('/api/feedback',json={**value,'website':'spam'}).status_code==400
        # SQLite serializes quota check+insert: 8 concurrent attempts still produce exactly 3 rows.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda n:client.post('/api/feedback',json=value,headers={'X-Forwarded-For':f'1.2.3.{n}'}),range(8)))
        assert sorted(r.status_code for r in results)==[200]*3+[429]*5,[r.text for r in results]
        assert all(int(r.headers['retry-after'])>0 for r in results if r.status_code==429)
        with get_db() as db:
            rows=db.execute('SELECT * FROM user_feedback').fetchall();assert len(rows)==3
            assert all(r['message']==value['message'] and len(r['client_ip_hash'])==64 and 'testclient' not in r['client_ip_hash'] for r in rows)
            db.execute("INSERT INTO users(id,username,role,credits) VALUES(99001,'inbox_admin','admin',0),(99002,'inbox_user','user',0)")
            db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('feedback-test',99001,'stable-private-ip',1)")
            # Use the real independent-session issuer; do not forge an admin flag.
            db.execute('INSERT INTO sessions(token,user_id) VALUES(?,99001)',('a'*64,))
            db.execute('INSERT INTO sessions(token,user_id) VALUES(?,99002)',('b'*64,))
        proxy={'X-BLIH-Proxy-Proof':'synthetic-feedback-proof','X-BLIH-Verified-Source':'feedback-test'}
        from app.services.admin_auth import issue
        token,_=issue(99001)
        headers={**proxy,'Authorization':'Bearer '+token}
        for h in ({},{'Authorization':'Bearer '+'b'*64},{'Authorization':'Bearer '+token}):
            assert client.get('/api/admin/feedback',headers=h).status_code in (401,403)
            assert client.post('/api/admin/feedback/1/read',headers=h).status_code in (401,403)
        response=client.get('/api/admin/feedback',headers=headers);assert response.status_code==200,response.text
        items=response.json()['items'];assert len(items)==3 and 'client_ip_hash' not in items[0]
        assert items[0]['message']==value['message'] # UI must render this as text, never v-html.
        assert client.post('/api/admin/feedback/1/read',headers=headers).status_code==200
        assert client.get('/api/admin/feedback?before=2',headers=headers).json()['items'][0]['status']=='read'
        assert client.post('/api/admin/feedback/999/read',headers=headers).status_code==404
        with get_db() as db:db.execute('UPDATE admin_sessions SET expires_at=?',(time.time()-1,))
        assert client.get('/api/admin/feedback',headers=headers).status_code==401
        assert client.get('/api/me').status_code==403
        os.environ.pop('CONTACT_EMAIL');assert client.get('/api/auth-status').json()['contact_email']==''

if __name__=='__main__':run()
