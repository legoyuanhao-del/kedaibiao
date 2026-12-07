#!/usr/bin/env python3
"""K5 残留验收：分类判定校验失败重试 + no_fit 可疑性区分（fake LLM + 副本库）。

覆盖任务书 4 场景（零生产 LLM，chat_completion 打桩）：
  ① stage1 首次返回非法节点 → 重试返回合法节点 → 成功（且只多调一次）；
  ② stage1 两次都非法 → 失败 + 显式告警（retried_once warning + job log）；
  ③ stage2 no_fit 无 gap（no_fit_no_gap）→ 标可疑（classification_candidates
     kind='suspicious_no_fit'），不当作正常 no_fit 静默落库；
  ④ stage2 no_fit 有 gap → 二审确认后写 model_gap 提案；
  ⑤ 重判（force=True）会覆盖该视频仍 pending 的可疑 no_fit 候选。

用法（项目根目录）：
    .venv/bin/python tests/extra_cases/k5_classifier_retry_no_fit.py
退出码 = 失败场景数（0 为全过）。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

from app.core import database  # noqa: E402
from app.core.database import dict_factory  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = dict_factory
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class FakeLLM:
    """打桩 chat_completion：按脚本返回原始文本，计数调用。"""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.calls: list[tuple[str, str]] = []  # (task, output)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str, task: str, temperature: float = 0.2):
        if not self.outputs:
            raise RuntimeError("fake LLM 脚本耗尽（多调了一次？）")
        content = self.outputs.pop(0)
        self.calls.append((task, content))
        self.prompts.append(prompt)
        return content, SimpleNamespace(name="mimo", model="mimo-v2.5-pro")


def _valid_stage1(node_id: int = 61, atype: str = "science_explanation") -> str:
    return json.dumps({
        "knowledge_status": "knowledge",
        "node_id": node_id,
        "analysis_type_id": atype,
        "content_features": [],
        "confidence": 0.9,
        "reason": "视频核心符合该学科（fake）",
        "taxonomy_gap": None,
        "type_gap": None,
    }, ensure_ascii=False)


def _invalid_stage1(node_id: int | None) -> str:
    return json.dumps({
        "knowledge_status": "knowledge",
        "node_id": node_id,  # 不存在/不属于最新 published 版本
        "analysis_type_id": "science_explanation",
        "content_features": [],
        "confidence": 0.9,
        "reason": "fake 非法节点",
        "taxonomy_gap": None,
        "type_gap": None,
    }, ensure_ascii=False)


def _stage2_done(node_id: int = 79) -> str:
    return json.dumps({"chosen_node_id": node_id, "reason": "选中人工智能簇（fake）",
                       "confidence": 0.8, "gap": None}, ensure_ascii=False)


def _stage2_no_fit_no_gap() -> str:
    return json.dumps({"chosen_node_id": None, "reason": "", "confidence": 0.4, "gap": None},
                      ensure_ascii=False)


def _stage2_no_fit_with_gap() -> str:
    return json.dumps({"chosen_node_id": None, "reason": "现有簇都不合适（fake）",
                       "confidence": 0.6,
                       "gap": {"proposed_node": "机器人伦理", "reason": "现有簇装不下"}},
                      ensure_ascii=False)


def _add_fixture_video(conn: sqlite3.Connection, bvid: str, title: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO videos (bvid, page_number, title, url, source_type)
        VALUES (?, 1, ?, ?, 'part')
        """,
        (bvid, title, f"https://b23.tv/{bvid}"),
    )
    vid = int(cur.lastrowid)
    conn.execute(
        """
        INSERT INTO summaries (video_id, summary_type, model_provider, model_name, prompt_version,
                               content_markdown, is_official, origin)
        VALUES (?, 'formal', 'mimo', 'mimo-v2.5-pro', 'v1', ?, 1, 'system')
        """,
        (vid, f"# {title}\n\n这是 fake 正式标准化总结，用于分类判定场景 {bvid}。"),
    )
    return vid


def _add_job(conn: sqlite3.Connection, kind: str) -> str:
    import uuid
    job_id = f"k5-test-{uuid.uuid4().hex[:8]}"
    conn.execute(
        "INSERT INTO jobs (id, kind, status, stage, stage_label, progress) VALUES (?, ?, 'running', 'k5', 'K5 测试', 0)",
        (job_id, kind),
    )
    conn.commit()
    conn.close()
    return job_id


