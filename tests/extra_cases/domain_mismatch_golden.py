#!/usr/bin/env python3
"""domain_mismatch 信号解析 golden。

固定三用例：
1. 明显偏离 → 应写入 admin_review_items(kind='domain_mismatch')。
2. 明显不偏离 → 不应写入。
3. 字段缺失或畸形 → 不应写入、不应抛异常。

再断言同输入两次只产生一条（幂等）。

用法（项目根目录）：
  .venv/bin/python scripts/domain_mismatch_golden.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core import database
from app.api.shared import record_domain_mismatch_review


SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_review_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  target_type TEXT NOT NULL,
  target_id INTEGER NOT NULL,
  creator_id INTEGER,
  video_id INTEGER,
  current_video_type TEXT,
  suggested_video_type TEXT,
  confidence REAL,
  title TEXT,
  reason TEXT,
  payload_json TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(kind, target_type, target_id)
);
CREATE TABLE videos (
  id INTEGER PRIMARY KEY,
  title TEXT,
  creator_id INTEGER
);
"""


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _count(db_path: str) -> int:
    with _connect(db_path) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM admin_review_items WHERE kind='domain_mismatch'"
        ).fetchone()[0]


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> None:
    db_path = os.path.join(tempfile.mkdtemp(), "domain_mismatch_golden.db")
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO videos VALUES (42, 'test', 7)")
    conn.commit()
    conn.close()

    original_db_path = database.DB_PATH
    database.DB_PATH = db_path
    try:
        # 用例 1：明显偏离
        row = record_domain_mismatch_review(
            video_id=42,
            parsed={
                "sub_category": "科普讲解·自然演化",
                "domain_mismatch": {
                    "suspect": True,
                    "suggested_type": "文化类",
                    "reason": "视频主体是中外文化差异闲聊",
                },
            },
            current_video_type="社会分析",
            title="test",
            creator_id=7,
        )
        _assert(row is not None, "明显偏离应写入复核队列")
        _assert(row["suggested_video_type"] == "文化类", "建议大类应为文化类")
        _assert(_count(db_path) == 1, "应只有 1 条复核项")

        # 幂等：同输入再写一次，仍只有一条
        row2 = record_domain_mismatch_review(
            video_id=42,
            parsed={
                "sub_category": "科普讲解·自然演化",
                "domain_mismatch": {
                    "suspect": True,
                    "suggested_type": "文化类",
                    "reason": "视频主体是中外文化差异闲聊",
                },
            },
            current_video_type="社会分析",
            title="test",
            creator_id=7,
        )
        _assert(row2 is not None, "幂等调用仍应返回复核项")
        _assert(_count(db_path) == 1, "幂等：同视频同建议只应产生 1 条复核项")

        # 用例 2：明显不偏离
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM admin_review_items")
        conn.commit()
        conn.close()
        row = record_domain_mismatch_review(
            video_id=42,
            parsed={
                "sub_category": "科普讲解·自然演化",
                "domain_mismatch": {
                    "suspect": False,
                    "suggested_type": "文化类",
                    "reason": "",
                },
            },
            current_video_type="社会分析",
            title="test",
            creator_id=7,
        )
        _assert(row is None, "明显不偏离不应写入")
        _assert(_count(db_path) == 0, "不偏离时队列为空")

        # 用例 3：字段缺失 / 畸形
        for malformed in [
            {"sub_category": "x"},  # 无 domain_mismatch
            {"sub_category": "x", "domain_mismatch": None},
            {"sub_category": "x", "domain_mismatch": {"suspect": True}},  # 缺 suggested_type
            {"sub_category": "x", "domain_mismatch": {"suspect": True, "suggested_type": "不存在"}},
            {"sub_category": "x", "domain_mismatch": "not a dict"},
            None,
            "not a dict",
        ]:
            row = record_domain_mismatch_review(
                video_id=42,
                parsed=malformed,  # type: ignore[arg-type]
                current_video_type="社会分析",
                title="test",
                creator_id=7,
            )
            _assert(row is None, f"畸形输入不应写入: {malformed}")
            _assert(_count(db_path) == 0, "畸形输入不应产生复核项")

        print("domain_mismatch golden PASS: 明显偏离/不偏离/畸形均符合预期，幂等通过")
    finally:
        database.DB_PATH = original_db_path
        try:
            os.unlink(db_path)
            os.rmdir(os.path.dirname(db_path))
        except OSError:
            pass


if __name__ == "__main__":
    import tempfile

    main()
