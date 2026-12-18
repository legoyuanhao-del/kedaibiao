#!/usr/bin/env python3
"""一期分析回归：真实SQLite/队列/发布/账本；模型输出用明确固定输入，不发外网。"""
import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'server'))
REPORT = Path(os.environ['BLIH_PHASE1_REPORT_DIR'])
REPORT.mkdir(parents=True, exist_ok=True)
tmp = tempfile.TemporaryDirectory(prefix='analysis-test-', dir=REPORT)
os.environ['BLIH_DATA_DIR'] = tmp.name
os.environ['BLIH_PHASE1_PRICES_JSON'] = json.dumps({'pricing_version':'TEST-ONLY', 'A':3, 'B':7, 'MOTION':11, 'non_knowledge':0})
from app.core import database
from app.services import jobs, credit_ledger
from app.api.routes_analysis import analysis as route
from app.api import shared
from fastapi import HTTPException
original_handlers = dict(jobs._HANDLERS)
original_pipeline = route._ensure_analysis_pipeline

def blocked(*args, **kwargs):
    raise AssertionError('测试禁止真实网络与付费模型')
socket.socket.connect = blocked
socket.create_connection = blocked
shared.chat_completion = blocked
route.chat_completion = blocked
database.init_db()
jobs.ensure_jobs_columns()
# M2：合成成功产物也须具备真实活跃内容簇，不再用无坐标 knowledge 冒完成。
with database.get_db() as db:
    ver=db.execute("INSERT INTO taxonomy_versions(version,status) VALUES('phase1-test','published')").lastrowid
    db.execute("INSERT INTO analysis_types(type_id,name_zh,scope,version) VALUES('science_explanation','科普讲解','general','phase1-test')")
    cluster=db.execute("INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth,content_status) VALUES(?,'test-cluster','合成簇','test-cluster',2,'active')",(ver,)).lastrowid

checks = []
def check(value, label):
    assert value, label
    checks.append(label)
    print('[PASS]', label)

def user(email):
    with database.get_db() as db:
        uid = db.execute("INSERT INTO users(email,email_verified,credits,role) VALUES (?,1,100,'user')", (email,)).lastrowid
    return int(uid)

def video(bvid, page=1):
    with database.get_db() as db:
        vid = int(db.execute("INSERT INTO videos(bvid,page_number,url,title,duration) VALUES (?,?,'https://example.test','TEST',60)", (bvid,page)).lastrowid)
        db.execute("INSERT INTO transcripts(video_id,content_text) VALUES(?,'TEST 合法字幕')", (vid,))
        return vid

def select_user(uid):
    with database.get_db() as db:
        shared._set_request_user(db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())
    shared._set_request_service_token(False)

def a_material(vid, jid=None, non=False):
    with database.get_db() as db:
        status = 'candidate' if jid else 'published'
        if not db.execute('SELECT 1 FROM summaries WHERE video_id=?',(vid,)).fetchone():
            db.execute("INSERT INTO summaries(video_id,summary_type,content_markdown,is_official,source_job_id,publication_status) VALUES (?,'formal',?, ?,?,?)",(vid,'TEST全文'*100,0 if jid else 1,jid,status))
        if not db.execute('SELECT 1 FROM video_classifications WHERE video_id=?',(vid,)).fetchone():
            db.execute("INSERT INTO video_classifications(video_id,knowledge_status,node_id,analysis_type_id,source,is_current,source_job_id,publication_status) VALUES (?,?,?,?,'manual_correction',?,?,?)",(vid,'non_knowledge' if non else 'knowledge',None if non else cluster,None if non else "science_explanation",0 if jid else 1,jid,status))

def b_material(vid,jid,status='completed'):
    with database.get_db() as db:
        db.execute("INSERT INTO analyses(video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,source_job_id,publication_status,version_status) VALUES (?,'TEST','typed-writing:science_explanation',?,?,0,?,'candidate','superseded')",(vid,'TEST专题'*100,json.dumps({'structure':{'status':status,'components':[]}}),jid))

