"""一期启动/清理对二期历史的保护；仅合成库，包含旧字段和真实外键。"""
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('case', ['restart', 'old-schema', 'delete', 'linked-analysis'])
def test_phase2_history_guard(case, tmp_path):
    env = dict(PATH=os.environ['PATH'], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               BLIH_DATA_DIR=str(tmp_path/'data'), PYTHONPATH=str(ROOT/'server'),
               BLIH_PUBLIC_ACCOUNTS_ENABLED='false', PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-B', __file__, case], env=env,
                            capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def run(case):
    import sqlite3
    import socket
    from app.core import database as d
    from app.core.config import DATA_DIR
    from unittest.mock import patch
    def forbidden(*a, **k): raise AssertionError('历史保护测试禁止外网')
    socket.socket.connect = forbidden
    DATA_DIR.mkdir(parents=True)
    if case == 'old-schema':
        with sqlite3.connect(d.DB_PATH) as c: c.executescript(d.SCHEMA)
    else: d.init_db()
    with sqlite3.connect(d.DB_PATH) as c:
        c.execute("INSERT INTO videos(id,bvid,page_number,url,title) VALUES(1,'BVHISTORY',1,'https://example.invalid','合成历史')")
        c.execute("INSERT INTO analyses(id,video_id,video_type,content_markdown) VALUES(1,1,'知识','一期专题')")
        c.execute("INSERT INTO summaries(id,video_id,summary_type,content_markdown) VALUES(1,1,'formal','一期梳理')")
        c.execute("INSERT INTO transcripts(video_id,content_text) VALUES(1,'字幕原字节')")
        c.execute("INSERT INTO artifacts(video_id,artifact_type,path,format) VALUES(1,'transcript','/synthetic/transcript','txt')")
        c.execute("INSERT INTO artifacts(video_id,artifact_type,path,format) VALUES(1,'summary','/synthetic/summary','html')")
        c.execute("INSERT INTO concepts(id,name) VALUES(1,' ＡＢＣ 历史概念 ')")
        c.execute("INSERT INTO concept_aliases(alias,canonical_id) VALUES('原别名',1)")
        c.execute("INSERT INTO issues(id,canonical_text) VALUES(1,'保留议题')")
        for i, origin in enumerate(('auto', 'auto_v2', 'manual'), 1):
            c.execute("""INSERT INTO knowledge_points(id,video_id,claim,point_type,origin,
                      card_kind,status,stance,source,publication_status,canonical_issue_id)
                      VALUES(?,1,'历史观点原文','事实',?,NULL,'',NULL,'历史来源','',1)""",(i,origin))
        c.execute("INSERT INTO knowledge_point_concepts(knowledge_point_id,concept_id) VALUES(1,1)")
        c.execute("INSERT INTO comparisons(id,type,source_point_ids,content_markdown) VALUES(1,'pk','[1,2]','历史碰撞原文')")
        if case == 'linked-analysis':
            c.execute('INSERT INTO knowledge_point_analysis_links(knowledge_point_id,analysis_id) VALUES(1,1)')
    tables = ('knowledge_points','knowledge_point_concepts','concepts','concept_aliases','issues','comparisons')
    if case != 'old-schema': tables += ('knowledge_point_analysis_links',)
    def snapshot():
        with sqlite3.connect(d.DB_PATH) as c:
            return {t: ([x[1] for x in c.execute(f'PRAGMA table_info({t})')],
                        sorted(c.execute(f'SELECT * FROM {t}').fetchall(), key=repr)) for t in tables}
    before = snapshot()
    def unchanged():
        with sqlite3.connect(d.DB_PATH) as c:
            for t,(cols,rows) in before.items():
                after=sorted(c.execute('SELECT '+','.join(cols)+' FROM '+t).fetchall(),key=repr)
                assert repr(after).encode()==repr(rows).encode(), f'{t} 历史行被改写'
    if case in ('restart','old-schema'):
        for _ in range(2): d.init_db(); unchanged()
        if case == 'old-schema':
            with sqlite3.connect(d.DB_PATH) as c:
                assert 'importance' in {r[1] for r in c.execute('PRAGMA table_info(knowledge_points)')}
    else:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.routes_admin import content
        app=FastAPI(); app.include_router(content.router,prefix='/api')
        with patch.object(content,'_require_admin',return_value={'id':1,'role':'admin'}), TestClient(app) as client:
            response=client.delete('/api/admin/videos/1/analysis-data')
        assert response.status_code == (409 if case=='linked-analysis' else 200), response.text
        unchanged()
        with sqlite3.connect(d.DB_PATH) as c:
            expected = 1 if case=='linked-analysis' else 0
            assert c.execute('SELECT COUNT(*) FROM analyses').fetchone()[0]==expected
            assert c.execute('SELECT COUNT(*) FROM summaries').fetchone()[0]==expected
            assert c.execute('SELECT content_text FROM transcripts').fetchone()[0]=='字幕原字节'
            assert c.execute("SELECT COUNT(*) FROM artifacts WHERE artifact_type='transcript'").fetchone()[0]==1
            assert not c.execute('PRAGMA foreign_key_check').fetchall()
    print(case, 'history bytes preserved')

if __name__=='__main__':run(sys.argv[1])
