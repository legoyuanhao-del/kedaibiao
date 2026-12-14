#!/usr/bin/env python3
"""Official offline maker check: compile, real pinned player, three screenshots. No DB/network credentials."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts'), str(ROOT/'server')]
import motion_content_form as form
import motion_scene_interface as interface
from motion_selfcheck import frames, static_checks

ARTIFACT = '00000001-1111-4111-8111-111111111111'
# Served only by this loopback checker, before the unchanged scene entry. Never written into an upload.
OBSERVER = b'''(()=>{const nonce=new URLSearchParams(location.hash.slice(1)).get('cmNonce');
const fail=detail=>{top.postMessage({selfcheckError:true,token:'__CHECK_TOKEN__',detail:String(detail).slice(0,500)},'*');parent.postMessage({cm:'failure',nonce},'*');};
addEventListener('error',e=>{const n=e.target;
// The pinned runtime contains these two inert, explicitly empty placeholders.
if(n?.getAttribute?.('src')===''&&((n.localName==='img'&&n.className==='from')||(n.localName==='audio'&&n.className==='audio-for-speech')))return;
fail(e.message||('resource: '+(n?.outerHTML||n?.src||n?.href||e.type)));},true);
addEventListener('unhandledrejection',e=>fail(e.reason));
const original=console.error;console.error=(...args)=>{fail(args.join(' '));original.apply(console,args)};})();'''


def preflight(source, maker, output):
    source, maker, output = (Path(p).absolute() for p in (source, maker, output))
    for p in (source, maker, output):
        if any(x.is_symlink() for x in (p, *p.parents)):
            raise ValueError('路径不能是软链接')
    if not source.is_file() or not maker.is_dir() or output.exists():
        raise ValueError('需要现存 source/maker 与全新输出目录；不得覆盖已有结果')
    for p in (source.parent, maker):
        if p == output or p in output.parents or output in p.parents:
            raise ValueError('输入和输出不得互相包含')
    allowed = {'scene.js', 'content-form.json', 'job.json', 'assets'}
    if set(p.name for p in maker.iterdir()) - allowed:
        raise ValueError('maker 只能含 scene.js/content-form.json/可选合法 job.json/assets')
    if form.read(maker/'content-form.json').get('framework') != form.V2:
        raise ValueError('本轻量工具仅检查新 v2，不能重写历史包')
    return source, maker, output


def host_html(token, steps):
    # QA controls drive the existing protocol; never a second timeline or renderer.
    return (ROOT/'scripts/motion_selfcheck/host.html').read_text().replace('__TOKEN__', token).replace('__STEPS__', json.dumps(steps).replace('<', r'\u003c').replace('&', r'\u0026'))


def make_handler(assembled, origin, steps, token):
    from app.services.motion_packages import render_player, security_headers, MIMES
    player, headers = render_player(origin, ARTIFACT)
    assets = interface.content_files(assembled, assembled=True)
    geometry = (ROOT/'scripts/motion_selfcheck/geometry.js').read_bytes().replace(b'__CHECK_TOKEN__', token.encode())
    prefix = '/api/motion-assets/' + ARTIFACT + '/'
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            if self.headers.get('Host') != origin.split('://')[1]:
                self.send_error(403); return
            p = urlsplit(self.path).path
            extra = {}; body = None; mime = 'text/html; charset=utf-8'
            if p == '/': body = host_html(token, steps).encode()
            elif p == '/api/motion-player/' + ARTIFACT:
                body = player.encode(); extra = headers
            elif p.startswith(prefix):
                name = p[len(prefix):]
                extra = security_headers(origin, ARTIFACT)
                if name == '__selfcheck_observer.js': body = OBSERVER.replace(b'__CHECK_TOKEN__', token.encode())
                elif name == '__selfcheck_geometry.js': body = geometry
                elif name in assets:
                    body = assets[name]
                    if name == 'index.html':
                        # Only diagnostic response instrumentation; immutable assembled files stay untouched.
                        body = body.replace(b'<head>', b'<head><script src="__selfcheck_observer.js"></script><script src="__selfcheck_geometry.js"></script>', 1)
                mime = MIMES.get(Path(name).suffix, 'application/octet-stream')
            if body is None: self.send_error(404); return
            self.send_response(200)
            for k, v in extra.items(): self.send_header(k, v)
            self.send_header('Content-Type', mime); self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(body)
        def do_POST(self): self.send_error(405)
        do_PUT = do_PATCH = do_DELETE = do_POST
    return Handler


def run(source, maker, output, shot_step=1, ego='ego-browser', space_id=None, *, grid_mode='desktop-light', diagnose_static=False, keep_assembled=False):
    source, maker, output = preflight(source, maker, output)
    steps = form.read(maker/'content-form.json')['steps']
    if not 1 <= shot_step <= len(steps): raise ValueError('截图步号不在本篇范围内')
    if grid_mode not in frames.MODES: raise ValueError('拼图模式不在支持范围内')
    output.mkdir(parents=True)
    result = {'schema': 'motion-agent-selfcheck/v1', 'passed': False, 'publishable': False,
              'manualVisualReviewRequired': True, 'articleJumpTested': False,
              'scope': '真实播放器检查；不是文章宿主准入/任务/上传；须目视指定步三图与全步拼图',
              'diagnosticInstrumentation': '本地响应注入错误监听与舞台测量，停驻时短暂隐藏文字采集实际底色'}
    server = None
    try:
        result['static'] = static_checks.inspect(maker, steps)
        static_failed = bool(result['static']['findings'])
        if static_failed:
            print(json.dumps(result['static'], ensure_ascii=False))
            if not diagnose_static:
                raise ValueError('静态预检未通过，详见 selfcheck-result.json')
        if not shutil.which(ego): raise ValueError('未安装 ego-browser；不自动安装浏览器')
        # This skill is the required browser entry; save full guide for review, never truncate it.
        guide = subprocess.run([ego, 'skill'], text=True, capture_output=True, timeout=20, check=True).stdout
        if '[ego-browser:skill] end of guide' not in guide: raise ValueError('ego 指南不完整')
        (output/'ego-guide.txt').write_text(guide)
        with tempfile.TemporaryDirectory(prefix='.selfcheck-', dir=output) as tmp:
            tmp = Path(tmp)
            result['compile'] = form.compile_input(source, maker/'content-form.json', maker/'scene.js', tmp/'compiled', tmp/'assembled')
            assembled = tmp/'assembled'
            api = form.contract_api()
            api['validate'](form.read(assembled/'assets/form-declaration.json'), form.read(assembled/'presentation.json'), lambda name: (assembled/name).read_bytes(), form.read(source))
            result['files'] = interface.file_records(interface.content_files(assembled, assembled=True))
            result['sourceSha256'] = interface.digest(source.read_bytes())
            result['sceneSha256'] = interface.digest((maker/'scene.js').read_bytes())
            result['formSha256'] = interface.digest((maker/'content-form.json').read_bytes())
            # No reserved fixed port, no daemon; socket lives exactly as long as this command.
            server = ThreadingHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler)
            origin = 'http://127.0.0.1:' + str(server.server_port)
            server.RequestHandlerClass = make_handler(assembled, origin, steps, secrets.token_hex(16))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            captures = tmp/'frames'
            captures.mkdir()
            config = {'gridMode': grid_mode, 'frames': str(captures), 'origin': origin, 'output': str(output), 'steps': steps, 'shotStep': shot_step, 'spaceId': space_id}
            script = (ROOT/'scripts/motion_selfcheck/check.mjs').read_text().replace('__CONFIG_JSON__', json.dumps(config))
            # At most three natural passes plus bounded per-step startup; no indefinite background work.
            seconds = sum(s['motionEnd']-s['start'] for s in steps)
            timeout = 90 + 3 * (seconds + 10*len(steps))
            p = subprocess.run([ego, 'nodejs'], input=script, text=True, capture_output=True, timeout=timeout)
            (output/'browser.log').write_text(p.stdout + p.stderr)
            evidence = form.read(output/'browser-result.json') if (output/'browser-result.json').is_file() else {}
            result['browser'] = evidence
            rows = evidence.get('rows', [])
            findings = frames.finish_rows(rows, captures)
            complete = [(r['view'], r['step']) for r in rows] == [
                (mode, step) for mode in frames.MODES for step in range(1, len(steps)+1)]
            evidence['passed'] = complete and not (p.returncode or evidence.get('error') or
                                                     any(f['severity']=='FAIL' for f in findings))
            form.save(output/'browser-result.json', evidence)
            if not complete or p.returncode or evidence.get('error'):
                raise ValueError('真实播放器检查未完成，查看 browser.log / browser-result.json')
            shots = sorted(output.glob('*.png'))
            if len(shots) != 3: raise ValueError('截图数量必须恰好三张')
            result['screenshots'] = [{'path': p.name, 'sha256': interface.digest(p.read_bytes())} for p in shots]
            target = output/'all-steps-grid.png'
            frames.make_grid(captures, grid_mode, len(steps), target)
            result['grid'] = {'path':target.name, 'mode':grid_mode, 'steps':len(steps),
                              'sha256':interface.digest(target.read_bytes())}
            if static_failed or not evidence['passed']:
                raise ValueError('存在硬拦截，详见 selfcheck-result.json 的 static 和 browser.rows')
            if keep_assembled:
                assembled.rename(output/'assembled')
            result['passed'] = True
    except Exception as e:
        result['error'] = str(e)[:1000]
        raise
    finally:
        if server: server.shutdown(); server.server_close()
        result['previewStopped'] = True
        form.save(output/'selfcheck-result.json', result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source-file', type=Path, required=True)
    p.add_argument('--maker-dir', type=Path, required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--shot-step', type=int, default=1, help='三图统一记录该关键步骤，默认1；全部步骤仍自然播放')
    p.add_argument('--grid-mode', choices=frames.MODES, default='desktop-light', help='全步拼图使用的视图')
    p.add_argument('--diagnose-static', action='store_true', help='静态失败后仍收集全部浏览器证据，最终仍报失败')
    a = p.parse_args()
    try:
        r = run(a.source_file, a.maker_dir, a.output_dir, a.shot_step, grid_mode=a.grid_mode, diagnose_static=a.diagnose_static)
        print(json.dumps({'passed': r['passed'], 'screenshots': 3, 'result': str(a.output_dir/'selfcheck-result.json'), 'publishable': False}, ensure_ascii=False))
    except (ValueError, OSError, subprocess.SubprocessError) as e: p.exit(2, '未通过：'+str(e)+'\n')


if __name__ == '__main__': main()
