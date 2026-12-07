"""Isolated UI QA only: synthetic feedback/inbox and sourceSection, loopback only."""
import os,sys,socket,secrets
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'server'),str(ROOT/'tests')]
from local_readonly_preview import preview_directory,install_readonly_guard

def serve(port=8842):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',port));sock.listen(128)
        parent=ROOT/'data/reports';parent.mkdir(parents=True,exist_ok=True)
        with preview_directory(parent) as tmp:
            scratch=Path(tmp)
            for key in list(os.environ):
                if key.startswith('BLIH_') or key in ('ADMIN_PHONE','ADMIN_PASSWORD','CONTACT_EMAIL','FEEDBACK_IP_HASH_KEY'):os.environ.pop(key)
            proof=secrets.token_hex(32)
            os.environ.update(BLIH_DATA_DIR=str(scratch/'data'),BLIH_PUBLIC_ACCOUNTS_ENABLED='false',BLIH_STATIC_MOTION_DIR=str(scratch/'empty-static'),BLIH_TRUSTED_PROXY_PROOF=proof,CONTACT_EMAIL='feedback@example.invalid',FEEDBACK_IP_HASH_KEY=secrets.token_hex(32))
            sys.dont_write_bytecode=True;install_readonly_guard(scratch)
            from plugin_motion_fixture import create,BV
            create(scratch,with_sections=True)
            from app.main import create_app
            from app.core.database import get_db
            from app.services.admin_auth import issue
            with get_db() as db:
                uid=db.execute("INSERT INTO users(username,role) VALUES('preview_inbox','admin')").lastrowid
                db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('preview-local',?,'stable-private-ip',1)",(uid,))
            token,_=issue(uid)
            from fastapi.responses import HTMLResponse,FileResponse,JSONResponse,Response
            import uvicorn
            app=create_app()
            shim='''<script>
const storage={panelDefaultMode:'expanded'};
window.chrome={tabs:{query:async()=>[{url:'https://www.bilibili.com/video/BV1MKbY6JECF?p=1'}]},storage:{local:{get(d,cb){const v={...d,...storage};if(cb)cb(v);return Promise.resolve(v)},set(v){Object.assign(storage,v);return Promise.resolve()},remove(){return Promise.resolve()}}},runtime:{getManifest:()=>({version:'0.1.54'}),async sendMessage(m){let path,init={};if(m.type==='PUBLIC_STATUS')path='/api/auth-status';else if(m.type==='SEND_FEEDBACK'){path='/api/feedback';init={method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(m.payload)}}else if(m.type==='SERVER_FETCH')path=new URL(m.url).pathname;else return {ok:false,error:'隔离预览不连接身份'};const r=await fetch(path,init),data=await r.json();return {ok:r.ok,status:r.status,data,error:data.detail?.message}}}};
</script>'''
            @app.middleware('http')
            async def fixture(request,call_next):
                path=request.url.path
                allowed_write=path=='/api/feedback' or path.startswith('/api/admin/feedback/') and path.endswith('/read')
                if request.method not in ('GET','HEAD') and not allowed_write:return JSONResponse({},status_code=405)
                if path.startswith('/api/admin/'):
                    if not path.startswith('/api/admin/feedback'):return JSONResponse({},status_code=403)
                    # Local synthetic gateway only; never used in production or real accounts.
                    if request.headers.get('authorization')=='Bearer '+token:
                        request.scope['headers'] += [(b'x-blih-proxy-proof',proof.encode()),(b'x-blih-verified-source',b'preview-local')]
                if path=='/__fixture/admin':return JSONResponse({'token':token},headers={'Cache-Control':'no-store'})
                if path=='/preview':return HTMLResponse('<meta charset="utf-8"><style>body{background:#edf2f7;font:14px system-ui;padding:20px}iframe{border:1px solid #dbe3ea;width:380px;height:540px;border-radius:12px}</style><h2>插件 0.1.54 · 原始 options 页面 / 隔离 Chrome API 桥</h2><iframe title="插件弹窗" src="/preview-extension/options.html"></iframe><p>仅合成数据；发送走真实本地 API。</p>')
                if path=='/plugin/video/'+BV:
                    text=(ROOT/'tests/extension/plugin-preview.html').read_text().replace('__PORT__',str(port)).replace("if(message.type==='SERVER_FETCH'){","if(message.type==='PUBLIC_STATUS'){const r=await fetch('/api/auth-status');return {ok:r.ok,data:await r.json()};} if(message.type==='OPEN_CONTACT'){window.open('/preview-extension/options.html?video=BV1MKbY6JECF_p1#contact');return {ok:true};} if(message.type==='SERVER_FETCH'){")
                    # Content script recognizes pathname; the prefix is only the HTTP entry selector.
                    text=text.replace('<script>','<script>history.replaceState({},"","/video/'+BV+'?p=1");',1)
                    return HTMLResponse(text,headers={'Cache-Control':'no-store'})
                if path.startswith('/preview-extension/'):
                    name=path.removeprefix('/preview-extension/')
                    if name not in ('options.html','options.js','settings.js','site-links.js','content.js','content.css','reading-renderer.js','reading-renderer.css'):return Response(status_code=404)
                    if name=='options.html':return HTMLResponse((ROOT/'extension/options.html').read_text().replace('<script src="options.js">',shim+'<script src="options.js">'))
                    return FileResponse(ROOT/'extension'/name,headers={'Cache-Control':'no-store'})
                return await call_next(request)
            print(f'preview=http://127.0.0.1:{port}/preview; synthetic-only; Ctrl+C cleans scratch',flush=True)
            uvicorn.Server(uvicorn.Config(app,access_log=False,log_level='warning')).run(sockets=[sock])
if __name__=='__main__':
    try:serve()
    except KeyboardInterrupt:pass
