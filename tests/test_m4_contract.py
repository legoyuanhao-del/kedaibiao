"""M4 assets/framework boundaries plus real HTTP/local assembly/billing regression."""
import os
from pathlib import Path
import subprocess
import sys
import pytest
ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('case',['assets','framework','sync','chain'])
def test_m4_contract(case,tmp_path):
    env={**os.environ,'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_STATIC_MOTION_DIR':str(tmp_path/'data/motion/static'),
         'PYTHONPATH':str(ROOT/'server'),'PYTHONDONTWRITEBYTECODE':'1','BLIH_PUBLIC_ACCOUNTS_ENABLED':'false',
         'BLIH_PHASE1_REPORT_DIR':str(tmp_path),'BILIUP_TEST_REPORT_DIR':str(tmp_path),'TMPDIR':str(tmp_path)}
    script=ROOT/'tests/core_cases/phase1_motion.py' if case=='chain' else Path(__file__)
    p=subprocess.run([sys.executable,'-B',str(script),case],cwd=ROOT,env=env,capture_output=True,text=True,timeout=120)
    assert p.returncode==0,p.stdout+p.stderr

def run(case):
    import hashlib,json,sqlite3
    from unittest.mock import patch
    sys.path.insert(0,str(ROOT/'scripts'));sys.path.insert(0,str(ROOT/'scripts/sync'))
    if case=='framework':
        import sync_motion_framework as framework
        assert framework.check()==[]
        subprocess.run(['node',str(ROOT/'.agents/skills/component-motion/scripts/test_player_bridge.cjs')],check=True,cwd=ROOT,capture_output=True,text=True,timeout=30)
        import motion_scene_interface as interface
        assert len(interface.frozen_bytes())==len(interface.FROZEN_SHA256)
        tracked=subprocess.check_output(['git','ls-files','web/public/component-motion'],cwd=ROOT,text=True).splitlines()
        forbidden=('articles/','presentations/','standard-258/','pilot/','bindings.json','manifest.json','manifest-j28.json')
        assert not [p for p in tracked if any(p.split('component-motion/',1)[1].startswith(f) for f in forbidden)]
        for f in forbidden:assert not (ROOT/'web/dist/component-motion'/f).exists(),f
        source=(ROOT/'web/src/utils/componentMotionRegistry.js').read_text()
        assert 'public/component-motion/' not in source
        for name in ('scene.js','index.html','data.js'):
            assert not list((ROOT/'web/dist/component-motion').glob('articles/*/'+name))
        return
    from app.services import static_motion_registry as registry
    data=Path(os.environ['BLIH_DATA_DIR']);static=registry.data_root();static.mkdir(parents=True)
    raw=b'<html>isolated historical scene</html>'
    name='articles/69/index.html';target=static/name;target.parent.mkdir(parents=True);target.write_bytes(raw)
    record=lambda b:{'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
    entries={'schema':'component-motion-bindings/v1','entries':[]}
    (static/'bindings.json').write_text(json.dumps(entries))
    inventory={'schema':'static-motion-assets/v1','files':{name:record(raw),'bindings.json':record((static/'bindings.json').read_bytes())}}
    (static/'asset-inventory.json').write_text(json.dumps(inventory))
    if case=='sync':
        import datalib
        con=sqlite3.connect(':memory:');con.executescript('CREATE TABLE artifacts(id,artifact_type,format,path); CREATE TABLE motion_artifacts(id,storage_key,status,manifest_json);')
        refs=datalib.expected_restore_refs(con,data)
        assert not refs['gaps'],refs
        assert {'motion/static/'+name,'motion/static/bindings.json','motion/static/asset-inventory.json'}<=refs['required'].keys()
        target.unlink();assert datalib.expected_restore_refs(con,data)['gaps']
        target.write_bytes(b'bad');assert datalib.expected_restore_refs(con,data)['gaps']
        target.unlink();target.symlink_to(static/'bindings.json');assert datalib.expected_restore_refs(con,data)['gaps']
        target.unlink();target.write_bytes(raw)
        import shutil
        sys.path.insert(0,str(ROOT/'tests/sync'))
        from fixture_base import Env,build_source
        import mirrorlib
        env=Env(data.parent/'sync-flow');build_source(env.source)
        shutil.copytree(static,env.source/'motion/static')
        env.refresh();env.sync();env.weekly(week='2026-W48')
        gen=mirrorlib.current_generation(env.root/'mirror')
        assert (gen/'motion/static'/name).read_bytes()==raw
        assert (env.root/'weekly/2026-W48/motion/static'/name).read_bytes()==raw
        (env.source/'motion/static'/name).unlink()
        env.refresh()
        for operation in (env.sync, lambda:env.weekly(week='2026-W49')):
            try: operation()
            except (ValueError,RuntimeError): pass
            else: raise AssertionError('静态缺口不许发布镜像/完整周备')
        assert mirrorlib.current_generation(env.root/'mirror')==gen
        return
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import init_db
    init_db()
    client=TestClient(create_app())
    assert client.get('/component-motion/'+name).content==raw
    assert client.head('/component-motion/'+name).status_code==200
    assert client.post('/component-motion/'+name).status_code==405
    assert client.get('/api/videos/999/static-motions').status_code==404
    assert registry.served_file('../app.db') is None
    for path in ['missing.js','asset-inventory.json','%2e%2e/app.db','articles/%2e%2e/%2e%2e/app.db','articles/%252e%252e/file','articles/69/not-listed.js']:
        assert client.get('/component-motion/'+path).status_code==404,path
    target.write_bytes(b'X'*len(raw));assert client.get('/component-motion/'+name).status_code==404
    target.unlink();target.symlink_to(static/'bindings.json');assert client.get('/component-motion/'+name).status_code==404
    target.unlink();target.write_bytes(raw)
    assert client.get('/component-motion/'+name).content==raw
    for bad in ([], None, {'schema':'static-motion-assets/v1','files':[]}):
        (static/'asset-inventory.json').write_text(json.dumps(bad))
        assert client.get('/component-motion/'+name).status_code==404
    (static/'asset-inventory.json').write_text(json.dumps(inventory))
    # A pinned, but malformed registry must stop paid requests conservatively.
    (static/'bindings.json').write_text('[]')
    inventory['files']['bindings.json']=record(b'[]')
    (static/'asset-inventory.json').write_text(json.dumps(inventory))
    assert registry.inspect_static_motions(69, {})['availability']=='unknown'
    (static/'asset-inventory.json').unlink();assert client.get('/component-motion/'+name).status_code==404
    print('M4 HTTP inventory, missing, tamper, symlink, traversal, method, anonymous read passed')

if __name__=='__main__':run(sys.argv[1])
