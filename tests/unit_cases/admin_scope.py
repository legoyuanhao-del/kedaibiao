"""J32 real create_app authorization boundary; synthetic DB/config only."""
import json
from pathlib import Path
import shutil
import sqlite3
import time
import unittest
from unittest.mock import patch
import admin_independent_auth as base
from fastapi.testclient import TestClient
from app.core import config
from app.api import shared
from app.api.routes_admin import config as config_routes


class AdminScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(base.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        shutil.rmtree(base.TEST_ROOT)

    def setUp(self):
        base.IndependentAdminFullApp.setUp(self)
        with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
            for table in ('ledger_entries', 'ledger_holds', 'account_audit', 'credit_transactions', 'jobs'):
                con.execute('DELETE FROM ' + table)
        self.config_dir = base.TEST_ROOT / 'scope-config'
        self.config_dir.mkdir(exist_ok=True)
        paths = {'CONFIG_DIR': self.config_dir,
                 'LLM_CONFIG_PATH': self.config_dir / 'llm.json',
                 'LLM_EXAMPLE_PATH': self.config_dir / 'llm.example.json',
                 'FEATURES_CONFIG_PATH': self.config_dir / 'features.json',
                 'FEATURES_EXAMPLE_PATH': self.config_dir / 'features.example.json',
                 'SYSTEM_PROMPTS_PATH': self.config_dir / 'system-prompts.json'}
        for module in (config, shared, config_routes):
            for name, value in paths.items():
                if hasattr(module, name):
                    mock = patch.object(module, name, value); mock.start(); self.addCleanup(mock.stop)
        paths['LLM_CONFIG_PATH'].write_text(json.dumps({'providers': {}, 'tasks': {}}))
        self.token = self.login()

    def proxy(self): return base.IndependentAdminFullApp.proxy(self)
    def auth(self, token): return base.IndependentAdminFullApp.auth(self, token)
    def login(self): return base.IndependentAdminFullApp.login(self)

    def test_a_nonprefix_configuration_and_jobs(self):
        for path in ('/api/config/llm', '/api/jobs', '/api/config/system-prompts'):
            with self.subTest(path=path):
                response = self.client.get(path, headers=self.auth(self.token))
                self.assertEqual(response.status_code, 200, response.text)

    def test_b_no_private_proof_cannot_adjust_balance(self):
        response = self.client.post('/api/admin/users/2/credits', json={'amount': 7},
                                    headers={'Authorization': 'Bearer ' + self.token})
        self.assertEqual(response.status_code, 403, response.text)
        with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
            self.assertEqual(con.execute('SELECT credits FROM users WHERE id=2').fetchone()[0], 0)
            self.assertEqual(con.execute('SELECT count(*) FROM ledger_entries').fetchone()[0], 0)

    def test_c_registered_owner_and_proof_required_on_all_route_groups(self):
        headers = [
            {'Authorization': 'Bearer ' + self.token},
            {**self.auth(self.token), 'X-BLIH-Proxy-Proof': 'wrong'},
            {**self.auth(self.token), 'X-BLIH-Verified-Source': 'unknown'},
        ]
        for changes in ({'owner_user_id': 2}, {'active': 0}):
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                for key, value in changes.items():
                    con.execute(f'UPDATE admin_trusted_sources SET {key}=?', (value,))
            for path in ('/api/jobs', '/api/admin/users', '/api/config/llm'):
                self.assertEqual(self.client.get(path, headers=self.auth(self.token)).status_code, 403)
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                con.execute('UPDATE admin_trusted_sources SET owner_user_id=1,active=1')
        for value in headers:
            for path in ('/api/jobs', '/api/admin/users', '/api/config/llm'):
                self.assertEqual(self.client.get(path, headers=value).status_code, 403)

    def test_d_real_config_and_ledger_write_only_isolated(self):
        features = {key: not bool(value) for key, value in config.DEFAULT_FEATURES.items()}
        response = self.client.put('/api/config/features', json=features, headers=self.auth(self.token))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(json.loads((self.config_dir / 'features.json').read_text()), features)
        payload = {'amount': 7, 'billing_key': 'j32-scope-only'}
        for _ in range(2):
            response = self.client.post('/api/admin/users/2/credits', json=payload, headers=self.auth(self.token))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['credits'], 7)
        with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
            self.assertEqual(con.execute('SELECT credits FROM users WHERE id=2').fetchone()[0], 7)
            self.assertEqual(con.execute('SELECT count(*) FROM ledger_entries').fetchone()[0], 1)

    def test_e_public_closed_and_backend_not_general_public_identity(self):
        for path in ('/api/me', '/api/me/account', '/api/auth/login'):
            response = self.client.get(path, headers=self.auth(self.token))
            self.assertEqual(response.status_code, 403, response.text)
            self.assertEqual(response.json()['detail']['code'], 'PUBLIC_ACCOUNTS_CLOSED')
        response = self.client.post('/api/videos/save', json={}, headers=self.auth(self.token))
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()['detail']['code'], 'ADMIN_OPERATION_NOT_ALLOWED')
        for path in ('/api/videos/69', '/api/knowledge/taxonomy/tree'):
            self.assertEqual(self.client.get(path).status_code, 200)
        self.assertIn(self.client.get('/api/knowledge/taxonomy/tree?include_inactive=1').status_code, (401, 403))
        self.assertEqual(self.client.get('/api/knowledge/taxonomy/tree?include_inactive=1', headers=self.auth(self.token)).status_code, 200)

    def test_f_producer_cannot_inherit_backend_or_adjust_credits(self):
        from app.services.motion_agent_auth import create_agent
        producer = create_agent('isolated-scope', 60, 1)['token']
        for extra in ({}, self.auth(self.token)):
            headers = {**extra, 'X-Motion-Agent-Token': producer}
            response = self.client.post('/api/admin/users/2/credits', json={'amount': 9}, headers=headers)
            self.assertEqual(response.status_code, 403, response.text)
        # A following request cannot inherit the previous independent context.
        self.assertEqual(self.client.get('/api/jobs').status_code, 401)
        with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
            self.assertEqual(con.execute('SELECT credits FROM users WHERE id=2').fetchone()[0], 0)

    def test_g_expired_revoked_role_and_ban_rejected(self):
        for update in ('expires_at=0', 'revoked_at=1'):
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                con.execute('UPDATE admin_sessions SET ' + update)
            self.assertEqual(self.client.get('/api/config/llm', headers=self.auth(self.token)).status_code, 401)
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                con.execute('UPDATE admin_sessions SET expires_at=?,revoked_at=NULL', (time.time() + 7200,))
        for update in ("role='user'", 'banned=1'):
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                con.execute('UPDATE users SET ' + update + ' WHERE id=1')
            self.assertEqual(self.client.get('/api/jobs', headers=self.auth(self.token)).status_code, 403)
            with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
                con.execute("UPDATE users SET role='admin',banned=0 WHERE id=1")

    def test_h_maintenance_uses_own_token_and_blocks_private_writes(self):
        good = {'X-Maintenance-Token': 'j32-maintenance-token'}
        self.assertEqual(self.client.get('/api/admin/maintenance', headers=good).status_code, 200)
        self.assertEqual(self.client.get('/api/admin/maintenance', headers=self.auth(self.token)).status_code, 401)
        self.assertEqual(self.client.get('/api/config/llm', headers=good).status_code, 401)
        self.assertEqual(self.client.get('/api/admin/maintenance', headers={'X-Maintenance-Token': 'wrong'}).status_code, 401)
        try:
            self.assertEqual(self.client.post('/api/admin/maintenance', json={'enabled': True}, headers=good).status_code, 200)
            response = self.client.post('/api/admin/users/2/credits', json={'amount': 7}, headers=self.auth(self.token))
            self.assertEqual(response.status_code, 503, response.text)
        finally:
            self.assertEqual(self.client.post('/api/admin/maintenance', json={'enabled': False}, headers=good).status_code, 200)

    def test_i_explicit_registry_matches_actual_mounted_guards(self):
        from app.services.admin_permissions import ADMIN_OPERATIONS, ADMIN_READS
        guarded = set()
        mounted = set()
        for route in base.app.routes:
            endpoint = getattr(route, 'endpoint', None)
            code = getattr(endpoint, '__code__', None)
            for method in getattr(route, 'methods', ()):
                key = (method, route.path)
                mounted.add(key)
                if code and '_require_admin' in code.co_names and route.path != '/api/knowledge/taxonomy/tree':
                    guarded.add(key)
        self.assertEqual(ADMIN_OPERATIONS, guarded)
        self.assertTrue(ADMIN_READS <= mounted)
        self.assertEqual(self.client.get('/api/admin/not-a-registered-operation', headers=self.auth(self.token)).status_code, 404)

    def test_j_private_admin_job_detail_and_public_job_visibility(self):
        with sqlite3.connect(base.TEST_ROOT / 'app.db') as con:
            base.insert_row(con, 'jobs', {'id': 'j32-private-read', 'video_id': 69, 'user_id': 2,
                                          'kind': 'synthetic', 'status': 'completed', 'progress': 100})
        path = '/api/jobs/j32-private-read'
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.auth(self.token)).status_code, 200)

    def test_k_independent_identity_does_not_call_public_core(self):
        with patch.dict('os.environ', {'BLIH_PUBLIC_ACCOUNTS_ENABLED': 'true'}):
            with patch('app.services.mature_auth.resolve_user', side_effect=AssertionError('must not call Core')):
                self.assertEqual(self.client.get('/api/jobs', headers=self.auth(self.token)).status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
