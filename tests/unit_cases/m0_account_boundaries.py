"""M0 公开 HTTP 入口与账本回归。仅替换 Core 会话查询，不运行在线模型。"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from threading import Barrier
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))

from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import app
from app.services import credit_ledger, jobs, mature_auth
from app.services.extension_authorizations import create_authorization
from app.services.motion_agent_auth import create_agent

PRICES = json.dumps({"pricing_version": "test-1", "A": 7, "B": 11, "MOTION": 13})
NEW_PRICES = json.dumps({"pricing_version": "test-2", "A": 17, "B": 19, "MOTION": 23})
MEMBER = {"Authorization": "Bearer test-member"}


async def resolve_fixture_user(request):
    if request.headers.get("Authorization") == MEMBER["Authorization"]:
        return {"id": 1}
    return None


class AccountBoundaries(unittest.TestCase):
    def test_http_and_concurrent_ledger(self):
        with TestClient(app) as client, patch.dict(os.environ, {"BLIH_SUPERTOKENS_CONNECTION_URI": "http://test-core.invalid"}), patch.object(
            mature_auth, "resolve_user", side_effect=resolve_fixture_user
        ):
            with get_db() as db:
                db.executemany(
                    "INSERT INTO users(id,email,username,auth_user_id,email_verified,credits,role) VALUES (?,?,?,?,?,?,?)",
                    [
                        (1, "reader@example.test", "reader", "reader-core", 0, 27, "user"),
                        (2, "owner@example.test", "owner", "owner-core", 1, 0, "admin"),
                    ],
                )
                db.execute("INSERT INTO videos(id,bvid,title,url,duration) VALUES(1,'BV1AsNC6CELD','测试公开文章','https://example.test',60)")
                db.execute("INSERT INTO videos(id,bvid,title,url,page_number,imported_by) VALUES(2,'BV1AsNC6CELD','测试私有原料','https://example.test',2,2)")
                db.execute("INSERT INTO videos(id,bvid,title,url,duration) VALUES(3,'BV1xx411c7mD','分析申请用例','https://example.test',60)")
                db.execute("INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(3,'有效字幕','[]')")

            self.assertTrue(client.get("/api/auth-status").json()["public_accounts_enabled"])
            for path in ("/api/videos", "/api/knowledge/taxonomy/tree"):
                self.assertEqual(client.get(path).status_code, 200)
            for segment in ("concepts", "points", "comparisons"):
                for method in ("GET", "POST"):
                    self.assertEqual(client.request(method, f"/api/{segment}").status_code, 404)
            for suffix in ("extract-knowledge-async", "knowledge-points/extract-v2"):
                self.assertEqual(client.post(f"/api/videos/3/{suffix}").status_code, 404)
            self.assertEqual(client.get("/api/videos/2/download/md").status_code, 404)
            self.assertEqual(client.get("/legacy").status_code, 410)
            self.assertEqual(client.post("/api/auth/login", headers={"Authorization": "Bearer old-phone-token"}).status_code, 410)

            chain = "/api/videos/3/analysis-chain"
            self.assertEqual(client.post(f"{chain}/both-async").status_code, 401)
            self.assertEqual(client.post("/api/videos/3/motion-request").status_code, 401)
            self.assertEqual(client.post(f"{chain}/both-async", headers=MEMBER).status_code, 409)

            extension = {"Authorization": "Bearer " + create_authorization(2, "后台账号的有限连接码")["token"]}
            self.assertEqual(client.get("/api/me", headers=extension).json()["role"], "user")
            for method, path in (
                ("GET", "/api/admin/users"),
                ("GET", "/api/me/ledger"),
                ("POST", f"{chain}/both-async"),
                ("GET", "/api/videos/3/paragraph-summary/quote"),
                ("POST", "/api/videos/3/paragraph-summary-async"),
                ("PUT", "/api/config/llm"),
            ):
                self.assertEqual(client.request(method, path, headers=extension).status_code, 403)
            producer = {"X-Motion-Agent-Token": create_agent("隔离测试制作身份", 300, 2)["token"]}
            for method, path in (("GET", "/api/admin/motion/tasks"), ("GET", "/api/me/ledger"), ("POST", f"{chain}/both-async")):
                self.assertEqual(client.request(method, path, headers={**MEMBER, **producer}).status_code, 403)

            bonus_results = self.concurrent(
                lambda: mature_auth.grant_signup_bonus_for_verified_user(auth_user_id="reader-core")
            )
            self.assertEqual(sorted(result["reused"] for result in bonus_results), [False, True])
            self.assert_balance(327, pending=0)
            missing_price = client.get(f"{chain}/quote", headers=MEMBER).json()
            self.assertFalse(missing_price["configured"])
            self.assertEqual(client.post(f"{chain}/both-async", headers=MEMBER, json={"quote_key": missing_price["quote_key"]}).status_code, 409)

            with patch.dict(os.environ, {"BLIH_PHASE1_PRICES_JSON": PRICES}):
                quote = client.get(f"{chain}/quote", headers=MEMBER).json()
                self.assertEqual(quote["required_credits"], 18)
            with patch.dict(os.environ, {"BLIH_PHASE1_PRICES_JSON": NEW_PRICES}):
                self.assertEqual(client.post(f"{chain}/both-async", headers=MEMBER, json={"quote_key": quote["quote_key"]}).status_code, 409)
            with get_db() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM jobs").fetchone())
            with patch.dict(os.environ, {"BLIH_PHASE1_PRICES_JSON": PRICES}):
                requests = self.concurrent(
                    lambda: client.post(f"{chain}/both-async", headers=MEMBER, json={"quote_key": quote["quote_key"]})
                )
            self.assertTrue(all(response.status_code == 200 for response in requests), [response.text for response in requests])
            job_ids = {response.json()["job_id"] for response in requests}
            self.assertEqual(len(job_ids), 1)
            job_id = job_ids.pop()
            self.assertEqual(client.get(f"/api/jobs/{job_id}").status_code, 404)
            self.assertEqual(client.get(f"/api/jobs/{job_id}", headers=MEMBER).status_code, 200)
            self.assert_balance(309, pending=18)
            with patch.dict(os.environ, {"BLIH_PHASE1_PRICES_JSON": NEW_PRICES}):
                def reserve_again():
                    with get_db() as db:
                        return credit_ledger.reserve_hold(
                            db, user_id=1, job_id=job_id, billing_key=f"{job_id}:A", segment="A", duration_seconds=60
                        )
                self.assertEqual(reserve_again()["reserved_amount"], 7)
                with get_db() as db:
                    settled = credit_ledger.settle_hold(db, billing_key=f"{job_id}:A")
                    again = credit_ledger.settle_hold(db, billing_key=f"{job_id}:A")
                self.assertEqual(settled["settled_amount"], 7)
                self.assertTrue(again["reused"])
                self.concurrent(lambda: jobs._release_job_billing(job_id, "隔离测试失败回调"))
            self.assert_balance(320, pending=0)
            ledger = client.get("/api/me/ledger", headers=MEMBER).json()
            self.assertEqual(ledger["balance"], 320)
            self.assertEqual(ledger["balance"], ledger["reconciliation"]["ledger_total"])
            with get_db() as db:
                self.assertEqual(db.execute(
                    "SELECT COUNT(*) AS n FROM ledger_entries WHERE billing_key=? AND entry_type='release'", (f"{job_id}:B",)
                ).fetchone()["n"], 1)

    def concurrent(self, action):
        ready = Barrier(2, timeout=15)

        def synchronized():
            ready.wait()
            return action()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(synchronized) for _ in range(2)]
            return [future.result(timeout=30) for future in futures]

    def assert_balance(self, balance, pending):
        with get_db() as db:
            result = credit_ledger.reconcile_user(db, 1)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["available_credits"], balance)
        self.assertEqual(result["pending_holds"], pending)


if __name__ == "__main__":
    unittest.main()
