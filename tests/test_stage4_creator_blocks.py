"""Real synthetic article + v1/v2 player gates; no business data or network."""
import os,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def test_creator_block_closure(tmp_path):
    env={**os.environ,'PYTHONPATH':str(ROOT/'server'),'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','BLIH_TRUSTED_PROXY_PROOF':'stage4-proof','BLOCK_FIXTURE':str(tmp_path)}
    r=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env=env,capture_output=True,text=True,timeout=150)
    assert r.returncode==0,r.stdout+r.stderr

def run():
    import hashlib,json
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.services import creator_blocks as blocks, runtime_ops, library
    from plugin_motion_fixture import create,BV
    from app.main import create_app
    from app.api import routes_plugin_motion
    root=Path(os.environ['BLOCK_FIXTURE']);fixture=create(root)
    dist=root/'dist';dist.mkdir();(dist/'motion-embed.html').write_text('<!--MOTION_EMBED_DATA-->')
    password='synthetic-stage4-only';salt=b'stage4';digest=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,100000)
    with get_db() as db:
        db.execute("INSERT INTO users(id,email,username,password_hash,role,credits,email_verified) VALUES(100,'admin@example.test','admin_stage4',?,'admin',100,1)",(salt.hex()+':'+digest.hex(),))
        db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('stage4',100,'stable-private-ip',1)")
        db.execute("INSERT INTO videos(id,bvid,parent_bvid,source_type,title,url) VALUES(101,'merged-unit',?,'merged','合并单元','x')",(BV,))
    def frozen():
        with get_db() as db:
            tables=('users','videos','creators','analyses','summaries','transcripts','motion_tasks','motion_artifacts','ledger_entries','ledger_holds')
            rows={t:db.execute(f'SELECT * FROM {t} ORDER BY rowid').fetchall() for t in tables}
        files={str(p.relative_to(root/'data')):hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'data/motion').rglob('*') if p.is_file()}
        return rows,files
    with patch.object(routes_plugin_motion,'DIST',dist),TestClient(create_app()) as client:
        proxy={'X-BLIH-Proxy-Proof':'stage4-proof','X-BLIH-Verified-Source':'stage4'}
        login=client.post('/api/admin/session/login',json={'identifier':'admin@example.test','password':password},headers=proxy)
        assert login.status_code==200,login.text
        auth={**proxy,'Authorization':'Bearer '+login.json()['token']}
        assert client.get('/api/admin/ops-settings',headers=auth).status_code==200
        assert client.put('/api/admin/ops-settings',json=runtime_ops.DEFAULTS,headers=auth).status_code==200
        generated=client.post('/api/admin/redemption/batches',headers=auth,json={'name':'合成批次','credits_amount':7,'quantity':2})
        assert generated.status_code==200 and 'no-store' in generated.headers['cache-control'],generated.text
        batch=generated.json()
        masked=client.get('/api/admin/redemption/batches/'+batch['batch_id'],headers=auth)
        assert masked.status_code==200 and all(code not in masked.text for code in batch['codes'])
        assert all('code_hash' not in item for item in masked.json()['items'])
        assert client.post('/api/admin/redemption/batches/'+batch['batch_id']+'/void',headers=auth).json()['voided']==2
        entry=fixture['2d'];key=entry['videoKey'];aid=entry['artifactId']
        public=[f'/api/videos/by-bvid/{BV}/detail?p=1', '/api/creators/by-mid/12345/home', f'/api/motion-player/{aid}',f'/api/motion-assets/{aid}/index.html',f'/embed/motion/{key}?artifact={aid}',f'/embed/motion-player/{key}/{aid}',f'/embed/motion-assets/{key}/{aid}/index.html']
        for url in public:assert client.get(url).status_code==200,url
        # Operational pause does not disable either website or plugin players.
        runtime_ops.update({**runtime_ops.DEFAULTS,'motion_requests_enabled':False},100)
        for url in public[2:]:assert client.get(url).status_code==200,url
        runtime_ops.update(runtime_ops.DEFAULTS,100)
        before=frozen()
        for state in ('pending_hidden','blocked'):
            r=client.put('/api/admin/creator-blocks/0012345',json={'status':state,'reason':'测试申诉','evidence_note':'测试核实'},headers=auth)
            assert r.status_code==200,r.text
            for url in public:assert client.get(url).status_code==404,url
            assert client.get('/api/videos').json()==[]
            assert client.get('/api/creators').json()==[]
            with get_db() as db:db.execute("UPDATE creators SET name='新昵称' WHERE id=1")
            assert client.get('/api/creators/by-mid/12345/home').status_code==404
            with get_db() as db:db.execute("UPDATE creators SET name='隔离合成验收' WHERE id=1")
            assert client.post('/api/videos/resolve-link',json={'text':BV}).json()['status']=='blocked'
            assert client.get(f'/api/videos/by-bvid/{BV}/status?p=1').json()['creator_blocked']
            assert client.get('/api/videos/by-bvid/BV1234567890/status?mid=12345').json()['creator_blocked']
            assert client.get('/api/videos/101').status_code==404
            for url in (f'/api/videos/{key}/motion-request', '/api/videos/1/analysis-chain/standardize-async','/api/videos/1/analysis-chain/typed-async','/api/videos/1/analysis-chain/both-async'):
                r=client.post(url,json={});assert r.status_code==403 and r.json()['detail']['code']=='CREATOR_BLOCKED',(url,r.text)
            for url in ('capture','save','save-async','transcript'):
                r=client.post('/api/videos/'+url,json={'bvid':'BV1234567890','metadata':{'owner':{'mid':' 0012345 ','name':'已改名'}}})
                assert r.status_code==403 and r.json()['detail']['code']=='CREATOR_BLOCKED',(url,r.text)
            assert frozen()==before
            # Plain token without the private proof cannot manage the block.
            assert client.put('/api/admin/creator-blocks/12345',json={'status':'withdrawn'},headers={'Authorization':auth['Authorization']}).status_code==403
        assert client.put('/api/admin/creator-blocks/12345',json={'status':'withdrawn'},headers=auth).status_code==200
        for url in public:assert client.get(url).status_code==200,url
        assert frozen()==before
        assert len(blocks.status('12345')['audit'])==3
if __name__=='__main__':run()
