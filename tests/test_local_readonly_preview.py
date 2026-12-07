"""真实 HTTP 启停；只用合成输入，原库/资产保持字节，写请求与外部写入被拒。"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
import io

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/'scripts/local_readonly_preview.py'

def test_preview_snapshot_and_guards(tmp_path):
    spec=importlib.util.spec_from_file_location('preview',SCRIPT)
    preview=importlib.util.module_from_spec(spec);spec.loader.exec_module(preview)
    src=tmp_path/'source.db'
    with sqlite3.connect(src) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE evidence(value TEXT)')
        db.execute("INSERT INTO evidence VALUES('committed-wal')");db.commit()
        preview.snapshot_database(src,tmp_path/'copy.db')
        with sqlite3.connect(tmp_path/'copy.db') as copy:
            assert copy.execute('SELECT value FROM evidence').fetchone()==('committed-wal',)
    scratch=tmp_path/'scratch';scratch.mkdir()
    external=tmp_path/'external';external.mkdir();(external/'sentinel').write_text('do not change')
    code='''import importlib.util,sys,sqlite3,socket
from pathlib import Path
spec=importlib.util.spec_from_file_location('p',sys.argv[1]);p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
s=Path(sys.argv[2]);e=Path(sys.argv[3]);(s/'assets').symlink_to(e,target_is_directory=True)
p.install_readonly_guard(s)
for fn in (lambda:(s/'assets/sentinel').write_text('bad'), lambda:sqlite3.connect(e/'bad.db'),lambda:socket.create_connection(('1.1.1.1',80))):
 try:fn()
 except PermissionError:pass
 else:raise AssertionError('not rejected')
(s/'ok').write_text('allowed');(s/'assets').unlink()
'''
    run=subprocess.run([sys.executable,'-B','-c',code,str(SCRIPT),str(scratch),str(external)],capture_output=True,text=True)
    assert run.returncode==0,run.stderr
    assert (external/'sentinel').read_text()=='do not change'
    assert not (external/'bad.db').exists()



def test_preview_cold_wal_no_source_sidecars_and_race_rejection(tmp_path, monkeypatch):
    spec=importlib.util.spec_from_file_location('preview_cold',SCRIPT)
    preview=importlib.util.module_from_spec(spec);spec.loader.exec_module(preview)
    source_dir=tmp_path/'source';source_dir.mkdir();src=source_dir/'app.db'
    with sqlite3.connect(src) as db:
        db.execute('PRAGMA journal_mode=WAL');db.execute('CREATE TABLE evidence(value TEXT)');db.commit()
    db.close()
    assert not (source_dir/'app.db-wal').exists()
    before={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source_dir.iterdir()}
    preview.snapshot_database(src,tmp_path/'cold-copy.db')
    assert {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in source_dir.iterdir()}==before
    # 源主库复制完、跨文件复核之前出现 WAL，必须拒绝并保持目标不存在。
    original=Path.open
    class RacingReader:
        def __init__(self, stream):self.stream=stream
        def __enter__(self):return self.stream
        def __exit__(self,*args):
            self.stream.close()
            (source_dir/'app.db-wal').write_bytes(b'concurrent writer')
    def race(path,*args,**kwargs):
        stream=original(path,*args,**kwargs)
        return RacingReader(stream) if path==src and args==('rb',) else stream
    monkeypatch.setattr(Path,'open',race)
    import pytest
    with pytest.raises(RuntimeError,match='变化'):
        preview.snapshot_database(src,tmp_path/'raced.db')
    assert not (tmp_path/'raced.db').exists()
    assert not list(tmp_path.glob('.sqlite-read-copy-*'))


def test_preview_real_http_lifecycle(tmp_path):
    # Root core runs after build, but don't require frontend compilation just for isolated test.
    if not (ROOT/'web/dist/index.html').is_file():
        import pytest
        pytest.skip('先构建 web/dist 后执行 HTTP 生命周期检查')
    data=tmp_path/'data';data.mkdir()
    db=data/'app.db'
    with sqlite3.connect(db) as conn:conn.execute('CREATE TABLE preview_evidence(value TEXT)');conn.execute("INSERT INTO preview_evidence VALUES('original')")
    conn.close()
    (data/'motion/static').mkdir(parents=True);(data/'motion/static/evidence.txt').write_text('asset unchanged')
    before=hashlib.sha256(db.read_bytes()).hexdigest()
    existing=set((ROOT/'data/reports').glob('.readonly-preview-*'))
    log=tmp_path/'preview.log'
    env={'PATH':os.environ['PATH'],'HOME':str(tmp_path),'PYTHONDONTWRITEBYTECODE':'1'}
    with log.open('w') as stream:
        proc=subprocess.Popen([sys.executable,'-B',str(SCRIPT),'--port','0','--data-dir',str(data)],env=env,cwd=ROOT,stdout=stream,stderr=stream)
        try:
            url=None
            for _ in range(150):
                text=log.read_text()
                for line in text.splitlines():
                    if line.startswith('只读终验：'):url=line.split('：',1)[1].removesuffix('/library')
                if url:break
                assert proc.poll() is None,text
                time.sleep(.1)
            assert url,log.read_text()
            def get(path,method='GET'):
                request=urllib.request.Request(url+path,method=method)
                try:
                    with urllib.request.urlopen(request,timeout=10) as response:return response.status,response.read()
                except urllib.error.HTTPError as e:return e.code,e.read()
            # Wait for listener to start accepting after banner.
            assert get('/api/health')[0]==200
            assert get('/library')[0]==200
            assert get('/api/jobs','POST')[0]==405
            assert get('/api/admin/users')[0]==403
            status,body=get('/api/extension/download');assert status==200
            with zipfile.ZipFile(io.BytesIO(body)) as z:assert json.loads(z.read('manifest.json'))['version']==json.loads((ROOT/'extension/manifest.json').read_text())['version']
        finally:
            proc.send_signal(signal.SIGINT);proc.wait(timeout=15)
    assert proc.returncode == 0,log.read_text()
    assert 'Traceback' not in log.read_text()
    assert '隔离副本已清理' in log.read_text()
    assert set((ROOT/'data/reports').glob('.readonly-preview-*'))==existing
    assert hashlib.sha256(db.read_bytes()).hexdigest()==before
    assert (data/'motion/static/evidence.txt').read_text()=='asset unchanged'
