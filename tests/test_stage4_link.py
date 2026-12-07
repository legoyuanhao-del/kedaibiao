import os, sys, subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def test_link_boundaries(tmp_path):
    p=subprocess.run([sys.executable,'-B',__file__,'run'],cwd=ROOT,env={**os.environ,'PYTHONPATH':str(ROOT/'server'),'BLIH_DATA_DIR':str(tmp_path/'data'),'BLIH_PUBLIC_ACCOUNTS_ENABLED':'false'},capture_output=True,text=True,timeout=60)
    assert p.returncode==0,p.stdout+p.stderr

def run():
    import asyncio,socket
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.core.database import get_db
    from app.services import link_resolver as lr
    async def checks():
        assert await lr.resolve('分享标题 https://m.bilibili.com/video/BV1AsNC6CELD?p=2') == ('BV1AsNC6CELD',2)
        for s in ('BV1AsNC6CELD_p2','BV1AsNC6CELD p2'):assert await lr.resolve(s)==('BV1AsNC6CELD',2)
        for s in ('BV1AsNC6CELD p0','BV1AsNC6CELD_p0','http://127.0.0.1/video/BV1AsNC6CELD','https://b23.tv.evil/x','https://a:b@b23.tv/x','https://b23.tv:81/x','https://bilibili.com/video/BV1AsNC6CELD?p=0'):
            assert isinstance(await lr.resolve(s),dict),s
        def dns(host,port,**kw):return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(host,port))]
        for ip in ('127.0.0.1','10.0.0.1','169.254.169.254','224.0.0.1','0.0.0.0','::ffff:127.0.0.1','::1','fe80::1'):
            with patch.object(lr.socket,'getaddrinfo',return_value=[(2,1,6,'',(ip,443))]):
                try:lr.public_addresses('b23.tv',443)
                except ValueError:pass
                else:raise AssertionError(ip)
        with patch.object(lr,'public_addresses',return_value=['8.8.8.8']),patch.object(lr,'redirect_once',return_value='http://127.0.0.1/x') as follow:
            assert (await lr.resolve('标题 https://b23.tv/a'))['status']=='resolve_failed';assert follow.call_count==1
        with patch.object(lr,'public_addresses',return_value=['8.8.8.8']),patch.object(lr,'redirect_once',return_value='https://www.bilibili.com/video/BV1AsNC6CELD?p=2'):
            assert await lr.resolve('分享 https://b23.tv/a')==('BV1AsNC6CELD',2)
        with patch.object(lr,'public_addresses',side_effect=TimeoutError):assert (await lr.resolve('https://b23.tv/a'))['status']=='resolve_failed'
        with patch.object(lr,'public_addresses',return_value=['8.8.8.8']),patch.object(lr,'redirect_once',return_value='https://b23.tv/again') as follow:
            assert (await lr.resolve('https://b23.tv/a'))['status']=='resolve_failed';assert follow.call_count==2
        class Response:
            status=302
            def getheader(self,name):return 'https://www.bilibili.com/video/BV1AsNC6CELD'
        from unittest.mock import MagicMock
        conn=MagicMock();conn.getresponse.return_value=Response()
        with patch.object(lr.http.client,'HTTPConnection',return_value=conn),patch.object(lr.socket,'create_connection'):
            lr.redirect_once('http://b23.tv/a',['8.8.8.8'],3)
        args=conn.request.call_args;assert 'Cookie' not in args.kwargs['headers'];assert args.kwargs['headers']['Host']=='b23.tv';conn.getresponse.return_value=Response()
    asyncio.run(checks())
    with TestClient(create_app()) as client:
        with get_db() as db:
            db.execute("INSERT INTO videos(bvid,title,url,source_type) VALUES('BV1AsNC6CELD','single','https://example.invalid','part')")
            # Multi-P promoted assets: merged synthetic units are independently public.
            db.execute("INSERT INTO videos(bvid,page_number,title,url,source_type) VALUES('BV14rDWBgE9Q',1,'p1','x','merged'),('BV14rDWBgE9Q',2,'p2','x','merged')")
        lr._rate.clear()
        def post(s):
            r=client.post('/api/videos/resolve-link',json={'text':s});assert r.status_code==200,r.text;return r.json()
        assert post('BV1AsNC6CELD')['path']=='/video/BV1AsNC6CELD?p=1'
        assert len(post('BV14rDWBgE9Q')['parts'])==2
        assert post('BV14rDWBgE9Q_p2')['page_number']==2
        assert post('BV14rDWBgE9Q_p3')['status']=='not_found'
        assert post('BV1MKbY6JECF')['status']=='not_found'
        for _ in range(20):client.post('/api/videos/resolve-link',json={'text':'BV1AsNC6CELD'})
        assert client.post('/api/videos/resolve-link',json={'text':'BV1AsNC6CELD'}).status_code==429
if __name__=='__main__':run()
