#!/usr/bin/env python3
"""C1/D3 商店后端收口：插件 allowlist 一键校验。

验证三层，全部在本机临时目录完成，不连 VPS、不碰项目 data/app.db：

1. 静态函数层：``_extension_scope_for_request`` 对路径/方法的允许与拒绝集合。
2. 中间件层：真实 ``create_app()`` + 临时业务库，Bearer 插件码打到模型/账本/
   管理员/授权/prompt/付费分析必须 403；过期/撤销/未知码必须 401。
3. 写路径：``extension:write`` 只允许 ``POST /api/videos/capture``，并真实落库。

用法：
    PYTHONPATH=server python3 tests/extra_cases/c1_extension_scope_check.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path


def authorization(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def check_static_scope() -> None:
    """直接测 allowlist 函数，不经过 HTTP。"""
    from app.api.shared import _extension_scope_for_request as scope_for

    allowed = [
        ("GET", "/api/me", "extension:read"),
        ("GET", "/api/health", "extension:read"),
        ("GET", "/api/bilibili/subtitle", "extension:read"),
        ("GET", "/api/bilibili/conclusion", "extension:read"),
        ("GET", "/api/videos/parts-status", "extension:read"),
        ("GET", "/api/creators", "extension:read"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD", "extension:read"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/status", "extension:read"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/detail", "extension:read"),
        ("POST", "/api/videos/capture", "extension:write"),
    ]
    for method, path, wanted in allowed:
        got = scope_for(method, path)
        assert got == wanted, f"allowlist 应允许 {method} {path} -> {wanted}，实际 {got}"
        print(f"[PASS] 静态允许 {method} {path} -> {got}")

    denied = [
        ("GET", "/api/me/ledger"),
        ("GET", "/api/me/extension-authorizations"),
        ("POST", "/api/me/extension-authorizations"),
        ("DELETE", "/api/me/extension-authorizations"),
        ("GET", "/api/me/analyses"),
        ("GET", "/api/me/jobs"),
        ("GET", "/api/me/skeletons"),
        ("GET", "/api/videos"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/model-summary"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/status/../model-summary"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/../../me/ledger"),
        ("GET", "/api/videos/by-bvid/BV1xx411c7mD/status/extra"),
        ("GET", "/api/videos/by-bvid/"),
        ("GET", "/api/admin/maintenance"),
        ("POST", "/api/admin/maintenance"),
        ("POST", "/api/admin/credits/adjust"),
        ("GET", "/api/prompts"),
        ("POST", "/api/videos/summary"),
        ("POST", "/api/videos/BV1xx411c7mD/analysis-chain/standardize-async"),
        ("POST", "/api/videos/BV1xx411c7mD/analysis-chain/typed-async"),
        ("POST", "/api/videos/BV1xx411c7mD/paragraph-summary"),
        ("POST", "/api/videos/BV1xx411c7mD/run-custom-analysis"),
        ("POST", "/api/videos/BV1xx411c7mD/reanalyze-async"),
        ("POST", "/api/videos/by-bvid/BV1xx411c7mD/byok-analysis"),
        ("POST", "/api/videos/by-bvid/BV1xx411c7mD/byok-typed-analysis"),
        ("POST", "/api/comparisons"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/me"),
        ("PUT", "/api/me/nickname"),
        ("HEAD", "/api/me"),
        ("GET", "/API/me"),
        ("GET", "/api/me/"),
    ]
    for method, path in denied:
        got = scope_for(method, path)
        assert got is None, f"allowlist 必须拒绝 {method} {path}，实际返回 {got}"
        print(f"[PASS] 静态拒绝 {method} {path}")


def check_http_matrix() -> None:
    """真实 FastAPI 中间件 + 临时业务库。"""
    from fastapi.testclient import TestClient
    from app.core.database import DB_PATH, get_db, init_db
    from app.main import create_app

    init_db()
    assert DB_PATH == Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "data/app.db", f"数据库未隔离到临时目录：{DB_PATH}"

    tokens = {
        "read": ("blih_ext_c1-d3-read", ["extension:read"], None, None),
        "write": ("blih_ext_c1-d3-write", ["extension:write"], None, None),
        "both": ("blih_ext_c1-d3-both", ["extension:read", "extension:write"], None, None),
        "expired": ("blih_ext_c1-d3-expired", ["extension:read"], "datetime('now', '-1 second')", None),
        "revoked": ("blih_ext_c1-d3-revoked", ["extension:read"], None, "CURRENT_TIMESTAMP"),
        "poisoned": ("blih_ext_c1-d3-poisoned", ["extension:read", "admin", "model:run", "ledger:write"], None, None),
    }
    with get_db() as db:
        db.execute(
            "INSERT INTO users (email, email_verified, role, credits, username) VALUES (?, 1, 'user', 100, 'scope_fixture')",
            ("c1-d3-scope@example.test",),
        )
        user = db.execute("SELECT id FROM users WHERE email=?", ("c1-d3-scope@example.test",)).fetchone()
        assert user, "临时测试用户创建失败"
        for name, (token, scopes, expiry_expr, revoked_expr) in tokens.items():
            expires_at = expiry_expr or "datetime('now', '+8 hours')"
            if revoked_expr:
                db.execute(
                    "INSERT INTO extension_authorizations "
                    "(user_id, token_hash, label, scopes_json, expires_at, revoked_at) "
                    f"VALUES (?, ?, ?, ?, {expires_at}, {revoked_expr})",
                    (int(user["id"]), hashlib.sha256(token.encode()).hexdigest(), name, json.dumps(scopes)),
                )
            else:
                db.execute(
                    "INSERT INTO extension_authorizations "
                    "(user_id, token_hash, label, scopes_json, expires_at) "
                    f"VALUES (?, ?, ?, ?, {expires_at})",
                    (int(user["id"]), hashlib.sha256(token.encode()).hexdigest(), name, json.dumps(scopes)),
                )

    capture_payload = {
        "bvid": "BV1xx411c7mD",
        "url": "https://www.bilibili.com/video/BV1xx411c7mD",
        "page_number": 1,
        "metadata": {"title": "D3 权限矩阵", "owner": {"name": "d3-scope"}, "duration": 0, "total_pages": 1},
        "subtitle_text": "D3 商店后端收口校验字幕。",
        "subtitle_segments": [],
        "official_conclusion": {},
    }
    summary_only = {
        **capture_payload,
        "subtitle_text": "",
        "official_conclusion": {"has_conclusion": True, "summary": "隔离样本已有 P1 字幕后补官方概要。"},
    }
    unknown_summary_only = {
        **summary_only,
        "bvid": "BV0000000001",
        "url": "https://www.bilibili.com/video/BV0000000001?p=1",
    }
    # 结构维度：允许读 / 允许写 / 拒写读反置 / 账本 / 授权 / 管理员 / prompt /
    # 模型正文 / 付费链 / 路径穿越 / 过期 / 撤销 / 未知 / 脏 scopes / 双 scope。
    matrix: list[tuple[str, str, str, str, dict | None, int]] = [
        ("read 读账号", "read", "GET", "/api/me", None, 200),
        ("read 读健康", "read", "GET", "/api/health", None, 200),
        # 先 capture 落库，再读 status/detail；顺序反了会得到业务 404，不是权限问题。
        ("write 导入字幕", "write", "POST", "/api/videos/capture", capture_payload, 200),
        ("read 读 BV status", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD/status", None, 200),
        ("read 读精确 P1 详情", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD/detail?p=1", None, 200),
        ("read 读不存在的 P2", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD/status?p=2", None, 404),
        ("read 读 BV 详情", "read", "GET", "/api/videos/by-bvid/BV1xx411c7mD", None, 200),
        ("read 按 P 读取字幕状态", "read", "GET", "/api/videos/parts-status?bvid=BV1xx411c7mD&p=1", None, 200),
        ("write 有原文时可只补概要", "write", "POST", "/api/videos/capture", summary_only, 200),
        ("write 无原文时不能用概要新建", "write", "POST", "/api/videos/capture", unknown_summary_only, 400),
        ("双 scope 读账号", "both", "GET", "/api/me", None, 200),
        ("read 不可写", "read", "POST", "/api/videos/capture", capture_payload, 403),
        ("write 不可读账号", "write", "GET", "/api/me", None, 403),
        ("账本拒绝", "both", "GET", "/api/me/ledger", None, 403),
        ("授权创建拒绝", "both", "POST", "/api/me/extension-authorizations", {}, 403),
        ("授权撤销拒绝", "both", "DELETE", "/api/me/extension-authorizations", None, 403),
        ("管理员维护拒绝", "both", "POST", "/api/admin/maintenance", {"enabled": True}, 401),
        ("管理员改积分拒绝", "both", "POST", "/api/admin/credits/adjust", {"user_id": 1, "amount": 1, "billing_key": "x", "note": "x"}, 403),
        ("prompt 拒绝", "both", "GET", "/api/prompts", None, 403),
        ("模型正文 model-summary 拒绝", "both", "GET", "/api/videos/by-bvid/BV1xx411c7mD/model-summary", None, 403),
        ("付费标准链拒绝", "both", "POST", "/api/videos/BV1xx411c7mD/analysis-chain/standardize-async", {}, 403),
        ("段落总结拒绝", "both", "POST", "/api/videos/BV1xx411c7mD/paragraph-summary", {}, 403),
        ("路径穿越 status/../model-summary", "both", "GET", "/api/videos/by-bvid/BV1xx411c7mD/status/../model-summary", None, 403),
        ("过期码 401", "expired", "GET", "/api/me", None, 401),
        ("撤销码 401", "revoked", "GET", "/api/me", None, 401),
        ("未知码 401", "unknown", "GET", "/api/me", None, 401),
        # 授权存储若混入未知 scope，现行合同明确撤销对整个码的信任。
        ("脏 scopes 整个码拒绝", "poisoned", "GET", "/api/me", None, 401),
        ("脏 scopes 不能写", "poisoned", "POST", "/api/videos/capture", capture_payload, 401),
        ("脏 scopes 碰不到管理员", "poisoned", "POST", "/api/admin/maintenance", {"enabled": True}, 401),
    ]

    app = create_app()
    with TestClient(app) as client:
        for label, token_name, method, path, payload, wanted in matrix:
            token = "blih_ext_c1-d3-unknown" if token_name == "unknown" else tokens[token_name][0]
            response = client.request(method, path, headers=authorization(token), json=payload)
            assert response.status_code == wanted, (
                f"{label}: 期望 {wanted}，实际 {response.status_code}，响应 {response.text}"
            )
            print(f"[PASS] HTTP {label}: {method} {path} -> {response.status_code}")

    with get_db() as db:
        saved = db.execute("SELECT imported_by FROM videos WHERE bvid=?", ("BV1xx411c7mD",)).fetchone()
        assert saved and int(saved["imported_by"]) == int(user["id"]), "capture 未按插件用户写入临时业务库"
        record = db.execute(
            "SELECT v.id, t.content_text FROM videos v JOIN transcripts t ON t.video_id=v.id WHERE v.bvid=? AND v.page_number=1",
            (capture_payload["bvid"],),
        ).fetchone()
        assert record and record["content_text"] == capture_payload["subtitle_text"]
        assert db.execute(
            "SELECT COUNT(*) AS n FROM summaries WHERE video_id=? AND summary_type='quick' AND model_provider='bilibili-official'",
            (record["id"],),
        ).fetchone()["n"] == 1
        assert db.execute("SELECT 1 FROM videos WHERE bvid=?", (unknown_summary_only["bvid"],)).fetchone() is None
    print("[PASS] capture 已写入临时业务库，未触碰项目 data/app.db")


def main() -> None:
    if "BLIH_DATA_DIR" not in os.environ:
        print("请通过临时 BLIH_DATA_DIR 运行，例如：", file=sys.stderr)
        print('  export BLIH_DATA_DIR="$(mktemp -d /tmp/c1-d3-scope-XXXXXX)"', file=sys.stderr)
        raise SystemExit(2)
    check_static_scope()
    check_http_matrix()
    print("C1/D3 插件 allowlist 校验：全部通过")


if __name__ == "__main__":
    main()
