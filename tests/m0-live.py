#!/usr/bin/env python3
"""Run M0 against Uvicorn, a fresh real SuperTokens Core and a loopback SMTP sink."""
import argparse
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[1]
CORE_IMAGE = 'supertokens/supertokens-postgresql:12.2.0'
PG_IMAGE = 'postgres:16.10-alpine'
ORIGIN = 'http://127.0.0.1'
EMAIL = 'reader@preview.example'
NEW_EMAIL = 'reader-updated@preview.example'
PASSWORD = 'M0-fixture-Initial-933'
CHANGED = 'M0-fixture-Changed-933'
RESET = 'M0-fixture-Reset-933'
PRICE = {'pricing_version': 'isolated-m0', 'A': 3, 'B': 7, 'MOTION': 11, 'non_knowledge': 0}
ADMIN_ID = 700
SOURCE = 'm0-local-fixture'


class MailSink(socketserver.StreamRequestHandler):
    """Minimal local SMTP receiver. It accepts synthetic recipients and never relays."""

    def reply(self, data):
        self.wfile.write(data + b'\r\n')

    def handle(self):
        self.request.settimeout(10)
        accepted = False
        self.reply(b'220 loopback.m0 ESMTP')
        while line := self.rfile.readline(65537):
            command = line.strip().upper()
            if command.startswith((b'EHLO ', b'HELO ')):
                self.reply(b'250 loopback.m0')
            elif command.startswith(b'MAIL FROM:'):
                accepted = False
                self.reply(b'250 OK')
            elif command.startswith(b'RCPT TO:'):
                accepted = bool(re.fullmatch(rb'RCPT TO:<[A-Z0-9._-]+@PREVIEW\.EXAMPLE>', command))
                self.reply(b'250 OK' if accepted else b'550 synthetic inbox only')
            elif command == b'DATA' and accepted:
                self.reply(b'354 End with period')
                raw = bytearray()
                while message_line := self.rfile.readline(65537):
                    if message_line == b'.\r\n':
                        message = BytesParser(policy=policy.default).parsebytes(bytes(raw))
                        with self.server.mail_lock:
                            self.server.mail.append(message)
                            if self.server.mail_dir:
                                path = self.server.mail_dir / f'{len(self.server.mail):03d}.eml'
                                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                                with os.fdopen(fd, 'wb') as out:
                                    out.write(raw)
                        self.reply(b'250 Captured')
                        break
                    raw.extend(message_line[1:] if message_line.startswith(b'..') else message_line)
                    if len(raw) > 65536:
                        self.reply(b'552 Message too large')
                        return
            elif command == b'QUIT':
                self.reply(b'221 Bye')
                return
            else:
                self.reply(b'503 Unsupported command or missing recipient')


