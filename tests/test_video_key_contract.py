"""BV+P与逻辑图退役：隔离真实库/应用/CLI，绝不读取业务库。"""
import os
from pathlib import Path
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]


def test_video_key_contract(tmp_path):
    env={**os.environ,'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_STATIC_MOTION_DIR':str(tmp_path/'data/motion/static'),
         'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false','PYTHONPATH':str(ROOT/'server'),'PYTHONDONTWRITEBYTECODE':'1','TMPDIR':str(tmp_path)}
    p=subprocess.run([sys.executable,'-B',str(__file__),'run'],cwd=ROOT,env=env,text=True,capture_output=True,timeout=100)
    assert p.returncode==0,p.stdout+p.stderr


def run():
    import asyncio, hashlib, json
    import httpx
    from unittest.mock import patch
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.database import init_db,get_db
    from app.core.config import DATA_DIR,LIBRARY_DIR
    from app.core.video_key import make_video_key,parse_video_key
    from app.api import shared,routes_motion
    from app.main import create_app
    from app.services import motion_tasks,motion_agent_auth,motion_requests,jobs
    init_db();sys.path.insert(0,str(ROOT/'scripts'))
    import motion_deliver as delivery
    import motion_local_delivery as local
    bv='BV1MKbY6JECF';single='BV1AsNC6CELD';merged=bv+'::merge_test'
    assert parse_video_key(bv+'_p2')==(bv,2)
    assert parse_video_key(bv+'::p2')==(bv,2)
    assert parse_video_key(merged+'_p3')==(merged,3)
    for invalid in [bv+'_p0',bv+'_p01',bv+'_p-1',bv+'_p9007199254740992',bv+'::p9007199254740992','../'+bv+'_p1']:
        try:parse_video_key(invalid)
        except ValueError:pass
        else:raise AssertionError(invalid)
    LIBRARY_DIR.mkdir(parents=True,exist_ok=True);picture=LIBRARY_DIR/'old-summary.png';picture.write_bytes(b'preserve historical image')
    with get_db() as db:
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,'contract','测试作者')")
        owner=db.execute("INSERT INTO users(username,role,email_verified) VALUES('key_admin','admin',1)").lastrowid
        for vid,bvid,page in [(11,bv,1),(12,bv,2),(13,single,1),(14,merged,3)]:
            db.execute("INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at,duration) VALUES(?,?,?,'same title','https://example.invalid',1,'2026-11-26',60)",(vid,bvid,page))
            db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES(?,?,'standalone')",(bvid,page))
            aid=vid+100
            body={'structure':{'status':'completed','source_analysis_id':aid,'components':[{'component_id':'one','type':'causal_chain','steps':[{'label':'first'},{'label':'next'}]}]}}
            db.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,content_json,is_official,version_status,publication_status) VALUES(?,?,'test','typed-writing:test','original source',?,1,'current','published')",(aid,vid,json.dumps(body)))
        old_id=db.execute("INSERT INTO artifacts(video_id,artifact_type,path,format) VALUES(11,'summary_image',?,'png')",(str(picture),)).lastrowid
        schemas=db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    app=create_app()
    paths={r.path for r in app.routes if hasattr(r,'path')}
    assert not any('generate-image' in p for p in paths)
    assert not hasattr(__import__('app.api.routes_admin',fromlist=['x']),'_job_generate_summary_image')
    assert not (ROOT/'server/app/services/image_gen.py').exists()
    with TestClient(app) as client:
        for vid,bvid,page in [(11,bv,1),(12,bv,2),(13,single,1),(14,merged,3)]:
            key=make_video_key(bvid,page)
            for alias in [key,str(vid)]:
                response=client.get('/api/videos/'+alias);assert response.status_code==200,response.text
                video=response.json()['video'];assert (video['id'],video['video_key'],video['page_number'])==(vid,key,page)
                for suffix in ['motions','static-motions','motion-request']:
                    r=client.get('/api/videos/'+alias+'/'+suffix);assert r.status_code==200,(alias,suffix,r.text)
                    assert r.json()['video_key']==key and r.json()['pageNumber']==page
            assert client.get('/api/videos/by-bvid/'+bvid+'/detail',params={'p':page}).json()['video']['video_key']==key
        assert client.get('/api/videos/'+bv).status_code==404
        assert client.get('/api/videos/'+single).json()['video']['id']==13
        for path in [bv+'_p9','9999']:
            assert client.get('/api/videos/'+path).status_code==404
            assert client.get('/api/videos/'+path+'/motions').status_code==404
        assert client.get('/api/videos/'+bv+'::p2').json()['video']['id']==12
        rows=client.get('/api/videos').json();rows=rows.get('items',[]) if isinstance(rows,dict) else rows
        assert {r['video_key'] for r in rows}=={bv+'_p1',bv+'_p2',single+'_p1',merged+'_p3'}
        old=client.get(f'/api/artifacts/{old_id}/file');assert old.status_code==200 and old.content==picture.read_bytes()
        md1=client.get('/api/videos/'+bv+'_p1/download/md');md2=client.get('/api/videos/'+bv+'_p2/download/md')
        assert md1.status_code==md2.status_code==200
        assert bv+'_p1.md' in md1.headers['content-disposition']
        assert bv+'_p2.md' in md2.headers['content-disposition']
    # 实际路由解析POST；业务写服务替身仅记录目标ID，不制造积分/任务。
    postapp=FastAPI();postapp.include_router(routes_motion.router,prefix='/api')
    with TestClient(postapp) as client,patch.object(routes_motion,'_require_auth',return_value={'id':owner}),patch.object(motion_requests,'request',side_effect=lambda vid,u,q:{'videoId':vid}) as apply:
        for page,vid in [(1,11),(2,12)]:
            r=client.post('/api/videos/'+bv+f'_p{page}/motion-request',json={'quote_key':'test'})
            assert r.status_code==200 and r.json()['videoId']==vid and r.json()['page_number']==page
        assert [c.args[0] for c in apply.call_args_list]==[11,12]
    agent=motion_agent_auth.create_agent('isolated BV contract',3600,owner)
    task=motion_tasks.create_task({'videoKey':bv+'_p2','agentId':agent['agentId'],'mode':'manual','createKey':'isolated-key-task'},owner)
    assert task['videoId']==12 and task['videoKey']==bv+'_p2'
    state=DATA_DIR/'delivery';state.mkdir()
    async def workflow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://localhost') as client:
            try:await delivery.prepare(client,agent['token'],state,None,'http://localhost',task['taskId'],bv+'_p1')
            except ValueError:pass
            else:raise AssertionError('wrong P claimed')
            assert not (state/'state.json').exists()
            with get_db() as db:assert db.execute('SELECT status FROM motion_tasks WHERE id=?',(task['taskId'],)).fetchone()['status']=='queued'
            result=await delivery.prepare(client,agent['token'],state,None,'http://localhost',task['taskId'],bv+'_p2')
            assert result['videoKey']==bv+'_p2'
    asyncio.run(workflow())
    info=json.loads((state/'state.json').read_bytes());source=json.loads((state/'input.json').read_bytes())
    try:delivery.source_for({**info,'videoKey':bv+'_p1'},state)
    except ValueError:pass
    else:raise AssertionError('state BV/P tamper accepted')
    for obj in [info,source]:assert (obj['videoKey'],obj['bvid'],obj['pageNumber'])==(bv+'_p2',bv,2)
    folder=DATA_DIR/'request';local.request(state,folder)
    assert json.loads((folder/'source.json').read_bytes())==source
    job=json.loads((folder/'job.json').read_bytes());assert job['videoKey']==bv+'_p2' and job['videoId']==12
    for selector in [('--video',bv+'_p2'),('--video-id','12')]:
        target=DATA_DIR/('request-'+selector[0][2:])
        p=subprocess.run([sys.executable,str(ROOT/'scripts/motion_local_delivery.py'),'request',*selector,'--state-dir',str(state),'--output-dir',str(target)],capture_output=True,text=True)
        assert p.returncode==0,p.stderr
    target=DATA_DIR/'wrong-request';p=subprocess.run([sys.executable,str(ROOT/'scripts/motion_local_delivery.py'),'request','--video',bv+'_p1','--state-dir',str(state),'--output-dir',str(target)],capture_output=True,text=True)
    assert p.returncode!=0 and not target.exists()
    for script in ['motion_deliver.py','motion_local_delivery.py']:
        args=['--help'] if script=='motion_deliver.py' else ['request','--help']
        p=subprocess.run([sys.executable,str(ROOT/'scripts'/script),*args],capture_output=True,text=True)
        assert p.returncode==0 and '--video ' in p.stdout and '--video-id' in p.stdout
    # 实际重封并脱离仓库解包：新增BV解析依赖必须随工具包交付。
    import zipfile, motion_content_form as form, package_motion_maker_kit as kit
    maker=DATA_DIR/'maker';maker.mkdir();(maker/'scene.js').write_text('export default {prepareFrame(){},resize(){}};')
    content=form.blank(state/'input.json');content['theme']='隔离接口'
    content['steps'][0].update(name='第一步',summary='original source',quote='original source',fieldPaths=['structure.components[0]'],start=0,boundaryEnd=2,motionEnd=1,timeSource='authored')
    form.save(maker/'content-form.json',content)
    assembled=DATA_DIR/'assembled'
    form.compile_input(state/'input.json',maker/'content-form.json',maker/'scene.js',DATA_DIR/'compiled',assembled)
    kit_path=DATA_DIR/'candidate-kit.zip';kit.export(kit_path,state/'input.json',maker/'content-form.json',assembled)
    portable=DATA_DIR/'portable'
    with zipfile.ZipFile(kit_path) as z:z.extractall(portable)
    env={**os.environ,'PYTHONPATH':''}
    for name in ['motion_deliver.py','motion_local_delivery.py']:
        p=subprocess.run([sys.executable,str(portable/'scripts'/name),'--help'],cwd=portable,env=env,text=True,capture_output=True)
        assert p.returncode==0,p.stderr
    p=subprocess.run([sys.executable,str(portable/'scripts/motion_content_form.py'),'compile','--source-file',str(portable/'EXAMPLE/source.json'),'--form-file',str(portable/'EXAMPLE/content-form.json'),'--scene-file',str(portable/'EXAMPLE/scene.js'),'--output-dir',str(DATA_DIR/'portable-compiled'),'--assemble-dir',str(DATA_DIR/'portable-assembled')],cwd=portable,env=env,text=True,capture_output=True)
    assert p.returncode==0,p.stderr
    import motion_scene_interface as interface
    interface.verify_assembled(DATA_DIR/'portable-assembled');interface.verify_assembled(assembled)
    files=lambda root:{str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}
    assert files(DATA_DIR/'portable-assembled')==files(assembled)
    with get_db() as db:
        assert db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()==schemas
        assert db.execute('SELECT path FROM artifacts WHERE id=?',(old_id,)).fetchone()['path']==str(picture)
        assert db.execute('SELECT COUNT(*) AS n FROM ledger_entries').fetchone()['n']==0
    assert picture.read_bytes()==b'preserve historical image'
    print('BV+P真实详情/列表/动画GET与POST解析/制作凭证prepare与CLI/request包/历史附件保全通过')


if __name__=='__main__':run()
