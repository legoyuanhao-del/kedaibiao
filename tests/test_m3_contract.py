"""M3 契约：隔离真实 SQLite、应用读取及任务发布，禁止真实模型请求。"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('case', ['pipeline', 'versions', 'badges', 'structure', 'calibration'])
def test_m3_contract(case, tmp_path):
    env = dict(PATH=os.environ['PATH'], HOME=str(tmp_path), TMPDIR=str(tmp_path),
               BLIH_DATA_DIR=str(tmp_path / 'data'), PYTHONPATH=str(ROOT / 'server'),
               BLIH_PUBLIC_ACCOUNTS_ENABLED='true', PYTHONDONTWRITEBYTECODE='1',
               BLIH_PHASE1_PRICES_JSON='{"pricing_version":"M3-TEST","A":3,"B":7,"MOTION":11,"non_knowledge":0}')
    result = subprocess.run([sys.executable, '-B', __file__, case], env=env,
                            cwd=ROOT, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def run(case):
    import asyncio
    import json
    import socket
    from types import SimpleNamespace
    from unittest.mock import patch
    from fastapi import HTTPException
    from app.core.database import init_db, get_db
    from app.services import jobs, classification_v2 as cv, taxonomy
    from app.api import shared
    from app.api.routes_analysis import analysis as a

    def forbidden(*args, **kwargs):
        raise AssertionError('M3 合成验收禁止外网与真实模型')
    socket.socket.connect = forbidden
    shared.chat_completion = forbidden
    a.chat_completion = forbidden
    init_db(); jobs.ensure_jobs_columns()
    with get_db() as db:
        uid = db.execute("INSERT INTO users(email,username,email_verified,credits,role) VALUES('m3@test.invalid','m3_user',1,1000,'admin')").lastrowid
        user = db.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        version = db.execute("INSERT INTO taxonomy_versions(version,status) VALUES('M3测试','published')").lastrowid
        root = db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth,content_status) VALUES(?,'m3-root','测试学科','m3-root',1,'active')", (version,)).lastrowid
        node = db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,parent_id,depth,content_status) VALUES(?,'m3-cluster','测试内容簇','m3-cluster',?,2,'active')", (version,root)).lastrowid
        db.execute("INSERT INTO analysis_types(type_id,name_zh,scope,version) VALUES('m3-type','测试类型','general','m3')")
    shared._set_request_user(user)
    serial = 0
    def video(bv=None, page=1, text='这是经过确认的字幕正文。'*70):
        nonlocal serial
        serial += 1
        with get_db() as db:
            vid = db.execute("INSERT INTO videos(bvid,page_number,url,title,duration) VALUES(?,?,'https://example.invalid',?,60)", (bv or f'BVM3{serial:08d}',page,f'M3标题{serial}')).lastrowid
            if text is not None:
                db.execute('INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)',(vid,text,json.dumps([{'from':0,'to':60,'content':text}],ensure_ascii=False)))
            return vid
    def summary(vid, typ='formal', status='published', text='完整全文梳理', job=None):
        with get_db() as db:
            return db.execute('INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,publication_status,source_job_id) VALUES(?,?,?,?,?,?)',(vid,typ,text,int(status=='published'),status,job)).lastrowid
    def classify(vid, status='knowledge', n=node):
        with get_db() as db:
            return cv.set_classification(db,vid,status,n if status=='knowledge' else None,'m3-type' if status=='knowledge' else None,'manual_correction')
    def legacy(vid):
        with get_db() as db: db.execute("UPDATE videos SET sub_category='非知识类',sub_category_status='not_recommended',sub_category_status_reason='历史残留' WHERE id=?",(vid,))
    from app.services import version_chain as vc, prompt_modules
    from app.api.routes_video import list_detail, creator, dashboard
    def analysis(vid, text='正式文章', official=1, status='current', publication='published'):
        with get_db() as db:
            return db.execute("INSERT INTO analyses(video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(?,'测试','typed-writing:m3-type',?,?,?,?,?)",(vid,text,json.dumps({'structure':{'status':'completed','components':[]}}),official,status,publication)).lastrowid
    def rejected(call):
        try: call()
        except HTTPException as e: assert e.status_code in (401,403,404,409); return
        raise AssertionError('应当拒绝')
    if case == 'versions':
        vid=video(); summary(vid); classify(vid)
        old=analysis(vid,'历史原文',0,'superseded')
        good=analysis(vid,'当前正式原文')
        bad=analysis(vid,'不可公开候选',0,'superseded','candidate')
        pending=video();analysis(pending,'唯一但未发布',1,'current','candidate')
        legacy=video();legacy_id=analysis(legacy,'迁移前空发布状态',1,'current','')
        with get_db() as db:assert vc.current_analysis_id(db,legacy) is None
        init_db()  # 现有启动迁移会把老空值正式归一为 published，不改迁移实现
        with get_db() as db:
            assert vc.current_analysis_id(db,legacy)==legacy_id
            db.execute("UPDATE analyses SET is_official=0,version_status='superseded' WHERE id=?",(legacy_id,))
        with get_db() as db:assert vc.current_analysis_id(db,pending) is None
        with get_db() as db:
            assert vc.current_analysis_id(db,vid)==good, '未发布候选遮掉当前版'
            visible=db.execute(f"SELECT a.id FROM analyses a JOIN videos v ON v.id=a.video_id WHERE {vc.public_analysis_visibility_sql()}").fetchall()
            assert [r['id'] for r in visible]==[good],visible
        shared._set_request_user(None)
        assert [r['id'] for r in list_detail.get_video(str(vid))['analyses']]==[good]
        from app.api.routes_analysis import versioning
        rejected(lambda:versioning.list_analysis_versions(str(vid)))
        with get_db() as db:
            reader=db.execute("INSERT INTO users(email,username,email_verified,role) VALUES('reader@test.invalid','reader',1,'user')").lastrowid
        shared._set_request_user({'id':reader,'role':'user'})
        rejected(lambda:versioning.get_official_version_chain(str(vid)))
        shared._set_request_user(user)
        # 原管理认证在M0独立契约中测试；本测试只替代身份门，不替代读库/版本链。
        with patch.object(versioning,'_require_admin',return_value=user):
            assert {r['id'] for r in versioning.list_analysis_versions(str(vid))['versions']}=={old,good,bad}
        with get_db() as db:
            db.execute("UPDATE analyses SET is_official=0 WHERE id=?",(bad,))
            vc.promote_to_current(db,vid,bad)
            db.execute("UPDATE analyses SET publication_status='published' WHERE id=?",(bad,))
            assert vc.current_analysis_id(db,vid)==bad
            previous=db.execute('SELECT * FROM analyses WHERE id=?',(good,)).fetchone()
            assert previous['version_status']=='superseded' and previous['content_markdown']=='当前正式原文'
            db.execute("UPDATE analyses SET version_status='superseded' WHERE id=?",(bad,))
            assert vc.current_analysis_id(db,vid) is None
    elif case == 'badges':
        with get_db() as db: cid=db.execute("INSERT INTO creators(mid,name) VALUES('99003','M3作者')").lastrowid
        vid=video()
        with get_db() as db: db.execute('UPDATE videos SET creator_id=? WHERE id=?',(cid,vid))
        summary(vid,'quick',text='只有概览没有章节')
        def check_badges():
            home=creator._creator_home_payload(cid)
            row=next(p for g in home['groups'] for p in g['parts'] if p['id']==vid)
            library=next(r for r in list_detail.list_videos() if r['id']==vid)
            dash=next(r for g in dashboard()['video_types'] for r in g.get('recent_videos',[]) if r['id']==vid)
            assert row['has_quick_summary']==library['has_quick_summary']==dash['has_quick_summary'],(row,library,dash)
        check_badges()
        with get_db() as db:
            db.execute("UPDATE summaries SET content_json=?,model_provider='bilibili-official' WHERE video_id=?",(json.dumps({'has_conclusion':True,'outline':[{'title':'第一章','timestamp':0,'part_outline':[{'content':'内容','timestamp':0}]}]}),vid))
        check_badges()
    elif case == 'pipeline':
        with get_db() as db:
            prompt_modules.seed_prompt_modules(db,seeds_dir=ROOT/'server/app/seeds')
            db.execute("UPDATE analysis_types SET type_id='science_explanation' WHERE type_id='m3-type'")
        def classify(vid, status='knowledge', n=node):
            with get_db() as db:return cv.set_classification(db,vid,status,n if status=='knowledge' else None,'science_explanation' if status=='knowledge' else None,'manual_correction')
        routes={r.path:r.endpoint for r in a.router.routes}
        assert routes['/videos/{video_key}/analysis-chain/both-async'] is routes['/videos/{video_key}/analysis-chain/typed-async']
        calls=[];mode={'kind':'good'};provider=SimpleNamespace(name='synthetic',model='synthetic')
        article='# 专题底稿\n\n## 一、机制\n\n'+'这是依据字幕写出的完整解释，证据只能支持当前结论，不扩展外部事实。'*14+'\n\n---\n**存疑与需核验**\n此处保留不确定性。'
        async def model(prompt,**kw):
            calls.append((kw.get('task'),prompt))
            if prompt=='M3-STAGE1':return json.dumps(dict(knowledge_status='knowledge',node_id=root,analysis_type_id='science_explanation',content_features=[],confidence=.99,reason='合成分类',taxonomy_gap=None,type_gap=None)),provider
            if prompt=='M3-STAGE2':return json.dumps(dict(chosen_node_id=node,gap=None,reason='内容簇',confidence=.99)),provider
            if kw.get('task')=='formal_summary':
                assert '任务三，基于同一材料写速览' in prompt
                return json.dumps({
                    'board':[{'title':'说清机制','lines':['说明条件和例子的边界'],'refs':[1]}],
                    'theme':'主题','timeline':[{'label':'顺序','ref':1}],
                    'logic':'字幕','claims':[{'claim':'论点','section':1}],
                },ensure_ascii=False),provider
            return '完整的正式全文内容。'*30,provider
        shared.chat_completion=a.chat_completion=model
        a._prescreen_non_knowledge=lambda *args,**kw: asyncio.sleep(0,result={'non_knowledge':False})
        a.classifier_v2.build_classifier_prompt_stage1=lambda *args,**kw:{'final_prompt':'M3-STAGE1'}
        a.classifier_v2.build_classifier_prompt_stage2=lambda *args,**kw:{'final_prompt':'M3-STAGE2','candidate_node_ids':[node]}
        shared._check_and_supplement=lambda *args,**kw:asyncio.sleep(0,result=(args[0],{'supplemented':False,'reason':'no changes'}))
        shared.planned_provider=lambda *args:('synthetic','synthetic')
        shared._structuring_retry_models=lambda:[None]
        shared._STRUCTURING_BATCH_BACKOFF=lambda attempt:0
        # 保持真实 prompt 组合，仅给模型桩一个可靠的调用阶段标记。
        original=shared.prompt_composer.compose_typed_writing
        def compose(*args,**kw):
            result=original(*args,**kw);result['final_prompt']='M3-WRITE\n'+result['final_prompt'];return result
        shared.prompt_composer.compose_typed_writing=compose
        orig_model=model
        async def tagged(prompt,**kw):
            if mode['kind']=='formal-safety' and kw.get('task') == 'formal_summary':
                raise refused()
            if prompt.startswith('M3-WRITE'):
                calls.append(('writing',prompt))
                if mode['kind']=='writing-fail':raise RuntimeError('写作合成失败')
                if mode['kind']=='writing-safety':raise refused()
                return ('' if mode['kind']=='empty-writing' else article),provider
            if kw.get('task')=='deep_analysis':
                calls.append(('structure',prompt))
                if mode['kind']=='structure-safety':raise refused()
                comps=[]
                if mode['kind']=='component' and 'insight_card' in prompt:
                    comps=[{'component_id':'mechanism','schema_version':'1.0','type':'insight_card','title':'证据边界','items':[{'statement':'证据只能支持当前结论'}],'anchor':{'quote':'这是依据字幕写出的完整解释','nearby_heading':'一、机制'},'source_refs':[]}]
                return ('not JSON' if mode['kind']=='structure-fail' else json.dumps({'components':comps,'inline_quotes':[],'candidate_decisions':[]})),provider
            return await orig_model(prompt,**kw)
        shared.chat_completion=a.chat_completion=shared.reading_qwen_completion=tagged
        def refused():
            return shared.LLMSafetyEmpty('DO-NOT-PERSIST upstream diagnostic', provider='mimo', model='mimo-v2.6-flash')
        def start(key,page=None):
            shared._set_request_user(user);q=a.get_analysis_chain_quote(str(key),'typed',page_number=page)
            return a.start_typed_analysis_chain(str(key),page_number=page,payload={'quote_key':q['quote_key']})
        def execute(jid):
            claim=jobs.claim_next_jobs('m3-worker',1);assert len(claim)==1,claim
            jobs.execute_job(jid,worker_id='m3-worker');shared._set_request_user(user);return jobs.get_job(jid)
        for raw in (None,''):
            vid=video(text=raw);rejected(lambda:start(vid))
        non=video();classify(non,'non_knowledge');assert start(non)['existing']  # 既有终态幂等返回，不建专题任务/不收费
        p1=video('BVM3MULTI001',1);p2=video('BVM3MULTI001',2)
        rejected(lambda:start('BVM3MULTI001',2))
        with get_db() as db:
            assert not db.execute('SELECT 1 FROM jobs').fetchone()
            db.execute("INSERT INTO bv_merge_state(bvid,decision) VALUES('BVM3MULTI001','declined')")
        summary(p1);classify(p1)
        for vid,page in ((p1,1),(p2,2)):
            q=a.get_analysis_chain_quote('BVM3MULTI001','typed',page_number=page)
            assert q['video_id']==vid and q['required_credits']==(7 if page==1 else 10),q
            job=execute(start('BVM3MULTI001',page)['job_id']);assert job['status']=='succeeded',job
            with get_db() as db:
                row=vc.current_analysis_row(db,vid);assert row and row['video_id']==vid
                parsed=json.loads(row['content_json']);assert parsed['structure']['status']=='completed'
                assert parsed['structure']['components']==[],'无结构不能造组件'
                assert parsed['writing']['draft_markdown']==article,'第一遍原始底稿必须持久保留'
                assert row['content_markdown'].startswith('## 一、机制')
                assert '专题底稿' not in row['content_markdown']
                assert db.execute("SELECT SUM(settled_amount) AS n FROM ledger_holds WHERE job_id=?",(job['id'],)).fetchone()['n']==(7 if page==1 else 10)
            before=len(calls);q=a.get_analysis_chain_quote(str(vid),'typed');assert q['required_credits']==0
            assert start(vid)['existing'] and len(calls)==before
        mode['kind']='component';vid=video();summary(vid);classify(vid)
        job=execute(start(vid)['job_id']);assert job['status']=='succeeded',job
        with get_db() as db:
            row=vc.current_analysis_row(db,vid);comp=json.loads(row['content_json'])['structure']['components']
            assert comp, '正常组件必须实际落库'
            from app.services import analysis_protocol as ap
            assert len({c['component_id'] for c in comp})==len(comp)
            for c in comp:assert ap.resolve_article_anchor(row['content_markdown'],c['anchor'])['ok'],c
            from app.services import motion_tasks
            cid=db.execute("INSERT INTO creators(mid,name) VALUES('99004','合成作者')").lastrowid
            db.execute("UPDATE videos SET creator_id=?,published_at='2026-11-25 00:00:00' WHERE id=?",(cid,vid))
            frozen=motion_tasks.freeze(db,vid)
            assert frozen['binding']['analysisId']==row['id']  # M4取到同一份已发布结构
        for failure in ['writing-fail','empty-writing','structure-fail']:
            mode['kind']=failure;vid=video();job=execute(start(vid)['job_id']);assert job['status']=='failed',(failure,job)
            with get_db() as db:
                holds={r['segment']:r for r in db.execute('SELECT * FROM ledger_holds WHERE job_id=?',(job['id'],)).fetchall()}
                assert holds['A']['settled_amount']==3 and holds['B']['status']=='released',holds
                assert shared._latest_summary(vid,'formal')
                assert vc.current_analysis_row(db,vid) is None
                for row in db.execute('SELECT * FROM analyses WHERE video_id=?',(vid,)).fetchall():
                    assert row['publication_status']=='withdrawn'
                    if failure=='structure-fail':assert json.loads(row['content_json'])['writing']['draft_markdown']==article
        from app.services import safety_refusal
        from app.api.routes_admin import batch
        from app.api.routes_analysis import admin as analysis_admin
        from fastapi.testclient import TestClient
        from app.main import create_app
        client = TestClient(create_app())
        with get_db() as db:
            viewer_id = db.execute("INSERT INTO users(email,username,email_verified,credits,role) VALUES('reader@test.invalid','reader',1,1000,'user')").lastrowid
            viewer = db.execute("SELECT * FROM users WHERE id=?", (viewer_id,)).fetchone()
        for scenario, stage in (('formal-safety','formal_summary'), ('writing-safety','analysis'), ('structure-safety','analysis')):
            mode['kind'] = scenario
            vid = video()
            job = execute(start(vid)['job_id'])
            assert job['status']=='failed' and job['error']==safety_refusal.REASON, job
            response = client.get(f'/api/videos/{vid}')
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body['safety_refusals']) == {stage}, body['safety_refusals']
            notice = body['safety_refusals'][stage]
            assert set(notice) == {'stage','reason','updated_at'} and 'DO-NOT-PERSIST' not in str(notice)
            assert body['formal_summary'] is not None if stage == 'analysis' else body['formal_summary'] is None
            assert body['analysis'] is None
            with get_db() as db:
                mark = db.execute("SELECT * FROM admin_review_items WHERE kind='safety_refusal' AND video_id=?",(vid,)).fetchone()
                assert mark['status']=='pending' and json.loads(mark['payload_json'])['model']=='mimo-v2.6-flash'
                assert 'DO-NOT-PERSIST' not in str(mark)
                holds = {h['segment']:h['status'] for h in db.execute('SELECT segment,status FROM ledger_holds WHERE job_id=?',(job['id'],))}
                assert holds == {'A':'released' if stage=='formal_summary' else 'settled','B':'released'}, holds
                withdrawn = db.execute("SELECT COUNT(*) n FROM analyses WHERE video_id=? AND publication_status='withdrawn'", (vid,)).fetchone()['n']
                assert withdrawn == int(scenario == 'structure-safety'), (scenario, withdrawn)
            shared._set_request_user(viewer)
            quote = a.get_analysis_chain_quote(str(vid),'typed')
            assert not quote['can_apply'] and quote['reason']==safety_refusal.SUPPORT_MESSAGE, quote
            try:
                a.start_typed_analysis_chain(str(vid),payload={'quote_key':quote['quote_key']})
                raise AssertionError('普通用户必须等管理员处理')
            except HTTPException as exc:
                assert exc.status_code==409 and exc.detail==safety_refusal.SUPPORT_MESSAGE, exc
            mode['kind'] = 'ok'
            retry = execute(start(vid)['job_id'])
            assert retry['status']=='succeeded', retry
            with get_db() as db:
                updated = db.execute("SELECT * FROM admin_review_items WHERE id=?",(mark['id'],)).fetchone()
                assert updated['status']=='resolved'
            assert client.get(f'/api/videos/{vid}').json()['safety_refusals'] == {}

        vid = video()
        summary(vid)
        original_id = analysis(vid, '继续保留这篇正式专题')
        refusal = {'results': {'analysis': {'safety_empty': True, 'reason': safety_refusal.REASON}}}
        with patch.object(analysis_admin, '_maybe_auto_assign_sub_category'), \
             patch.object(analysis_admin, '_generate_video_artifact', return_value=refusal), \
             patch.object(analysis_admin, 'append_job_log') as log:
            result = asyncio.run(analysis_admin._job_admin_generate_analysis('admin-retry', {
                'video_id': vid, 'replace_existing': True,
            }))
        assert result == refusal and not log.called
        with get_db() as db:
            assert vc.current_analysis_id(db, vid) == original_id

        # The real batch loop sees a real prerequisite refusal, then processes the next title.
        first, second = video(), video()
        async def two_items(vid, *args, **kwargs):
            mode['kind'] = 'formal-safety' if vid == first else 'ok'
            return await a._ensure_analysis_pipeline(vid, *args, **kwargs)
        rows = [{'id':first,'bvid':'batch-first'},{'id':second,'bvid':'batch-second'}]
        with patch.object(batch, 'append_job_log'), patch.object(batch, 'update_job'):
            result = batch._run_batch_analyze(rows, None, {'max_concurrent_items':1}, two_items)
        assert result['done_count'] == 2 and [item['status'] for item in result['items']] == ['failed','completed'], result
        assert safety_refusal.REASON in result['items'][0]['error']
        assert client.get(f'/api/videos/{first}').json()['safety_refusals']['formal_summary']
        assert client.get(f'/api/videos/{second}').json()['formal_summary']
        assert not any('opinion' in task or 'collision' in task for task,_ in calls if task)
        with get_db() as db:assert db.execute('SELECT COUNT(*) AS n FROM knowledge_points').fetchone()['n']==0
    elif case == 'calibration':
        vid=video()
        text='## 一、实际操作\n\n作者本期持有样本资产。'
        aid=analysis(vid,text,0,'superseded','candidate')
        with get_db() as db:
            db.execute("INSERT INTO analysis_types(type_id,name_zh,scope,version) VALUES('portfolio_review','持仓复盘','general','m3')")
            cv.set_classification(db,vid,'knowledge',node,'portfolio_review','manual_correction')
        original_prompt='请根据本文提取资产条目。'
        staged={'relation_candidates':[],'semantic_candidates':[],'relation_batches':[],
                'semantic_batches':[],
                'stock_summary_batches':[{'batch_index':1,'candidates':[],'final_prompt':original_prompt}]}
        shell={'component_id':'stock','type':'stock_holdings_summary','schema_version':'1.0',
               'source_refs':[],'title':'样本资产','fallback_markdown':'样本资产的操作记录。'}
        no_items=json.dumps({'components':[shell]},ensure_ascii=False)
        malformed=no_items.replace('}]}','"]}',1)
        item={'stock_name':'样本资产','stock_code':'未提供','sector':'未提供',
              'investment_logic':'未提供','period_change':'持有','outlook_risk':'未提供'}
        complete=json.dumps({'components':[{**shell,'items':[item]}]},ensure_ascii=False)
        for replies,status in (([malformed,complete],'completed'),([no_items]*2,'failed')):
            prompts=[]
            async def fake_stock(prompt, *, task, temperature, model):
                prompts.append((prompt,task,model))
                return replies[len(prompts)-1],SimpleNamespace(name='mimo',model='mimo-v2.6-flash')
            with patch.object(shared,'chat_completion',fake_stock), \
                 patch.object(shared.prompt_composer,'compose_staged_structuring_passes',return_value=staged), \
                 patch.object(shared,'_STRUCTURING_BATCH_BACKOFF',lambda _: 0), \
                 patch.object(shared,'official_model_enabled',return_value=True), \
                 patch.object(shared,'_structuring_retry_models',return_value=[None,'do-not-switch-for-format']):
                result=asyncio.run(shared.run_structuring_pass_for_analysis(vid,aid,text))
            assert result['status']==status,result
            assert len(prompts)==2 and prompts[0]==(original_prompt,'deep_analysis',None),prompts
            assert all(task=='deep_analysis' and model is None for _,task,model in prompts)
            assert '服务端校验反馈' in prompts[1][0] and 'components[0].items' in prompts[1][0]
            assert replies[0] in prompts[1][0]
            metrics=result['metrics']['stages']['2p']['batches'][0]
            assert metrics['validation_corrections']==1 and metrics['retries']==1,metrics
            if status=='completed':
                assert result['components'][0]['items'][0]['stock_name']=='样本资产',result
            with get_db() as db:
                assert db.execute("SELECT content_markdown FROM analyses WHERE id=?",(aid,)).fetchone()['content_markdown']==text
    else:
        from app.services import analysis_protocol as ap
        text='## 一、过程\n\n先测量输入，再验证结果。\n\n## 二、结论\n\n先测量输入，再验证结果。'
        start=text.index('先测量输入');end=start+len('先测量输入，再验证结果。')
        anchor={'heading_path':['一、过程'],'heading_occurrence':1,'start_offset':start,'end_offset':end,'excerpt':text[start:end]}
        resolved=ap.resolve_article_anchor(text,anchor)
        assert resolved['ok'],resolved
        assert not ap.resolve_article_anchor(text,{**anchor,'end_offset':len(text)+1})['ok']
        empty=ap.clean_structuring_output('{"components":[]}',text,require_candidate_decisions=False)
        assert empty['ok'] and empty['components']==[]
        bad=ap.clean_structuring_output('{"components":[{"component_id":"bad","type":"timeline","items":[]}]}',text,require_candidate_decisions=False)
        assert bad['components']==[] and bad['warnings']
        assert not ap.clean_structuring_output('no JSON',text)['ok']
        stock_check = {'allowed_types': {'stock_holdings_summary'}, 'analysis_type_id': 'portfolio_review',
                       'require_candidate_decisions': False}
        stock_card = {'component_id':'stock','type':'stock_holdings_summary','schema_version':'1.0',
                      'title':'持仓概览','source_refs':[],'fallback_markdown':'| 标的 | 操作 |'}
        # 生产坏样本的有效外壳只包含展示表，items 整个字段缺失。
        stock_without_items=ap.clean_structuring_output(json.dumps({'components':[stock_card]}),text,**stock_check)
        assert not stock_without_items['ok'],stock_without_items
        assert any(w.endswith(':items_empty') for w in stock_without_items['warnings'])
        assert ap.clean_structuring_output('{"components":[]}',text,**stock_check)['ok']
        stock_card['items']=[{'stock_name':'样本资产','stock_code':'未提供','sector':'未提供',
                             'investment_logic':'未提供','period_change':'持有','outlook_risk':'未提供'}]
        assert ap.clean_structuring_output(json.dumps({'components':[stock_card]}),text,**stock_check)['ok']

        base={'schema_version':'1.0','type':'insight_card','title':'验证','items':[{'statement':'先测量，再验证'}],'anchor':{'quote':'先测量输入','nearby_heading':'一、过程'},'coverage':{'start_offset':start,'end_offset':end,'excerpt':text[start:end]}}
        clean=ap.clean_structuring_output(json.dumps({'components':[{**base,'component_id':'one'},{**base,'component_id':'two'}]}),text,require_candidate_decisions=False)
        array = json.dumps([{**base, 'component_id': 'one'}, {**base, 'component_id': 'two'}])
        for wrapped in (array, '```json\n' + array + '\n```'):
            namespaced = ap.namespace_structuring_component_ids(wrapped, 'batch_')
            normalized = ap.clean_structuring_output(namespaced, text, require_candidate_decisions=False)
            assert [component['component_id'] for component in normalized['components']] == ['batch_one', 'batch_two']
            assert all(ap.resolve_article_anchor(text, c['anchor'])['ok'] for c in normalized['components'])
        # Missing object closer immediately before a JSON array ends (observed in production 2B).
        card = {**base, 'component_id': 'one', 'fallback_markdown': '先测量输入'}
        card['anchor'] = card.pop('anchor')
        complete_wrapper = json.dumps({'components': [card], 'candidate_decisions': [], 'inline_quotes': []})
        missing_closer = complete_wrapper.replace('}}],', '}],', 1)
        assert complete_wrapper != missing_closer
        assert ap._extract_json(missing_closer)[0] is None
        namespaced = ap.namespace_structuring_component_ids(missing_closer, 'batch_')
        fixed = ap.clean_structuring_output(namespaced, text, require_candidate_decisions=False)
        assert [c['component_id'] for c in fixed['components']] == ['batch_one'], fixed
        assert ap.resolve_article_anchor(text, fixed['components'][0]['anchor'])['ok']
        assert not ap.clean_structuring_output('[{"type":{"v":1}]', text)['ok']
        assert not ap.clean_structuring_output('[null]', text, require_candidate_decisions=False)['ok']
        assert not ap.clean_structuring_output('[{"type":"unknown"}]', text, require_candidate_decisions=False)['ok']
        bad_anchor = {**base, 'component_id':'bad', 'type':'evidence_check',
                      'anchor': {'quote':'不存在的锚点'}, 'fallback_markdown':'无有效定位',
                      'items':[{'claim':'事实','status':'supported','explanation':'依据'}]}
        assert not ap.clean_structuring_output(json.dumps([bad_anchor]), text, require_candidate_decisions=False)['ok']
        assert ap.clean_structuring_output('[]', text, require_candidate_decisions=False)['ok']
        candidates = [{'candidate_id':'r1'}]
        assert ap.clean_structuring_output('[]', text, candidates=candidates)['warnings'] == ap.clean_structuring_output(
            '{"components":[]}', text, candidates=candidates)['warnings']

        assert len(clean['components'])==2 and sum('coverage' in c for c in clean['components'])==1,clean
        assert any('coverage_overlap' in w for w in clean['warnings']),clean
        for c in clean['components']:assert ap.resolve_article_anchor(text,c['anchor'])['ok'],c

    print(case+' passed')

if __name__ == '__main__':run(sys.argv[1])