def docker(context, *args, quiet=False):
    result = subprocess.run(
        ['docker', '--context', context, *args],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode and not quiet:
        raise RuntimeError(f'Docker {args[0]} failed: {result.stderr.strip()}')
    return result.stdout.strip()


def wait_for(label, predicate, process=None):
    for _ in range(100):
        if process and process.poll() is not None:
            raise RuntimeError(f'{label} exited ({process.returncode})')
        try:
            if predicate():
                return
        except httpx.TransportError:
            pass
        time.sleep(.2)
    raise RuntimeError(f'{label} did not become ready')


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start_core(stack, runtime, port, context, ssh_config, ssh_host):
    from functools import partial
    engine = partial(docker, context)
    name = 'bili-m0-' + uuid.uuid4().hex[:12]
    pg = name + '-pg'
    core = name + '-core'
    # Local image inspection and --pull never let Docker reuse the fixed images offline.
    for image in (CORE_IMAGE, PG_IMAGE):
        engine('image', 'inspect', image, '--format', '{{.Id}}')
    engine('network', 'create', '--internal', name)
    stack.callback(engine, 'network', 'rm', name, quiet=True)
    password = secrets.token_hex(24)
    engine('run', '-d', '--pull=never', '--name', pg, '--network', name, '--tmpfs',
           '/var/lib/postgresql/data:rw,size=88m', '-e', 'POSTGRES_USER=m0',
           '-e', 'POSTGRES_DB=m0', '-e', 'POSTGRES_PASSWORD=' + password, PG_IMAGE)
    stack.callback(engine, 'rm', '-f', pg, quiet=True)
    wait_for('new PostgreSQL', lambda: 'accepting connections' in engine(
        'exec', pg, 'pg_isready', '-h', '127.0.0.1', '-U', 'm0', '-d', 'm0', quiet=True))
    engine('run', '-d', '--pull=never', '--name', core, '--network', name,
           '-e', f'POSTGRESQL_CONNECTION_URI=postgresql://m0:{password}@{pg}:5432/m0', CORE_IMAGE)
    stack.callback(engine, 'rm', '-f', core, quiet=True)
    guest_ip = engine('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', core)
    with (runtime / 'ssh.log').open('w') as log:
        tunnel = subprocess.Popen(
            ['ssh', '-F', str(ssh_config), '-S', 'none', '-o', 'ControlMaster=no',
             '-o', 'ExitOnForwardFailure=yes', '-nNT', '-L', f'127.0.0.1:{port}:{guest_ip}:3567',
             ssh_host], stdout=log, stderr=log,
        )
    stack.callback(stop, tunnel)
    origin = f'{ORIGIN}:{port}'
    with httpx.Client(trust_env=False, timeout=1) as client:
        wait_for('new SuperTokens Core', lambda: client.get(origin + '/hello').text.strip() == 'Hello', tunnel)
    return origin


def initialise_fixture(runtime, admin_password, old_token):
    from app.core.database import get_db, init_db
    from app.services import motion_packages
    init_db()
    config = runtime / 'config'
    config.mkdir()
    channel = config / 'motion-channel-policy.json'
    channel.write_text(json.dumps({'format': 'bili-motion-channel-policy/v1', **motion_packages._LIMITS}))
    channel.chmod(0o600)
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', admin_password.encode(), bytes.fromhex(salt), 100000).hex()
    with get_db() as db:
        db.execute("INSERT INTO users(id,email,role,password_hash) VALUES(?,?,'admin',?)",
                   (ADMIN_ID, 'owner@preview.example', f'{salt}:{digest}'))
        db.execute("INSERT INTO users(id,phone,role,credits) VALUES(701,'13900000000','user',0)")
        db.execute("INSERT INTO sessions(token,user_id) VALUES(?,701)", (old_token,))
        db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES(?,?,'stable-private-ip',1)", (SOURCE, ADMIN_ID))
        db.execute("INSERT INTO creators(id,mid,name) VALUES(1,'m0-fixture','M0 合成作者')")
        for vid in (801, 802):
            aid = vid + 1000
            bv = f'BV0000000{vid}'
            db.execute("""INSERT INTO videos(id,bvid,page_number,title,url,creator_id,published_at,duration)
                       VALUES(?,?,1,'M0 合成文章','https://preview.example',1,'2026-11-25',120)""", (vid, bv))
            db.execute("INSERT INTO video_part_dispositions(bvid,page_number,disposition) VALUES(?,1,'standalone')", (bv,))
            content = {'structure': {'status': 'completed', 'source_analysis_id': aid, 'components': [
                {'component_id': 'core', 'type': 'causal_chain', 'title': '关系',
                 'steps': [{'label': '原因'}, {'label': '结果'}]}
            ]}}
            db.execute("""INSERT INTO analyses(id,video_id,video_type,prompt_template_id,content_markdown,
                       content_json,is_official,version_status,publication_status)
                       VALUES(?,?,'测试专题','typed-writing:test','# 隔离文章\n测试因果内容',?,1,'current','published')""",
                       (aid, vid, json.dumps(content, ensure_ascii=False)))

        for vid, page in ((803, 1), (804, 2)):
            db.execute("""INSERT INTO videos(id,bvid,page_number,title,url,creator_id,duration)
                       VALUES(?,'BV0000000803',?,'M0 私有未转正原料','https://preview.example',1,120)""",
                       (vid, page))


def serve(runtime, port, readonly):
    from app.core import config
    config.CONFIG_DIR = runtime / 'config'
    config.LLM_CONFIG_PATH = config.CONFIG_DIR / 'llm.json'
    config.LLM_EXAMPLE_PATH = config.CONFIG_DIR / 'llm.example.json'
    from app.main import app
    if readonly:
        from fastapi.responses import JSONResponse

        @app.middleware('http')
        async def read_only(request, call_next):
            if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
                return JSONResponse({'detail': '只读复验模式'}, status_code=405)
            return await call_next(request)
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=port, access_log=False)


