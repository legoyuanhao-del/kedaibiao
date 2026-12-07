"""Local-only detail and private-list contracts, including the paragraph generation endpoint."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = (
    'comparisons', 'concept_aliases', 'concepts', 'issues',
    'knowledge_point_analysis_links', 'knowledge_point_concepts', 'knowledge_point_deletions',
    'knowledge_point_embeddings', 'knowledge_point_review_batches', 'knowledge_points',
    'knowledge_points_fts', 'knowledge_points_fts_config', 'knowledge_points_fts_content',
    'knowledge_points_fts_data', 'knowledge_points_fts_docsize', 'knowledge_points_fts_idx',
    'prompt_results', 'prompts', 'result_likes', 'sessions', 'user_skeletons',
)


def test_safety_refusal_detail_private_list_and_paragraph_recovery(tmp_path):
    env = dict(PATH=os.environ['PATH'], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               PYTHONPATH=str(ROOT/'server'), BLIH_DATA_DIR=str(tmp_path/'data'),
               BLIH_PUBLIC_ACCOUNTS_ENABLED='false', BLIH_TRUSTED_PROXY_PROOF='synthetic-proof')
    p = subprocess.run([sys.executable, '-B', __file__], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stdout + p.stderr


def fingerprints(db):
    import hashlib
    import json

    def digest(value):
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                         default=lambda value: {'blob': bytes(value).hex()}).encode()
        return hashlib.sha256(raw).hexdigest()

    schema = list(db.execute('SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name'))
    return {
        'tables': sum((row['type'] if isinstance(row, dict) else row[0]) == 'table' for row in schema),
        'schema': digest(schema),
        'protected': {table: digest(sorted(digest(row) for row in db.execute(f'SELECT * FROM "{table}"')))
                      for table in PROTECTED},
    }


def run():
    import json
    import socket
    from types import SimpleNamespace
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app.core.database import get_db
    from app.main import create_app
    from app.services import admin_auth, library, llm, paragraph_summary, safety_refusal

    def refuse_network(*args, **kwargs):
        raise AssertionError('测试禁止外网')
    socket.socket.connect = refuse_network
    with TestClient(create_app()) as client:
        key = 'BV1gXpZeAEDH_p1'
        video = '/api/videos/' + key
        with get_db() as db:
            db.execute("INSERT INTO videos(id,bvid,page_number,url,title,duration) VALUES(508,'BV1gXpZeAEDH',1,'https://test.invalid','合成审核视频',60)")
            db.execute("INSERT INTO transcripts(video_id,content_text) VALUES(508,'这是足够的合成字幕，用于章节回归。')")
            db.execute("INSERT INTO users(id,username,role) VALUES(9951,'refusal_admin','admin'),(9952,'refusal_reader','user')")
            db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('synthetic-private',9951,'stable-private-ip',1)")
            db.execute("INSERT INTO concepts(id,name) VALUES(1,'旧概念原字节')")
            account_token = 'a'*64
            db.execute("INSERT INTO sessions(token,user_id) VALUES(?,9952)", (account_token,))
            before = fingerprints(db)
        token, _ = admin_auth.issue(9951)
        headers = {'Authorization':'Bearer '+token, 'X-BLIH-Proxy-Proof':'synthetic-proof', 'X-BLIH-Verified-Source':'synthetic-private'}
        admin = '/api/admin/safety-refusals'
        for rejected in ({}, {'Authorization':'Bearer '+token}, {**headers,'Authorization':'Bearer '+account_token},
                         {**headers,'X-BLIH-Verified-Source':'outside'}):
            assert client.get(admin, headers=rejected).status_code in (401,403)
        assert client.get(admin, headers=headers).json() == {'items': []}

        first = llm.LLMSafetyEmpty('secret vendor detail', provider='mimo', model='mimo-v2.6-flash')
        with patch.object(paragraph_summary, 'chat_completion', side_effect=first) as calls:
            failed = client.post(video+'/paragraph-summary', headers=headers)
        assert calls.call_count == 1
        assert failed.status_code == 502 and failed.json()['detail']['code'] == 'safety_refusal', failed.text
        safety_refusal.record(508, 'paragraph', first)
        safety_refusal.record(508, 'formal_summary', llm.LLMSafetyEmpty(
            'secret vendor detail', provider='deepseek', model='tp-secret-test',
        ))
        safety_refusal.record(508, 'analysis', first)
        rows = client.get(admin, headers=headers).json()['items']
        assert len(rows) == 3 and [r['updated_at'] for r in rows] == sorted([r['updated_at'] for r in rows], reverse=True)
        assert all((r['video_id'],r['bvid'],r['page_number'],r['title']) == (508,'BV1gXpZeAEDH',1,'合成审核视频') for r in rows)
        assert next(r for r in rows if r['target_type']=='formal_summary')['model'] is None
        detail = client.get(video).json()['safety_refusals']
        assert set(detail)==set(safety_refusal.STAGES)
        assert all(set(r)=={'stage','reason','updated_at'} for r in detail.values())
        assert client.get('/api/videos/by-bvid/BV1gXpZeAEDH/detail?p=1').json()['safety_refusals'] == detail

        with get_db() as db:
            slot = db.execute("SELECT id,payload_json,reason FROM admin_review_items WHERE video_id=508 AND target_type='paragraph'").fetchone()
            assert 'secret' not in str(slot)
            assert set(json.loads(slot['payload_json'])) == {'provider','model','stage','updated_at'}
            # A private draft cannot mask a public refusal.
            db.execute("INSERT INTO summaries(video_id,summary_type,is_official,publication_status,content_markdown) VALUES(508,'formal',0,'candidate','私有候选')")
        assert client.post(f"/api/admin/review-items/{slot['id']}/resolve", headers=headers).status_code == 409
        assert client.get(video).json()['safety_refusals']['formal_summary']
        library.save_summary(508,'quick','mimo','mimo-v2.6-flash','仅有概要，缺少可跳转章节')
        assert client.get(video).json()['safety_refusals']['paragraph']
        outline = '## 概要\n这是本视频的总览。\n\n## 章节\n### 00:00 开场\n- 00:00 内容梳理'
        with patch.object(paragraph_summary, 'chat_completion', return_value=(outline, SimpleNamespace(name='deepseek',model='deepseek-flash'))):
            success = client.post(video+'/paragraph-summary', headers=headers)
        assert success.status_code == 200 and success.json()['status'] == 'generated', success.text
        assert 'paragraph' not in client.get(video).json()['safety_refusals']
        assert client.get(admin+'?status=resolved', headers=headers).json()['items'][0]['target_type']=='paragraph'
        # A published work wins even when a pending row outlives a legacy writer.
        with get_db() as db:
            db.execute("""INSERT INTO summaries(video_id,summary_type,is_official,publication_status,content_markdown)
                          VALUES(508,'formal',1,'published','已发布的全文')""")
        assert set(client.get(video).json()['safety_refusals']) == {'analysis'}
        assert [row['target_type'] for row in client.get(admin, headers=headers).json()['items']] == ['analysis']
        with get_db() as db:
            assert db.execute("SELECT COUNT(*) n FROM admin_review_items WHERE kind='safety_refusal' AND target_type='paragraph' AND target_id=508").fetchone()['n'] == 1
            assert fingerprints(db) == before


if __name__ == '__main__':
    run()
