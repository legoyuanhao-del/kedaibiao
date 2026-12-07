#!/usr/bin/env python3
"""一期动画：真实HTTP路由/来源冻结/SQLite/ZIP/账本，认证身份仅使用隔离测试注入。"""
from __future__ import annotations
import concurrent.futures
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import uuid
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path(os.environ['BLIH_PHASE1_REPORT_DIR'])
REPORT.mkdir(parents=True, exist_ok=True)
RUNTIME = Path(tempfile.mkdtemp(prefix='motion-isolated-', dir=REPORT))
os.environ['BLIH_DATA_DIR'] = str(RUNTIME/'data')
os.environ['BLIH_PUBLIC_ACCOUNTS_ENABLED'] = 'true'
os.environ['BLIH_PHASE1_PRICES_JSON'] = json.dumps({'pricing_version':'test-only','A':3,'B':7,'MOTION':11,'non_knowledge':0})
sys.path.insert(0, str(ROOT/'server'))
sys.path.insert(0, str(ROOT/'scripts'))
from fastapi import FastAPI, Request, HTTPException
from fastapi.testclient import TestClient
from fastapi.responses import JSONResponse
from motion_deliver import build_package
from motion_scene_interface import assemble_scene
from app.core import database, config
from app.api import routes_motion as routes, shared
from app.services import motion_tasks as tasks, motion_requests as requests, motion_agent_auth as auth, motion_packages as packages, static_motion_registry as static_registry, mature_auth
from app.services.credit_ledger import adjust_credits, reconcile_user, reserve_hold

results=[]
def must(value, label):
    if not value: raise AssertionError(label)
    results.append({'test':label,'status':'PASS'})

def balance(user_id):
    with database.get_db() as db: return db.execute('SELECT credits FROM users WHERE id=?',(user_id,)).fetchone()['credits']

def headers(user_id): return {'X-Isolated-Test-User':str(user_id)}

def user(user_id):
    with database.get_db() as db: return db.execute('SELECT * FROM users WHERE id=?',(user_id,)).fetchone()