def main() -> int:
    import shutil
    import tempfile
    from app.services import prompt_modules, taxonomy

    src = ROOT / "data" / "k5-prod-copy" / "app.db"
    tmp = Path(tempfile.mkdtemp(prefix="k5-"))
    db_path = tmp / "k5.db"
    original = database.DB_PATH
    database.DB_PATH = db_path
    if src.exists():
        shutil.copy(src, db_path)
        print(f"使用指定副本库：{src}")
    else:
        # 副本库是可选的生产快照，不能让它缺失时把整套机械回归变成“未验”。
        # 这里造的是完整空白 schema + 当前 taxonomy 种子；所有视频和模型响应仍由脚本
        # 自己的夹具/假 LLM 提供，绝不读取生产数据。
        database.init_db()
        seed_conn = _connect(db_path)
        taxonomy.seed_taxonomy(seed_conn, seeds_dir=ROOT / "server" / "app" / "seeds")
        prompt_modules.seed_prompt_modules(seed_conn, seeds_dir=ROOT / "server" / "app" / "seeds")
        seed_conn.commit()
        seed_conn.close()
        print("未提供 data/k5-prod-copy/app.db：使用当前种子构建隔离夹具库")

    from app.api import routes_analysis as RA
    # 兼容主库拆分：routes_analysis 已由单文件拆成包，判定执行在 routes_analysis.analysis 子模块。
    # （单文件旧结构时不存在子模块，退化为包自身）
    try:
        from app.api.routes_analysis import analysis as K5_MOD
    except ImportError:
        K5_MOD = RA

    conn = _connect(db_path)
    # 夹具：4 个视频 + 1 个重判覆盖视频
    v1 = _add_fixture_video(conn, "BVK50001A", "场景1重试成功")
    v2 = _add_fixture_video(conn, "BVK50002A", "场景2两次失败")
    v3 = _add_fixture_video(conn, "BVK50003A", "场景3可疑no_fit")
    v4 = _add_fixture_video(conn, "BVK50004A", "场景4正常no_fit")
    v5 = _add_fixture_video(conn, "BVK50005A", "场景5重判覆盖")
    conn.commit()

    # 场景⑤ 前置：预置一条 pending suspicious_no_fit 候选
    conn.execute(
        """
        INSERT INTO classification_candidates (video_id, kind, payload_json, status)
        VALUES (?, 'suspicious_no_fit', ?, 'pending')
        """,
        (v5, json.dumps({"signal": "no_fit_no_gap", "reason": "旧可疑"})),
    )
    conn.commit()
    conn.close()  # 夹具落盘后立即释放连接，避免遗留写锁影响后续场景

    # ---------- 场景①：stage1 非法 → 重试合法 → 成功 ----------
    print("场景①：stage1 校验失败 → 重试一次成功")
    fake = FakeLLM([_invalid_stage1(None), _valid_stage1(), _stage2_done()])
    _orig_chat = K5_MOD.chat_completion
    K5_MOD.chat_completion = fake
    try:
        res = asyncio.run(RA._maybe_classify_v2(v1, job_id=None))
    finally:
        K5_MOD.chat_completion = _orig_chat
    check("① 重试后成功（status=done, knowledge）",
          res.get("status") == "done" and res.get("knowledge_status") == "knowledge", str(res.get("status")))
    check("① 落点为簇 79（人工智能）", res.get("path_text") and "人工智能" in str(res["path_text"]), str(res.get("path_text")))
    check("① 恰好调用 3 次（stage1×2 重试 + stage2×1）", len(fake.calls) == 3, f"calls={len(fake.calls)}")
    check("① 校验重试携带空 node_id 的具体错误和原候选表",
          fake.prompts[1].startswith(fake.prompts[0]) and
          "node_id 非法：None" in fake.prompts[1][len(fake.prompts[0]):] and
          "从原候选" in fake.prompts[1][len(fake.prompts[0]):])
    check("① 带 retried_once 告警标记", "retried_once" in (res.get("warnings") or []), str(res.get("warnings")))

    # ---------- 场景②：两次都非法 → 失败 + 告警 ----------
    print("场景②：stage1 两次都非法 → 失败 + 显式告警")
    fake = FakeLLM([_invalid_stage1(999), _invalid_stage1(888)])
    K5_MOD.chat_completion = fake
    job_id2 = _add_job(_connect(db_path), "k5-sc2")
    try:
        res = asyncio.run(RA._maybe_classify_v2(v2, job_id=job_id2))
    finally:
        K5_MOD.chat_completion = _orig_chat
    check("② 状态为 failed", res.get("status") == "failed", str(res.get("status")))
    check("② 错误说明校验失败（节点非法）", "node_id" in str(res.get("error") or ""), str(res.get("error"))[:80])
    check("② 带 retried_once + 重试后仍失败警告",
          "retried_once" in (res.get("warnings") or []) and res.get("error"), str(res.get("warnings")))
    conn = _connect(db_path)
    logs = json.loads((conn.execute("SELECT logs_json FROM jobs WHERE id=?", (job_id2,)).fetchone() or {"logs_json": "[]"})["logs_json"] or "[]")
    check("② 告警日志含「重试后仍校验失败」", any("重试后仍校验失败" in str(x) for x in logs), str(logs)[:200])
    check("② 未写入分类（原样未分类）", conn.execute("SELECT COUNT(*) AS c FROM video_classifications WHERE video_id=?", (v2,)).fetchone()["c"] == 0)
    conn.close()

    # ---------- 场景③：stage2 no_fit 无 gap → 标可疑 ----------
    print("场景③：stage2 no_fit 无 gap → 可疑候选，不当正常 no_fit")
    fake = FakeLLM([_valid_stage1(), _stage2_no_fit_no_gap(), _stage2_no_fit_no_gap()])
    K5_MOD.chat_completion = fake
    try:
        with patch.object(K5_MOD.llm, "classification_second_opinion", return_value=None):
            res = asyncio.run(RA._maybe_classify_v2(v3, job_id=None))
    finally:
        K5_MOD.chat_completion = _orig_chat
    check("③ 二审未配置：保留一级待细分",
          res.get("status") == "pending" and res.get("classification_id"), str(res.get("path_text")))
    check("③ 保留 no_fit_no_gap 信号",
          res.get("stages", {}).get("stage2", {}).get("signal") == "no_fit_no_gap", str(res.get("stages", {}).get("stage2")))
    conn = _connect(db_path)
    cand = conn.execute(
        "SELECT * FROM classification_candidates WHERE video_id=? AND kind='suspicious_no_fit'", (v3,)
    ).fetchall()
    check("③ 已写入 suspicious_no_fit 候选", len(cand) == 1, f"cand={len(cand)}")
    payload = json.loads(cand[0]["payload_json"] or "{}") if cand else {}
    check("③ 候选 signal=no_fit_no_gap 且 status=pending",
          cand and payload.get("signal") == "no_fit_no_gap" and cand[0]["status"] == "pending", str(payload))
    check("③ 未产生 model_gap 候选（它不是正常弃选）",
          conn.execute("SELECT COUNT(*) AS c FROM classification_candidates WHERE video_id=? AND kind='model_gap'", (v3,)).fetchone()["c"] == 0)
    conn.close()

    # ---------- 场景④：stage2 no_fit 有 gap → 正常 ----------
    print("场景④：stage2 no_fit 有 gap → 正常弃选，不标可疑")
    fake = FakeLLM([_valid_stage1(), _stage2_no_fit_with_gap()])
    K5_MOD.chat_completion = fake
    second = json.dumps({
        "decision": "propose_new", "proposed_depth": 2, "proposed_parent_node_id": 61,
        "proposed_node": "测试新分类", "definition": "收录同一类重复出现的子领域。",
        "reason": "现有类覆盖不足，样本有可重复收录的范围。", "best_existing_coverage": 20,
    })
    try:
        with patch.object(K5_MOD.llm, "classification_second_opinion",
                          return_value=(second, SimpleNamespace(name="deepseek", model="deepseek-v4-pro"))):
            res = asyncio.run(RA._maybe_classify_v2(v4, job_id=None))
    finally:
        K5_MOD.chat_completion = _orig_chat
    check("④ 二审确认提案后落一级待细分",
          res.get("status") == "pending" and res.get("stages", {}).get("stage2", {}).get("signal") == "no_fit", str(res.get("stages")))
    check("④ 只调 2 次（不重试正常 no_fit）", len(fake.calls) == 2, f"calls={len(fake.calls)}")
    conn = _connect(db_path)
    susp = conn.execute("SELECT COUNT(*) AS c FROM classification_candidates WHERE video_id=? AND kind='suspicious_no_fit'", (v4,)).fetchone()["c"]
    gap = conn.execute("SELECT COUNT(*) AS c FROM classification_candidates WHERE video_id=? AND kind='model_gap'", (v4,)).fetchone()["c"]
    check("④ 无 suspicious 候选、有 model_gap 提案", susp == 0 and gap == 1, f"suspicious={susp} model_gap={gap}")
    conn.close()

    # ---------- 场景⑤：重判覆盖 pending 可疑候选 ----------
    print("场景⑤：force 重判覆盖该视频 pending 可疑 no_fit 候选")
    fake = FakeLLM([_valid_stage1(), _stage2_done()])
    K5_MOD.chat_completion = fake
    try:
        res = asyncio.run(RA._maybe_classify_v2(v5, job_id=None, force=True))
    finally:
        K5_MOD.chat_completion = _orig_chat
    check("⑤ force 重判成功", res.get("status") == "done", str(res.get("status")))
    conn = _connect(db_path)
    cand5 = conn.execute(
        "SELECT * FROM classification_candidates WHERE video_id=? AND kind='suspicious_no_fit'", (v5,)
    ).fetchall()
    check("⑤ 旧可疑候选被重判覆盖（status=rejected）",
          cand5 and all(str(c["status"]) == "rejected" for c in cand5), str([(c["id"], c["status"]) for c in cand5]))
    conn.close()

    # ---------- 收尾 ----------
    database.DB_PATH = original
    print()
    if FAILURES:
        print(f"失败 {len(FAILURES)} 项：")
        for f in FAILURES:
            print("  -", f)
    else:
        print("ALL PASS（K5 残留：校验失败重试 + no_fit 可疑性区分）")
    return len(FAILURES)


if __name__ == "__main__":
    sys.exit(main())