def start_app(runtime, port, env, *, enabled, prices=None, readonly=False):
    env = {**env, 'BLIH_PUBLIC_ACCOUNTS_ENABLED': str(enabled).lower()}
    if prices:
        env['BLIH_PHASE1_PRICES_JSON'] = json.dumps(prices)
    with (runtime / 'uvicorn.log').open('a') as log:
        command = [sys.executable, __file__, '--serve', str(runtime), '--app-port', str(port)]
        if readonly:
            command.append('--readonly')
        process = subprocess.Popen(command, env=env, stdout=log, stderr=log, cwd=ROOT)
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            wait_for('Uvicorn', lambda: client.get(f'{ORIGIN}:{port}/api/health').status_code == 200, process)
    except Exception:
        stop(process)
        raise
    return process


class Checks:
    def __init__(self, report):
        self.report = report
        self.results = []

    def check(self, label, value):
        self.results.append({'check': label, 'passed': bool(value)})
        self.report.write_text(json.dumps(self.results, ensure_ascii=False, indent=2) + '\n')
        if not value:
            raise AssertionError(label)

    def request(self, client, method, path, status=200, **kwargs):
        response = client.request(method, path, **kwargs)
        # Log only route and status. Responses can contain private links and credentials.
        safe_path = path.split('?')[0]
        self.check(f'{method} {safe_path}: expected {status}, got {response.status_code}',
                   response.status_code == status)
        return response


def fields(email, password=None, username=None):
    data = {'email': email}
    if password:
        data['password'] = password
    if username:
        data['username'] = username
    return {'formFields': [{'id': key, 'value': value} for key, value in data.items()]}


def mail_token(mailbox, index, email, port, suffix):
    assert len(mailbox) == index + 1
    message = mailbox[index]
    assert message['To'].addresses[0].addr_spec == email
    href = re.search(r'href="([^"]+)"', message.get_content()).group(1)
    url = urlsplit(href)
    assert url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port == port
    assert url.path.endswith(suffix)
    return parse_qs(url.query)['token'][0]


def new_client(port):
    return httpx.Client(base_url=f'{ORIGIN}:{port}', timeout=15, trust_env=False,
                        headers={'rid': 'emailpassword', 'st-auth-mode': 'cookie'})


def public_reads(checks, guest):
    home = checks.request(guest, 'GET', '/')
    article = checks.request(guest, 'GET', '/video/801?tab=motion')
    checks.check('生产 SPA 路由提供同一 HTML', home.content == article.content)
    for asset in re.findall(r'(?:src|href)="(/assets/[^"]+)"', home.text):
        checks.request(guest, 'GET', asset)
    checks.check('生产 HTML 引用已构建的 JS', bool(re.search(r'/assets/[^"]+\.js', home.text)))
    video = checks.request(guest, 'GET', '/api/videos/801').json()
    checks.check('匿名读到合成视频', 'M0 合成文章' in json.dumps(video, ensure_ascii=False))
    checks.request(guest, 'GET', '/api/videos/sub-categories')
    checks.request(guest, 'GET', '/api/videos/801/motions')


def admin_login(checks, admin, admin_password, proof):
    payload = {'identifier': 'owner@preview.example', 'password': admin_password}
    checks.request(admin, 'POST', '/api/admin/session/login', 403, json=payload)
    admin.headers.update({'X-BLIH-Proxy-Proof': proof, 'X-BLIH-Verified-Source': SOURCE})
    state = checks.request(admin, 'POST', '/api/admin/session/login', json=payload).json()
    checks.check('独立后台会话', state['sessionType'] == 'independent-admin')
    admin.headers['Authorization'] = 'Bearer ' + state['token']
    checks.request(admin, 'GET', '/api/admin/motion/tasks')