try:
    database.init_db()
    static_registry.BINDINGS_PATH=RUNTIME/'empty-static-bindings.json'
    static_registry.BINDINGS_PATH.write_text(json.dumps({'schema':'component-motion-bindings/v1','entries':[]}))
    config.CONFIG_DIR = RUNTIME/'config'; config.CONFIG_DIR.mkdir()
    policy=config.CONFIG_DIR/'motion-channel-policy.json'
    policy.write_text(json.dumps({'format':'bili-motion-channel-policy/v1', **packages._LIMITS}))
    policy.chmod(0o600)
    with database.get_db() as db:
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,'test-creator','隔离UP')")
        for uid in (701,702,703,704):
            db.execute("INSERT INTO users(id,email,email_verified,role,credits) VALUES(?,?,?,'user',0)",(uid,f'u{uid}@example.invalid',int(uid != 703)))
        for uid in (701,702): adjust_credits(db,user_id=uid,amount=100,billing_key=f'opening-test:{uid}',note='明确隔离测试余额')
        for vid,page in ((801,1),(802,2),(803,1),(804,1),(805,1),(807,1)):
            bv={801:'BV1234567890',802:'BV1234567890',803:'BV2345678901',804:'BV3456789012',805:'BV4567890123',807:'BV5678901234'}[vid]
            db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at,duration) VALUES(?,?,?,'隔离输入','https://example.invalid',1,'2026-11-18',120)",(vid,bv,page))
            db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES(?,?,'standalone')",(bv,page))
            if vid==803: continue
            aid=vid+1000
            components=[] if vid==804 else [{'component_id':'core','type':'causal_chain','title':'测试关系','steps':[{'label':'原因'},{'label':'结果'}]}]
            content={'structure':{'status':'completed','source_analysis_id':aid,'components':components}}
            db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(?,?,'测试专题','typed-writing:test','# 隔离文章\n测试因果内容',?,1,'current','published')",(aid,vid,json.dumps(content,ensure_ascii=False)))
    # M4 input gate exercises actual M3 visibility before any task/hold exists.
    def freeze_denied(label):
        with database.get_db() as db:
            before=db.execute('SELECT COUNT(*) AS n FROM motion_tasks').fetchone()['n']
            try: tasks.freeze(db,802)
            except HTTPException as exc: must(exc.status_code==409,label)
            else: raise AssertionError(label)
            must(db.execute('SELECT COUNT(*) AS n FROM motion_tasks').fetchone()['n']==before,label+'不建空单')
    for column,bad,good in [('publication_status','candidate','published'),('version_status','superseded','current'),('is_official',0,1)]:
        with database.get_db() as db: db.execute(f'UPDATE analyses SET {column}=? WHERE id=1802',(bad,))
        freeze_denied('拒绝非正式M3输入:'+column)
        with database.get_db() as db: db.execute(f'UPDATE analyses SET {column}=? WHERE id=1802',(good,))
    with database.get_db() as db: db.execute("DELETE FROM video_part_dispositions WHERE bvid='BV1234567890' AND page_number=2")
    freeze_denied('未确认多P原料不能制作动画')
    with database.get_db() as db:
        db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES('BV1234567890',2,'standalone')")
        db.execute("UPDATE videos SET sub_category='非知识类',sub_category_status='not_recommended' WHERE id=802")
    freeze_denied('非知识内容不能制作动画')
    with database.get_db() as db: db.execute("UPDATE videos SET sub_category=NULL,sub_category_status=NULL WHERE id=802")
    agent=auth.create_agent('isolated-test-producer',3600,701)
    os.environ['BLIH_MOTION_AGENT_ID']=agent['agentId']
    app=FastAPI()
    @app.middleware('http')
    async def isolated_identity(req:Request, call_next):
        shared._set_request_user(None); shared._set_request_auth_unavailable(False)
        if 'X-Motion-Agent-Token' in req.headers:
            try:
                req.state.motion_agent=auth.authenticate(req.headers['X-Motion-Agent-Token'])
                if not auth.allowed(req.method,req.url.path): raise HTTPException(403,'restricted producer')
            except HTTPException as exc:return JSONResponse({'detail':exc.detail},status_code=exc.status_code)
        else:
            uid=req.headers.get('X-Isolated-Test-User')
            if uid: shared._set_request_user(user(int(uid)))
        return await call_next(req)
    app.include_router(routes.router,prefix='/api')
    with TestClient(app) as client:
        def post(path, **kwargs):
            if path.endswith('/motion-request') and 'json' not in kwargs:
                quoted = client.get(path, headers=kwargs.get('headers',{})).json()
                kwargs['json'] = {'quote_key': quoted.get('quote_key')}
            return client.post(path, **kwargs)
        agent_headers = {'X-Motion-Agent-Token': agent['token']}

        def seal_upload(claim, raw):
            path = f"/api/motion-agent/v1/tasks/{claim['taskId']}"
            sha = hashlib.sha256(raw).hexdigest()
            upload_key = 'test-package-' + claim['taskId']
            lease = {'leaseId': claim['leaseId'], 'attempt': claim['attempt']}
            headers = {**agent_headers, 'X-Motion-Lease-Id': claim['leaseId'],
                       'X-Motion-Attempt': str(claim['attempt']), 'X-Motion-Package-Sha256': sha,
                       'X-Motion-Upload-Key': upload_key}
            response = post(path + '/heartbeat', headers=agent_headers,
                            json={**lease, 'phase': 'produced', 'packageSha256': sha,
                                  'uploadKey': upload_key, 'productionStopped': True})
            return path + '/artifact', headers, response

        # A2/P1：静态成品不在motion_tasks，但同样必须在服务端识别并免费复用。
        static_url='/api/videos/805/motion-request'
        with database.get_db() as db:
            frozen_static=tasks.freeze(db,805)
        static_binding=frozen_static['binding']
        static_entry={'videoId':805,**static_binding,'title':'隔离静态成品','status':'published','scope':'测试已有成品','playerPath':'/component-motion/player.html?article=805&embed=1'}
        static_root=RUNTIME/'served-static';static_root.mkdir()
        static_names=['player.html','articles/805/index.html','articles/805/data.js','articles/805/scene.js','runtime/om-engine.js','runtime/player-bridge.js','runtime/om.js','vendor/gsap.min.js','fonts/fonts.css']
        static_files={name:('/* isolated static asset '+name+' */').encode() for name in static_names}
        for name,raw_asset in static_files.items():
            asset_path=static_root/name;asset_path.parent.mkdir(parents=True,exist_ok=True);asset_path.write_bytes(raw_asset)
        static_manifest={'files':{name:{'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in static_files.items()}}
        # 其它文章已损坏，也不应阻止当前这份成品复用。
        static_manifest['files']['articles/999/scene.js']={'bytes':1,'sha256':'0'*64}
        static_json=RUNTIME/'static-bindings.json';static_json.write_text(json.dumps({'schema':'component-motion-bindings/v1','entries':[static_entry]}))
        static_manifest_json=RUNTIME/'static-manifest.json';static_manifest_json.write_text(json.dumps(static_manifest))
        with patch.object(static_registry,'BINDINGS_PATH',static_json),patch.object(static_registry,'MANIFEST_PATH',static_manifest_json),patch.object(static_registry,'asset_root',lambda:static_root):
            ready=client.get(static_url,headers=headers(701)).json()
            must(ready['status']=='playable' and ready['staticAvailability']=='ready' and not ready['canApply'] and ready['task'] is None,'有效静态成品无需动态任务即在服务端识别可播放')
            must(ready['staticMotions'][0]['analysisId']==1805 and ready['binding']==static_binding,'静态成品绑定当前视频专题正文与组件')
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                static_responses=list(pool.map(lambda uid:client.post(static_url,headers=headers(uid),json={}), (701,702)))
            must(all(r.status_code==200 and r.json()['reused'] for r in static_responses),'两名读者并发申请有效静态成品均直接复用')
            must(post(static_url,headers=headers(701)).json()['reused'] and balance(701)+balance(702)==200,'有效静态成品重复点击不扣款')
            with database.get_db() as db:
                must(db.execute('SELECT COUNT(*) AS n FROM motion_tasks').fetchone()['n']==0 and db.execute('SELECT COUNT(*) AS n FROM ledger_holds').fetchone()['n']==0,'静态成品复用不创建制作任务或预占')
            static_prices=os.environ.pop('BLIH_PHASE1_PRICES_JSON');static_agent=os.environ.pop('BLIH_MOTION_AGENT_ID')
            must(client.get(static_url).json()['status']=='playable' and client.post(static_url,headers=headers(704),json={}).json()['reused'],'静态成品匿名可读且无余额无价格无Agent也无需再付制作费')
            os.environ['BLIH_PHASE1_PRICES_JSON']=static_prices;os.environ['BLIH_MOTION_AGENT_ID']=static_agent
            # 模拟旧缺陷已经生成的同来源付费任务；静态优先不能隐藏旧预占。
            legacy=tasks.create_task({'agentId':agent['agentId'],'videoId':805,'createKey':'motion:legacy-static-fixture','mode':'manual'},701)
            legacy_id=legacy['taskId']
            with database.get_db() as db:
                reserve_hold(db,user_id=701,billing_key='motion:'+legacy_id,job_id='motion:'+legacy_id,segment='MOTION',duration_seconds=120,note='隔离模拟旧重复任务的预占')
            coexist=client.get(static_url,headers=headers(701)).json()
            must(coexist['status']=='playable' and coexist['task']['taskId']==legacy_id and coexist['task']['status']=='queued' and coexist['billing']['status']=='reserved' and coexist['billing']['paidByCurrentUser'],'静态成品与旧排队任务共存时保留当前申请人task和预占')
            must(post(static_url,headers=headers(701)).json()['reused'] and balance(701)==89,'静态与旧预占共存时重复申请不新收费也不冒称已退款')
            lease_old=tasks.claim_for_task(agent['agentId'],legacy_id,str(uuid.uuid4()),'manual')
            tasks.heartbeat(agent['agentId'],legacy_id,lease_old['leaseId'],lease_old['attempt'],'producing')
            producing=client.get(static_url,headers=headers(701)).json()
            must(producing['status']=='playable' and producing['task']['status']=='producing' and producing['billing']['status']=='reserved','已有静态不抹去正在制作的旧任务与资金状态')
            with database.get_db() as db:
                db.execute('UPDATE motion_tasks SET lease_expires_at=0 WHERE id=?',(legacy_id,));tasks.expire(db,agent['agentId'])
            unknown=client.get(static_url,headers=headers(701)).json()
            must(unknown['task']['status']=='execution_unknown' and unknown['billing']['status']=='reserved' and balance(701)==89,'已有静态不擅自把未知远端执行当已停止或退款')
            try:requests.terminate(legacy_id,701,'未确认停止不得退款',False)
            except HTTPException as exc:must(exc.status_code==409 and balance(701)==89,'未知执行需明确确认停止才可终止退款')
            else:raise AssertionError('未确认停止却终止旧预占')
            requests.terminate(legacy_id,701,'隔离旧重复任务已确认无远端进程',True)
            must(client.get(static_url,headers=headers(701)).json()['billing']['status']=='released' and balance(701)==100,'静态共存旧任务按既有安全终止规则退回并继续可查')
            with patch.object(static_registry,'asset_root',lambda:RUNTIME/'unbuilt-dist'):
                unavailable=client.get(static_url,headers=headers(701)).json()
                must(unavailable['status']=='unavailable' and not unavailable['canApply'] and not unavailable['staticMotions'],'没有实际served构建资源不伪称可播放')
                must(post(static_url,headers=headers(701)).status_code==409 and balance(701)==100,'成品存在但构建资源丢失不再次收制作费')
            asset=static_root/'articles/805/index.html';asset.unlink()
            must(client.get(static_url,headers=headers(701)).json()['staticAvailability']=='unavailable' and post(static_url,headers=headers(701)).status_code==409,'本篇静态文件缺失进入待修复并拒绝扣款')
            asset.write_bytes(static_files['articles/805/index.html'])
            must(client.get(static_url).json()['status']=='playable','静态资源补回后恢复可播放且不重建任务')
            for name in ('articles/805/scene.js','runtime/om-engine.js'):
                asset=static_root/name;original=asset.stat();raw_asset=static_files[name]
                asset.write_bytes(raw_asset[:-1]+b'!');os.utime(asset,ns=(original.st_atime_ns,original.st_mtime_ns))
                invalid=client.get(static_url,headers=headers(701)).json()
                must(invalid['staticAvailability']=='unavailable' and not invalid['canApply'] and post(static_url,headers=headers(701)).status_code==409,'同长度且恢复mtime的'+name+'篡改仍使缓存失效并禁扣款')
                asset.write_bytes(raw_asset)
                must(client.get(static_url).json()['status']=='playable',name+'恢复原哈希后重新验证可播放')
            static_manifest_json.unlink()
            must(client.get(static_url,headers=headers(701)).json()['status']=='unavailable' and post(static_url,headers=headers(701)).status_code==409,'已登记成品资产清单缺失不转为付费重制作')
            static_manifest_json.write_text(json.dumps(static_manifest))
            registry_text=static_json.read_text();static_json.write_text('{invalid')
            must(client.get(static_url,headers=headers(701)).json()['staticAvailability']=='unknown' and post(static_url,headers=headers(701)).status_code==409,'成品登记损坏时先停收费而不相信客户端')
            static_json.write_text(registry_text)
            old_quote=client.get(static_url,headers=headers(701)).json()['quote_key']
            with database.get_db() as db:db.execute("UPDATE analyses SET content_markdown=content_markdown || ' 新版本' WHERE id=1805")
            stale=client.get(static_url,headers=headers(701)).json()
            must(stale['status']=='not_requested' and stale['staticAvailability']=='none' and stale['canApply'],'正文来源变化时旧静态成品不冒充新目标')
            must(client.post(static_url,headers=headers(701),json={'quote_key':old_quote,'hasStaticMotion':True}).status_code==409 and balance(701)==100,'客户端自报静态成品及旧来源确认均不能绕过服务端')
            fresh=post(static_url,headers=headers(701)).json()
            must(not fresh['reused'] and balance(701)==89,'新来源明确确认后可正常申请且仅预占一次')
            requests.terminate(fresh['task']['taskId'],701,'静态过期来源测试收尾',True)
            with database.get_db() as db:
                db.execute("UPDATE analyses SET content_markdown='# 隔离文章\n测试因果内容' WHERE id=1805")
                old_content=json.loads(db.execute('SELECT content_json FROM analyses WHERE id=1805').fetchone()['content_json'])
                changed_content=json.loads(json.dumps(old_content));changed_content['structure']['components'][0]['title']='组件已更新'
                db.execute('UPDATE analyses SET content_json=? WHERE id=1805',(json.dumps(changed_content),))
            changed_state=client.get(static_url,headers=headers(701)).json()
            must(changed_state['staticAvailability']=='none' and changed_state['canApply'],'取材组件变化时不复用旧静态成品')
            with database.get_db() as db:
                db.execute('UPDATE analyses SET content_json=? WHERE id=1805',(json.dumps(old_content),))
                db.execute("UPDATE analyses SET is_official=0,version_status='superseded' WHERE id=1805")
                current_content=json.loads(json.dumps(old_content));current_content['structure']['source_analysis_id']=1806
                db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(1806,805,'测试专题','typed-writing:test','# 隔离文章\n测试因果内容',?,1,'current','published')",(json.dumps(current_content),))
            replaced=client.get(static_url,headers=headers(701)).json()
            must(replaced['staticAvailability']=='none' and replaced['canApply'],'同正文组件但当前专题ID变化仍不串用旧成品')
            with database.get_db() as db:
                db.execute('DELETE FROM analyses WHERE id=1806');db.execute("UPDATE analyses SET is_official=1,version_status='current' WHERE id=1805")
            must(client.get(static_url).json()['status']=='playable' and balance(701)==100,'恢复原正式来源后静态成品仍可读且测试预占已退回')
        legacy_url = '/api/videos/807/motion-request'
        legacy_request = post(legacy_url, headers=headers(701)).json()
        legacy_task = legacy_request['task']['taskId']
        legacy_claim = post('/api/motion-agent/v1/claims', headers=agent_headers,
                            json={'claimKey': str(uuid.uuid4())}).json()
        must(legacy_claim['taskId'] == legacy_task, '旧样包领取独立读者任务')
        binding = legacy_request['binding']
        html = b'<!doctype html><p>isolated legacy motion package</p>'
        files = [{'path': 'index.html', 'bytes': len(html), 'sha256': hashlib.sha256(html).hexdigest()}]
        legacy_manifest = {
            'schema': 'motion-package/v1', 'entry': 'index.html', 'taskId': legacy_task,
            'inputSha256': legacy_claim['inputSha256'], 'binding': binding,
            'title': '隔离旧样包', 'scope': '测试旧包上传边界',
            'producer': {'name': 'test-producer', 'version': '1'}, 'files': files,
            'qa': {'schema': 'motion-qa/v1', 'passed': True, 'articleSha256': binding['articleSha256'],
                   'filesSha256': tasks.digest(tasks.encoded(files))},
        }
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as zipped:
            zipped.writestr('index.html', html)
            zipped.writestr('manifest.json', json.dumps(legacy_manifest))
        legacy_raw = archive.getvalue()
        artifact_url, upload_headers, response = seal_upload(legacy_claim, legacy_raw)
        must(response.status_code == 200 and balance(701) == 89
             and client.get(legacy_url).json()['billing']['status'] == 'reserved',
             '拒绝前旧样包任务确实已预占且已封包')
        rejected = client.put(artifact_url, headers=upload_headers, content=legacy_raw)
        must(rejected.status_code == 422 and 'new packages must declare a J28 adapter' in rejected.json()['detail'],
             '新上传拒绝缺少J28适配器的旧样包')
        must(client.get(legacy_url).json()['billing']['status'] == 'released' and balance(701) == 100
             and client.get('/api/videos/807/motions').json()['items'] == [],
             '拒绝旧样包释放预占、不结算且不发布')
        endpoint='/api/videos/802/motion-request'
        must(post(endpoint).status_code==401,'匿名申请拒绝')
        must(post(endpoint,headers=headers(703)).status_code==403,'未验证邮箱拒绝')
        must(post(endpoint,headers=headers(704)).status_code==409 and balance(704)==0,'余额不足不建任务不扣款')
        for vid in (803,804):
            r=post(f'/api/videos/{vid}/motion-request',headers=headers(701))
            must(r.status_code==409,f'{vid}缺专题或空组件拒绝申请')
        saved=os.environ.pop('BLIH_PHASE1_PRICES_JSON')
        must(not client.get(endpoint).json()['canApply'] and post(endpoint,headers=headers(701)).status_code==409,'未配置价格不猜价')
        os.environ['BLIH_PHASE1_PRICES_JSON']=saved
        for invalid in (0,-1,None):
            bad=json.loads(saved)
            if invalid is None: bad.pop('MOTION')
            else: bad['MOTION']=invalid
            os.environ['BLIH_PHASE1_PRICES_JSON']=json.dumps(bad)
            quoted=client.get(endpoint,headers=headers(701)).json()
            must(not quoted['canApply'] and not quoted['quote']['configured'],f'动画配置{invalid}界面门槛不可申请')
            must(post(endpoint,headers=headers(701)).status_code==409 and balance(701)==100,f'动画配置{invalid}业务409且余额未动')
        os.environ['BLIH_PHASE1_PRICES_JSON']=saved
        confirmed = client.get(endpoint,headers=headers(701)).json()['quote_key']
        must(client.post(endpoint,headers=headers(701)).status_code==409,'未确认动画报价不扣款')
        changed=json.loads(saved);changed['MOTION']=30
        os.environ['BLIH_PHASE1_PRICES_JSON']=json.dumps(changed)
        must(client.post(endpoint,headers=headers(701),json={'quote_key':confirmed}).status_code==409 and balance(701)==100,'确认后调价409且不预占新价')
        os.environ['BLIH_PHASE1_PRICES_JSON']=saved
        def apply(uid): return post(endpoint,headers=headers(uid))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(apply,(701,702)))
        must(all(r.status_code==200 for r in responses),'两个读者并发申请成功返回同一任务')
        bodies=[r.json() for r in responses]; task_id=bodies[0]['task']['taskId']
        must(bodies[1]['task']['taskId']==task_id and sum(not b['reused'] for b in bodies)==1,'同一目标只建一个制作任务')
        payer=701 if balance(701)==89 else 702
        must(balance(701)+balance(702)==189,'两个读者总共只预占11测试积分')
        with database.get_db() as db:
            admissions_before=db.execute("SELECT count(*) n FROM runtime_daily_admissions WHERE kind='motion'").fetchone()['n']
            must(db.execute("SELECT count(*) n FROM runtime_daily_admissions WHERE kind='motion' AND admission_key=?",(task_id,)).fetchone()['n']==1,'多人复用在途任务仅占一个日名额')
        must(post(endpoint,headers=headers(payer)).json()['reused'],'重复点击复用且不重复收费')
        with database.get_db() as db:
            must(db.execute("SELECT count(*) n FROM runtime_daily_admissions WHERE kind='motion'").fetchone()['n']==admissions_before,'重复点击日名额不增加')
        must(client.get('/api/videos/801/motion-request').json()['status']=='not_requested','P2申请不串P1状态')
        ah={'X-Motion-Agent-Token':agent['token']}
        claim=post('/api/motion-agent/v1/claims',headers=ah,json={'claimKey':str(uuid.uuid4())}).json()
        must(claim['taskId']==task_id,'受限制作身份领取读者任务')
        lease={'leaseId':claim['leaseId'],'attempt':claim['attempt']}
        post(f'/api/motion-agent/v1/tasks/{task_id}/heartbeat',headers=ah,json={**lease,'phase':'producing'})
        must(client.get(endpoint).json()['status']=='producing','读者可见制作中')
        import motion_local_delivery as local
        import motion_deliver as delivery
        binding = bodies[0]['binding']
        title = '隔离测试动画'
        state=RUNTIME/'local-state';state.mkdir()
        input_response=client.get(f'/api/motion-agent/v1/tasks/{task_id}/input',headers=delivery.lease_headers(ah,{'claim':claim}))
        must(input_response.status_code==200 and delivery.sha(input_response.content)==claim['inputSha256'],'领取输入字节与冻结来源一致')
        (state/'input.json').write_bytes(input_response.content)
        local.save(state/'state.json',{'videoId':802,'origin':'http://testserver','claim':claim,'uploadKey':str(uuid.uuid4())})
        source=delivery.source_for(json.loads((state/'state.json').read_bytes()),state)
        must(source['video']['page_number']==2 and source['analysis']['id']==1802,'M3标准输入严格绑定P2正式专题')
        maker=RUNTIME/'maker';local.request(state,maker,framework=local.form.V1)
        content=local.form.read(maker/'content-form.json');content['theme']=title
        content['steps'][0].update(name='原因和结果',summary='测试因果内容',quote='测试因果内容',
            fieldPaths=['structure.components[0]'],start=0,boundaryEnd=3,motionEnd=2,timeSource='authored')
        local.save(maker/'content-form.json',content)
        (maker/'scene.js').write_text("export default {prepareFrame(){},resize(){}};\n")
        # request source is for reading only, not part of the maker submission.
        (maker/'source.json').unlink()
        handoff=RUNTIME/'handoff';local.submit(maker,handoff);local.receive(state,handoff)
        assembled=state/'accepted/assembled'
        presentation=json.loads((assembled/'presentation.json').read_bytes())
        from motion_scene_interface import verify_assembled
        pinned=assembled/'runtime.js';original=pinned.read_bytes();pinned.chmod(0o600);pinned.write_bytes(original+b'/*tampered*/')
        try: verify_assembled(assembled,binding)
        except ValueError: pass
        else: raise AssertionError('公共框架篡改必须拒绝')
        pinned.write_bytes(original)
        must(verify_assembled(assembled,binding)['status']=='verified','恢复固定公共框架后可校验')
        files = []
        for path in sorted(assembled.rglob('*')):
            if path.is_file():
                data = path.read_bytes()
                files.append({'path': path.relative_to(assembled).as_posix(),
                              'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        qa_path = RUNTIME / 'standard-qa.json'
        # 合成回执只验证隔离封包与结算，不作为视觉QA。
        qa_path.write_text(tasks.encoded({
            'schema': 'motion-qa/v1', 'passed': True, 'articleSha256': binding['articleSha256'],
            'filesSha256': tasks.digest(tasks.encoded(files)),
        }), encoding='utf-8')
        raw = build_package({'claim': claim}, source, assembled, qa_path, title, '测试来源绑定',
                            {'name': 'test-producer', 'version': 'j28-standard-v1+scene-interface-v1'})
        artifact_url, upload_headers, r = seal_upload(claim, raw)
        must(r.status_code==200 and client.get(endpoint).json()['status']=='awaiting_review' and client.get(endpoint).json()['billing']['status']=='reserved','完成制作待验收仍只预占')
        r=client.put(artifact_url,headers=upload_headers,content=raw)
        must(r.status_code==200,'真实ZIP经通道校验后验收发布' if r.status_code==200 else r.text)
        must(client.get(endpoint).json()['status']=='playable' and client.get(endpoint).json()['billing']['status']=='settled','发布同事务结算')
        must(client.put(artifact_url,headers=upload_headers,content=raw).status_code==200 and balance(701)+balance(702)==189,'重复交付不重复结算')
        item=client.get('/api/videos/802/motions').json()['items'][0]
        must(item['adapterVersion'] == 'j28-standard-v1' and item['presentation'] == presentation and item.get('contentForm'),
             '发布成品回读当前J28标准适配器和同包展示内容')
        must(client.get(item['playerPath']).status_code==200 and client.get('/api/videos/801/motions').json()['items']==[],'真实播放器HTTP可读且P1无P2动画')
        os.environ.pop('BLIH_PHASE1_PRICES_JSON')
        must(post(endpoint,headers=headers(704)).json()['reused'],'已有成品余额不足且价格未配置仍复用免费阅读')
        os.environ['BLIH_PHASE1_PRICES_JSON']=saved
        # 独立P1走失败退款；明确已停止，不把未知远程进程直接释放。
        p1=post('/api/videos/801/motion-request',headers=headers(701)).json()
        t1=p1['task']['taskId']; c1=post('/api/motion-agent/v1/claims',headers=ah,json={'claimKey':str(uuid.uuid4())}).json()
        r=post(f'/api/motion-agent/v1/tasks/{t1}/failure',headers=ah,json={'leaseId':c1['leaseId'],'attempt':c1['attempt'],'code':'not_suitable','productionStopped':True})
        must(r.status_code==200 and client.get('/api/videos/801/motion-request').json()['billing']['status']=='released','无法制作释放该项预占')
        again=post('/api/videos/801/motion-request',headers=headers(701)).json(); t2=again['task']['taskId']
        requests.terminate(t2,701,'隔离测试超时终止',True); requests.terminate(t2,701,'重复终止',True)
        must(balance(701)+balance(702)==189,'终止和重复终止只退一次')
        must(post('/api/admin/motion/tasks/'+t2+'/terminate',headers=headers(701),json={'reason':'越权','confirmedStopped':True}).status_code==403,'普通读者无法调用管理员终止')
        must(post('/api/admin/motion/tasks/'+t2+'/terminate',headers=ah,json={'reason':'越权','confirmedStopped':True}).status_code==403,'制作身份无法调用管理员接口')
        # 来源更新后旧成品不冒充新专题。
        with database.get_db() as db:
            db.execute("UPDATE analyses SET content_markdown=content_markdown || ' 来源改版' WHERE id=1802")
        must(client.get(endpoint).json()['status']=='not_requested' and client.get('/api/videos/802/motions').json()['items']==[], '专题来源变化隐藏旧动画，不冒充新版本')
        old=client.get(endpoint,headers=headers(payer)).json()['previousRequests']
        must(bool(old) and old[0]['billing']['status']=='settled','专题换版后旧来源已结算任务仍可追溯')
        # 新排队任务被撤销身份时释放预占。
        pending=post('/api/videos/801/motion-request',headers=headers(702)).json()
        auth.revoke_agent(agent['agentId'])
        must(client.get('/api/videos/801/motion-request').json()['billing']['status']=='released', '制作身份撤销对未开工任务退款')
        must(balance(701)+balance(702)==189,'撤销任务不影响已发布项目结算')
    # 真实业务验证赠额回调幂等：不启动Core，不将其冒充邮件全链。
    with database.get_db() as db:
        db.execute("UPDATE users SET auth_user_id=? WHERE id=704", ('isolated-verified-core-user',))
    must(mature_auth.grant_signup_bonus_for_verified_user(business_user_id=704) is None and balance(704)==0,
         '只有业务ID而没有已绑定的Core身份不发赠分')
    for _ in range(2):
        mature_auth.grant_signup_bonus_for_verified_user(
            business_user_id=704, auth_user_id='isolated-verified-core-user')
    must(balance(704)==300,'已验证业务回调重复只赠300积分一次')
    with database.get_db() as db:
        must(all(reconcile_user(db,uid)['ok'] for uid in (701,702,704)),'积分分录与余额全部对账一致')
    (REPORT/'motion-test-results.json').write_text(json.dumps({'status':'PASS','identity_note':'仅身份在HTTP测试中注入；真实业务路由、来源冻结、ZIP验收、数据库和账本，未启动Core/SMTP','tests':results},ensure_ascii=False,indent=2))
    print(json.dumps({'status':'PASS','tests':len(results),'report':str(REPORT/'motion-test-results.json')},ensure_ascii=False))
finally:
    shutil.rmtree(RUNTIME)
