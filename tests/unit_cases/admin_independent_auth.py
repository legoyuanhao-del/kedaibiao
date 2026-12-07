import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TEST_ROOT = Path(tempfile.mkdtemp(prefix='j32-full-app-', dir=Path(os.environ["BILIUP_TEST_REPORT_DIR"])))
os.environ['BLIH_DATA_DIR'] = str(TEST_ROOT)
os.environ['BLIH_PUBLIC_ACCOUNTS_ENABLED'] = 'false'
os.environ['BLIH_TRUSTED_PROXY_PROOF'] = 'j32-proxy-proof'
os.environ['BILI_MAINTENANCE_TOKEN'] = 'j32-maintenance-token'

import sys
sys.path.insert(0, str(ROOT / 'server'))
from app.main import app
from fastapi.testclient import TestClient


def password_hash(password):
    salt = b'j32-test-salt'
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 100000)
    return salt.hex() + ':' + digest.hex()


def insert_row(con, table, row):
    columns = {item[1] for item in con.execute(f'PRAGMA table_info({table})')}
    values = {key: value for key, value in row.items() if key in columns}
    con.execute(f'INSERT INTO {table}({",".join(values)}) VALUES({",".join("?" for _ in values)})', tuple(values.values()))


class IndependentAdminFullApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        shutil.rmtree(TEST_ROOT)

    def setUp(self):
        with sqlite3.connect(TEST_ROOT / 'app.db') as con:
            for table in ('motion_attempts', 'motion_tasks', 'motion_agents', 'admin_sessions', 'sessions', 'transcripts', 'analyses', 'videos', 'creators', 'admin_trusted_sources', 'users'):
                con.execute(f'DELETE FROM {table}')
            con.execute("INSERT INTO users(id,email,username,password_hash,role,credits,banned) VALUES(1,'admin@example.com','admin',?,'admin',0,0)", (password_hash('correct-password'),))
            con.execute("INSERT INTO users(id,email,username,password_hash,role,credits,banned) VALUES(2,'user@example.com','user',?,'user',0,0)", (password_hash('correct-password'),))
            con.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind,active) VALUES('j32-test',1,'stable-private-ip',1)")
            con.execute('INSERT INTO sessions(token,user_id) VALUES(?,1)', ('a' * 64,))
            con.execute('INSERT INTO sessions(token,user_id) VALUES(?,2)', ('b' * 64,))
            insert_row(con, 'creators', {'id': 1, 'name': '隔离 UP', 'mid': '7'})
            insert_row(con, 'videos', {'id': 69, 'bvid': 'BV1234567890',
                'page_number': 1, 'title': '隔离视频', 'url': 'https://example.invalid',
                'creator_id': 1, 'published_at': '2026-01-01', 'duration': 60})
            components = [{'component_id': 'core', 'type': 'causal_chain',
                'title': '测试关系', 'steps': [{'label': '原因'}, {'label': '结果'}]}]
            insert_row(con, 'analyses', {'id': 508, 'video_id': 69,
                'video_type': '测试专题', 'prompt_template_id': 'typed-writing:test',
                'content_markdown': '隔离输入的因果内容',
                'content_json': json.dumps({'structure': {'status': 'completed',
                    'source_analysis_id': 508, 'components': components}}),
                'is_official': 1, 'version_status': 'current', 'publication_status': 'published'})

    def proxy(self):
        return {'X-BLIH-Proxy-Proof': 'j32-proxy-proof', 'X-BLIH-Verified-Source': 'j32-test'}

    def auth(self, token):
        return {'Authorization': 'Bearer ' + token, **self.proxy()}

    def login(self, identifier='admin@example.com', password='correct-password'):
        response = self.client.post('/api/admin/session/login', json={'identifier': identifier, 'password': password}, headers=self.proxy())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['token']

    def test_full_login_task_lifecycle_and_recovery(self):
        token = self.login()
        current = self.client.get('/api/admin/session/current', headers=self.auth(token))
        self.assertEqual(current.status_code, 200, current.text)
        self.assertTrue(current.json()['is_admin'])
        public = self.client.get('/api/me')
        self.assertEqual(public.status_code, 403)
        self.assertEqual(public.json()['detail']['code'], 'PUBLIC_ACCOUNTS_CLOSED')
        self.assertEqual(self.client.post('/api/auth/login').status_code, 410)
        agent = self.client.post('/api/admin/motion/agents', json={'name': 'full-app-maker', 'lifetimeSeconds': 3600}, headers=self.auth(token))
        self.assertEqual(agent.status_code, 200, agent.text)
        for video in (69,):
            created = self.client.post('/api/admin/motion/tasks', json={'agentId': agent.json()['agentId'], 'videoId': video, 'createKey': 'full-app-video-' + str(video), 'mode': 'manual'}, headers=self.auth(token))
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()['videoId'], video)
        self.assertEqual(self.client.post('/api/admin/session/renew', headers=self.auth(token)).status_code, 200)
        self.assertEqual(self.client.post('/api/admin/session/revoke', headers=self.auth(token)).status_code, 200)
        self.assertEqual(self.client.get('/api/admin/session/current', headers=self.auth(token)).status_code, 401)
        self.login()
        self.assertEqual(self.client.post('/api/admin/session/login', json={'identifier': 'admin@example.com', 'password': 'wrong'}, headers=self.proxy()).status_code, 401)
        self.assertEqual(self.client.post('/api/admin/session/login', json={'identifier': 'user@example.com', 'password': 'correct-password'}, headers=self.proxy()).status_code, 403)

    def test_legacy_exchange_retired_and_independent_login_recovery(self):
        for open_mode in ('true', 'false'):
            with patch.dict(os.environ, {'BLIH_PUBLIC_ACCOUNTS_ENABLED': open_mode}):
                for old_token in ('a' * 64, 'b' * 64):
                    response = self.client.post('/api/admin/session/exchange', headers=self.auth(old_token))
                    self.assertEqual(response.status_code, 410, response.text)
                    self.assertEqual(response.json()['detail']['code'], 'ADMIN_LEGACY_EXCHANGE_CLOSED')
        with sqlite3.connect(TEST_ROOT / 'app.db') as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM admin_sessions').fetchone()[0], 0)
        token = self.login()
        revoked = self.client.post('/api/admin/session/revoke-legacy', json={'legacyToken': 'a' * 64}, headers=self.auth(token))
        self.assertEqual(revoked.status_code, 200, revoked.text)
        with sqlite3.connect(TEST_ROOT / 'app.db') as con:
            con.execute('UPDATE admin_sessions SET expires_at=0')
        self.assertEqual(self.client.get('/api/admin/session/current', headers=self.auth(token)).status_code, 401)
        self.login()

    def test_maintenance_token_and_business_write_gate(self):
        good = {'X-Maintenance-Token': 'j32-maintenance-token'}
        token = self.login()
        self.assertEqual(self.client.get('/api/admin/maintenance', headers=good).status_code, 200)
        self.assertEqual(self.client.get('/api/admin/maintenance', headers={'X-Maintenance-Token': 'wrong'}).status_code, 401)
        enabled = self.client.post('/api/admin/maintenance', json={'enabled': True, 'reason': 'full-app-test'}, headers=good)
        self.assertEqual(enabled.status_code, 200, enabled.text)
        blocked = self.client.post('/api/admin/motion/agents', json={'name': 'blocked', 'lifetimeSeconds': 3600}, headers=self.auth(token))
        self.assertEqual(blocked.status_code, 503, blocked.text)
        disabled = self.client.post('/api/admin/maintenance', json={'enabled': False, 'reason': 'full-app-test-complete'}, headers=good)
        self.assertEqual(disabled.status_code, 200, disabled.text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