def accounts(checks, reader, guest, mail, port):
    from app.core.database import get_db
    status = checks.request(guest, 'GET', '/api/auth-status')
    checks.check('开放态 Core 和回环 SMTP 已配置', all(status.json()[key] for key in (
        'public_accounts_enabled', 'login_available', 'registration_available', 'email_available')))
    signup = checks.request(reader, 'POST', '/api/auth/signup', json=fields(EMAIL, PASSWORD, 'M0Reader'))
    checks.check('Core 注册成功', signup.json()['status'] == 'OK')
    checks.request(reader, 'POST', '/api/videos/801/motion-request', 401, json={})
    with get_db() as db:
        pending = db.execute('SELECT id, credits, email_verified, auth_user_id FROM users WHERE email=?',
                             (EMAIL,)).fetchone()
    checks.check('验证前未赠分且不能申请', pending and pending['credits'] == 0 and not pending['email_verified'])
    checks.request(reader, 'POST', '/api/auth/user/email/verify/token', headers={'rid': 'emailverification'}, json={})
    token = mail_token(mail, 0, EMAIL, port, '/verify-email')
    checks.check('回环 SMTP 捕获实际验证邮件', bool(token))
    verified = checks.request(reader, 'POST', '/api/auth/user/email/verify', headers={'rid': 'emailverification'}, json={'token': token}).json()
    checks.check('Core 验证成功', verified['status'] == 'OK')
    checks.request(reader, 'POST', '/api/auth/user/email/verify', headers={'rid': 'emailverification'}, json={'token': token})
    me = checks.request(reader, 'GET', '/api/me').json()
    checks.check('验证后账户关联且获得 300', me['credits'] == 300 and me['email_verified'] and me['username'].lower() == 'm0reader')
    with new_client(port) as duplicate:
        conflict = checks.request(duplicate, 'POST', '/api/auth/signup',
                                  json=fields('duplicate@preview.example', PASSWORD, 'm0reader')).json()
        checks.check('用户名大小写等价，重名被挡下', conflict['status'] == 'FIELD_ERROR')
    checks.request(reader, 'GET', '/api/admin/motion/tasks', 401)
    extension = checks.request(reader, 'POST', '/api/me/extension-authorizations', json={}).json()
    checks.check('生成受限插件授权', bool(extension.get('token')))
    ext_headers = {'Authorization': 'Bearer ' + extension['token']}
    checks.request(guest, 'GET', '/api/me', headers=ext_headers)
    checks.request(guest, 'POST', '/api/videos/801/motion-request', 403, headers=ext_headers, json={})
    checks.request(guest, 'GET', '/api/admin/motion/tasks', 403, headers=ext_headers)
    checks.request(reader, 'POST', '/api/me/security/password', 400, json={
        'current_password': 'invalid', 'new_password': CHANGED})
    changed = checks.request(reader, 'POST', '/api/me/security/password', json={
        'current_password': PASSWORD, 'new_password': CHANGED}).json()
    checks.check('改密成功并清理旧会话', changed['password_changed'] and not changed['cleanup_pending'])
    checks.request(guest, 'GET', '/api/me', 401, headers=ext_headers)
    reader.cookies.clear()
    wrong = checks.request(reader, 'POST', '/api/auth/signin', json=fields(EMAIL, PASSWORD)).json()
    checks.check('旧密码失效', wrong['status'] == 'WRONG_CREDENTIALS_ERROR')
    checks.check('可用新密码登录', checks.request(reader, 'POST', '/api/auth/signin',
                 json=fields(EMAIL, CHANGED)).json()['status'] == 'OK')
    # Seed the durable state left after Core password update and interrupted cleanup.
    # All recovery calls and protected operations below still go through real HTTP and Core.
    now = time.time()
    op_id = uuid.uuid4().hex
    with get_db() as db:
        db.execute('''INSERT INTO account_security_operations
            (op_id,user_id,auth_user_id,action,status,password_changed,created_at,updated_at)
            VALUES (?,?,?,'password_change','cleanup_pending',1,?,?)''',
            (op_id, pending['id'], pending['auth_user_id'], now, now))
    blocked = checks.request(reader, 'POST', '/api/videos/801/motion-request', 409, json={})
    checks.check('遗留改密清理状态阻止付费申请', blocked.json()['detail']['code'] == 'ACCOUNT_SECURITY_PENDING')
    recovery = '/api/me/security/password/recover'
    checks.request(reader, 'POST', recovery, 400, json={'op_id': op_id, 'current_password': PASSWORD})
    result = checks.request(reader, 'POST', recovery, json={'op_id': op_id, 'current_password': CHANGED}).json()
    checks.check('Core 核对现用密码后才恢复，旧会话继续清理', result['password_changed']
                 and result['current_password_confirmed'] and not result['cleanup_pending'])
    reader.cookies.clear()
    checks.check('安全恢复后可以重新登录', checks.request(reader, 'POST', '/api/auth/signin',
                 json=fields(EMAIL, CHANGED)).json()['status'] == 'OK')
    checks.request(reader, 'POST', '/api/me/security/email-change', json={
        'current_password': CHANGED, 'new_email': NEW_EMAIL})
    token = mail_token(mail, 1, NEW_EMAIL, port, '/change-email')
    checks.request(reader, 'POST', '/api/me/security/email-change/confirm', json={'token': token})
    reader.cookies.clear()
    checks.request(guest, 'POST', '/api/auth/user/password/reset/token', json=fields(NEW_EMAIL))
    token = mail_token(mail, 2, NEW_EMAIL, port, '/reset-password')
    reset = checks.request(guest, 'POST', '/api/auth/user/password/reset', json={
        'token': token, 'formFields': [{'id': 'password', 'value': RESET}]}).json()
    checks.check('回环 SMTP 重置密码', reset['status'] == 'OK')
    checks.check('新邮箱可使用重置后密码登录', checks.request(reader, 'POST', '/api/auth/signin',
                 json=fields(NEW_EMAIL, RESET)).json()['status'] == 'OK')
    ledger = checks.request(reader, 'GET', '/api/me/ledger').json()
    signup_entries = [entry for entry in ledger['entries'] if entry['billing_key'] == f"signup_bonus:{me['id']}"]
    checks.check('重试验证、改密、换邮与找回后只发一次 300', ledger['balance'] == 300
                 and len(signup_entries) == 1 and signup_entries[0]['amount'] == 300)


