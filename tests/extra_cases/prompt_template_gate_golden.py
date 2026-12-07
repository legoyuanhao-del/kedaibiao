#!/usr/bin/env python3
"""Prompt 模板待审门控 golden set。

验证 n=1 自动派生模板在 pending 阶段能被审核端看见，但不会被正式分析流程消费。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path


_CWD = Path.cwd()
if (_CWD / "app").exists() and (_CWD.parent / "data" / "app.db").exists():
    _PROJECT_ROOT = _CWD.parent
    sys.path.insert(0, str(_CWD))
else:
    _PROJECT_ROOT = _CWD
    sys.path.insert(0, str(_CWD / "server"))

from app.core import database  # noqa: E402
from app.services.library import get_prompt_template  # noqa: E402
from app.api import routes_admin  # noqa: E402
from app.api.routes_admin import concepts as routes_admin_concepts  # noqa: E402


def _insert_template(
    db_path: Path,
    *,
    template_id: str,
    video_type: str = "测试小分类",
    review_status: str = "pending",
    is_default: int = 0,
    name: str | None = None,
) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute(
            """
            INSERT INTO prompt_templates
            (id, video_type, parent_category, name, version, prompt_text, enabled, is_default, review_status)
            VALUES (?, ?, '测试大类', ?, 'golden', '测试框架', 1, ?, ?)
            """,
            (template_id, video_type, name or video_type, is_default, review_status),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    fd, raw_path = tempfile.mkstemp(prefix="prompt-template-gate-", suffix=".db")
    os.close(fd)
    db_path = Path(raw_path)
    original_db_path = database.DB_PATH
    # 拆分后端点实际查的是 concepts 子模块自己的全局绑定；替换聚合包导出
    # 不会影响它，测试必须替换真实调用点。
    original_require_admin = routes_admin_concepts._require_admin
    try:
        database.DB_PATH = db_path
        routes_admin_concepts._require_admin = lambda: None
        database.init_db()

        pending_id = "official-subcategory:golden-pending"
        _insert_template(
            db_path,
            template_id=pending_id,
            name="测试小分类（待审自动生成）",
        )

        if get_prompt_template("测试小分类") is not None:
            raise AssertionError("pending 模板不应被 get_prompt_template 消费")

        drafts = routes_admin.list_auto_sub_category_drafts()["items"]
        draft_ids = {row["id"] for row in drafts}
        if pending_id not in draft_ids:
            raise AssertionError("official-subcategory pending 模板必须进入待审列表")

        promoted = routes_admin.promote_auto_sub_category_draft(pending_id)["template"]
        if promoted["review_status"] != "approved" or promoted["is_default"] != 1:
            raise AssertionError("pending 模板转正后必须 approved + default")
        if get_prompt_template("测试小分类") is None:
            raise AssertionError("approved 模板应可被 get_prompt_template 消费")

        reject_id = "official-subcategory:golden-reject"
        _insert_template(db_path, template_id=reject_id, video_type="测试小分类2")
        rejected = routes_admin.reject_auto_sub_category_draft(reject_id)
        if rejected["deleted_id"] != reject_id:
            raise AssertionError("official-subcategory pending 模板必须可驳回删除")

        print("Prompt 模板待审门控 golden set PASS：pending 可审核、不可消费、可转正/驳回")
        return 0
    finally:
        routes_admin_concepts._require_admin = original_require_admin
        database.DB_PATH = original_db_path
        try:
            db_path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
