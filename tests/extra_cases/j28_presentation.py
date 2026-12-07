"""J28新包校验/隔离上传/公开读取/历史成品兼容。只写自动清理的独立小库。"""
from __future__ import annotations
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path(os.environ['BILIUP_TEST_REPORT_DIR'])
REPORT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT/'server'))
checks = []
def check(label, value):
    assert value, label
    checks.append(label)
def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

with tempfile.TemporaryDirectory(prefix='isolated-', dir=REPORT) as isolated:
    runtime = Path(isolated)
    os.environ['BLIH_DATA_DIR'] = str(runtime/'data')
    os.environ.pop('BLIH_PUBLIC_ACCOUNTS_ENABLED', None)
    from app.main import app
    from app.core import database, config
    from app.services import motion_tasks as tasks, motion_packages as packages, motion_agent_auth as auth
    from app.services.motion_presentation import validate
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    config.CONFIG_DIR = runtime/'config'
    config.CONFIG_DIR.mkdir()
    policy = config.CONFIG_DIR/'motion-channel-policy.json'
    policy.write_text(encoded({'format':'bili-motion-channel-policy/v1', **packages._LIMITS}))
    policy.chmod(0o600)
    with database.get_db() as db:
        db.execute("INSERT INTO users(id,email,role,credits) VALUES(701,'isolated@example.invalid','admin',123)")
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,'test-creator','隔离UP')")
        db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at,duration) VALUES(801,'BV1234567890',1,'隔离输入','https://example.invalid',1,'2026-11-18',120)")
        db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES('BV1234567890',1,'standalone')")
        components=[{'component_id':'core','type':'causal_chain','title':'测试关系','steps':[{'label':'原因'},{'label':'结果'}]}]
        content={'structure':{'status':'completed','source_analysis_id':1801,'components':components}}
        db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(1801,801,'测试专题','typed-writing:test','# 隔离文章\n测试因果内容',?,1,'current','published')",(encoded(content),))
        frozen=tasks.freeze(db,801)
    binding=frozen['binding']
    agent=auth.create_agent('isolated-j28-producer',3600,701)
    agent_headers={'X-Motion-Agent-Token':agent['token']}
    presentation={'schema':'motion-presentation/v1','binding':binding,'title':'隔离动画',
        'capabilities':{'inspect':True,'theme':False,'accent':False},
        'steps':[{'id':'cause','title':'原因','text':'原因使结果变化。','sourceQuote':'测试因果内容','fieldPaths':['structure.components[0]'], 'start':0,'boundaryEnd':3,'motionEnd':2.1,'timeSource':'authored'},
                 {'id':'effect','title':'结果','text':'变化结束后停驻。','sourceQuote':'测试因果内容','fieldPaths':['structure.components[0]'],'start':3,'boundaryEnd':8,'motionEnd':6.4,'timeSource':'timeline'}]}
    def new_task():
        return tasks.create_task({'agentId':agent['agentId'],'videoId':801,'createKey':str(uuid.uuid4()),'mode':'manual'},701)
    def task_row(ident):
        with database.get_db() as db:
            return db.execute('select * from motion_tasks where id=?',(ident,)).fetchone()
    def manifest(task, adapter='j28-standard-v1'):
        data=b'<!doctype html><p>isolated immutable scene</p>'
        files=[{'path':'index.html','bytes':len(data),'sha256':packages.sha(data)}]
        canonical=json.dumps(sorted(files,key=lambda f:f['path']),ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
        value={'schema':'motion-package/v1','entry':'index.html','taskId':task['id'],'inputSha256':task['input_sha256'],'binding':binding,'title':'隔离动画','scope':'正式来源绑定','producer':{'name':'isolated-test','version':'1'},'files':files,
            'qa':{'schema':'motion-qa/v1','passed':True,'articleSha256':binding['articleSha256'],'filesSha256':packages.sha(canonical)},'adapterVersion':adapter,'presentation':copy.deepcopy(presentation)}
        return value,data
    def archive(value, data):
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as z:
            z.writestr('index.html',data)
            z.writestr('manifest.json',encoded(value))
        return out.getvalue()
    # 已集成旧包按历史状态植入隔离库/文件；不经新上传规则，不修改任何原历史包。
    legacy_task=new_task(); legacy=task_row(legacy_task['taskId'])
    old_manifest,data=manifest(legacy)
    old_manifest.pop('adapterVersion');old_manifest.pop('presentation')
    legacy_id=str(uuid.uuid4())
    legacy_dir=packages.root()/'artifacts'/legacy_id
    legacy_dir.mkdir(parents=True)
    (legacy_dir/'index.html').write_bytes(data)
    (legacy_dir/'manifest.json').write_text(encoded(old_manifest))
    legacy_hash=packages.sha(data)
    with database.get_db() as db:
        db.execute("INSERT INTO motion_artifacts(id,task_id,package_sha256,manifest_json,binding_json,storage_key,title,status,created_at) VALUES(?,?,?,?,?,?,?,'integrated',?)",(legacy_id,legacy['id'],packages.sha(archive(old_manifest,data)),encoded(old_manifest),encoded(binding),legacy_id,'历史隔离成品',time.time()))
        db.execute("UPDATE motion_tasks SET status='integrated',artifact_id=? WHERE id=?",(legacy_id,legacy['id']))
    with TestClient(app) as client:
        def motions():
            r=client.get('/api/videos/801/motions')
            check('motions返回JSON与no-store',r.status_code==200 and r.headers.get('cache-control')=='no-store')
            return r.json()['items']
        old=motions()[0]
        check('历史包无新契约仍公开',old['artifactId']==legacy_id and old['presentation'] is None and old['adapterVersion'] is None)
        old_asset=client.get('/api/motion-assets/'+legacy_id+'/index.html')
        check('历史不可变文件原字节可读',old_asset.status_code==200 and packages.sha(old_asset.content)==legacy_hash)
        current_task=new_task();current=task_row(current_task['taskId'])
        base,data=manifest(current)
        # 一个真实reservation逐一校验；畸形ZIP均应422，不占用额外并发/限频槽。
        matrix=[('有效Standard',None,True),('有效OM',lambda m:m.update(adapterVersion='j28-om-v1'),True),
          ('错专题binding',lambda m:m['presentation']['binding'].update(analysisId=99999),False),
          ('重复step',lambda m:m['presentation']['steps'][1].update(id='cause'),False),
          ('倒置边界',lambda m:m['presentation']['steps'][0].update(boundaryEnd=0),False),
          ('重叠步骤',lambda m:m['presentation']['steps'][1].update(start=2),False),
          ('运动超界',lambda m:m['presentation']['steps'][0].update(motionEnd=3.1),False),
          ('非有限时间',lambda m:m['presentation']['steps'][0].update(motionEnd=float('nan')),False),
          ('缺来源字段',lambda m:m['presentation']['steps'][0].pop('fieldPaths'),False),
          ('空来源字段',lambda m:m['presentation']['steps'][0].update(fieldPaths=[]),False),
          ('缺引用字段',lambda m:m['presentation']['steps'][0].pop('sourceQuote'),False),
          ('布尔时间',lambda m:m['presentation']['steps'][0].update(start=True),False),
          ('未知时间正确降级',lambda m:m['presentation']['steps'][0].update(motionEnd=None,timeSource='unknown'),True),
          ('未知时间缺终点键拒绝',lambda m:(m['presentation']['steps'][0].update(timeSource='unknown'),m['presentation']['steps'][0].pop('motionEnd')),False),
          ('未知时间不得伪精确',lambda m:m['presentation']['steps'][0].update(timeSource='unknown'),False),
          ('新上传旧契约包拒绝',lambda m:(m.pop('adapterVersion'),m.pop('presentation')),False)]
        # 深拷贝保留manifest.binding与presentation.binding相互独立，故错绑定不是同时改两边。
        with packages.UploadReservation(agent['agentId'],current['id'],1,'matrix-only',packages.sha(b'matrix')) as reservation:
            for index,(label,mutate,expected) in enumerate(matrix):
                m=json.loads(encoded(base))
                if mutate:mutate(m)
                p=reservation.directory/('case-'+str(index)+'.zip')
                p.write_bytes(archive(m,data));reservation.register(p)
                try:
                    result,stage=packages.validate_archive(p,current)
                    accepted=True
                except HTTPException as exc:
                    check(label+'准确422',exc.status_code==422)
                    accepted=False
                check(label+'接纳结论',accepted is expected)
        malformed=copy.deepcopy(presentation)
        malformed['steps'][0]['timeSource']='unknown'
        malformed['steps'][0].pop('motionEnd')
        try:
            validate(malformed,binding)
            raise AssertionError('missing motionEnd accepted')
        except ValueError:
            check('缺motionEnd抛准确ValueError而非KeyError',True)
        # 在隔离历史manifest中植入残缺展示字段，公开读取须降级，不让旧成品消失。
        broken_old={**old_manifest,'presentation':malformed}
        with database.get_db() as db:
            db.execute('UPDATE motion_artifacts SET manifest_json=? WHERE id=?',(encoded(broken_old),legacy_id))
        check('历史残缺展示字段公开降级',motions()[0]['presentation'] is None)
        with database.get_db() as db:
            db.execute('UPDATE motion_artifacts SET manifest_json=? WHERE id=?',(encoded(old_manifest),legacy_id))
        # 原领取->上传->公开motions链；不模拟鉴别、不模拟freeze、不调用模型。
        r=client.post('/api/motion-agent/v1/claims',json={'claimKey':'j28-current-claim','mode':'manual'},headers=agent_headers)
        check('真实受限身份领取',r.status_code==200)
        claim=r.json()
        check('领取目标任务准确',claim['taskId']==current['id'])
        raw=archive(base,data)
        upload_headers={**agent_headers,'X-Motion-Lease-Id':claim['leaseId'],'X-Motion-Attempt':str(claim['attempt']),'X-Motion-Package-Sha256':packages.sha(raw),'X-Motion-Upload-Key':'j28-current-upload'}
        r=client.put('/api/motion-agent/v1/tasks/'+claim['taskId']+'/artifact',content=raw,headers=upload_headers)
        check('真实新J28包上传集成',r.status_code==200 and r.json()['status']=='integrated')
        artifact_id=r.json()['artifactId']
        item=motions()[0]
        check('公开motion带准确标题文字及适配版本',item['artifactId']==artifact_id and item['presentation']==presentation and item['adapterVersion']=='j28-standard-v1')
        r=client.get(item['playerPath'])
        check('新包隔离宿主可读且CSP保留',r.status_code==200 and 'sandbox allow-scripts allow-same-origin' in r.headers.get('content-security-policy',''))
        r=client.get('/api/motion-assets/'+artifact_id+'/index.html')
        check('新包资源字节正确',r.status_code==200 and r.content==data)
        r=client.put('/api/motion-agent/v1/tasks/'+claim['taskId']+'/artifact',content=raw,headers=upload_headers)
        check('同包重传幂等',r.status_code==200 and r.json()['artifactId']==artifact_id)
        # 再提交一个旧契约新包应失败，当前新成品和历史字节不能受损。
        bad_task=new_task()
        r=client.post('/api/motion-agent/v1/claims',json={'claimKey':'j28-bad-new-claim','mode':'manual'},headers=agent_headers)
        bad_claim=r.json();bad_row=task_row(bad_claim['taskId'])
        bad,data=manifest(bad_row);bad.pop('adapterVersion');bad.pop('presentation');bad_raw=archive(bad,data)
        r=client.put('/api/motion-agent/v1/tasks/'+bad_claim['taskId']+'/artifact',content=bad_raw,headers={**agent_headers,'X-Motion-Lease-Id':bad_claim['leaseId'],'X-Motion-Attempt':str(bad_claim['attempt']),'X-Motion-Package-Sha256':packages.sha(bad_raw),'X-Motion-Upload-Key':'j28-bad-new-upload'})
        check('真实上传旧契约新包422',r.status_code==422)
        check('失败上传未替换当前成品',motions()[0]['artifactId']==artifact_id)
        check('历史成品字节始终不改',packages.sha((legacy_dir/'index.html').read_bytes())==legacy_hash)
        with database.get_db() as db:
            check('没有收费任务或积分交易',db.execute('select count(*) n from jobs').fetchone()['n']==0 and db.execute('select count(*) n from credit_transactions').fetchone()['n']==0)
            check('测试身份积分不变',db.execute('select credits from users where id=701').fetchone()['credits']==123)
    result={'passed':len(checks),'checks':checks,'scope':'真实ASGI+SQLite+身份+来源freeze+ZIP reservation+上传+公开motions/资源；仅合成身份/文章/任务，不生产/不模型/不浏览器；旧包为直接植入的隔离历史fixture','limitations':['fieldPaths仅格式校验，未证明引用内容语义真实','无浏览器播放验收']}
    (REPORT/'evidence.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(json.dumps(result,ensure_ascii=False))
