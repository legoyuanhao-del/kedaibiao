"""Real current public packages, paginated lists/facets, filesystem invalidation."""
import os
from pathlib import Path
import subprocess
import sys
ROOT = Path(__file__).resolve().parents[1]


def test_library_playable_batch_index(tmp_path):
    env = {**os.environ, 'BLIH_DATA_DIR': str(tmp_path/'data'), 'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false',
           'BLIH_STATIC_MOTION_DIR':str(tmp_path/'static'), 'FIXTURE_ROOT':str(tmp_path),
           'PYTHONPATH':str(ROOT/'server')+os.pathsep+str(ROOT/'tests'), 'PYTHONDONTWRITEBYTECODE':'1'}
    result = subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env=env,text=True,capture_output=True,timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr


def run():
    import json
    import shutil
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.main import create_app
    from app.services import library_motion, motion_tasks as tasks, static_motion_registry as static
    from plugin_motion_fixture import create
    root = Path(os.environ['FIXTURE_ROOT']); fixture = create(root)
    with get_db() as db:
        for i in range(5,35):
            db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id) VALUES(?,?,1,'无作品','',1)",(i,'BV'+str(i).zfill(10)))
    with TestClient(create_app()) as c:
        def listing(**params):
            r=c.get('/api/videos',params={'with_facets':'1','include_parts':'true','limit':100,**params});assert r.status_code==200,r.text;return r.json()
        exporter = tasks.exporter()
        with patch.object(exporter, 'batch_component_fingerprints',
                          wraps=exporter.batch_component_fingerprints) as fingerprint:
            cold = listing(content_status='motion', cards=1)
            assert {v['id'] for v in cold['items']} == {1, 2, 3}
            fingerprint.assert_called_once()
            assert len(fingerprint.call_args.args[0]) >= 3
        for filters in ({}, {'content_status':'motion'}, {'content_status':'analysis,formal','creator_id':1}, {'limit':1,'offset':2}):
            baseline = listing(**filters)
            compact = listing(cards=1,**filters)
            assert all(compact[k]==baseline[k] for k in ('total','nodes','creators','has_more'))
            assert len(compact['items'])==len(baseline['items'])
            for small, full in zip(compact['items'],baseline['items']):
                assert all(v==full[k] for k,v in small.items())
        first=listing(); assert {v['id'] for v in first['items'] if v['has_motion']}=={1,2,3}
        assert all(type(v['has_motion']) is bool for v in first['items'])
        with get_db() as db:
            traced=[];db.set_trace_callback(traced.append)
            assert library_motion.playable_video_ids(db)=={1,2,3}
            assert len([sql for sql in traced if sql.lstrip().upper().startswith('SELECT')])==4
        from app.services.classification_v2 import set_classification
        with get_db() as db:set_classification(db,2,'non_knowledge',None,None,'manual_correction')
        assert {v['id'] for v in listing(status='motion')['items']}=={1,3}
        with get_db() as db:db.execute('DELETE FROM video_classifications WHERE video_id=2')
        assert {v['id'] for v in listing(status='motion')['items']}=={1,2,3}
        # Warm path must not rerun per-video freezing/validators or read file bytes.
        with patch.object(tasks,'freeze_rows',side_effect=AssertionError('warm freeze')),patch.object(tasks,'visible_from_rows',side_effect=AssertionError('warm validator')),patch.object(Path,'read_bytes',side_effect=AssertionError('warm disk read')):
            warm=listing(status='motion',limit=2); assert warm['total']==3 and len(warm['items'])==2 and warm['has_more']
            tail=listing(content_status='motion,formal',limit=2,offset=2);assert len(tail['items'])==1
            assert sum(x['video_count'] for x in tail['creators'])==3
        with get_db() as db:
            aid=fixture['v1']['artifactId']; saved=db.execute('SELECT manifest_json FROM motion_artifacts WHERE id=?',(aid,)).fetchone()['manifest_json']
            malformed=json.loads(saved);malformed.pop('contentForm',None);malformed['files']=[None]
            db.execute('UPDATE motion_artifacts SET manifest_json=? WHERE id=?',(json.dumps(malformed),aid))
        assert {v['id'] for v in listing(status='motion')['items']}=={1,2}
        with get_db() as db:db.execute('UPDATE motion_artifacts SET manifest_json=? WHERE id=?',(saved,aid))
        creator=c.get('/api/creators/1/home');assert creator.status_code==200,creator.text
        parts=[p for g in creator.json()['groups'] for p in g['parts']]
        assert {p['id'] for p in parts if p['has_motion']}=={1,2,3}
        assert c.get('/api/videos?content_status=unknown').status_code==422
        # Current source changed, hidden, revoked: each invalidates DB-key without expiry.
        with get_db() as db:db.execute("UPDATE analyses SET content_markdown=content_markdown||'变更' WHERE id=1")
        assert {v['id'] for v in listing(status='motion')['items']}=={2,3}
        with get_db() as db:db.execute("UPDATE analyses SET publication_status='candidate' WHERE id=2")
        assert {v['id'] for v in listing(status='motion')['items']}=={3}
        with get_db() as db:db.execute("UPDATE analyses SET publication_status='published' WHERE id=2")
        # Missing scene is not a playable card, and restoration immediately recovers.
        path=Path(fixture['3d']['directory'])/'assets/maker/scene.js'; original=path.read_bytes();stat=path.stat()
        path.chmod(0o600);path.write_bytes(b'x'*len(original));os.utime(path,ns=(stat.st_atime_ns,stat.st_mtime_ns))
        assert {v['id'] for v in listing(status='motion')['items']}=={3}
        path.write_bytes(original)
        assert {v['id'] for v in listing(status='motion')['items']}=={2,3}
        # A newer broken current package must not revive the older good package.
        with get_db() as db:
            old=db.execute("SELECT * FROM motion_tasks WHERE video_id=2").fetchone(); artifact=db.execute("SELECT * FROM motion_artifacts WHERE task_id=?",(old['id'],)).fetchone()
            old.update(id='newer-task',artifact_id='newer-artifact',create_key='new-key',created_at=old['created_at']+100)
            db.execute('INSERT INTO motion_tasks('+','.join(old)+') VALUES('+','.join('?' for _ in old)+')',tuple(old.values()))
            manifest=json.loads(artifact['manifest_json']);manifest['contentForm']['slotsSha256']='0'*64
            shutil.copytree(Path(fixture['3d']['directory']),Path(fixture['3d']['directory']).parent/'newer-artifact')
            artifact.update(id='newer-artifact',task_id='newer-task',storage_key='newer-artifact',manifest_json=json.dumps(manifest))
            db.execute('INSERT INTO motion_artifacts('+','.join(artifact)+') VALUES('+','.join('?' for _ in artifact)+')',tuple(artifact.values()))
        assert {v['id'] for v in listing(status='motion')['items']}=={3}
        with get_db() as db:db.execute("UPDATE motion_artifacts SET status='withdrawn' WHERE id=?",(fixture['v1']['artifactId'],))
        assert listing(status='motion')['total']==0
        # Static registration is checked too, with unchanged historical on-disk contract.
        with get_db() as db:binding=tasks.freeze(db,4)['binding']
        store=static.data_root();store.mkdir(exist_ok=True); static.BINDINGS_PATH=store/'bindings.json';static.MANIFEST_PATH=store/'manifest-j28.json'
        entry={'videoId':4,**binding,'status':'published','playerPath':'/component-motion/player.html?article=4&embed=1'}
        (store/'bindings.json').write_text(json.dumps({'schema':'component-motion-bindings/v1','entries':[entry]}))
        framework=root/'framework';framework.mkdir()
        files={}
        for name in static.REQUIRED_SHARED | {'articles/4/index.html','articles/4/data.js','articles/4/scene.js'}:
            base=store if static.is_work(name) else framework;p=base/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('synthetic '+name)
            files[name]={'bytes':p.stat().st_size,'sha256':tasks.digest(p.read_text())}
        (store/'manifest-j28.json').write_text(json.dumps({'files':files}))
        inventory={name:rec for name,rec in files.items() if static.is_work(name)}
        for name in ('bindings.json','manifest-j28.json'):
            p=store/name;inventory[name]={'bytes':p.stat().st_size,'sha256':tasks.digest(p.read_text())}
        (store/'asset-inventory.json').write_text(json.dumps({'schema':'static-motion-assets/v1','files':inventory}))
        with patch.object(static,'asset_root',return_value=framework):
            assert {v['id'] for v in listing(status='motion')['items']}=={4}
            (store/'articles/4/scene.js').unlink()
            assert listing(status='motion')['total']==0
        static.BINDINGS_PATH.write_text('{"entries":null}')
        assert listing(status='motion')['total']==0
        print('library batch current/legacy/static/source/hidden/newest-broken/missing/recovery/facets/pagination/warm-zero-read PASS')
if __name__=='__main__':run()