u1,u2=user('one@example.test'),user('two@example.test')
with database.get_db() as db: credit_ledger.migrate_opening_balances(db,[u1,u2])
v=video('BVTESTONE01')
select_user(u1)
price=os.environ.pop('BLIH_PHASE1_PRICES_JSON')
q=route.get_analysis_chain_quote(str(v),'both')
check(not q['configured'] and not q['can_apply'],'未配置价格不允许申请')
try:
    route.start_typed_analysis_chain(str(v))
    raise AssertionError('未配价格不应入队')
except HTTPException as exc:
    check(exc.status_code==409,'未配置价格申请409且未建任务')
os.environ['BLIH_PHASE1_PRICES_JSON']=price
for segment in ('A','B'):
    for invalid in (0,-1,None):
        bad=json.loads(price)
        if invalid is None: bad.pop(segment)
        else: bad[segment]=invalid
        os.environ['BLIH_PHASE1_PRICES_JSON']=json.dumps(bad)
        quoted=route.get_analysis_chain_quote(str(v),'both')
        check(not quoted['configured'] and not quoted['can_apply'],f'{segment}配置{invalid}不显示可申请')
        try: route.start_typed_analysis_chain(str(v),payload={'quote_key':quoted['quote_key']}); raise AssertionError('非法价格应准确拒绝')
        except HTTPException as exc: check(exc.status_code==409,f'{segment}配置{invalid}申请业务409不触发数据库500')
