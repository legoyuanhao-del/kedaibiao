#!/usr/bin/env python3
"""只供 VPS 本机控制台使用的管理员可信设备恢复工具。

它不读取浏览器 IP、不连接远端数据库；操作者必须把 VPS 上的 app.db 明确传入，
并输入双重确认词。运行前先备份数据库，运行后会留下 account_audit 记录。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--owner-user-id", type=int, required=True)
    parser.add_argument("--source", required=True, help="反代验证后的稳定私网/固定公网来源标识")
    parser.add_argument("--source-kind", choices=("stable-private-ip", "fixed-public-ip"), required=True)
    parser.add_argument("--confirm-local-vps", action="store_true")
    args = parser.parse_args()
    if not args.confirm_local_vps:
        raise SystemExit("拒绝执行：必须显式传 --confirm-local-vps；此工具仅限 VPS 本机控制台")
    if not args.db.is_file():
        raise SystemExit("拒绝执行：--db 必须是已存在的单个 app.db 文件")
    with sqlite3.connect(args.db) as db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute("SELECT id, role FROM users WHERE id=?", (args.owner_user_id,)).fetchone()
        if not owner or owner[1] != "admin":
            raise SystemExit("拒绝执行：目标不是唯一管理员")
        db.execute("UPDATE admin_trusted_sources SET active=0, revoked_at=CURRENT_TIMESTAMP WHERE owner_user_id=? AND active=1", (args.owner_user_id,))
        db.execute("INSERT OR REPLACE INTO admin_trusted_sources (source, owner_user_id, source_kind, active, note, revoked_at) VALUES (?, ?, ?, 1, 'VPS 本机恢复工具登记', NULL)", (args.source, args.owner_user_id, args.source_kind))
        db.execute("INSERT INTO account_audit (action, actor_user_id, subject_user_id, detail_json) VALUES ('recover_trusted_admin_source', ?, ?, ?)", (args.owner_user_id, args.owner_user_id, json.dumps({'source': args.source, 'source_kind': args.source_kind}, ensure_ascii=False)))
        db.commit()
    print("恢复完成：旧来源已撤销，新来源已登记；请从该设备经私有反代重新登录验证。")


if __name__ == '__main__':
    main()
