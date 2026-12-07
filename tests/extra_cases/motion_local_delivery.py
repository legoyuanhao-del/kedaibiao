"""J31 bounded local handoff/real ASGI integration. No production writes/models.

Uses the tracked legacy example and an isolated article. Stops at the real-QA gate.
"""
import asyncio, json, os
from pathlib import Path
import shutil, sys, tempfile, uuid
ROOT=Path(__file__).resolve().parents[2]
OUT=Path(os.environ['BILIUP_TEST_REPORT_DIR'])
OUT.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(ROOT/'scripts'))
import motion_local_delivery as local,motion_deliver as cli,motion_content_form as form,motion_scene_interface as interface
checks=[]
def check(name,ok):
    assert ok,name
    checks.append(name)
def rejected(name,fn):
    try:fn()
    except (ValueError,FileNotFoundError,KeyError):checks.append(name);return
    raise AssertionError('not rejected: '+name)
def write(path,value):path.write_bytes(cli.canonical(value))
with tempfile.TemporaryDirectory(prefix='local-test-',dir=OUT) as temporary:
    runtime=Path(temporary);os.environ['BLIH_DATA_DIR']=str(runtime/'data');os.environ['BLIH_PUBLIC_ACCOUNTS_ENABLED']='false'
    sys.path.insert(0,str(ROOT/'server'))
    import httpx
    from app.main import app
    from app.core import database,config
    from app.services import motion_tasks as tasks,motion_agent_auth as auth,motion_packages as packages,motion_content_form as validation
    example=runtime/'example'
    example.mkdir();(example/'maker').mkdir()
    local.save(example/'source.json',{'video':{'bvid':'BV1234567890'},'quoteChoices':['隔离因果正文']})
    (example/'maker/scene.js').write_text('export default {prepareFrame(){},resize(){}};\n')
    legacy=json.loads((example/'source.json').read_bytes())
    article="\n\n".join(legacy['quoteChoices'])
    component={'component_id':'isolated-flow','type':'causal_chain','title':'隔离结构'}
    content={'structure':{'status':'completed','source_analysis_id':477,'components':[component]}}
    with database.get_db() as db:
        db.execute("INSERT INTO users(id,email,role,credits) VALUES(1,'local-isolated@example.invalid','admin',123)")
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,'local-mid','隔离 UP')")
        db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at) VALUES(69,?,1,'隔离文章','https://example.invalid',1,'2026-11-18')",(legacy['video']['bvid'],))
        db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(477,69,'隔离专题','typed-writing:test',?,?,1,'current','published')",(article,json.dumps(content)))
    config.CONFIG_DIR=runtime/'config';config.CONFIG_DIR.mkdir()
    policy=config.CONFIG_DIR/'motion-channel-policy.json';write(policy,{'format':'bili-motion-channel-policy/v1',**packages._LIMITS});policy.chmod(0o600)
    agent=auth.create_agent('isolated-local-picture-form',3600,1)
    task=tasks.create_task({'agentId':agent['agentId'],'videoId':69,'createKey':str(uuid.uuid4()),'mode':'manual'},1)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://isolated.test',timeout=30) as client:
            state=runtime/'state';state.mkdir();await cli.prepare(client,agent['token'],state,69,'https://isolated.test',task['taskId'])
            public=runtime/'request';local.request(state,public,framework=form.V1)
            check('request无token/lease/uploadKey',not any(k in (public/'job.json').read_text() for k in ('token','leaseId','uploadKey')))
            maker=example/'maker';shutil.copyfile(public/'job.json',maker/'job.json')
            content=form.blank(state/'input.json');content['theme']='隔离文字层';content['steps'][0].update(name='第一步',summary='隔离因果正文',quote='隔离因果正文',fieldPaths=['structure.components[0]'],start=0,boundaryEnd=3,motionEnd=2,timeSource='authored');write(maker/'content-form.json',content)
            handoff=runtime/'handoff';local.submit(maker,handoff)
            check('submit原样重试幂等',local.submit(maker,handoff)['reused'])
            incomplete=runtime/'incomplete';incomplete.mkdir();rejected('无完成标记不能收',lambda:local.receive(state,incomplete))
            result=local.receive(state,handoff);check('完整接收等待真实QA',result['status']=='awaiting_real_qa')
            check('receive重试同一包',local.receive(state,handoff)['handoffSha256']==result['handoffSha256'])
            (state/'local-receive.json').unlink()
            check('原子接收后登记中断可恢复',local.receive(state,handoff)['handoffSha256']==result['handoffSha256'])
            assets=state/'accepted/assembled';source=cli.source_for(json.loads((state/'state.json').read_bytes()),state)
            m=json.loads((assets/'assets/form-declaration.json').read_bytes());pres=json.loads((assets/'presentation.json').read_bytes())
            check('服务器纯校验同包框架/文字/真来源通过',validation.validate(m,pres,lambda name:(assets/name).read_bytes(),source)==m)
            rejected('坏声明不能降级',lambda:validation.validate({**m,'frameworkSha256':'0'*64},pres,lambda name:(assets/name).read_bytes(),source))
            changed=dict(source);changed['analysis']={**source['analysis'],'content_markdown':''}
            rejected('引文不在冻结正文拒绝',lambda:validation.validate(m,pres,lambda name:(assets/name).read_bytes(),changed))
            changed_job=json.loads((handoff/'job.json').read_bytes());changed_job['attempt']+=1
            b=runtime/'bad-maker';shutil.copytree(maker,b);write(b/'job.json',changed_job);bad=runtime/'bad';local.submit(b,bad)
            rejected('任务attempt不匹配拒绝',lambda:local.receive(state,bad))
            for key,value in [('frameworkSha256','0'*64),('inputSha256','0'*64),('taskId',str(uuid.uuid4()))]:
                other=runtime/('bad-'+key);shutil.copytree(maker,other);job=json.loads((maker/'job.json').read_bytes());job[key]=value;write(other/'job.json',job)
                delivered=runtime/('handoff-'+key);local.submit(other,delivered)
                rejected('绑定不匹配拒绝:'+key,lambda:local.receive(state,delivered))
            (handoff/'scene.js').write_bytes(b'changed after completion');rejected('接收独立复核文件SHA',lambda:local.receive(state,handoff))
            files=[{'path':p.relative_to(assets).as_posix(),'bytes':p.stat().st_size,'sha256':cli.sha(p.read_bytes())} for p in sorted(assets.rglob('*')) if p.is_file()]
            qa=runtime/'qa.json';write(qa,{'schema':'motion-qa/v1','passed':True,'testFixture':True,'articleSha256':source['binding']['articleSha256'],'filesSha256':cli.sha(cli.canonical(files))})
            rejected('机械fixture不能冒真实QA放行',lambda:local.qa_ready(state,qa))
            class OldServer:
                async def request(self,method,url,**kwargs):
                    check('旧服务器预检不发送PUT',method=='GET')
                    response=await client.request(method,url,**kwargs);value=response.json();value.pop('contentFormSupport',None);value.pop('contentFormCompatibility',None)
                    return httpx.Response(response.status_code,json=value,request=response.request)
            try:await local.remote('publish',state,agent['token'],OldServer())
            except ValueError as e:check('旧服务器未配套先停上传',str(e)=='LOCAL_SERVER_FRAMEWORK_NOT_READY')
            else:raise AssertionError('unsupported old server accepted')

            import io,zipfile
            # A deliberately mechanical fixture probes server rejection only;
            # it never passes the local real-QA gate or touches production.
            info=json.loads((state/'state.json').read_bytes())
            valid_raw=cli.build_package(info,source,assets,qa,pres['title'],'隔离坏声明拒收探针',{'name':'isolated-negative','version':'scene-interface-v1+picture-form-v1'})
            with zipfile.ZipFile(io.BytesIO(valid_raw)) as original:
                members={n:original.read(n) for n in original.namelist()}
            bad_agent=auth.create_agent('isolated-negative-form',3600,1)
            bad_task=tasks.create_task({'agentId':bad_agent['agentId'],'videoId':69,'createKey':str(uuid.uuid4()),'mode':'manual'},1)
            bad_state=runtime/'bad-state';bad_state.mkdir()
            await cli.prepare(client,bad_agent['token'],bad_state,69,'https://isolated.test',bad_task['taskId'])
            bad_info=json.loads((bad_state/'state.json').read_bytes())
            manifest=json.loads(members['manifest.json']);manifest['taskId']=bad_task['taskId'];manifest['inputSha256']=bad_info['claim']['inputSha256'];manifest['contentForm']['frameworkSha256']='0'*64
            body=io.BytesIO()
            with zipfile.ZipFile(body,'w') as z:
                for name,data in {**members,'manifest.json':cli.canonical(manifest)}.items():
                    record=zipfile.ZipInfo(name);record.external_attr=0o100444<<16;z.writestr(record,data)
            bad_raw=body.getvalue();bad_info['packageSha256']=cli.sha(bad_raw)
            await cli.beat(client,{'X-Motion-Agent-Token':bad_agent['token']},bad_info,True)
            r=await client.put('/api/motion-agent/v1/tasks/'+bad_task['taskId']+'/artifact',content=bad_raw,headers={**cli.lease_headers({'X-Motion-Agent-Token':bad_agent['token']},bad_info),'Content-Type':'application/zip','X-Motion-Package-Sha256':cli.sha(bad_raw),'X-Motion-Upload-Key':bad_info['uploadKey']})
            check('实际服务器坏声明明确422拒绝',r.status_code==422 and 'CONTENT_FORM' in r.text)
            # Explicit finite foreground heartbeat; check deadline and terminal stop.
            with database.get_db() as db:
                original_expiry=db.execute('SELECT lease_expires_at FROM motion_tasks WHERE id=?',(task['taskId'],)).fetchone()['lease_expires_at']
                db.execute('UPDATE motion_tasks SET lease_expires_at=1 WHERE id=?',(task['taskId'],))
            try:await local.remote('heartbeat',state,agent['token'],client)
            except ValueError:checks.append('过期租约停止且不另领任务')
            else:raise AssertionError('expired lease accepted')
            with database.get_db() as db:db.execute('UPDATE motion_tasks SET lease_expires_at=? WHERE id=?',(original_expiry,task['taskId']))
            lease_result=await local.session(state,agent['token'],client,1,1)
            check('前台session有界续租并按截止停止',lease_result['status']=='session_deadline' and lease_result['heartbeats']>=1)

            return {'checks':checks,'status':'awaiting_real_qa',
                'filesSha256':cli.sha(cli.canonical(files)),
                'visualQaRunByThisScript':False,'productionWrites':0,'productionTasksCreated':0}
    result=asyncio.run(run())
    write(OUT/'local-mechanical.json',result)
    print(json.dumps(result,ensure_ascii=False))
