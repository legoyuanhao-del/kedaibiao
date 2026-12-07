"""隔离临时小库验证关闭账号边界；不连接Core/网络，不改原库。"""
import os
from pathlib import Path
import sys
import tempfile
import sqlite3
import json
from unittest.mock import patch, AsyncMock

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path(os.environ['BILIUP_TEST_REPORT_DIR'])
REPORT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / 'server'))
with tempfile.TemporaryDirectory(prefix='isolated-', dir=REPORT) as isolated:
    os.environ['BLIH_DATA_DIR'] = isolated
    os.environ.pop('BLIH_PUBLIC_ACCOUNTS_ENABLED', None)
    os.environ['BLIH_SUPERTOKENS_CONNECTION_URI'] = 'http://core-must-not-be-contacted.invalid'
    from app.main import app
    from app.services import mature_auth, public_account_mode, motion_agent_auth
    from app.core.database import get_db
    from fastapi.testclient import TestClient
    from fastapi import HTTPException
    checks = []
    def check(name, condition):
        assert condition, name
        checks.append(name)
    with TestClient(app, raise_server_exceptions=True) as client, patch.object(mature_auth, 'resolve_user', AsyncMock(side_effect=AssertionError('Core called'))) as core:
        r = client.get('/api/auth-status')
        check('状态为JSON并明确关闭', r.status_code == 200 and r.json()['public_accounts_enabled'] is False)
        check('Core配置存在也不启用SDK', not mature_auth.configured())
        check('关闭启动不导入SuperTokensSDK', 'supertokens_python' not in sys.modules)
        for path in ['/api/auth/signin', '/api/auth/signup', '/api/auth/session/refresh', '/api/auth/user/password/reset/token', '/api/auth/user/email/verify', '/api/me/security/password', '/api/me/extension-authorizations']:
            r = client.post(path, json={}, headers={'Cookie':'sAccessToken=old', 'Authorization':'Bearer ext_old'})
            check(path + '直接拒绝', r.status_code == 403 and r.json()['detail']['code'] == 'PUBLIC_ACCOUNTS_CLOSED')
        for path in ['/api/auth/login', '/api/auth/logout', '/api/auth/change-password']:
            check(path + '旧入口明确退役', client.post(path, headers={'Authorization': 'Bearer ' + 'a' * 64}).status_code == 410)
        check('/legacy 明确退役', client.get('/legacy/old-page').status_code == 410)
        check('旧会话不恢复身份', client.get('/api/me', headers={'Cookie':'sAccessToken=old'}).status_code == 403)
        check('公开健康读保留', client.get('/api/health').status_code == 200)
        check('公开视频读保留', client.get('/api/videos').status_code == 200)
        for path in ['/api/videos/summary', '/api/videos/1/reanalyze-async', '/api/videos/1/motion-request', '/api/videos/1/analysis-chain/standardize-async', '/api/videos/1/analysis-chain/both-async']:
            check(path + '收费申请拒绝', client.post(path, json={}, headers={'Authorization':'Bearer ext_old'}).status_code == 403)
        # 空载荷应到达原路由校验422，证明匿名写入口未被账号闸门封堵；不发真实导入/模型请求。
        for path in ['/api/videos/capture', '/api/videos/transcript']:
            check(path + '匿名入口到达校验', client.post(path, json={'metadata': 123}).status_code == 422)
        check('非法制作凭据拒绝', client.post('/api/motion-agent/v1/claims', json={}, headers={'X-Motion-Agent-Token':'bad'}).status_code == 401)
        with patch.object(motion_agent_auth, 'authenticate', return_value={'id':'test', 'expires_at':9999999999}):
            check('制作身份不能越权公众接口', client.get('/api/health', headers={'X-Motion-Agent-Token':'valid'}).status_code == 403)
            r = client.post('/api/motion-agent/v1/claims', json={}, headers={'X-Motion-Agent-Token':'valid'})
            check('制作身份到达原claims参数校验', r.status_code == 422)
        from app.services import maintenance
        with patch.object(motion_agent_auth, 'authenticate', return_value={'id':'test', 'expires_at':9999999999}), patch.object(maintenance, 'get_maintenance_state', return_value={'enabled':True, 'reason':'QA'}):
            check('制作投递仍受维护门限制', client.post('/api/motion-agent/v1/claims', json={}, headers={'X-Motion-Agent-Token':'valid'}).status_code == 503)
        check('关闭模式从未读取Core', core.await_count == 0)
        with get_db() as db:
            check('拒绝请求未建任务', db.execute('select count(*) from jobs').fetchone()['count(*)'] == 0)
            check('拒绝请求未建用户', db.execute('select count(*) from users').fetchone()['count(*)'] == 0)
        from app.api.routes_video import upload
        from app.services import llm

        with get_db() as db:
            user_id = db.execute("INSERT INTO users(email,credits) VALUES('isolated@example.invalid', 123)").lastrowid
            owner_id = db.execute("INSERT INTO creators(name,mid) VALUES('PRIVATE-CREATOR','99123')").lastrowid
            for page in (1, 2):
                video_id = db.execute(
                    "INSERT INTO videos(bvid,page_number,title,url,creator_id,imported_by,description) VALUES (?,?,?,?,?,?,?)",
                    ("BV1M0Secret0", page, "隔离字幕收录", "https://www.bilibili.com/video/BV1M0Secret0" + ("?p=2" if page == 2 else ""), owner_id, user_id, f"PRIVATE-PART-{page}"),
                ).lastrowid
                db.execute(
                    "INSERT INTO summaries(video_id,summary_type,content_markdown,is_official) VALUES (?,'quick',?,1)",
                    (video_id, f"PRIVATE-QUICK-{page}"),
                )
                db.execute(
                    "INSERT INTO analyses(video_id,video_type,content_markdown,is_official,version_status) VALUES (?,?,?,1,'current')",
                    (video_id, f"PRIVATE-TYPE-{page}", f"PRIVATE-ANALYSIS-{page}"),
                )
            db.execute("INSERT INTO bv_merge_state(bvid,decision) VALUES('BV1M0Secret0','pending')")

        with patch.object(upload, 'chat_completion', AsyncMock(side_effect=AssertionError('上传触发模型'))) as route_model, patch.object(
            llm, 'chat_completion', AsyncMock(side_effect=AssertionError('上传触发模型'))
        ) as service_model:
            private_payload = {
                'bvid': 'BV1M0Secret0', 'page_number': 1, 'metadata': {'title': '隔离字幕收录', 'owner': {'mid': 99123}},
                'subtitle_text': '隔离字幕收录，本次提交的字幕。',
                'official_conclusion': {'summary': '本次提交的 B 站摘要'},
            }
            for mode, prefix in (('false', '关闭态'), ('true', '开放态')):
                with patch.dict(os.environ, {'BLIH_PUBLIC_ACCOUNTS_ENABLED': mode}), patch.object(
                    mature_auth, 'resolve_user', AsyncMock(return_value=None)
                ) as guest_core:
                    check(prefix + '状态正确', client.get('/api/auth-status').json()['public_accounts_enabled'] == (mode == 'true'))
                    for index, kind in enumerate(('capture', 'transcript')):
                        path = '/api/videos/' + kind
                        bvid = f'BV1M0Test{int(mode == "true")}{index}0'
                        public_payload = {
                            **private_payload, 'bvid': bvid,
                            'metadata': {'title': '隔离字幕收录', 'owner': {'mid': 123, 'name': '隔离UP'},
                                         'source_type': 'merged', 'parent_bvid': 'BV1M0Secret0', 'total_pages': 1},
                        }
                        result = client.post(path, json=public_payload)
                        check(prefix + path + '真实匿名收录成功', result.status_code == 200)
                        receipt = result.json()
                        check(prefix + path + '准确录入且无磁盘路径', receipt['llm_skipped'] and receipt['import_status'] == 'created' and receipt['transcript_paths'] is None)
                        if kind == 'capture':
                            check(prefix + '公开原摘要仍随收录返回', '本次提交的 B 站摘要' in receipt['summary'])
                            check(prefix + '两种导出路径未披露', receipt['markdown_path'] is None and receipt['quick_summary_paths'] is None)
                        with get_db() as db:
                            check(prefix + path + '原文真实写库', bool(db.execute(
                                "SELECT 1 FROM transcripts t JOIN videos v ON v.id=t.video_id WHERE v.bvid=? AND t.content_text=? AND v.imported_by IS NULL AND v.source_type='part' AND v.parent_bvid IS NULL",
                                (bvid, public_payload['subtitle_text']),
                            ).fetchone()))

                        result = client.post(path, json=private_payload)
                        check(prefix + path + '可重复收录但响应隐藏私有内容', result.status_code == 200
                              and result.json()['video_id'] is None and 'PRIVATE-' not in result.text)
                        if kind == 'capture':
                            receipt = result.json()
                            check(prefix + '待合并导航保留且不暴露其他分P', receipt['merge_required']
                                  and receipt['part_count'] is None and receipt['creator_id'] is None
                                  and not receipt['has_analysis'] and receipt['summary'] == ''
                                  and not receipt['dedupe']['quick_summary'])
                    for path in ('/api/videos/save', '/api/videos/save-async', '/api/videos/1/analysis-chain/both-async',
                                 '/api/videos/1/motion-request', '/api/admin/credits/adjust'):
                        denied = client.post(path, json={})
                        check(prefix + path + '拒绝匿名生成或调账', denied.status_code in (401, 403))
                    if mode == 'false':
                        check('关闭态匿名从未访问Core', guest_core.await_count == 0)
            check('双态收录没有触发模型', route_model.await_count == 0 and service_model.await_count == 0)
        with get_db() as db:
            for table in ('jobs', 'motion_tasks', 'ledger_entries', 'ledger_holds', 'credit_transactions'):
                check('双态匿名没有写入 ' + table, not db.execute(f'SELECT 1 FROM {table}').fetchone())
            check('相邻私有分P摘要仍在且未改写', db.execute(
                "SELECT COUNT(*) AS n FROM summaries WHERE content_markdown LIKE 'PRIVATE-QUICK-%'"
            ).fetchone()['n'] == 2)
        agent = motion_agent_auth.create_agent('isolated-existing-agent', 300, user_id)
        headers = {'X-Motion-Agent-Token':agent['token']}
        r = client.post('/api/motion-agent/v1/claims', json={'claimKey':'public-mode-qa','mode':'manual'}, headers=headers)
        check('真实独立身份原空队列领取204', r.status_code == 204)
        with patch.dict(os.environ, {'BLIH_PUBLIC_ACCOUNTS_ENABLED':'true'}):
            check('显式true恢复原配置判定', mature_auth.configured())
        with patch.dict(os.environ, {'BLIH_PUBLIC_ACCOUNTS_ENABLED':'1'}):
            check('含糊开关值不开放', not public_account_mode.enabled())
    # 用独立旧管理员fixture验证真实init_db；不覆盖HTTP测试库。
    from app.core import database
    original_path = database.DB_PATH
    database.DB_PATH = Path(isolated)/'old-admin.sqlite'
    try:
        with sqlite3.connect(database.DB_PATH) as db:
            db.executescript(database.SCHEMA)
            db.execute("INSERT INTO users(id,email,phone,password_hash,credits,role) VALUES(81,'old-a@example.invalid','old-phone-a','managed-by-app-password',321,'admin')")
            db.execute("INSERT INTO users(id,email,phone,password_hash,credits,role) VALUES(82,'old-b@example.invalid','old-phone-b','',654,'admin')")
            columns = 'id,email,phone,password_hash,credits,role,banned'
            before = db.execute('SELECT '+columns+' FROM users ORDER BY id').fetchall()
        with patch.dict(os.environ, {'ADMIN_PHONE':'synthetic-new-admin','ADMIN_PASSWORD':'Synthetic_Test_Only_123!'}):
            database.init_db()
            database.init_db()
            with sqlite3.connect(database.DB_PATH) as db:
                after=db.execute('SELECT '+columns+' FROM users ORDER BY id').fetchall()
                check('关闭模式两次启动旧管理员账号余额角色逐字段不变',after==before)
                check('多管理员冲突不静默建唯一索引',db.execute("SELECT count(*) FROM sqlite_master WHERE name='ux_users_single_admin'").fetchone()[0]==0)
                check('其他用户名迁移仍完成','username' in {r[1] for r in db.execute('PRAGMA table_info(users)')})
                check('其他账号表迁移仍完成',db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('account_username_claims','account_security_operations','account_email_changes')").fetchone()[0]==3)
            with patch.dict(os.environ, {'BLIH_PUBLIC_ACCOUNTS_ENABLED':'true'}):
                database.init_db()
            with sqlite3.connect(database.DB_PATH) as db:
                check('显式开放保留原管理员初始化行为',db.execute('SELECT phone,credits,role FROM users WHERE id=81').fetchone()==('synthetic-new-admin',99999,'admin'))
                check('显式开放保留原多管理员处理',db.execute('SELECT role FROM users WHERE id=82').fetchone()[0]=='user')
            database.DB_PATH=Path(isolated)/'empty-admin.sqlite'
            database.init_db()
            with sqlite3.connect(database.DB_PATH) as db:
                check('关闭模式空库不凭ADMIN环境建号',db.execute('SELECT count(*) FROM users').fetchone()[0]==0)
    finally:
        database.DB_PATH=original_path
    result = {'passed':len(checks), 'checks':checks, 'core_calls':0, 'scope':'隔离SQLite + 真实ASGI路由；真实独立制作token空队列领取；维护分支模拟；未做真实上传/生产验收'}
    (REPORT/'api-evidence.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False))