def make_package(runtime, claim, source):
    import motion_deliver
    import motion_scene_interface
    binding = source['binding']
    scene = runtime / 'scene'
    scene.mkdir()
    (scene / 'scene.js').write_text(
        'export default { prepareFrame(t,s){}, resize(w,h){}, rotate(x,y){}, '
        'zoom(f){}, reset(){}, setTheme(v){}, setAccent(v){} };\n')
    title = 'M0 合成验收动画'
    presentation = {
        'schema': 'motion-presentation/v1', 'binding': binding, 'title': title,
        'capabilities': {'inspect': False, 'theme': False, 'accent': False},
        'steps': [{'id': 'cause', 'title': '原因和结果', 'text': '测试因果内容',
                   'sourceQuote': '测试因果内容', 'fieldPaths': ['structure.components[0]'],
                   'start': 0, 'boundaryEnd': 3, 'motionEnd': 2, 'timeSource': 'authored'}],
    }
    (scene / 'presentation.json').write_bytes(motion_deliver.canonical(presentation))
    assembled = runtime / 'assembled'
    motion_scene_interface.assemble_scene(scene, assembled, source)
    files = []
    for path in sorted(assembled.rglob('*')):
        if path.is_file():
            raw = path.read_bytes()
            files.append({'path': path.relative_to(assembled).as_posix(), 'bytes': len(raw),
                          'sha256': hashlib.sha256(raw).hexdigest()})
    # Synthetic fixture certificate for transport and billing only, with no visual verdict.
    qa = runtime / 'package-fixture.json'
    qa.write_bytes(motion_deliver.canonical({
        'schema': 'motion-qa/v1', 'passed': True, 'articleSha256': binding['articleSha256'],
        'filesSha256': motion_deliver.sha(motion_deliver.canonical(files)),
    }))
    return motion_deliver.build_package({'claim': claim}, source, assembled, qa, title, 'Synthetic M0 billing fixture',
                                       {'name': 'm0-fixture', 'version': 'j28-standard-v1+scene-interface-v1'})


