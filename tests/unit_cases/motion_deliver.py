import asyncio
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import uuid
import zipfile

import httpx
from motion_fixture import presentation

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('motion_deliver', ROOT/'scripts/motion_deliver.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='cli-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root/'state'; self.state.mkdir()
        self.assets = self.root/'assets'; self.assets.mkdir()
        (self.assets/'index.html').write_text('<html>finished work</html>')
        self.source = {'video':{'id':69}, 'binding':{'analysisId':7,'articleSha256':'b'*64,'components':[{'componentId':'one','sha256':'c'*64}]}}
        (self.assets/'presentation.json').write_bytes(m.canonical(presentation(self.source['binding'])))
        self.input = m.canonical(self.source)
        self.claim = {'taskId':str(uuid.uuid4()),'leaseId':str(uuid.uuid4()),'attempt':1,'mode':'manual','inputSha256':m.sha(self.input)}
        self.receipt = {'taskId':self.claim['taskId'],'inputSha256':self.claim['inputSha256'],'videoId':69,'articlePath':'/video/69?tab=motion', 'status':'leased','leaseExpired':False,'artifactId':None,'packageSha256':None,'selected':False}
        files = [{'path': path.name, 'bytes': path.stat().st_size,
                  'sha256': m.sha(path.read_bytes())} for path in sorted(self.assets.iterdir())]
        self.qa = self.root/'qa.json'
        self.qa.write_bytes(m.canonical({'schema':'motion-qa/v1','passed':True,'articleSha256':'b'*64,'filesSha256':m.sha(m.canonical(files))}))
        self.calls = []
        self.lost_upload = False
        self.producer = {'name':'Kimi Code contract fixture','version':'1'}

    def handle(self, request):
        self.calls.append((request.method,request.url.path))
        self.assertEqual(request.headers['X-Motion-Agent-Token'],'fixture-token')
        path = request.url.path
        if path.endswith('/claims') or path.endswith('/claim'):
            self.assertEqual(json.loads(request.content)['mode'],'manual')
            return httpx.Response(200,json=self.claim)
        if path.endswith('/input'):
            return httpx.Response(200,content=self.input,headers={'X-Motion-Input-Sha256':m.sha(self.input)})
        if path.endswith('/receipt'):
            return httpx.Response(200,json=self.receipt)
        if path.endswith('/heartbeat'):
            body = json.loads(request.content)
            if body['phase'] == 'produced':
                self.assertTrue(body['productionStopped']); self.assertEqual(body['packageSha256'],m.sha((self.state/'package.zip').read_bytes()))
            return httpx.Response(200,json={'status':'producing'})
        if path.endswith('/artifact'):
            archive = zipfile.ZipFile(io.BytesIO(request.content))
            manifest = json.loads(archive.read('manifest.json'))
            self.assertTrue(manifest['qa']['passed'])
            self.assertEqual(manifest['producer'],self.producer)
            self.receipt.update(status='integrated',selected=True,artifactId=str(uuid.uuid4()),packageSha256=m.sha(request.content))
            if self.lost_upload:
                self.lost_upload=False
                raise httpx.ReadError('lost reply',request=request)
            return httpx.Response(200,json=self.receipt)
        raise AssertionError(path)

    async def prepare(self, client):
        return await m.prepare(client,'fixture-token',self.state,69,'https://example.test')

    async def deliver(self, client):
        return await m.deliver(client,'fixture-token',self.state,self.assets,self.qa,'标题','范围',self.producer)

    def test_upload_then_duplicate_receipt_has_no_second_put(self):
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await self.prepare(client)
                result = await self.deliver(client)
                self.assertTrue(result['selected'])
                self.assertEqual(result,await self.deliver(client))
                self.assertEqual(sum(method=='PUT' for method,path in self.calls),1)
        asyncio.run(run())

    def test_lost_upload_reply_resumes_same_transaction_without_put(self):
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await self.prepare(client); self.lost_upload=True
                with self.assertRaises(httpx.ReadError): await self.deliver(client)
                state = (self.state/'state.json').read_bytes()
                self.assertEqual((await self.deliver(client))['status'],'integrated')
                self.assertEqual(state,(self.state/'state.json').read_bytes())
                self.assertEqual(sum(method=='PUT' for method,path in self.calls),1)
        asyncio.run(run())

    def test_wrong_video_blocks_before_input_or_upload(self):
        self.receipt['videoId']=108
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                with self.assertRaisesRegex(ValueError,'videoId'): await self.prepare(client)
                self.assertFalse(any(path.endswith('/input') or method=='PUT' for method,path in self.calls))
        asyncio.run(run())

    def test_bad_qa_or_mutated_assets_never_upload(self):
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await self.prepare(client)
                qa = json.loads(self.qa.read_bytes()); qa['passed']=False; self.qa.write_bytes(m.canonical(qa))
                with self.assertRaisesRegex(ValueError,'QA'): await self.deliver(client)
                qa['passed']=True; self.qa.write_bytes(m.canonical(qa)); (self.assets/'index.html').write_text('mutated')
                with self.assertRaisesRegex(ValueError,'QA'): await self.deliver(client)
                self.assertFalse(any(method=='PUT' for method,path in self.calls))
        asyncio.run(run())

    def test_terminal_and_expired_do_not_reclaim(self):
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await self.prepare(client)
                for status in ('execution_unknown','superseded','rejected'):
                    self.receipt['status']=status
                    with self.assertRaisesRegex(ValueError,'cannot continue'): await self.deliver(client)
                self.receipt.update(status='leased',leaseExpired=True)
                with self.assertRaisesRegex(ValueError,'cannot continue'): await self.deliver(client)
                self.assertEqual(sum(path.endswith('/claims') for method,path in self.calls),1)
        asyncio.run(run())

    def test_deterministic_bytes_and_symlink_rejection(self):
        state={'claim':self.claim}
        a = m.build_package(state,self.source,self.assets,self.qa,'标题','范围',self.producer)
        self.assertEqual(a,m.build_package(state,self.source,self.assets,self.qa,'标题','范围',self.producer))
        (self.assets/'escape.js').symlink_to(self.qa)
        with self.assertRaisesRegex(ValueError,'symlink'): m.build_package(state,self.source,self.assets,self.qa,'标题','范围',self.producer)

    def test_nested_assets_use_protocol_path_order(self):
        (self.assets/'a').mkdir(); (self.assets/'a'/'b.js').write_text('nested')
        (self.assets/'a.js').write_text('sibling')
        files=[]
        for path in sorted(self.assets.rglob('*'),key=lambda p:p.relative_to(self.assets).as_posix()):
            if path.is_file():
                raw=path.read_bytes(); files.append({'path':path.relative_to(self.assets).as_posix(),'bytes':len(raw),'sha256':m.sha(raw)})
        qa=json.loads(self.qa.read_bytes()); qa['filesSha256']=m.sha(m.canonical(files)); self.qa.write_bytes(m.canonical(qa))
        raw=m.build_package({'claim':self.claim},self.source,self.assets,self.qa,'标题','范围',self.producer)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            manifest=json.loads(z.read('manifest.json'))
            self.assertEqual([f['path'] for f in manifest['files']],['a.js','a/b.js','index.html','presentation.json'])

    def test_target_claim_and_subset_qa(self):
        self.source['binding']['components'].append({'componentId':'two','sha256':'d'*64})
        self.input=m.canonical(self.source); self.claim['inputSha256']=m.sha(self.input); self.receipt['inputSha256']=m.sha(self.input)
        qa=json.loads(self.qa.read_bytes()); qa['binding']={**self.source['binding'],'components':[{'componentId':'one','sha256':'c'*64}]}; self.qa.write_bytes(m.canonical(qa))
        self.receipt['articlePath']='/video/BV1234567890?p=1&tab=motion'
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await m.prepare(client,'fixture-token',self.state,69,'https://example.test',self.claim['taskId'])
                await self.deliver(client)
                self.assertTrue(any(path.endswith('/'+self.claim['taskId']+'/claim') for method,path in self.calls))
                with zipfile.ZipFile(self.state/'package.zip') as z:
                    self.assertEqual(json.loads(z.read('manifest.json'))['binding']['components'],[{'componentId':'one','sha256':'c'*64}])
        asyncio.run(run())

    def test_completed_expired_transport_can_rebind_same_package(self):
        async def run():
            async with httpx.AsyncClient(base_url='https://example.test',transport=httpx.MockTransport(self.handle)) as client:
                await self.prepare(client)
                state=json.loads((self.state/'state.json').read_bytes())
                raw=m.build_package(state,self.source,self.assets,self.qa,'标题','范围',self.producer)
                state['packageSha256']=m.sha(raw); m.save(self.state/'state.json',state)
                (self.state/'package.zip').write_bytes(raw)
                self.receipt.update(status='produced',leaseExpired=True)
                result=await self.deliver(client)
                self.assertEqual(result['status'],'integrated')
        asyncio.run(run())

    def test_token_permissions_and_url(self):
        path=self.root/'token'; path.write_text('ma_'+'a'*43); path.chmod(0o600)
        self.assertEqual(m.credential(path),'ma_'+'a'*43)
        path.chmod(0o644)
        with self.assertRaises(ValueError):m.credential(path)
        for value in ('http://example.test','https://x:p@example.test','https://example.test/api'):
            with self.assertRaises(ValueError):m.origin(value)
        self.assertEqual(m.origin('http://127.0.0.1:8000/'),'http://127.0.0.1:8000')

if __name__=='__main__':unittest.main()
