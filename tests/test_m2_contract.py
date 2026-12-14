"""M2 契约：隔离真实 SQLite、应用读取及任务发布，禁止真实模型请求。"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('case', ['authority', 'pipeline', 'typed_at_l1', 'typed_at_l1_without_summary', 'visibility', 'http', 'alternate_headings', 'artifact_long_title', 'withdrawn_formal_slot', 'domain_limited_classification'])
def test_m2_contract(case, tmp_path):
    env = dict(PATH=os.environ['PATH'], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               BLIH_DATA_DIR=str(tmp_path / 'data'), PYTHONPATH=str(ROOT / 'server'),
               BLIH_PUBLIC_ACCOUNTS_ENABLED='true', PYTHONDONTWRITEBYTECODE='1',
               BLIH_PHASE1_PRICES_JSON='{"pricing_version":"M2-TEST","A":3,"B":7,"MOTION":11,"non_knowledge":0}')
    result = subprocess.run([sys.executable, '-B', __file__, case], env=env,
                            cwd=ROOT, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def run(case):
    import asyncio
    import json
    import socket
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from fastapi import HTTPException
    from app.core.database import init_db, get_db
    from app.services import jobs, classification_v2 as cv, taxonomy
    from app.services.article_format import readable_char_count
    from app.api import shared
    from app.api.routes_analysis import analysis as a

    def forbidden(*args, **kwargs):
        raise AssertionError('M2 合成验收禁止外网与真实模型')
    socket.socket.connect = forbidden
    shared.chat_completion = forbidden
    a.chat_completion = forbidden
    init_db(); jobs.ensure_jobs_columns()
    with get_db() as db:
        uid = db.execute("INSERT INTO users(email,username,email_verified,credits,role) VALUES('m2@test.invalid','m2_user',1,1000,'admin')").lastrowid
        user = db.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        version = db.execute("INSERT INTO taxonomy_versions(version,status) VALUES('M2测试','published')").lastrowid
        root = db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth,content_status) VALUES(?,'m2-root','测试学科','m2-root',1,'active')", (version,)).lastrowid
        node = db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,parent_id,depth,content_status) VALUES(?,'m2-cluster','测试内容簇','m2-cluster',?,2,'active')", (version,root)).lastrowid
        db.execute("INSERT INTO analysis_types(type_id,name_zh,scope,version) VALUES('m2-type','测试类型','general','m2')")
    shared._set_request_user(user)
    serial = 0
    def video(bv=None, page=1, text='这是经过确认的字幕正文。'*70):
        nonlocal serial
        serial += 1
        with get_db() as db:
            vid = db.execute("INSERT INTO videos(bvid,page_number,url,title,duration) VALUES(?,?,'https://example.invalid',?,60)", (bv or f'BVM2{serial:08d}',page,f'M2标题{serial}')).lastrowid
            if text is not None:
                db.execute('INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)',(vid,text,json.dumps([{'from':0,'to':60,'content':text}],ensure_ascii=False)))
            return vid
    def summary(vid, typ='formal', status='published', text='完整全文梳理', job=None):
        with get_db() as db:
            return db.execute('INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,publication_status,source_job_id) VALUES(?,?,?,?,?,?)',(vid,typ,text,int(status=='published'),status,job)).lastrowid
    def classify(vid, status='knowledge', n=node):
        with get_db() as db:
            return cv.set_classification(db,vid,status,n if status=='knowledge' else None,'m2-type' if status=='knowledge' else None,'manual_correction')
    def legacy(vid):
        with get_db() as db: db.execute("UPDATE videos SET sub_category='非知识类',sub_category_status='not_recommended',sub_category_status_reason='历史残留' WHERE id=?",(vid,))
    if case == 'artifact_long_title':
        from app.services import library

        vid = video('BVM2LONG0001', page=7)
        title = '投资测试🎬' + '极长中文视频标题' * 26
        with get_db() as db:
            db.execute('UPDATE videos SET title=? WHERE id=?', (title, vid))
        exports = library.write_html_artifact(vid, 'formal_summary', '正文', title=title)
        html = Path(exports['html'])
        assert html.name.endswith('_BVM2LONG0001_p7_formal_summary.html'), html.name
        assert len(html.name.split('_BVM2LONG0001', 1)[0].encode('utf-8')) <= 120
        assert title in html.read_text()
        subtitles = library.export_transcript_files(vid)
        for path in subtitles.values():
            assert '_BVM2LONG0001_p7_transcript.' in Path(path).name
        assert library.export_markdown(vid).name.endswith('_BVM2LONG0001_p7_video_note.md')
        with get_db() as db:
            db.execute('UPDATE videos SET title=? WHERE id=?', ('投资.测试', vid))
        exports = library.write_html_artifact(vid, 'formal_summary', '正文', title='投资.测试')
        assert Path(exports['html']).name == '投资.测试_BVM2LONG0001_p7_formal_summary.html'
    elif case == 'withdrawn_formal_slot':
        from app.services import library

        vid = video()
        old = summary(vid, status='withdrawn', text='历史撤回原文', job='old')
        with get_db() as db:
            db.execute('UPDATE summaries SET is_official=1 WHERE id=?', (old,))
        with patch.object(library, '_job_publication_state', return_value=('candidate-job', 'candidate')):
            assert library.save_summary_if_absent(vid, 'formal', 'test', 'test', '新正文')
            assert not library.save_summary_if_absent(vid, 'formal', 'test', 'test', '同任务重复写入')
        assert not shared._latest_summary(vid, 'formal')
        with get_db() as db:
            jobs._publish_job_publications_in_db(db, 'candidate-job')
            previous = db.execute('SELECT * FROM summaries WHERE id=?', (old,)).fetchone()
            assert previous['content_markdown'] == '历史撤回原文'
            assert previous['source_job_id'] == 'old' and previous['publication_status'] == 'withdrawn'
            assert previous['is_official'] == 0
        current = shared._latest_summary(vid, 'formal')
        assert current['content_markdown'] == '新正文'
        assert not library.save_summary_if_absent(vid, 'formal', 'test', 'test', '不得覆盖')
        assert shared._latest_summary(vid, 'formal')['id'] == current['id']
        direct = video()
        old_direct = summary(direct, status='withdrawn')
        with get_db() as db:
            db.execute('UPDATE summaries SET is_official=1 WHERE id=?', (old_direct,))
        newid = library.save_summary(direct, 'formal', 'test', 'test', '直接生成的新正文')
        assert shared._latest_summary(direct, 'formal')['id'] == newid
    elif case == 'domain_limited_classification':
        from app.services import classifier_v2

        data = dict(knowledge_status='knowledge', node_id=None, analysis_type_id='portfolio_review',
                    content_features=['causal_chain'], confidence=0.92, reason='多个标的逐一复盘',
                    taxonomy_gap=None, type_gap=None)
        with get_db() as db:
            db.execute("UPDATE taxonomy_nodes SET name='金融学' WHERE id=?", (root,))
            db.execute("""INSERT OR REPLACE INTO analysis_types
                          (type_id,name_zh,scope,limited_domain,version)
                          VALUES('portfolio_review','投资组合复盘','domain_limited','金融学','m2')""")
            result = classifier_v2.validate_stage1_result(db, data)
            assert result['ok'] and result['cleaned']['node_id'] == root, result
            assert 'node_id_from_limited_domain' in result['warnings']
            assert not classifier_v2.validate_classifier_result(db, data)['ok']
            assert not classifier_v2.validate_stage1_result(db, {**data, 'analysis_type_id': 'm2-type'})['ok']
            assert not classifier_v2.validate_stage1_result(db, {**data, 'node_id': node})['ok']
            assert not classifier_v2.validate_stage1_result(db, {**data, 'taxonomy_gap': {'reason': '有缺口'}})['ok']
            assert classifier_v2.validate_stage1_result(db, {**data, 'node_id': root})['warnings'] == []
            db.execute("UPDATE analysis_types SET status='retired' WHERE type_id='portfolio_review'")
            assert not classifier_v2.validate_stage1_result(db, data)['ok']
    elif case == 'alternate_headings':
        from app.services import official_prompt

        metadata = {'title': '视频原题'}
        provider = SimpleNamespace(name='m2-synthetic', model='m2-synthetic')
        body = '## 章节\n\n```text\n# 围栏内的原文\n```\n\n' + '视频正文。' * 30
        headed = '# 模型改写的总标题\n\n' + body
        vid = video()
        with patch.object(shared, 'chat_completion', new=AsyncMock(return_value=(headed, provider))):
            asyncio.run(shared._generate_formal_summary(vid, metadata, '测试字幕。' * 100))
        with get_db() as db:
            stored = db.execute('SELECT content_markdown FROM summaries WHERE video_id=?', (vid,)).fetchone()
            assert stored['content_markdown'] == body

        design = json.dumps({'name': '测试专题', 'prompt': '使用二级章节梳理原文。' * 14})
        with patch.object(official_prompt, 'chat_completion', side_effect=[(design, provider), (headed, provider)]):
            generated = asyncio.run(official_prompt.generate_official_prompt_and_analysis(metadata, '测试字幕'))
        assert generated['analysis'] == body
    elif case == 'authority':
        vid=video(); summary(vid); classify(vid); legacy(vid)
        with get_db() as db:
            assert not shared._is_non_knowledge_video(vid,db=db), '新 knowledge 被旧非知识盖掉'
            assert not db.execute(f'SELECT {shared._non_knowledge_condition("v")} AS no FROM videos v WHERE id=?',(vid,)).fetchone()['no']
            assert a._assert_analysis_generation_gate(db,vid,require_formal=True)['id']==vid
        assert not shared.is_row_non_knowledge({'sub_category':'非知识类','sub_category_status':'not_recommended','classification':{'knowledge_status':'knowledge'}})
        assert a._chain_db_snapshot(vid)['steps']['classification']['status']=='completed'
        classify(vid, n=root)
        assert a._chain_db_snapshot(vid)['steps']['classification']['status']=='pending', '一级不能冒分类完成'
        assert not a._standard_segment_is_complete(vid)
        with get_db() as db:
            row=db.execute('SELECT sub_category,sub_category_status,sub_category_status_reason FROM videos WHERE id=?',(vid,)).fetchone()
            assert all(v is None for v in row.values()), row
        from app.services import classifier_v2
        with get_db() as db:
            empty_node=db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth,content_status) VALUES(?,'empty','空学科','empty',1,'active')",(version,)).lastrowid
            candidates=classifier_v2._serialize_level1(db)[1]
            assert empty_node in {n['node_id'] for n in candidates}
            assert empty_node not in taxonomy.visible_node_ids(db,shared._visible_video_condition('v'))
        deadvideo=video(); classify(deadvideo)
        old=video(); legacy(old)
        assert shared._is_non_knowledge_video(old)
        classify(old,'unclassified')
        assert not shared._is_non_knowledge_video(old)
        with get_db() as db:
            db.execute("UPDATE taxonomy_nodes SET content_status='inactive' WHERE id=?",(node,))
            try: cv.set_classification(db,vid,'knowledge',node,'m2-type','manual_correction'); raise AssertionError('失效节点必须拒绝')
            except ValueError: pass
            assert node not in taxonomy.visible_node_ids(db,shared._visible_video_condition('v'))
            assert node not in {n['node_id'] for n in classifier_v2._serialize_subtree(db,root)}
            assert cv.completion_state(db,cv.get_current(db,deadvideo))=='invalid'
            invalid=classifier_v2.validate_stage2_result(db,{'chosen_node_id':node},[node])
            assert invalid['chosen_node_id'] is None
        from app.api.routes_knowledge import knowledge_video_classification
        assert knowledge_video_classification(str(vid))['completion_status']=='pending'
        print('authority passed')
    elif case in ('typed_at_l1', 'typed_at_l1_without_summary'):
        vid = video()
        has_summary = case == 'typed_at_l1'
        if has_summary:
            summary(vid)
        classification_id = classify(vid, n=root)
        with get_db() as db:
            assert a._assert_analysis_generation_gate(db, vid, require_knowledge=True)
            db.execute("UPDATE analysis_types SET status='retired' WHERE type_id='m2-type'")
            assert not cv.ready_for_typed_analysis(db, cv.get_current(db, vid))
            db.execute("UPDATE analysis_types SET status='active' WHERE type_id='m2-type'")
            db.execute("UPDATE taxonomy_nodes SET content_status='inactive' WHERE id=?", (root,))
            assert not cv.ready_for_typed_analysis(db, cv.get_current(db, vid))
            db.execute("UPDATE taxonomy_nodes SET content_status='active' WHERE id=?", (root,))
        for status in ('non_knowledge', 'unclassified'):
            other = video()
            summary(other)
            classify(other, status)
            with get_db() as db:
                try:
                    a._assert_analysis_generation_gate(db, other, require_formal=True, require_knowledge=True)
                    raise AssertionError('未归类及非知识视频不能进入专题')
                except HTTPException as exc:
                    assert exc.status_code == 409

        quote = a.get_analysis_chain_quote(str(vid), 'typed')
        assert quote['missing'] == (['B'] if has_summary else ['A', 'B'])
        assert quote['required_credits'] == (7 if has_summary else 10)
        assert 'A' in a.get_analysis_chain_quote(str(vid), 'standardize')['missing']
        job_id = a.start_typed_analysis_chain(str(vid), payload={'quote_key': quote['quote_key']})['job_id']
        provider = SimpleNamespace(name='fixture', model='fixture')
        output = (
            '## 一、观察\n\n这是经过确认的字幕正文，讲者说明了关键原因。\n'
            '<<<CORRECTION_NOTES>>>\n'
            '[{"kind":"uncertain","original":"字幕正文","explanation":"统计周期缺失。"}]'
        )
        async def formal_summary(video_id, metadata, transcript, job_id, **kwargs):
            assert not has_summary
            summary(video_id, status='candidate', job=job_id)
            return {'formal_summary': {'content': '完整全文梳理'}, 'knowledge_points': {'count': 0}}

        with (
            patch.object(shared, '_generate_formal_summary_with_fields', new=formal_summary),
            patch.object(a, '_maybe_classify_v2', side_effect=AssertionError('已有一级不得重分类')) as classifier,
            patch.object(shared, 'chat_completion', new=AsyncMock(return_value=(output, provider))),
            patch.object(shared, 'planned_provider', return_value=('fixture', 'fixture')),
            patch.object(shared, '_check_and_supplement', return_value=('', {'supplemented': False})),
            patch.object(shared.prompt_composer, 'compose_typed_writing', return_value={
                'analysis_type_id': 'm2-type', 'analysis_type_name': '测试类型',
                'final_prompt': 'fixture', 'final_hash': 'fixture', 'composition_id': None,
            }),
            patch.object(shared.prompt_composer, 'compose_staged_structuring_passes', return_value={
                key: [] for key in ('relation_batches', 'semantic_batches', 'relation_candidates', 'semantic_candidates')
            }),
        ):
            assert jobs.claim_next_jobs('m2-worker', 1)
            jobs.execute_job(job_id, worker_id='m2-worker')
            classifier.assert_not_called()
        shared._set_request_user(user)
        job = jobs.get_job(job_id)
        assert job['status'] == 'succeeded', job
        snapshot = a.get_analysis_chain_status(str(vid))
        assert snapshot['overall_status'] == 'completed', snapshot
        assert snapshot['steps']['classification']['status'] == 'pending'
        with get_db() as db:
            assert cv.get_current(db, vid)['id'] == classification_id
            expected_holds = {'B': 'settled'} if has_summary else {'A': 'released', 'B': 'settled'}
            holds = db.execute('SELECT segment,status FROM ledger_holds WHERE job_id=?', (job_id,)).fetchall()
            assert {hold['segment']: hold['status'] for hold in holds} == expected_holds
            assert db.execute("SELECT is_official FROM summaries WHERE video_id=? AND publication_status='published'", (vid,)).fetchone()['is_official']
            result = db.execute(
                "SELECT * FROM analyses WHERE video_id=? AND is_official=1 AND publication_status='published' AND version_status='current'",
                (vid,),
            ).fetchone()
            assert result and '<<<CORRECTION_NOTES>>>' not in result['content_markdown']
            assert json.loads(result['content_json'])['structure']['correction_notes'][0]['original'] == '字幕正文'
        assert a.get_analysis_chain_quote(str(vid), 'typed')['existing']
    elif case == 'pipeline':
        calls=[]
        mode={'kind':'good'}
        provider=SimpleNamespace(name='m2-synthetic', model='m2-synthetic')
        async def model(prompt, **kwargs):
            calls.append((kwargs.get('task'),prompt))
            if mode['kind']=='exception': raise RuntimeError('synthetic model unavailable')
            if prompt=='M2-STAGE1':
                status='non_knowledge' if mode['kind']=='non' else ('drift' if mode['kind']=='bad-status' else 'knowledge')
                return json.dumps(dict(knowledge_status=status,node_id=root if status=='knowledge' else None,
                    analysis_type_id='m2-type' if status=='knowledge' else None,content_features=[],confidence=.99,
                    reason='合成判定',taxonomy_gap=None,type_gap=None)),provider
            if prompt=='M2-STAGE2':
                if mode['kind']=='bad-stage2': return 'this is not classification JSON',provider
                if mode['kind']=='pending': return json.dumps(dict(chosen_node_id=None,gap={'name':'新内容簇','reason':'现有簇不合适'},reason='待细分',confidence=.9)),provider
                return json.dumps(dict(chosen_node_id=node, gap=None, reason='合成内容簇',confidence=.98)),provider
            if mode['kind']=='empty': return '',provider
            if mode['kind']=='too-long': return '超过字幕长度。'*300,provider
            if 'Pass2' in prompt:
                if mode['kind']=='bad-json': return 'not JSON',provider
                if mode['kind']=='bad-fields': return json.dumps({'wrong':'不是速览字段'}),provider
                return json.dumps({'主题':'合成全文','视频结构':'原因到结果','逻辑来源':'字幕事实','核心论点':'字幕证据'}),provider
            if mode['kind']=='format-heavy':
                return '# 不保留的总标题\n\n## 主线\n\n' + '- **要点**：**这是经过确认的字幕正文。**\n\n'*26,provider
            if mode['kind']=='short-first':
                if '把下方全文梳理压到' in prompt:
                    return '这是经过确认的字幕正文，说明原因和结果。'*14,provider
                return '这是经过确认的字幕正文，说明原因和结果。'*(36 if '【字数校正】' in prompt else 4),provider
            if '【字数校正】' in prompt:
                return '# 完整全文梳理\n\n' + '这是经过确认的字幕正文，说明原因和结果。'*14,provider
            return '# 完整全文梳理\n\n' + '这是经过确认的字幕正文，说明原因和结果。'*30,provider
        a.classifier_v2.build_classifier_prompt_stage1=lambda *x,**kw:{'final_prompt':'M2-STAGE1'}
        a.classifier_v2.build_classifier_prompt_stage2=lambda *x,**kw:{'final_prompt':'M2-STAGE2','candidate_node_ids':[node]}
        shared.get_system_prompt=lambda key:None
        # 使用内置全文提示词与字数校正；模型及其他阶段输入用本地桩。
        from app.services import prompts
        prompts.build_summary_field_extract_prompt=lambda text:'Pass2 '+text
        shared.chat_completion=model; a.chat_completion=model
        def count(table):
            with get_db() as db:return db.execute(f'SELECT COUNT(*) n FROM {table}').fetchone()['n']
        def assert_rejected(fn):
            before=[count(t) for t in ('jobs','summaries','video_classifications','ledger_entries')]
            try: fn(); raise AssertionError('非法输入必须拒绝')
            except HTTPException as exc: assert exc.status_code in (400,404,409),exc
            assert before==[count(t) for t in ('jobs','summaries','video_classifications','ledger_entries')]
        for text in (None,'   '):
            empty=video(text=text)
            assert_rejected(lambda:a.get_analysis_chain_quote(str(empty),'standardize'))
            assert_rejected(lambda:asyncio.run(a.classify_video_async(str(empty))))
        p1=video('BVMULTI00001',1);p2=video('BVMULTI00001',2)
        for vid in (p1,p2):
            assert_rejected(lambda:a.start_standardize_analysis_chain(str(vid)))
            assert_rejected(lambda:asyncio.run(a.classify_video_async(str(vid))))
        assert not calls
        with get_db() as db:
            db.execute("INSERT INTO bv_merge_state(bvid,decision) VALUES('BVMULTI00001','declined')")
        def start(vid):
            shared._set_request_user(user)
            quote=a.get_analysis_chain_quote(str(vid),'standardize')
            return a.start_standardize_analysis_chain(str(vid),payload={'quote_key':quote['quote_key']})
        def execute(jid):
            claims=jobs.claim_next_jobs('m2-worker',1)
            assert len(claims)==1,claims
            jobs.execute_job(jid,worker_id='m2-worker')
            shared._set_request_user(user)
            return jobs.get_job(jid)
        for vid,page in ((p1,1),(p2,2)):
            quote=a.get_analysis_chain_quote('BVMULTI00001','standardize',page_number=page)
            assert quote['video_id']==vid and quote['page_number']==page
            r=a.start_standardize_analysis_chain('BVMULTI00001',page_number=page,payload={'quote_key':quote['quote_key']})
            assert start(vid)['job_id']==r['job_id']
            job=execute(r['job_id'])
            assert job['status']=='succeeded',job
            with get_db() as db:
                sm=db.execute("SELECT * FROM summaries WHERE video_id=? AND summary_type='formal' AND is_official=1 AND publication_status='published'",(vid,)).fetchone()
                assert sm and sm['source_job_id']==r['job_id']
                assert not sm['content_markdown'].startswith('# ')
                n = readable_char_count(sm['content_markdown'])
                raw = db.execute('SELECT content_text FROM transcripts WHERE video_id=?',(vid,)).fetchone()['content_text']
                assert .25 <= n / readable_char_count(raw) <= .50
                assert any(t=='formal_summary' and '【字数校正】' in text for t,text in calls)
                assert cv.get_current(db,vid)['node_id']==node
                assert db.execute("SELECT status FROM ledger_holds WHERE job_id=?",(r['job_id'],)).fetchone()['status']=='settled'
            before=len(calls); total=count('ledger_entries')
            assert a.get_analysis_chain_quote(str(vid),'standardize')['required_credits']==0
            assert start(vid)['existing'] and len(calls)==before and count('ledger_entries')==total
        with get_db() as db:
            keys=[r['target_bvid'] for r in db.execute('SELECT target_bvid FROM jobs')]
            assert len(set(keys))==2, keys
        # 只有正式全文而无分类时复用正文，只跑分类；不把quick当全文。
        reuse=video();sid=summary(reuse);before=len(calls)
        assert a.get_analysis_chain_quote(str(reuse),'standardize')['required_credits']==0
        before_holds=count('ledger_holds')
        assert execute(start(reuse)['job_id'])['status']=='succeeded'
        assert all(task=='classification' for task,_ in calls[before:])
        assert count('ledger_holds')==before_holds
        with get_db() as db: assert db.execute("SELECT id FROM summaries WHERE video_id=? AND summary_type='formal'",(reuse,)).fetchone()['id']==sid
        quick=video();summary(quick,'quick');before=len(calls)
        assert execute(start(quick)['job_id'])['status']=='succeeded'
        assert any(task=='formal_summary' for task,_ in calls[before:])
        mode['kind']='format-heavy';vid=video();before=len(calls)
        job=execute(start(vid)['job_id'])
        assert job['status']=='succeeded',job
        assert not any('【字数校正】' in text for _,text in calls[before:])
        with get_db() as db:
            formatted=db.execute('SELECT content_markdown FROM summaries WHERE video_id=?',(vid,)).fetchone()['content_markdown']
            assert formatted.startswith('## 主线\n\n- **要点**')
            assert '不保留的总标题' not in formatted
        mode['kind']='short-first';vid=video();before=len(calls)
        job=execute(start(vid)['job_id'])
        assert job['status']=='succeeded',job
        assert any('把下方全文梳理压到' in text for task,text in calls[before:] if task=='formal_summary')
        with get_db() as db:
            bounded=db.execute('SELECT content_markdown FROM summaries WHERE video_id=?',(vid,)).fetchone()['content_markdown']
            assert bounded == '这是经过确认的字幕正文，说明原因和结果。'*14
        for bad in ('exception','empty','too-long','bad-status','bad-stage2','bad-fields','bad-json'):
            mode['kind']=bad;vid=video();legacy(vid)
            # 新unclassified显式覆盖旧遗留，且失败不得清掉新的旧标记/旧记录。
            classify(vid,'unclassified');legacy(vid)
            with get_db() as db:balance=db.execute('SELECT credits FROM users WHERE id=?',(uid,)).fetchone()['credits']
            job=execute(start(vid)['job_id'])
            assert job['status']=='failed',(bad,job)
            with get_db() as db:
                assert db.execute('SELECT credits FROM users WHERE id=?',(uid,)).fetchone()['credits']==balance
                assert not db.execute("SELECT 1 FROM summaries WHERE video_id=? AND publication_status='published'",(vid,)).fetchone()
                assert cv.get_current(db,vid)['knowledge_status']=='unclassified'
                assert db.execute('SELECT sub_category FROM videos WHERE id=?',(vid,)).fetchone()['sub_category']=='非知识类'
                assert db.execute('SELECT status FROM ledger_holds WHERE job_id=?',(job['id'],)).fetchone()['status']=='released'
        mode['kind']='good';vid=video();old_id=classify(vid,'unclassified');legacy(vid)
        r=start(vid)
        with patch('app.services.credit_ledger.settle_hold', side_effect=RuntimeError('注入发布事务失败')):
            job=execute(r['job_id'])
        assert job['status']=='failed'
        with get_db() as db:
            assert cv.get_current(db,vid)['id']==old_id
            assert db.execute('SELECT sub_category FROM videos WHERE id=?',(vid,)).fetchone()['sub_category']=='非知识类'
            assert not db.execute("SELECT 1 FROM summaries WHERE video_id=? AND publication_status='published'",(vid,)).fetchone()
            assert db.execute('SELECT status FROM ledger_holds WHERE job_id=?',(job['id'],)).fetchone()['status']=='released'
        mode['kind']='pending';vid=video()
        job=execute(start(vid)['job_id'])
        assert job['status']=='partial',job
        assert a._chain_db_snapshot(vid)['steps']['classification']['status']=='pending'
        with get_db() as db:
            assert cv.get_current(db,vid)['node_id']==root
            assert db.execute('SELECT status FROM ledger_holds WHERE job_id=?',(job['id'],)).fetchone()['status']=='released'
        mode['kind']='good'
        assert a.get_analysis_chain_quote(str(vid),'standardize')['required_credits']==0
        assert execute(start(vid)['job_id'])['status']=='succeeded'
        # 只补分类/强制翻案同样走真实worker发布，不依赖生成全文时顺便写job.video_id。
        only=video();summary(only)
        job=execute(asyncio.run(a.classify_video_async(str(only)))['job_id'])
        assert job['status']=='succeeded',job
        classify(only,'non_knowledge');legacy(only)
        from app.api.routes_admin.correction import override_non_knowledge
        job=execute(override_non_knowledge(str(only))['job_id'])
        assert job['status']=='succeeded',job
        with get_db() as db:
            assert cv.get_current(db,only)['knowledge_status']=='knowledge'
            assert db.execute('SELECT sub_category FROM videos WHERE id=?',(only,)).fetchone()['sub_category'] is None
        mode['kind']='non';vid=video();before=count('summaries')
        job=execute(start(vid)['job_id'])
        assert job['status']=='succeeded',job
        assert count('summaries')==before
        with get_db() as db:
            assert cv.get_current(db,vid)['knowledge_status']=='non_knowledge'
            hold=db.execute('SELECT settled_amount FROM ledger_holds WHERE job_id=?',(job['id'],)).fetchone()
            assert hold['settled_amount']==0
        assert count('knowledge_points')==0
        assert not any('opinion' in str(task) or 'collision' in str(task) for task,_ in calls)
        print('pipeline: 空/多P/报价/任务/真实两段全文/两段分类/重复/复用/失败退回/非知识/零观点 passed')
    elif case == 'http':
        from fastapi.testclient import TestClient
        from app.main import create_app
        async def resolve_user(request):
            return {"id": uid} if request.headers.get('X-M2-Viewer') else None
        with patch('app.services.mature_auth.initialise'), patch('app.services.mature_auth.configured', return_value=False) as configured, patch('app.services.mature_auth.resolve_user', new=resolve_user):
            client=TestClient(create_app());configured.return_value=True
            headers={'X-M2-Viewer':'yes'}
            empty=video(text='')
            for method,suffix in [('get','quote'),('post','standardize-async')]:
                r=getattr(client,method)(f'/api/videos/{empty}/analysis-chain/{suffix}',headers=headers)
                assert r.status_code==409,r.text
            p1=video('BVHTTP000001',1);p2=video('BVHTTP000001',2)
            r=client.post('/api/videos/BVHTTP000001/analysis-chain/standardize-async?page_number=2',headers=headers)
            assert r.status_code==409,r.text
            with get_db() as db:
                assert not db.execute('SELECT 1 FROM jobs').fetchone()
                db.execute("INSERT INTO bv_merge_state(bvid,decision) VALUES('BVHTTP000001','declined')")
            for vid,page in ((p1,1),(p2,2)):
                q=client.get(f'/api/videos/BVHTTP000001/analysis-chain/quote?page_number={page}&scope=standardize',headers=headers)
                assert q.status_code==200,q.text
                assert q.json()['video_id']==vid
                r=client.post(f'/api/videos/BVHTTP000001/analysis-chain/standardize-async?page_number={page}',headers=headers,json={'quote_key':q.json()['quote_key']})
                assert r.status_code==200,r.text
                with get_db() as db:
                    row=db.execute('SELECT payload_json FROM jobs WHERE id=?',(r.json()['job_id'],)).fetchone()
                    assert json.loads(row['payload_json'])['params']['video_id']==vid
            summary(p1);classify(p1);legacy(p1)
            d=client.get('/api/videos/by-bvid/BVHTTP000001/detail?p=1')
            assert d.status_code==200 and d.json()['formal_summary'],d.text
        print('http passed')
    else:
        from app.api.routes_video.list_detail import list_videos, get_video
        vid=video(); summary(vid,'quick')
        shared._set_request_user(None)
        rows=list_videos()
        row=next(r for r in rows if r['id']==vid)
        assert not row['has_formal_summary']
        summary(vid,status='withdrawn')
        assert not next(r for r in list_videos() if r['id']==vid)['has_formal_summary']
        summary(vid); classify(vid); legacy(vid)
        detail=get_video(str(vid))
        assert detail['formal_summary'] and detail['transcript'], '旧标记不能隐藏新知识正文'
        classify(vid,'non_knowledge')
        hidden=get_video(str(vid))
        assert hidden['formal_summary'] is None and hidden['transcript'] is None and not hidden['analyses']
        from app.api.routes_video.list_detail import get_video_status_by_bvid
        assert not get_video_status_by_bvid(detail['video']['bvid'])['has_formal_summary']
        print('visibility passed')

if __name__ == '__main__':
    run(sys.argv[1])