def motion(checks, runtime, guest, reader, admin, agent, other, restart):
    path = '/api/videos/801/motion-request'
    quote = checks.request(reader, 'GET', path).json()
    checks.check('未配置价格时明确不允许申请', not quote['quote']['configured'] and not quote['canApply'])
    checks.request(reader, 'POST', path, 409, json={'quote_key': quote['quote_key']})
    restart(PRICE)
    quote = checks.request(reader, 'GET', path).json()
    checks.check('已报价 11 积分', quote['quote']['amount'] == 11 and quote['canApply'])
    revised = {**PRICE, 'MOTION': 17, 'pricing_version': 'isolated-m0-revised'}
    restart(revised)
    checks.request(reader, 'POST', path, 409, json={'quote_key': quote['quote_key']})
    checks.check('调价后的旧报价未扣分', checks.request(reader, 'GET', '/api/me/ledger').json()['balance'] == 300)
    restart(PRICE)
    quoted = checks.request(reader, 'GET', path).json()
    request = checks.request(reader, 'POST', path, json={'quote_key': quoted['quote_key']}).json()
    task_id = request['task']['taskId']
    duplicate = checks.request(reader, 'POST', path, json={'quote_key': quoted['quote_key']}).json()
    ledger = checks.request(reader, 'GET', '/api/me/ledger').json()
    checks.check('重复申请同一任务，余额 289，预占 11', duplicate['reused']
                 and duplicate['task']['taskId'] == task_id and ledger['balance'] == 289
                 and ledger['reconciliation']['pending_holds'] == 11)
    restart(revised)
    task = f'/api/motion-agent/v1/tasks/{task_id}'
    checks.request(other, 'POST', task + '/claim', 404, json={'claimKey': uuid.uuid4().hex})
    checks.request(agent, 'GET', '/api/admin/motion/tasks', 403)
    checks.request(agent, 'GET', '/api/me/account', 403)
    claim = checks.request(agent, 'POST', task + '/claim', json={'claimKey': uuid.uuid4().hex}).json()
    lease = {'leaseId': claim['leaseId'], 'attempt': claim['attempt']}
    lease_headers = {'X-Motion-Lease-Id': lease['leaseId'], 'X-Motion-Attempt': str(lease['attempt'])}
    extracted = checks.request(agent, 'GET', task + '/input', headers=lease_headers)
    checks.check('受授制作身份领取原任务并拿到同源冻结输入', claim['taskId'] == task_id
                 and hashlib.sha256(extracted.content).hexdigest() == claim['inputSha256'])
    package = make_package(runtime, claim, extracted.json())
    package_hash = hashlib.sha256(package).hexdigest()
    upload_key = 'm0-' + uuid.uuid4().hex
    checks.request(agent, 'POST', task + '/heartbeat', json={
        **lease, 'phase': 'produced', 'packageSha256': package_hash,
        'uploadKey': upload_key, 'productionStopped': True,
    })
    put_headers = {**lease_headers, 'X-Motion-Package-Sha256': package_hash,
                   'X-Motion-Upload-Key': upload_key, 'Content-Type': 'application/zip'}
    checks.request(agent, 'PUT', task + '/artifact', headers=put_headers, content=package)
    checks.request(agent, 'PUT', task + '/artifact', headers=put_headers, content=package)
    settled = checks.request(reader, 'GET', path).json()['billing']
    checks.check('配置从 11 调到 17，发布仍按冻结的 11 结算', settled['status'] == 'settled'
                 and settled['amount'] == 11)
    item = checks.request(guest, 'GET', '/api/videos/801/motions').json()['items'][0]
    checks.request(guest, 'GET', item['playerPath'])
    fail_path = '/api/videos/802/motion-request'
    fail_quote = checks.request(reader, 'GET', fail_path).json()
    failed = checks.request(reader, 'POST', fail_path, json={'quote_key': fail_quote['quote_key']}).json()
    fail_id = failed['task']['taskId']
    fail_task = f'/api/motion-agent/v1/tasks/{fail_id}'
    failure = checks.request(agent, 'POST', fail_task + '/claim', json={'claimKey': uuid.uuid4().hex}).json()
    checks.request(agent, 'POST', fail_task + '/failure', json={'leaseId': failure['leaseId'],
                   'attempt': failure['attempt'], 'code': 'not_suitable', 'productionStopped': True})
    terminate = f'/api/admin/motion/tasks/{fail_id}/terminate'
    for _ in range(2):
        checks.request(admin, 'POST', terminate, json={'reason': 'M0 repeated terminal callback', 'confirmedStopped': True})
    released = checks.request(reader, 'GET', fail_path).json()['billing']
    checks.check('失败任务的 17 积分已退回', released['status'] == 'released' and released['amount'] == 17)
    ledger = checks.request(reader, 'GET', '/api/me/ledger').json()
    totals = {kind: sum(x['amount'] for x in ledger['entries'] if x['entry_type'] == kind)
              for kind in ('admin_adjust', 'reserve', 'settle', 'release')}
    checks.check('账本对账与流水一致', ledger['reconciliation']['ok']
                 and not ledger['reconciliation']['pending_holds'] and ledger['balance'] == 289
                 and totals == {'admin_adjust': 300, 'reserve': -28, 'settle': 0, 'release': 17})
    return item['playerPath']


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))