os.environ['BLIH_PHASE1_PRICES_JSON']=price
check(credit_ledger.price_quote('A',60,non_knowledge=True)['amount']==0,'非知识结算允许明确0积分策略')
shared._set_request_user(None)
try: route.start_typed_analysis_chain(str(v)); raise AssertionError('匿名不应入队')
except HTTPException as exc: check(exc.status_code==401,'匿名申请401')
select_user(u1)
q=route.get_analysis_chain_quote(str(v),'both')
check(q['missing']==['A','B'] and q['required_credits']==10,'新内容双分析只报价A+B')
try: route.start_typed_analysis_chain(str(v)); raise AssertionError('无确认报价不应预占')
except HTTPException as exc: check(exc.status_code==409,'新申请无quote_key拒绝')
confirmed=q['quote_key']
os.environ['BLIH_PHASE1_PRICES_JSON']='{"pricing_version":"TEST-CHANGED","A":4,"B":7,"MOTION":11,"non_knowledge":0}'
try: route.start_typed_analysis_chain(str(v),payload={'quote_key':confirmed}); raise AssertionError('调价后应重新确认')
except HTTPException as exc: check(exc.status_code==409,'GET后调价：旧quote_key申请409')
with database.get_db() as db:
    check(db.execute('SELECT COUNT(*) AS n FROM ledger_holds').fetchone()['n']==0 and db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n']==0,'报价拒绝不产生任务和预占')
os.environ['BLIH_PHASE1_PRICES_JSON']=price
original_create_job=route.create_job
def price_change_before_write(*args,**kwargs):
    os.environ['BLIH_PHASE1_PRICES_JSON']='{"pricing_version":"TEST-WRITE-RACE","A":4,"B":7,"MOTION":11,"non_knowledge":0}'
    return original_create_job(*args,**kwargs)
route.create_job=price_change_before_write
try: route.start_typed_analysis_chain(str(v),payload={'quote_key':confirmed}); raise AssertionError('事务内调价必须拒绝')
except HTTPException as exc: check(exc.status_code==409,'请求校验后写锁内调价：快照不一致409')
finally: route.create_job=original_create_job;os.environ['BLIH_PHASE1_PRICES_JSON']=price
with database.get_db() as db:
    check(db.execute('SELECT COUNT(*) AS n FROM ledger_holds').fetchone()['n']==0 and db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n']==0,'事务内报价变化完整回滚任务和预占')

with database.get_db() as db: db.execute('UPDATE users SET email_verified=0 WHERE id=?',(u1,))
check(not route.get_analysis_chain_quote(str(v),'both')['can_apply'],'未验证账号不可申请')
with database.get_db() as db: db.execute('UPDATE users SET email_verified=1 WHERE id=?',(u1,))
os.environ['BLIH_PHASE1_PRICES_JSON']='{"pricing_version":"TEST-HIGH","A":103,"B":7,"MOTION":11}'
check(route.get_analysis_chain_quote(str(v),'both')['reason']=='积分不足','余额不足给出准确拒绝原因')
os.environ['BLIH_PHASE1_PRICES_JSON']=price
try: route.get_analysis_chain_quote('0','both'); raise AssertionError('空内容应拒绝')
except HTTPException as exc: check(exc.status_code==404,'0条输入没有任务和扣费')
try: asyncio.run(route.generate_video_artifact_async(str(v),'analysis')); raise AssertionError('旧入口不应绕过计费')
except HTTPException as exc: check(exc.status_code==403,'旧散装生成入口普通用户不可绕过')


# 两用户同一瞬间请求：真实create_job唯一索引决定唯一付款人。
with database.get_db() as db:
    target=route._analysis_job_target(db.execute("SELECT * FROM videos WHERE id=?", (v,)).fetchone())
barrier=threading.Barrier(2); result=[]; errors=[]
def concurrent(uid):
    try:
        select_user(uid); barrier.wait()
        result.append(jobs.create_job('analysis_chain_typed',target,uid,params={'video_id':v},billing_segments=['A','B'],billing_duration_seconds=60,identity={'user':{'id':uid}}))
    except Exception as exc: errors.append(str(exc))
threads=[threading.Thread(target=concurrent,args=(uid,)) for uid in (u1,u2)]
for t in threads:t.start()
for t in threads:t.join()
check(not errors and len(set(result))==1,'两用户并发同目标只创建一个任务')
jid=result[0]
with database.get_db() as db:
    check(db.execute('SELECT COUNT(*) AS n FROM ledger_holds WHERE job_id=?',(jid,)).fetchone()['n']==2,'并发只预占A/B各一次')
    check(db.execute('SELECT SUM(credits) AS n FROM users').fetchone()['n']==190,'两个用户合计只预占10测试积分')

# 固定输入只替代生产模型边界，真实worker发布A后模拟B模型失败。
@jobs.register_handler('analysis_chain_typed')
def partial_handler(job_id, params):
    vid=params['video_id'];jobs.update_job(job_id,video_id=vid)
    a_material(vid,job_id)
    jobs.settle_job_segment(job_id,'A')
    b_material(vid,job_id,'failed')
    raise RuntimeError('TEST-B-MODEL-FAILURE')
jobs.claim_next_jobs('phase1-test-worker',1)
jobs.execute_job(jid,worker_id='phase1-test-worker')
with database.get_db() as db:
    check(db.execute("SELECT publication_status,is_official FROM summaries WHERE video_id=?",(v,)).fetchone()=={'publication_status':'published','is_official':1},'A成功B失败：全文仍正式可读')
    check(db.execute('SELECT segment,status FROM ledger_holds WHERE job_id=? ORDER BY segment',(jid,)).fetchall()==[{'segment':'A','status':'settled'},{'segment':'B','status':'released'}],'A成功B失败：A结算B释放')
    check(db.execute('SELECT status FROM jobs WHERE id=?',(jid,)).fetchone()['status']=='failed','B失败任务不报成功')
    check(db.execute('SELECT publication_status FROM analyses WHERE source_job_id=?',(jid,)).fetchone()['publication_status']=='withdrawn','失败专题候选撤回')
    before=db.execute('SELECT SUM(credits) AS n FROM users').fetchone()['n']
jobs._release_job_billing(jid,'重复失败回调')
with database.get_db() as db:check(db.execute('SELECT SUM(credits) AS n FROM users').fetchone()['n']==before,'重复失败回调不多退')
select_user(u1)
q=route.get_analysis_chain_quote(str(v),'typed')
check(q['missing']==['B'] and q['required_credits']==7,'已有全文仅补专题B')

# 恢复真实handler，固定流水线边界输出有效结构；不生成轻卡/观点卡。
jobs._HANDLERS['analysis_chain_typed'] = original_handlers['analysis_chain_typed']
async def fixed_pipeline(vid,job_id,**kwargs):
    a_material(vid,job_id)
    if kwargs.get('include_analysis'):
        b_material(vid,job_id)
    return {'classification_v2':{'status':'completed'}}
route._ensure_analysis_pipeline = fixed_pipeline
r=route.start_typed_analysis_chain(str(v),payload={'quote_key':route.get_analysis_chain_quote(str(v),'typed')['quote_key']});jid2=r['job_id']
for panel in (False,True):
    check(route._reader_chain_state(v,jid2,panel=panel)['job']['reused_summary'] is True,'只补专题时标明复用已有梳理及分类')
    check(route._reader_chain_state(v,jid,panel=panel)['job']['reused_summary'] is False,'同一任务新生成的梳理不属于已有内容')
jobs.claim_next_jobs('phase1-test-worker',1);jobs.execute_job(jid2,worker_id='phase1-test-worker')
with database.get_db() as db:
    check(db.execute('SELECT status FROM jobs WHERE id=?',(jid2,)).fetchone()['status']=='succeeded','零观点卡而正文结构完整：专题可正式发布')
    check(db.execute('SELECT COUNT(*) AS n FROM knowledge_points').fetchone()['n']==0,'官方链不生成轻卡或观点卡')
    count=db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n']
check(route.start_typed_analysis_chain(str(v))['existing'],'已有双分析直接阅读')
with database.get_db() as db:check(db.execute('SELECT COUNT(*) AS n FROM jobs').fetchone()['n']==count,'已有双分析不新建任务')
check(set(route.get_analysis_chain_status(str(v))['steps'])=={'formal_summary','classification','typed_analysis','components'},'公开状态只有一期四步骤')

# P2定位贯穿报价/任务，不误落同BV首P。
p1,p2=video('BVTESTMULTI',1),video('BVTESTMULTI',2)
with database.get_db() as db:
    for p in (1,2):db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES ('BVTESTMULTI',?,'standalone')",(p,))
a_material(p1)
q=route.get_analysis_chain_quote('BVTESTMULTI','both',page_number=2)
check(q['video_id']==p2 and q['page_number']==2 and q['missing']==['A','B'],'P2报价不读取P1全文')
r=route.start_typed_analysis_chain('BVTESTMULTI',page_number=2,payload={'quote_key':q['quote_key']})
check(jobs.get_job(r['job_id'])['payload']['params']['video_id']==p2,'P2任务持久参数绑定精确video_id')
jobs.claim_next_jobs('phase1-test-worker',1);jobs.execute_job(r['job_id'],worker_id='phase1-test-worker')
with database.get_db() as db:
    check(db.execute('SELECT status FROM jobs WHERE id=?',(r['job_id'],)).fetchone()['status']=='succeeded','全新P2双分析真实链handler成功发布')
    check(db.execute('SELECT segment,status FROM ledger_holds WHERE job_id=? ORDER BY segment',(r['job_id'],)).fetchall()==[{'segment':'A','status':'settled'},{'segment':'B','status':'settled'}],'双分析分别成功结算A和B')
check(route.get_analysis_chain_status(str(p2))['overall_status']=='completed','P2双分析四步状态完整')
check(route.get_analysis_chain_quote(str(p1),'both')['missing']==['B'],'P2生成不改变P1专题缺失状态')


# 固定价下时长未知依然可申请，None从报价一直保留到任务与预占快照。
for outcome in ('success','failure'):
    uv=video('BVUNKNOWN'+outcome)
    with database.get_db() as db: db.execute('UPDATE videos SET duration=NULL WHERE id=?',(uv,))
    uq=route.get_analysis_chain_quote(str(uv),'typed')
    check(uq['can_apply'] and all(x['duration_seconds'] is None for x in uq['segments']),f'缺时长{outcome}报价保持None且可申请')
    uj=route.start_typed_analysis_chain(str(uv),payload={'quote_key':uq['quote_key']})['job_id']
    check(route.start_typed_analysis_chain(str(uv))['job_id']==uj,f'缺时长{outcome}重复点击复用同任务')
    with database.get_db() as db:
        unknown_job=db.execute('SELECT billing_duration_seconds,billing_plan_json FROM jobs WHERE id=?',(uj,)).fetchone()
        unknown_holds=db.execute('SELECT price_snapshot_json FROM ledger_holds WHERE job_id=?',(uj,)).fetchall()
        check(unknown_job['billing_duration_seconds'] is None and all(x['duration_seconds'] is None for x in json.loads(unknown_job['billing_plan_json'])) and len(unknown_holds)==2 and all(json.loads(x['price_snapshot_json'])['duration_seconds'] is None for x in unknown_holds),f'缺时长{outcome}任务和预占快照均为None')
    if outcome=='failure':
        @jobs.register_handler('analysis_chain_typed')
        def unknown_failure(*_args,**_kwargs): raise RuntimeError('TEST-UNKNOWN-DURATION-FAILURE')
    jobs.claim_next_jobs('phase1-test-worker',1);jobs.execute_job(uj,worker_id='phase1-test-worker')
    with database.get_db() as db:
        expected='settled' if outcome=='success' else 'released'
        check(db.execute('SELECT status FROM jobs WHERE id=?',(uj,)).fetchone()['status']==('succeeded' if outcome=='success' else 'failed') and all(x['status']==expected for x in db.execute('SELECT status FROM ledger_holds WHERE job_id=?',(uj,)).fetchall()),f'缺时长{outcome}正常完成结算或失败全退')
    if outcome=='failure':
        jobs._release_job_billing(uj,'TEST重复退款')
        with database.get_db() as db:check(db.execute("SELECT SUM(released_amount) AS n FROM ledger_holds WHERE job_id=?",(uj,)).fetchone()['n']==10,'缺时长失败重复回调只退原预占')
    jobs._HANDLERS['analysis_chain_typed']=original_handlers['analysis_chain_typed']
for invalid_duration in (-1,1.5,True,'invalid'):
    try: credit_ledger.price_quote('A',invalid_duration); raise AssertionError('无效已知时长不应放行')
    except credit_ledger.LedgerError: check(True,f'已知无效时长{invalid_duration!r}准确拒绝')
check(credit_ledger.price_quote('A',60.0)['duration_seconds']==60,'整秒浮点时长同源规范化为整数')

# 新视频无全文：真实预筛、校验、落库和worker，不用已有全文掩盖预筛短路。
route._ensure_analysis_pipeline=original_pipeline
route.classifier_v2.build_classifier_prompt_stage1=lambda *_args,**_kwargs:{'final_prompt':'TEST-PRESCREEN-ONLY'}
async def fixed_prescreen_model(*_args,**_kwargs):
    result={key:None for key in route.classifier_v2.REQUIRED_RESULT_FIELDS}
    result.update(knowledge_status='non_knowledge',confidence=0.99,reason='TEST娱乐内容，无知识表达')
    return json.dumps(result),type('Provider',(),{'model':'TEST-ONLY'})()
route.chat_completion=fixed_prescreen_model
route._load_prescreen_config=lambda:{'enabled':True,'non_knowledge_conf_threshold':0.9}
for scope,non_amount in [('standardize',0),('typed',1)]:
    os.environ['BLIH_PHASE1_PRICES_JSON']=json.dumps({'pricing_version':'TEST-PRESCREEN','A':3,'B':7,'MOTION':11,'non_knowledge':non_amount})
    nv=video('BVNONKNOW'+scope)
    with database.get_db() as db:
        check(not db.execute('SELECT 1 FROM summaries WHERE video_id=?',(nv,)).fetchone(),f'{scope}预筛输入是全新无全文视频')
        for origin in ('auto','auto_v2','user'):
            db.execute("INSERT INTO knowledge_points(video_id,claim,origin) VALUES (?,?,?)",(nv,'TEST历史观点哨兵-'+origin,origin))
        sentinel_before=db.execute('SELECT * FROM knowledge_points WHERE video_id=? ORDER BY id',(nv,)).fetchall()

    nq=route.get_analysis_chain_quote(str(nv),scope)
    start=route.start_standardize_analysis_chain if scope=='standardize' else route.start_typed_analysis_chain
    nj=start(str(nv),payload={'quote_key':nq['quote_key']})['job_id']
    os.environ['BLIH_PHASE1_PRICES_JSON']='{"pricing_version":"CHANGED-AFTER-QUEUE","A":3,"B":7,"MOTION":11,"non_knowledge":3}'
    jobs.claim_next_jobs('phase1-test-worker',1);jobs.execute_job(nj,worker_id='phase1-test-worker')
    with database.get_db() as db:
        check(db.execute('SELECT status FROM jobs WHERE id=?',(nj,)).fetchone()['status']=='succeeded',f'{scope}真实预筛命中合法终态，不报失败')
        check(db.execute('SELECT * FROM knowledge_points WHERE video_id=? ORDER BY id',(nv,)).fetchall()==sentinel_before,f'{scope}历史auto/auto_v2/user观点逐字段保持不变')

        check(db.execute('SELECT knowledge_status,is_current,publication_status FROM video_classifications WHERE video_id=?',(nv,)).fetchone()=={'knowledge_status':'non_knowledge','is_current':1,'publication_status':'published'},f'{scope}非知识分类正式发布且不撤回')
        check(not db.execute('SELECT 1 FROM summaries WHERE video_id=?',(nv,)).fetchone() and not db.execute('SELECT 1 FROM analyses WHERE video_id=?',(nv,)).fetchone(),f'{scope}不为非知识预筛制造全文或专题')
        a=db.execute("SELECT status,settled_amount,released_amount FROM ledger_holds WHERE job_id=? AND segment='A'",(nj,)).fetchone()
        check(a=={'status':'settled','settled_amount':non_amount,'released_amount':3-non_amount},f'{scope}A按预占时非知识策略{non_amount}结算并退款')
        if scope=='typed':check(db.execute("SELECT status,released_amount FROM ledger_holds WHERE job_id=? AND segment='B'",(nj,)).fetchone()=={'status':'released','released_amount':7},'非知识预筛B全额释放')
    ns=route.get_analysis_chain_status(str(nv))
    check(ns['non_knowledge'] and ns['steps']['formal_summary']['status']=='not_applicable' and ns['steps']['classification']['status']=='completed' and ns['steps']['typed_analysis']['status']=='not_applicable',f'{scope}公开状态准确显示预筛终止、不伪造正文')
    check(start(str(nv))['existing'],'非知识终态重复点击不收费不建任务')
os.environ['BLIH_PHASE1_PRICES_JSON']=price

# 所有结算按创建时快照，不随运行中价格变动。
with database.get_db() as db:
    credit_ledger.reserve_hold(db,user_id=u1,billing_key='snapshot-A',job_id='snapshot',segment='A',duration_seconds=60)
os.environ['BLIH_PHASE1_PRICES_JSON']='{"pricing_version":"CHANGED","A":99,"B":99,"MOTION":99,"non_knowledge":99}'
with database.get_db() as db:
    x=credit_ledger.settle_hold(db,billing_key='snapshot-A',non_knowledge=True)
    check(x['settled_amount']==0 and x['released_amount']==3,'非知识策略冻结于预占快照，不受新配置影响')
    for uid in (u1,u2):check(credit_ledger.reconcile_user(db,uid)['ok'],f'用户{uid}账本余额核对一致')
(REPORT/'analysis-tests.json').write_text(json.dumps({'passed':len(checks),'checks':checks,'model_calls':0,'data':'独立临时SQLite，测试退出删除'},ensure_ascii=False,indent=2))
print('一期分析回归通过',len(checks))
tmp.cleanup()
