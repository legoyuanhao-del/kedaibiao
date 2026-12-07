import os
from pathlib import Path
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]


def test_real_plugin_embed_contract(tmp_path):
    env={**os.environ,'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','PYTHONPATH':str(ROOT/'server'),'PYTHONDONTWRITEBYTECODE':'1','PLUGIN_FIXTURE_ROOT':str(tmp_path),'BLIH_PLUGIN_EMBED_LOOPBACK_ORIGINS':'http://localhost:8842'}
    result=subprocess.run([sys.executable,'-B',str(__file__),'run'],cwd=ROOT,env=env,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr


def run():
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.services import plugin_motion, motion_packages, motion_tasks
    from plugin_motion_fixture import create, BV
    from unittest.mock import patch
    root=Path(os.environ['PLUGIN_FIXTURE_ROOT']);fixture=create(root)
    from app.main import create_app
    from app.api import routes_plugin_motion
    temp=root/'dist';temp.mkdir();(temp/'motion-embed.html').write_text('<div><!--MOTION_EMBED_DATA--></div>')
    with patch.object(routes_plugin_motion,'DIST',temp), TestClient(create_app()) as c:
        key=fixture['2d']['videoKey'];aid=fixture['2d']['artifactId'];prefix='/embed/motion-assets/'+key+'/'+aid+'/'
        url=f'/embed/motion/{key}?mode=plugin&artifact={aid}'
        r=c.get(url);assert r.status_code==200,r.text
        assert r.headers['content-security-policy'].endswith("frame-ancestors 'self' https://www.bilibili.com http://localhost:8842")
        assert "connect-src 'none'" in r.headers['content-security-policy']
        assert '<script type="application/json"' in r.text
        p=c.get(f'/embed/motion-player/{key}/{aid}');assert p.status_code==200
        assert prefix in p.text and 'sandbox allow-scripts allow-same-origin' in p.headers['content-security-policy']
        assert "connect-src 'none'" in p.headers['content-security-policy']
        asset=c.get(prefix+'index.html');assert asset.status_code==200
        assert 'sandbox allow-scripts' in asset.headers['content-security-policy']
        assert "frame-src 'none'" in asset.headers['content-security-policy']
        assert c.get(prefix+'index.html',headers={'Sec-Fetch-Dest':'document'}).status_code==403
        assert c.get(prefix+'missing.js').status_code==404
        assert c.get(prefix+'%2e%2e/app.db').status_code==404
        assert c.post(url).status_code==405
        for endpoint in (f'/api/motion-player/{aid}',f'/api/motion-assets/{aid}/index.html'):
            r=c.get(endpoint);assert r.status_code==200
            assert "frame-ancestors 'self';" in r.headers['content-security-policy']
            assert 'bilibili.com' not in r.headers['content-security-policy']
        old=fixture['v1'];assert c.get('/api/motion-player/'+old['artifactId']).status_code==200
        assert c.get(f"/embed/motion/{old['videoKey']}?artifact={old['artifactId']}").status_code==404
        for suffix in ('motion-player','motion-assets'):
            tail='/index.html' if suffix=='motion-assets' else ''
            assert c.get(f"/embed/{suffix}/{old['videoKey']}/{old['artifactId']}{tail}").status_code==404
        assert c.get(f'/embed/motion/{BV}_p2?artifact={aid}').status_code==404
        assert c.get(f'/embed/motion/{key}?artifact={aid}&mode=full').status_code==400
        assert c.get(f'/embed/motion/1?artifact={aid}').status_code==404
        for vid,state in ((1,'ready'),(2,'ready'),(3,'none'),(4,'none')):
            status=c.get(f'/api/videos/by-bvid/{BV}/detail?p={vid}&include_motion=true').json()['motion_status']
            assert status['availability']==state,status
            assert status['fixed']==[]
        assert 'bilibili.com' not in c.get('/api/health').headers.get('content-security-policy','')
        assert c.get('/api/me').status_code==403
        # Install exact historical public framework bytes in this synthetic artifact.
        # This exercises visible_motions validation AND all three real embed routes.
        import json
        from motion_v2_fixture import interface, form, local
        d=Path(fixture['2d']['directory'])
        legacy='e4b6cef9446a0e12d7fa8e2fc0f115cfc04235beb784c8f5f151f225d3d2c33d'
        contents=interface.content_files(d,assembled=True)
        for name in ('form-content-layer.js','palette-rules.js'):
            contents['assets/'+name]=(ROOT/'tests/fixtures/motion-v2-pre-square'/name).read_bytes()
        contents['scene.js']=(ROOT/'tests/fixtures/motion-v2-pre-panzoom-scene.js').read_bytes()
        contents['runtime.js']=interface.frozen_bytes()['runtime.js']
        contents.pop('assets/panzoom-2d.js');(d/'assets/panzoom-2d.js').unlink()
        decl=form.contract_api()['declaration'](contents['assets/content-slots.json'],form.V2,legacy)
        contents['assets/form-declaration.json']=interface.encoded(decl)+b'\n'
        lock=json.loads(contents['assets/form-framework-lock.json']);lock['wrapperSha256']=interface.digest(contents['scene.js'])
        contents['assets/form-framework-lock.json']=interface.encoded(lock)+b'\n'
        public=interface.public_bytes(contents,interface.frozen_bytes(),verify=True)
        lock=json.loads(contents['interface-lock.json']);lock['frozen']=interface.file_records(public)
        lock['content']=interface.file_records({n:v for n,v in contents.items() if n in ('scene.js','presentation.json') or n.startswith('assets/')})
        contents['interface-lock.json']=interface.encoded(lock)+b'\n'
        for name,raw in contents.items():
            file=d/name;file.chmod(0o600);file.write_bytes(raw)
        interface.verify_assembled(d)
        with get_db() as db:
            manifest=json.loads(db.execute('SELECT manifest_json FROM motion_artifacts WHERE id=?',(aid,)).fetchone()['manifest_json'])
            manifest['contentForm']=decl
            manifest['files']=[{'path':n,**v} for n,v in interface.file_records(contents).items()]
            db.execute('UPDATE motion_artifacts SET manifest_json=? WHERE id=?',(motion_tasks.encoded(manifest),aid))
        for endpoint in (url,f'/embed/motion-player/{key}/{aid}',prefix+'index.html'):
            response=c.get(endpoint);assert response.status_code==200,response.text
            assert 'https://www.bilibili.com' in response.headers['content-security-policy']
        assert c.get(f'/api/videos/by-bvid/{BV}/detail?p=1&include_motion=true').json()['motion_status']['availability']=='ready'
        # All three layers independently deny hidden, stale and tampered works.
        endpoints=[url,f'/embed/motion-player/{key}/{aid}',prefix+'index.html']
        with get_db() as db:db.execute("UPDATE analyses SET publication_status='candidate' WHERE id=1")
        assert all(c.get(u).status_code==404 for u in endpoints)
        with get_db() as db:db.execute("UPDATE analyses SET publication_status='published' WHERE id=1")
        raw=Path(fixture['2d']['directory'])/'assets/content-slots.json';before=raw.read_bytes();raw.chmod(0o600);raw.write_bytes(b'{}')
        assert all(c.get(u).status_code==409 for u in endpoints)
        raw.write_bytes(before)
        with get_db() as db:db.execute("UPDATE analyses SET content_markdown=content_markdown||' changed' WHERE id=1")
        assert all(c.get(u).status_code==404 for u in endpoints)
        for bad in ('https://evil.test','http://localhost','http://localhost:8842/path',"http://localhost:8842; https://evil.test",'http://localhost:8842@evil.test'):
            with patch.dict(os.environ,{'BLIH_PLUGIN_EMBED_LOOPBACK_ORIGINS':bad}):
                assert c.get(url).status_code==503
        escaped=plugin_motion.bootstrap({'title':'</script><script>alert(1)</script>'},key)
        assert '</script>' not in escaped
        # Original trusted template and header builders stay untouched by dedicated wrappers.
        original_html,original_headers=motion_packages.render_player('http://testserver',aid)
        assert '/embed/' not in original_html and 'bilibili' not in original_headers['Content-Security-Policy']
        with get_db() as db:
            assert db.execute('SELECT COUNT(*) n FROM jobs').fetchone()['n']==0
            assert db.execute('SELECT COUNT(*) n FROM credit_transactions').fetchone()['n']==0
    print('real-v2 M4/three routes/CSP isolation/source-mismatch/hidden/v1 rejection/old API compatibility/read-only PASS')
if __name__=='__main__':run()


def test_preview_real_start_stop(tmp_path):
    """真实启停，验证回环、读限制、自动清理；不依赖老板数据库。"""
    import re
    import signal
    import time
    import urllib.request
    import urllib.error
    log=tmp_path/'preview.log'
    with log.open('w') as output:
        process=subprocess.Popen([sys.executable,'-B',str(ROOT/'scripts/preview_extension_motion.py'),'--port','0'],cwd=ROOT,stdout=output,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                text=log.read_text()
                match=re.search(r'http://localhost:(\d+)/video/',text)
                if match:break
                assert process.poll() is None,text
                time.sleep(.1)
            assert match,text
            base='http://127.0.0.1:'+match[1]
            with urllib.request.urlopen(base+'/api/health') as response:assert response.status==200
            for path,method,expected in (('/api/health','POST',405),('/api/admin/users','GET',403)):
                try:urllib.request.urlopen(urllib.request.Request(base+path,method=method))
                except urllib.error.HTTPError as exc:assert exc.code==expected
                else:raise AssertionError('preview accepted forbidden request')
        finally:
            if process.poll() is None:process.send_signal(signal.SIGINT)
            process.wait(timeout=15)
    text=log.read_text();assert process.returncode==0,text
    scratch=Path(re.search(r'临时现场：([^；]+)',text)[1])
    assert not scratch.exists()