def main(args):
    if not (ROOT / 'web/dist/index.html').is_file():
        raise RuntimeError('请先在当前源码树运行 npm --prefix web run build')
    if args.app_port == args.core_port:
        raise RuntimeError('站点和 Core 必须使用不同端口')
    port_free(args.app_port)
    port_free(args.core_port)
    ssh_config = Path(args.ssh_config).expanduser() if args.ssh_config else next(
        (parent / 'data/reports/auth-rt-1023/_lima/colima-a/ssh.config'
         for parent in (ROOT, *ROOT.parents)
         if (parent / 'data/reports/auth-rt-1023/_lima/colima-a/ssh.config').is_file()), None)
    if not ssh_config or not ssh_config.is_file():
        raise RuntimeError('请通过 --ssh-config 指定已启动的本机专用 Colima VM 配置')
    endpoint = subprocess.check_output(['docker', 'context', 'inspect', args.docker_context,
                                        '--format', '{{.Endpoints.docker.Host}}'], text=True).strip()
    if not endpoint.startswith('unix://'):
        raise RuntimeError('隔离验收只允许本机 Unix socket Docker context')
    ssh = subprocess.check_output(['ssh', '-F', str(ssh_config), '-G', args.ssh_host], text=True, stderr=subprocess.DEVNULL)
    if 'hostname 127.0.0.1' not in ssh.splitlines():
        raise RuntimeError('隔离验收只允许回环 SSH')
    report = Path(args.report).resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    if args.mode == 'check':
        report.write_text('[]\n')
    with ExitStack() as stack:
        runtime = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='m0-live-', dir=report.parent)))
        mailbox = stack.enter_context(socketserver.ThreadingTCPServer(('127.0.0.1', 0), MailSink))
        mailbox.daemon_threads = True
        mailbox.mail = []
        mailbox.mail_lock = threading.Lock()
        mailbox.mail_dir = runtime / 'mail' if args.interactive else None
        if mailbox.mail_dir:
            mailbox.mail_dir.mkdir(mode=0o700)
        thread = threading.Thread(target=mailbox.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join)
        stack.callback(mailbox.shutdown)

        origin = start_core(stack, runtime, args.core_port, args.docker_context, ssh_config, args.ssh_host)
        site = f'{ORIGIN}:{args.app_port}'
        proof = secrets.token_hex(24)
        admin_password = secrets.token_urlsafe(24)
        old_token = secrets.token_hex(32)
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'TMPDIR') if key in os.environ}
        env.update({
            'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHONPATH': str(ROOT / 'server'),
            'BLIH_DATA_DIR': str(runtime / 'data'),
            'BLIH_SUPERTOKENS_CONNECTION_URI': origin,
            'BLIH_API_DOMAIN': site,
            'BLIH_WEBSITE_DOMAIN': site,
            'BLIH_EMAIL_PROVIDER': 'smtp',
            'BLIH_SMTP_HOST': '127.0.0.1',
            'BLIH_SMTP_PORT': str(mailbox.server_address[1]),
            'BLIH_SMTP_FROM': 'm0@preview.example',
            'BLIH_TRUSTED_PROXY_PROOF': proof,
        })
        os.environ['BLIH_DATA_DIR'] = env['BLIH_DATA_DIR']
        sys.path[:0] = [str(ROOT / 'server'), str(ROOT / 'scripts')]
        initialise_fixture(runtime, admin_password, old_token)
        app = None

        def restart(prices=None, *, enabled=True, readonly=False):
            nonlocal app
            if app is not None:
                stop(app)
            app = start_app(runtime, args.app_port, env, enabled=enabled, prices=prices, readonly=readonly)

        def stop_app():
            if app is not None:
                stop(app)

        stack.callback(stop_app)
        checks = Checks(report)
        try:
            if args.mode != 'check':
                if args.interactive:
                    from app.services.motion_agent_auth import create_agent
                    producer = create_agent('M0 preview producer', 7200, ADMIN_ID)
                    env['BLIH_MOTION_AGENT_ID'] = producer['agentId']
                    credentials = runtime / 'fixture-credentials.json'
                    credentials.touch(mode=0o600, exist_ok=False)
                    credentials.write_text(json.dumps({
                        'administrator': 'owner@preview.example', 'administratorPassword': admin_password,
                        'X-BLIH-Proxy-Proof': proof, 'X-BLIH-Verified-Source': SOURCE,
                        'X-Motion-Agent-Token': producer['token'],
                    }, indent=2) + '\n')
                    print(f'临时账号和制作授权 {credentials}\n本机测试收件箱 {mailbox.mail_dir}', flush=True)
                restart(PRICE, enabled=args.mode == 'open', readonly=not args.interactive)
                kind = '隔离交互' if args.interactive else '只读'
                print(f'{args.mode} {kind}复验入口 {site}，按 Ctrl-C 停止', flush=True)
                app.wait()
                return
            restart()
            guest, reader, admin, agent, other = [
                stack.enter_context(new_client(args.app_port)) for _ in range(5)]
            public_reads(checks, guest)
            checks.request(guest, 'POST', '/api/videos/801/motion-request', 401, json={})
            checks.request(guest, 'POST', '/api/videos/801/analysis-chain/both-async', 401, json={})
            checks.request(guest, 'GET', '/api/me/account', 401)
            checks.request(guest, 'GET', '/api/admin/motion/tasks', 401)
            checks.request(guest, 'GET', '/api/videos/803/download/md', 404)
            admin_login(checks, admin, admin_password, proof)
            producer = checks.request(admin, 'POST', '/api/admin/motion/agents', json={'name': 'M0 fixture producer'}).json()
            unassigned = checks.request(admin, 'POST', '/api/admin/motion/agents', json={'name': 'M0 fixture unassigned'}).json()
            agent.headers['X-Motion-Agent-Token'] = producer['token']
            other.headers['X-Motion-Agent-Token'] = unassigned['token']
            env['BLIH_MOTION_AGENT_ID'] = producer['agentId']
            accounts(checks, reader, guest, mailbox.mail, args.app_port)
            player = motion(checks, runtime, guest, reader, admin, agent, other, restart)

            restart(enabled=False)
            public_reads(checks, guest)
            checks.request(guest, 'GET', player)
            status = checks.request(guest, 'GET', '/api/auth-status')
            checks.check('关闭态准确且不可缓存', not any(status.json()[key] for key in (
                'public_accounts_enabled', 'login_available', 'registration_available', 'email_available'))
                         and status.headers['Cache-Control'] == 'no-store')
            for path in ('/api/auth/signin', '/api/auth/signup',
                         '/api/videos/801/analysis-chain/both-async', '/api/videos/801/motion-request'):
                closed = checks.request(guest, 'POST', path, 403, json={}).json()
                checks.check(f'{path} 明确关闭', closed['detail']['code'] == 'PUBLIC_ACCOUNTS_CLOSED')
            admin.headers.pop('Authorization')
            admin.headers.pop('X-BLIH-Proxy-Proof')
            admin_login(checks, admin, admin_password, proof)
            checks.request(guest, 'GET', '/legacy', 410)
            for path in ('/login', '/logout', '/change-password'):
                checks.request(guest, 'POST', '/api/auth' + path, 410, json={})
            checks.request(guest, 'GET', '/api/admin/motion/tasks', 401,
                           headers={'Authorization': 'Bearer ' + old_token})
            checks.request(guest, 'POST', '/api/admin/session/exchange', 410,
                           headers={'Authorization': 'Bearer ' + old_token})
            checks.request(agent, 'GET', '/api/admin/motion/tasks', 403)
            checks.request(agent, 'POST', '/api/motion-agent/v1/claims', 204, json={'claimKey': uuid.uuid4().hex})
            print(f'{len(checks.results)} 项通过。证据 {report}', flush=True)
            if args.hold:
                restart(PRICE, enabled=args.hold == 'open', readonly=True)
                print(f'{args.hold} 只读复验入口 {site}/video/801?tab=motion，按 Ctrl-C 停止', flush=True)
                app.wait()
        except Exception as exc:
            print(f'M0 自检未完成（{type(exc).__name__}），脱敏步骤见 {report}', file=sys.stderr)
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=('check', 'open', 'closed'), default='check')
    parser.add_argument('--report', required=False, help='脱敏 JSON 证据路径')
    parser.add_argument('--app-port', type=int, default=8815)
    parser.add_argument('--core-port', type=int, default=8826)
    parser.add_argument('--docker-context', default='colima-a')
    parser.add_argument('--ssh-config', help='本机 Lima/Colima ssh.config 文件')
    parser.add_argument('--ssh-host', default='lima-colima-a')
    parser.add_argument('--interactive', action='store_true', help='open/closed 模式允许在临时库内交互')
    parser.add_argument('--hold', choices=('open', 'closed'), help='check 成功后保留真实已发布合成动画的只读现场')
    parser.add_argument('--serve', help=argparse.SUPPRESS)
    parser.add_argument('--readonly', action='store_true', help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.serve:
        serve(Path(options.serve), options.app_port, options.readonly)
    else:
        if options.interactive and options.mode == 'check':
            parser.error('--interactive only applies to open or closed mode')
        if options.hold and options.mode != 'check':
            parser.error('--hold only applies to check mode')
        if not options.report:
            parser.error('--report is required')
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            main(options)
        except KeyboardInterrupt:
            pass
