"""C5 插件有限授权码的正式 FastAPI + 临时业务库权限矩阵。

不替换、不 monkeypatch 业务权限判断：每一项都经过 create_app() 的真实中间件和
路由。临时目录由本脚本创建，绝不会碰项目 data/app.db。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path


def _authorization_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="biliup-c5-extension-scope-") as temp_dir:
        os.environ["BLIH_DATA_DIR"] = temp_dir
        # 本矩阵刻意不配置 Core：它验证的是插件码的本地可撤销边界，不把网页
        # Cookie 会话伪装成插件身份。/api/me 与 capture 是插件实际必要的入口。
        os.environ.pop("BLIH_SUPERTOKENS_CONNECTION_URI", None)

        from fastapi.testclient import TestClient
        from app.core.database import DB_PATH, get_db, init_db
        from app.main import create_app

        init_db()
        assert DB_PATH == Path(temp_dir) / "app.db", f"数据库未隔离：{DB_PATH}"
        tokens = {
            "read": ("blih_ext_c5-read-only", ["extension:read"], None),
            "write": ("blih_ext_c5-write-only", ["extension:write"], None),
            "both": ("blih_ext_c5-read-write", ["extension:read", "extension:write"], None),
            "expired": ("blih_ext_c5-expired", ["extension:read"], "datetime('now', '-1 second')"),
            "revoked": ("blih_ext_c5-revoked", ["extension:read"], None),
        }
        with get_db() as db:
            db.execute(
                "INSERT INTO users (email, email_verified, role, credits, username) VALUES (?, 1, 'user', 100, 'scope_fixture')",
                ("scope-matrix@example.test",),
            )
            user = db.execute("SELECT id FROM users WHERE email=?", ("scope-matrix@example.test",)).fetchone()
            assert user, "临时测试用户创建失败"
            for name, (token, scopes, expiry_expr) in tokens.items():
                expires_at = "datetime('now', '+8 hours')" if expiry_expr is None else expiry_expr
                db.execute(
                    "INSERT INTO extension_authorizations (user_id, token_hash, label, scopes_json, expires_at, revoked_at) "
                    f"VALUES (?, ?, ?, ?, {expires_at}, ?)" if name == "revoked" else
                    "INSERT INTO extension_authorizations (user_id, token_hash, label, scopes_json, expires_at) "
                    f"VALUES (?, ?, ?, ?, {expires_at})",
                    ((int(user["id"]), hashlib.sha256(token.encode()).hexdigest(), name, json.dumps(scopes), "CURRENT_TIMESTAMP")
                     if name == "revoked" else
                     (int(user["id"]), hashlib.sha256(token.encode()).hexdigest(), name, json.dumps(scopes))),
                )

        # 传入完整元数据，capture 不会请求外网；这是真实的非计费导入写路由。
        capture_payload = {
            "bvid": "BV1xx411c7mD",
            "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "page_number": 1,
            "metadata": {"title": "插件权限矩阵", "owner": {"name": "scope-test"}, "duration": 0, "total_pages": 1},
            "subtitle_text": "这是权限矩阵的本地测试字幕。",
            "subtitle_segments": [],
            "official_conclusion": {},
        }
        matrix: list[tuple[str, str, str, str, dict | None, int]] = [
            ("read 可读取账号", "read", "GET", "/api/me", None, 200),
            ("read 可读取健康", "read", "GET", "/api/health", None, 200),
            ("write 可导入字幕与官方摘要", "write", "POST", "/api/videos/capture", capture_payload, 200),
            ("read 可读取当前 BV 状态", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD/status", None, 200),
            ("read 可读取明确的 P1 状态", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD/status?p=1", None, 200),
            ("双 scope 可读取账号", "both", "GET", "/api/me", None, 200),
            ("read 不可写入", "read", "POST", "/api/videos/capture", capture_payload, 403),
            ("write 不可读取账号", "write", "GET", "/api/me", None, 403),
            ("账本不可访问", "both", "GET", "/api/me/ledger", None, 403),
            ("授权管理不可访问", "both", "GET", "/api/me/extension-authorizations", None, 403),
            ("管理员不可访问", "both", "POST", "/api/admin/maintenance", {"enabled": True}, 401),
            ("prompt 不可访问", "both", "GET", "/api/prompts", None, 403),
            ("付费分析不可访问", "both", "POST", "/api/videos/BV1xx411c7mD/analysis-chain/standardize-async", {}, 403),
            ("过期码明确 401", "expired", "GET", "/api/me", None, 401),
            ("撤销码明确 401", "revoked", "GET", "/api/me", None, 401),
            ("未知码明确 401", "unknown", "GET", "/api/videos", None, 401),
        ]

        app = create_app()
        with TestClient(app) as client:
            for label, token_name, method, path, payload, wanted in matrix:
                token = "blih_ext_c5-unknown" if token_name == "unknown" else tokens[token_name][0]
                response = client.request(method, path, headers=_authorization_header(token), json=payload)
                assert response.status_code == wanted, (
                    f"{label}: 期望 {wanted}，实际 {response.status_code}，响应 {response.text}"
                )
                print(f"PASS {label}: {method} {path} -> {response.status_code}")

        # 确认真正允许的 write 路由已留下项目业务数据，而不是只测中间件短路。
        with get_db() as db:
            saved = db.execute("SELECT imported_by FROM videos WHERE bvid=?", ("BV1xx411c7mD",)).fetchone()
            assert saved and int(saved["imported_by"]) == int(user["id"]), "capture 未按插件用户写入真实业务库"
        print("PASS 临时业务库真实写入且未触碰项目 data/app.db")


if __name__ == "__main__":
    main()
