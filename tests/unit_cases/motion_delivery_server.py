"""真实路由→隔离SQLite→ZIP校验→公开查询；不读取生产库。"""
import asyncio
import contextlib
import hashlib
import httpx
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'server'))
sys.path.insert(0, str(ROOT/'scripts'))
import motion_deliver as delivery
from motion_scene_interface import assemble_scene
from motion_fixture import presentation
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from app.api import routes_motion as routes, shared
from app.core.database import _migrate_motion_tasks
from app.core import database
from app.services import motion_tasks as tasks, motion_agent_auth as auth, motion_packages as packages


class DeliveryServer(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.dbpath = self.root/'test.sqlite'
        @contextlib.contextmanager
        def db():
            con = sqlite3.connect(self.dbpath)
            con.row_factory = lambda c, row: dict(zip([x[0] for x in c.description], row))
            try:
                yield con
                con.commit()
            except BaseException:
                con.rollback()
                raise
            finally:
                con.close()
        self.db = db
        with db() as con:
            _migrate_motion_tasks(con)
            con.executescript("CREATE TABLE videos(id INTEGER PRIMARY KEY,bvid TEXT,page_number INTEGER); INSERT INTO videos VALUES(69,'BV1234567890',1);")
        self.binding = {'analysisId':508,'articleSha256':'a'*64,'components':[{'componentId':'core','sha256':'b'*64}]}
        def freeze(con, video_id):
            return {'schema':'component-motion-input/v1','video':{'id':video_id,'bvid':'BV1234567890','page_number':1},'binding':self.binding}
        self.patches = [patch.object(mod, 'get_db', db) for mod in (routes,tasks,auth,database,shared)]
        # 此套只隔离交付状态机；完整公开可见性由真实app的video_key契约覆盖。
        self.patches += [patch.object(routes,'_visible_video_condition',lambda alias:'1=1'),patch.object(tasks,'freeze',freeze),patch.object(packages,'root',lambda:self.root/'motion'),patch.object(packages,'channel_policy',lambda:dict(packages._LIMITS))]
        for p in self.patches:p.start()
        self.a = auth.create_agent('Codex',3600,1)
        self.b = auth.create_agent('Kimi Code',3600,1)
        app = FastAPI()
        @app.middleware('http')
        async def identity(request:Request, call_next):
            if request.url.path.startswith('/api/motion-agent/'):
                try:request.state.motion_agent=auth.authenticate(request.headers.get('X-Motion-Agent-Token',''))
                except Exception as exc:return JSONResponse({'detail':str(exc.detail)},status_code=exc.status_code)
            return await call_next(request)
        app.include_router(routes.router,prefix='/api')
        self.app=app
        self.client=TestClient(app)

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches):p.stop()
        shutil.rmtree(self.root)

    def headers(self,agent):return {'X-Motion-Agent-Token':agent['token']}
    def task(self,agent,mode='manual'):
        return tasks.create_task({'agentId':agent['agentId'],'videoId':69,'createKey':str(__import__('uuid').uuid4()),'mode':mode},1)
    def claim(self,agent,mode='manual'):
        r=self.client.post('/api/motion-agent/v1/claims',json={'claimKey':str(__import__('uuid').uuid4()),'mode':mode},headers=self.headers(agent))
        self.assertEqual(r.status_code,200,r.text)
        return r.json()
    def archive(self,claim,qa=True,text='valid'):
        data=('<!doctype html><p>'+text+'</p>').encode()
        content = {"index.html": data}
        files = [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                 for name, raw in sorted(content.items())]
        m={'schema':'motion-package/v1','entry':'index.html','taskId':claim['taskId'],'inputSha256':claim['inputSha256'],'binding':self.binding,'title':'既有动画','scope':'正式来源绑定','producer':{'name':'any-agent','version':'1'},'files':files}
        m.update(adapterVersion='j28-om-v1', presentation=presentation(self.binding))
        if qa:m['qa']={'schema':'motion-qa/v1','passed':True,'articleSha256':self.binding['articleSha256'],'filesSha256':tasks.digest(tasks.encoded(files))}
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w') as z:
            z.writestr('index.html',data);z.writestr('manifest.json',json.dumps(m))
        return out.getvalue()
    def upload(self,agent,claim,raw):
        prefix = '/api/motion-agent/v1/tasks/' + claim['taskId']
        package_sha = hashlib.sha256(raw).hexdigest()
        upload_key = 'fixed-upload-key'
        path = prefix + '/heartbeat'
        if tasks.receipt(agent['agentId'], claim['taskId'])['status'] in ('leased', 'producing'):
            response = self.client.post(path, headers=self.headers(agent), json={
                'leaseId': claim['leaseId'], 'attempt': claim['attempt'], 'phase': 'produced',
                'packageSha256': package_sha, 'uploadKey': upload_key, 'productionStopped': True,
            })
            if response.status_code == 409:
                return response
            self.assertEqual(response.status_code, 200, response.text)
        return self.client.put(prefix + '/artifact', content=raw, headers={
            **self.headers(agent), 'X-Motion-Lease-Id': claim['leaseId'],
            'X-Motion-Attempt': str(claim['attempt']),
            'X-Motion-Package-Sha256': package_sha, 'X-Motion-Upload-Key': upload_key,
        })
    def visible(self):
        r=self.client.get('/api/videos/69/motions');self.assertEqual(r.headers['cache-control'],'no-store');return r.json()['items']

    def test_newer_wins_late_old_and_second_identity_isolation(self):
        old=self.task(self.a);old_claim=self.claim(self.a)
        new=self.task(self.b);new_claim=self.claim(self.b)
        r=self.upload(self.b,new_claim,self.archive(new_claim));self.assertEqual(r.status_code,200,r.text)
        newest=r.json()['artifactId']
        r=self.upload(self.a,old_claim,self.archive(old_claim));self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['status'],'superseded');self.assertEqual(r.json()['errorCode'],'newer_version_integrated')
        self.assertEqual([x['artifactId'] for x in self.visible()],[newest])
        r=self.client.get('/api/motion-agent/v1/tasks/'+new['taskId']+'/receipt',headers=self.headers(self.a));self.assertEqual(r.status_code,404)

    def test_bad_qa_does_not_replace_and_duplicate_has_one_artifact(self):
        self.assertEqual(self.visible(),[])
        self.task(self.a);c=self.claim(self.a);raw=self.archive(c)
        first=self.upload(self.a,c,raw);self.assertEqual(first.status_code,200,first.text)
        again=self.upload(self.a,c,raw);self.assertEqual(again.json()['artifactId'],first.json()['artifactId'])
        self.task(self.b);bad=self.claim(self.b)
        r=self.upload(self.b,bad,self.archive(bad,qa=False));self.assertEqual(r.status_code,422,r.text)
        self.assertEqual([x['artifactId'] for x in self.visible()],[first.json()['artifactId']])
        with self.db() as db:self.assertEqual(db.execute('SELECT count(*) n FROM motion_artifacts').fetchone()['n'],1)

    def test_source_changed_and_revoked_identity(self):
        self.task(self.a);c=self.claim(self.a);raw=self.archive(c)
        self.binding={**self.binding,'articleSha256':'c'*64}
        r=self.upload(self.a,c,raw);self.assertEqual(r.status_code,409,r.text);self.assertEqual(self.visible(),[])
        auth.revoke_agent(self.a['agentId'])
        r=self.client.get('/api/motion-agent/v1/tasks/'+c['taskId']+'/receipt',headers=self.headers(self.a));self.assertEqual(r.status_code,401)

    def test_older_then_newer_and_simulation_is_never_public(self):
        self.task(self.a);c=self.claim(self.a);r=self.upload(self.a,c,self.archive(c));old=r.json()['artifactId']
        self.task(self.b);n=self.claim(self.b);r=self.upload(self.b,n,self.archive(n,text='new'));self.assertEqual(r.status_code,200,r.text)
        self.assertNotEqual(old,r.json()['artifactId']);self.assertEqual(len(self.visible()),1)
        self.assertFalse(tasks.receipt(self.a['agentId'],c['taskId'])['selected'])
        self.task(self.a,'simulation');s=self.claim(self.a,'simulation');r=self.upload(self.a,s,self.archive(s,qa=False));self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.visible()[0]['artifactId'],tasks.receipt(self.b['agentId'],n['taskId'])['artifactId'])

    def test_new_version_commits_while_old_package_validates(self):
        self.task(self.a);old=self.claim(self.a)
        self.task(self.b);new=self.claim(self.b)
        validate=packages.validate_archive
        def concurrent(archive,task):
            if task['id']==old['taskId']:
                r=self.upload(self.b,new,self.archive(new));self.assertEqual(r.status_code,200,r.text)
            return validate(archive,task)
        with patch.object(packages,'validate_archive',concurrent):
            r=self.upload(self.a,old,self.archive(old))
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['status'],'superseded')
        self.assertEqual(self.visible()[0]['taskId'],new['taskId'])
        with self.db() as db:self.assertEqual(db.execute('SELECT count(*) n FROM motion_artifacts').fetchone()['n'],1)


    def test_local_thread_admission(self):
        route = '/api/motion-agent/v1/local-tasks'
        body = {'videoKey': 'BV1234567890_p1',
                'bindingSha256': tasks.digest(tasks.encoded(self.binding)),
                'requestId': '0ad41317-e203-4dd0-9e02-f75134f1771f'}
        def post(agent, **changes):
            return self.client.post(route, headers=self.headers(agent), json={**body, **changes})
        with patch.dict(os.environ, BLIH_MOTION_LOCAL_AGENT_ID=''):
            self.assertEqual(post(self.a).status_code, 403)
        with patch.dict(os.environ, BLIH_MOTION_LOCAL_AGENT_ID=self.a['agentId']):
            self.assertTrue(auth.allowed('POST', route))
            self.assertEqual(post(self.b).status_code, 403)
            self.assertEqual(self.client.post(route, json=body).status_code, 401)
            self.assertEqual(post(self.a, agentId=self.b['agentId']).status_code, 422)
            self.assertEqual(post(self.a, bindingSha256='0'*64).status_code, 409)
            first = post(self.a)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(post(self.a).json()['taskId'], first.json()['taskId'])
            self.assertEqual(post(self.a, videoKey='BV1234567890_p2').status_code, 409)
            conflict = post(self.a, requestId='71c21ab8-8454-418c-8562-dc9f98b115f1')
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json()['detail']['taskId'], first.json()['taskId'])
            auth.revoke_agent(self.a['agentId'])
            self.assertEqual(post(self.a).status_code, 401)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) n FROM motion_tasks').fetchone()['n'], 1)

    def test_current_j28_through_cli_asgi_and_same_package_no_second_put(self):
        self.exercise_http_delivery(local=False)

    def test_local_thread_recovers_open_then_rejects_unchecked_package(self):
        with patch.dict(os.environ, BLIH_MOTION_LOCAL_AGENT_ID=self.a['agentId']):
            self.exercise_http_delivery(local=True)

    def exercise_http_delivery(self, local):
        self.binding = {'analysisId': 508, 'articleSha256': 'a' * 64,
                        'components': [{'componentId': 'core', 'sha256': 'b' * 64}]}
        task = None if local else self.task(self.a)
        scene = self.root / "scene"
        scene.mkdir()
        scene_text = "export default {prepareFrame(){},resize(){}};\n"
        (scene / "scene.js").write_text(scene_text)
        (scene / "presentation.json").write_bytes(delivery.canonical(presentation(self.binding)))
        assembled = self.root / "assembled"
        assemble_scene(scene, assembled, {"binding": self.binding})
        files = [{"path": path.relative_to(assembled).as_posix(), "bytes": path.stat().st_size,
                  "sha256": delivery.sha(path.read_bytes())}
                 for path in sorted(assembled.rglob("*")) if path.is_file()]
        qa = self.root / "qa.json"
        qa.write_bytes(delivery.canonical({"schema": "motion-qa/v1", "passed": True,
            "articleSha256": self.binding["articleSha256"],
            "filesSha256": delivery.sha(delivery.canonical(files))}))
        calls = []
        directory = self.root / "client"
        directory.mkdir()

        async def capture(request):
            calls.append(request.method)

        async def exercise():
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                        event_hooks={"request": [capture]}) as client:
                if local:
                    offline = self.root / 'offline.json'
                    offline.write_bytes(delivery.canonical({
                        'video': {'bvid': 'BV1234567890', 'page_number': 1},
                        'binding': self.binding,
                    }))
                    async def lose_first_response(response):
                        if response.request.url.path.endswith('/local-tasks'):
                            raise httpx.ReadError('lost response')
                    params = (client, self.a['token'], directory, 'http://localhost',
                              'BV1234567890_p1', offline)
                    client.event_hooks['response'].append(lose_first_response)
                    with self.assertRaises(httpx.ReadError):
                        await delivery.prepare_local(*params)
                    client.event_hooks['response'].clear()
                    await delivery.prepare_local(*params)
                    with self.db() as db:
                        self.assertEqual(db.execute('SELECT count(*) n FROM motion_tasks').fetchone()['n'], 1)
                    self.assertTrue((directory / 'input.json').exists())
                else:
                    await delivery.prepare(client, self.a["token"], directory, 69, "http://localhost", task["taskId"])
                args = (client, self.a["token"], directory, assembled, qa, "隔离作品", "隔离绑定",
                        {"name": "J28 fixture", "version": "j28-standard"})
                if local:
                    with self.assertRaises(httpx.HTTPStatusError) as failure:
                        await delivery.deliver(*args)
                    self.assertEqual(failure.exception.response.status_code, 422)
                    self.assertIn('machine player audit', failure.exception.response.text)
                    return None
                first = await delivery.deliver(*args)
                self.assertTrue(first["selected"])
                self.assertEqual(first["status"], "integrated")
                self.assertEqual(calls.count("PUT"), 1)
                second = await delivery.deliver(*args)
                self.assertEqual(first["artifactId"], second["artifactId"])
                self.assertEqual(calls.count("PUT"), 1)
                return first

        receipt = asyncio.run(exercise())
        if local:
            self.assertEqual(self.visible(), [])
            return
        row = self.visible()[0]
        self.assertEqual(row["artifactId"], receipt["artifactId"])
        self.assertEqual(row["adapterVersion"], "j28-standard-v1")
        asset_path, _ = tasks.asset_record(receipt["artifactId"], "scene.js")
        self.assertEqual(asset_path.read_text(), scene_text)
        self.assertEqual(len(list((self.root / "motion/artifacts").iterdir())), 1)
        self.assertEqual(list((self.root / "motion/.channel/sessions").iterdir()), [])


if __name__=='__main__':unittest.main(verbosity=2)
