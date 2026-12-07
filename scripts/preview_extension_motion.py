#!/usr/bin/env python3
"""0.1.53 隔离合成侧栏：不读真库，不连接生产，不加载真实扩展身份。"""
import argparse
from contextlib import closing
import os
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]


def serve(port):
    if not (ROOT/'web/dist/motion-embed.html').is_file():
        raise RuntimeError('请先执行 npm --prefix web run build（本命令不会安装或联网构建）')
    from local_readonly_preview import preview_directory, install_readonly_guard
    with closing(socket.socket()) as sock:
        sock.bind(('127.0.0.1', port)); sock.listen(128)
        port = sock.getsockname()[1]
        parent = ROOT/'data/reports'; parent.mkdir(parents=True, exist_ok=True)
        with preview_directory(parent) as tmp:
            scratch = Path(tmp)
            for key in list(os.environ):
                if key.startswith('BLIH_') or key in ('ADMIN_PHONE','ADMIN_PASSWORD'):
                    os.environ.pop(key)
            os.environ.update(BLIH_DATA_DIR=str(scratch/'data'), BLIH_PUBLIC_ACCOUNTS_ENABLED='false',
                BLIH_STATIC_MOTION_DIR=str(scratch/'empty-static'),
                BLIH_PLUGIN_EMBED_LOOPBACK_ORIGINS=f'http://localhost:{port}')
            sys.dont_write_bytecode = True
            sys.path[:0] = [str(ROOT/'server'),str(ROOT/'tests')]
            install_readonly_guard(scratch)
            from plugin_motion_fixture import create, BV
            create(scratch)
            from app.main import create_app
            from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
            import uvicorn
            app = create_app()
            # Middleware serves the fixture host before the website SPA catch-all.
            @app.middleware('http')
            async def preview(request, call_next):
                if request.method not in ('GET','HEAD'):
                    return JSONResponse({'code':'SYNTHETIC_PREVIEW_READ_ONLY'},status_code=405)
                path=request.url.path
                if path.startswith(('/api/admin/','/api/config/')):
                    return JSONResponse({'code':'SYNTHETIC_PREVIEW_READ_ONLY'},status_code=403)
                if path == '/video/'+BV:
                    text=(ROOT/'tests/extension/plugin-preview.html').read_text().replace('__PORT__',str(port))
                    return HTMLResponse(text,headers={'Cache-Control':'no-store'})
                if path.startswith('/preview-extension/'):
                    name=path.removeprefix('/preview-extension/')
                    if name not in ('settings.js','site-links.js','content.js','content.css','reading-renderer.js','reading-renderer.css'):
                        return JSONResponse({},status_code=404)
                    return FileResponse(ROOT/'extension'/name,headers={'Cache-Control':'no-store'})
                return await call_next(request)
            print(f'隔离合成侧栏：http://localhost:{port}/video/{BV}?p=1',flush=True)
            print(f'临时现场：{scratch}；只用合成库/作品，禁止写接口与主动联网。Ctrl+C 后自动清理。',flush=True)
            uvicorn.Server(uvicorn.Config(app,log_level='warning',access_log=False)).run(sockets=[sock])
        print('预览已退出；合成库和作品均已清理。',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=8842)
    args=parser.parse_args()
    if not 0<=args.port<=65535: parser.error('端口须为 0–65535')
    try: serve(args.port)
    except KeyboardInterrupt: pass
    except (RuntimeError,OSError) as exc: parser.exit(2,f'未启动：{exc}\n')
