"""M5: actual isolated export/transfer/read/weekly/restore, no production access."""
import os
from pathlib import Path
import subprocess
import sys
import pytest
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('case', ['chain', 'release', 'guards', 'idle_wal_snapshot'])
def test_m5_contract(case, tmp_path):
    env = {**os.environ, 'BILIUP_TEST_REPORT_DIR': str(tmp_path),
           'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(tmp_path)}
    p = subprocess.run([sys.executable, '-B', str(Path(__file__)), case],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stdout + p.stderr


def run(case):
    import hashlib, json, shutil, sqlite3, threading
    from unittest.mock import patch
    sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'scripts/sync'), str(ROOT/'tests/sync')]
    from fixture_base import Env, build_source, get_baseline, _http
    import mirrorlib as ml
    import restore_point, read_service, verify_static_migration
    base = Path(os.environ['BILIUP_TEST_REPORT_DIR'])
    record = lambda b: {'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()}
    if case == 'idle_wal_snapshot':
        src = base / 'app.db'
        with sqlite3.connect(src) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE test (id INTEGER PRIMARY KEY)')
            db.execute('INSERT INTO test VALUES (42)')
        db.close()
        assert not (base / 'app.db-wal').exists()

        connect = sqlite3.connect
        def sandbox_connect(path, *args, **kwargs):
            if str(path) in (src.as_uri() + '?mode=ro', f'file:{src}?mode=ro'):
                error = sqlite3.OperationalError('unable to open database file')
                error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
                raise error
            return connect(path, *args, **kwargs)

        with patch.object(ml.sqlite3, 'connect', side_effect=sandbox_connect):
            snap = ml.consistent_snapshot(base, base / 'snapshot', required=('app.db',))
        with connect(snap['app.db']['db']) as db:
            assert db.execute('SELECT id FROM test').fetchone() == (42,)
        db.close()
        assert not (base / 'app.db-wal').exists()

        copyfile = shutil.copyfile
        def interrupted(source, target):
            copyfile(source, target)
            (base / 'app.db-wal').touch()

        with (patch.object(ml.sqlite3, 'connect', side_effect=sandbox_connect),
              patch.object(ml.shutil, 'copyfile', side_effect=interrupted)):
            with pytest.raises(RuntimeError, match='快照期间'):
                ml.consistent_snapshot(base, base / 'interrupted', required=('app.db',))
        assert not (base / 'interrupted' / 'app.db').exists()
        return

    if case == 'release':
        import shared_build, release_assets
        web=base/'web'; web.mkdir()
        (web/'index.html').write_text('<html>ok</html>')
        for name in ('data/app.db', '.workbuddy/memory.txt', 'reports/qa.txt'):
            p=web/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('must not ship')
        assert [x['path'] for x in shared_build.source_entries(web) if x['type']=='file']==['index.html']
        scene=web/'public/component-motion/articles/69/scene.js'
        scene.parent.mkdir(parents=True);scene.write_text('artwork')
        try: shared_build.source_entries(web)
        except shared_build.BuildError: pass
        else: raise AssertionError('artwork accepted as build input')
        release=base/'release';release.mkdir();(release/'.workbuddy').mkdir()
        (release/'.workbuddy/memory').write_text('private memory')
        from types import SimpleNamespace
        args=SimpleNamespace(command='archive-release', release_dir=str(release),archive_root=str(base/'archive'), name='r',legacy_observed=False,split_path=[])
        with patch.object(release_assets,'verify_dist',return_value={}), patch.object(release_assets,'locked_restic',side_effect=AssertionError('must reject before restic')):
            try:release_assets.archive(args)
            except release_assets.BackupError as exc:assert '工具记忆' in str(exc)
            else:raise AssertionError('memory archived')
        deploy=(ROOT/'scripts/release_deploy.sh').read_text()
        assert '--exclude=/.workbuddy/' in deploy and '--exclude=/data/' in deploy and '--exclude=/web/public/component-motion/articles/' in deploy
        remote=(ROOT/'scripts/release_remote.sh').read_text()
        assert remote.index('verify_static_migration.py')<remote.index("gate_set true")
        for name,code in [('sync_vps.sh',2),('autosync_post_commit.sh',0)]:
            p=subprocess.run(['bash',str(ROOT/'scripts'/name)],capture_output=True,text=True)
            assert p.returncode==code and ('停用' in p.stderr or '禁用' in p.stderr)
        return
    env=Env(base/'flow')
    build_source(env.source,motions=[{'id':'dynamic','key':'k','files':{'index.html':b'<html>scene</html>','scene.js':b'window.scene=true'}}])
    static=env.source/'motion/static';static.mkdir(parents=True)
    bl=get_baseline()
    con=sqlite3.connect(env.source/'app.db');binding=bl.freeze_binding(con,100);con.close()
    entry={**binding,'videoId':100,'status':'published','playerPath':'/component-motion/player.html?article=100&embed=1'}
    files={}
    for name,raw in {'articles/100/index.html':b'<html>static scene</html>','articles/100/data.js':b'window.steps=[]','articles/100/scene.js':b'window.scene=true'}.items():
        p=static/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw);files[name]=record(raw)
    framework=ROOT/'web/public/component-motion'
    for name in bl.static.REQUIRED_SHARED:
        files[name]=record((framework/name).read_bytes())
    # The migration snapshot intentionally preserves its old common player too.
    (static/'player.html').write_bytes((framework/'player.html').read_bytes())
    (static/'bindings.json').write_text(json.dumps({'schema':'component-motion-bindings/v1','entries':[entry]}))
    (static/'manifest-j28.json').write_text(json.dumps({'files':files}))
    inventory={'schema':'static-motion-assets/v1','files':{p.relative_to(static).as_posix():record(p.read_bytes()) for p in static.rglob('*') if p.is_file()}}
    (static/'asset-inventory.json').write_text(json.dumps(inventory))
    assert verify_static_migration.verify(static)['status']=='verified'
    assert 'server/app/services/static_motion_registry.py' in bl.sourceHashes
    env.refresh();env.sync()
    gen=ml.current_generation(env.root/'mirror')
    if case=='guards':
        original=(static/'articles/100/scene.js').read_bytes()
        for bad in ('missing','tampered','symlink','inventory'):
            p=static/'articles/100/scene.js'
            if p.exists() or p.is_symlink():p.unlink()
            if bad=='tampered':p.write_bytes(b'bad')
            elif bad=='symlink':p.symlink_to(static/'player.html')
            elif bad=='inventory':p.write_bytes(original);(static/'asset-inventory.json').write_text('[]')
            try:verify_static_migration.verify(static)
            except (ValueError,OSError):pass
            else:raise AssertionError(bad)
            try:
                env.refresh();env.sync()
            except (ValueError,RuntimeError):pass
            else:raise AssertionError('bad static published: '+bad)
            assert ml.current_generation(env.root/'mirror')==gen
            if p.exists() or p.is_symlink():p.unlink()
            p.write_bytes(original);(static/'asset-inventory.json').write_text(json.dumps(inventory))
        env.refresh();env.sync()
        env.weekly('2026-W48')
        point=env.root/'weekly/2026-W48'
        target=base/'restore-denied'
        try:restore_point.restore(point,target,allowed_roots=[base])
        except RuntimeError:pass
        else:raise AssertionError('unregistered mount accepted')
        assert not target.exists()
        p=point/'llm_calls.db';p.write_bytes(b'broken')
        try:restore_point.restore(point,target,allowed_roots=[base],allow_unverified_mount=True)
        except ValueError:pass
        else:raise AssertionError('corrupt restore accepted')
        assert not target.exists()
        return
    _,tr=env.refresh();assert tr['bytesRead']==0,tr
    assert env.sync()['result']=='nochange'
    for week in range(43,49):assert env.weekly(f'2026-W{week}')['result']=='created'
    assert sorted(p.name for p in (env.root/'weekly').iterdir() if p.is_dir() and not p.name.startswith('.'))==[f'2026-W{i}' for i in range(44,49)]
    assert env.weekly('2026-W48')['result']=='existing'
    point=env.root/'weekly/2026-W48';target=base/'restored'
    restored=restore_point.restore(point,target,allowed_roots=[base],allow_unverified_mount=True)
    assert restored['verification']['ok']
    assert all(record(p.read_bytes())==record((target/p.relative_to(point)).read_bytes()) for p in point.rglob('*') if p.is_file())
    for db in ('app.db','llm_calls.db'):
        c=sqlite3.connect(f'file:{target/db}?mode=ro',uri=True);assert c.execute('pragma integrity_check').fetchone()[0]=='ok';c.close()
    try:restore_point.restore(point,target,allowed_roots=[base],allow_unverified_mount=True)
    except ValueError:pass
    else:raise AssertionError('overwrote existing restore')
    server,reader=read_service.make_server(env.root,repo_root=ROOT)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    port=server.server_address[1]
    try:
        code,body,_=_http(port,'/api/videos/100/static-motions');assert code==200 and json.loads(body)['availability']=='ready',body
        for url in ['/component-motion/player.html?article=100&embed=1','/component-motion/articles/100/scene.js','/api/motion-player/dynamic','/api/motion-assets/dynamic/index.html']:
            code,body,headers=_http(port,url);assert code==200,(url,body)
            assert headers.get('Content-Security-Policy'),url
        for url in ['/component-motion/asset-inventory.json','/component-motion/bindings.json','/component-motion/articles/999/scene.js','/files/app.db']:
            assert _http(port,url)[0]==404,url
        assert _http(port,'/api/videos',method='POST')[0]==405
    finally:
        server.shutdown();server.server_close();thread.join();reader.stop()
    print('M5 static + dynamic + dual DB export/zero-transfer/5-week/independent restore/read-only HTTP passed')

if __name__=='__main__':run(sys.argv[1])
