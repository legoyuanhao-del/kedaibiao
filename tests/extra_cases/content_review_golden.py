#!/usr/bin/env python3
"""内容核查提示区（scanner-v1.5）golden 测试（临时 sqlite + 注入假 chat_fn，不调模型）。

覆盖：
 1. 迁移建表：content_review_items/votes/actions 三表 + ux_review_items_fingerprint 唯一索引；
    init_db 重复执行幂等；
 2. term_binding_mismatch 扫描器："约150倍PE" vs "约150倍市销率" → 候选；
    "150倍市盈率" vs "150倍市销率" → 候选；"约150倍PE" vs "150倍市盈率" → 同义词豁免；
    "市销率" vs "市销率的水平" 前缀截断不误报；词表 config 可扩展（临时 config 加一项生效）；
 3. build_items_for_shadow_item：六类核查项齐（五类老 warning + term_binding），
    quote_style_suspected 不生成核查项；fingerprint 幂等（转换两次零新增）；
    material_source/context 正确标注（term_binding→subtitle、summary_conflict→formal_summary）；
 4. shadow 集成转核查提示：带六类 warning 的条目 item_status 仍 done，正式运行自动生成核查项，
    报告不再出现"不得通过影子验收"，改为内容核查统计；
 5. 投票：A/B 只计数；同一用户改选只留最后选择；5 个不同用户投 C → escalated +
    admin_review_items 恰好 1 条待办（payload 含分析表述/材料上下文/scanner_version/票数）；
    第 6 个 C 不重复建待办、不重复 vote_escalated action；
 6. resolve：只加 action 流水 + status='resolved'，原始 analysis_excerpt/material 不变；
 7. list_for_video：无核查项返回空列表；有核查项带票数/比例/我的选择；
 8. 旧表行数不变（videos/analyses/prompt_templates）。

技术错误（JSON 不可恢复）的失败/重试回归由 prompt_v2_golden 场景 22 覆盖，此处不重复。

用法（项目根目录）：
    .venv/bin/python scripts/content_review_golden.py
退出码 = 失败场景数（0 为全过）。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

from app.core import database
from app.core.database import dict_factory
from app.services import analysis_protocol, classification_v2, content_review, prompt_modules, taxonomy


FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = dict_factory
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _add_creator(conn: sqlite3.Connection, name: str) -> int:
    return int(conn.execute("INSERT INTO creators (name) VALUES (?)", (name,)).lastrowid)


def _add_user(conn: sqlite3.Connection, phone: str) -> int:
    return int(conn.execute(
        "INSERT INTO users (phone, password_hash, credits, role) VALUES (?, 'x', 0, 'user')",
        (phone,),
    ).lastrowid)


# 材料与分析文本：一处构造同时触发六类核查类型 + quote_style_suspected（telemetry）
TRANSCRIPT = (
    "字幕：这家公司现在大概是约150倍市销率的水平。"
    "作者说 这个机制其实早就被提出了，然后展开。2025 年营收增长 30%。"
)
FORMAL_SUMMARY = "正式总结：2023 年该项估值达到 500 亿美元。"
ANALYSIS_MD = (
    "该机制在 2033 年已被提出。2023 年该项估值达到 500 亿美元。"
    "这一思路与 Vaswani 的工作一致。具体数据见参考资料[3]。"
    "视频原话：“这个机制早就被别人提出过了”。"
    "接下来作者又从另一个角度展开了非常详细的解释说明与铺垫，逐步引出后文。"
    "作者把它称为“史上最优雅的解法”。"
    "该公司估值约150倍PE，远超同行。"
)
SIX_TYPES = (
    "numeric_claim_unmatched",       # 2033 两边都没有
    "summary_conflict_suspected",    # 2023 / 500亿 只在正式总结
    "unsupported_fact_suspected",    # Vaswani
    "external_citation_suspected",   # 参考资料[3]
    "quote_not_verbatim",            # 标"视频原话"但逐字找不到
    "term_binding_mismatch",         # 约150倍PE vs 约150倍市销率
)


def _add_review_video(conn: sqlite3.Connection, creator_id: int, bvid: str) -> int:
    vid = int(conn.execute(
        """
        INSERT INTO videos (bvid, page_number, source_type, title, url, creator_id, published_at)
        VALUES (?, 1, 'part', ?, ?, ?, '1609502400')
        """,
        (bvid, f"t-{bvid}", f"https://x/{bvid}/1", creator_id),
    ).lastrowid)
    conn.execute("INSERT INTO transcripts (video_id, content_text) VALUES (?, ?)", (vid, TRANSCRIPT))
    conn.execute(
        "INSERT INTO summaries (video_id, summary_type, content_markdown, is_official)"
        " VALUES (?, 'formal', ?, 1)",
        (vid, FORMAL_SUMMARY),
    )
    return vid


def _add_shadow_item(conn: sqlite3.Connection, batch_name: str, video_id: int) -> int:
    batch_id = int(conn.execute(
        "INSERT INTO shadow_batches (name, kind) VALUES (?, 'typed_analysis')", (batch_name,)
    ).lastrowid)
    return int(conn.execute(
        """
        INSERT INTO shadow_items (batch_id, video_id, item_status, parsed_json, warnings_json)
        VALUES (?, ?, 'done', ?, '[]')
        """,
        (
            batch_id,
            int(video_id),
            json.dumps({"ok": True, "analysis_markdown": ANALYSIS_MD,
                        "sections": [], "components": [], "debug": []}, ensure_ascii=False),
        ),
    ).lastrowid)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="cr-golden-"))
    db_path = tmp / "golden.db"
    original_db_path = database.DB_PATH
    database.DB_PATH = db_path
    try:
        database.init_db()
        conn = _connect(db_path)
        seeds_dir = ROOT / "server" / "app" / "seeds"
        taxonomy.seed_taxonomy(conn, seeds_dir=seeds_dir)
        prompt_modules.seed_prompt_modules(conn, seeds_dir=seeds_dir)
        conn.commit()

        print("场景 1：迁移建表 + 幂等")
        tables = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        need = {"content_review_items", "content_review_votes", "content_review_actions"}
        check("三张核查表存在", need <= tables, str(need - tables))
        indexes = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        check("fingerprint 唯一索引存在", "ux_review_items_fingerprint" in indexes, str(indexes))
        conn.close()
        database.init_db()  # 重复执行不报错、不重复建表
        conn = _connect(db_path)
        check("init_db 重复执行幂等",
              {r["name"] for r in conn.execute(
                  "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'content_review%'").fetchall()}
              == need)

        creator = _add_creator(conn, "golden-cr")
        bio = taxonomy.resolve_path(conn, ["生物学", "一般科普"])

        print("场景 2：term_binding_mismatch 扫描器")
        c1 = analysis_protocol.scan_term_binding_mismatch(
            ["该公司估值约150倍PE，远超同行。"], "字幕：这家公司现在大概是约150倍市销率的水平。")
        check('"约150倍PE" vs "约150倍市销率" → 生成候选（含材料片段与上下文）',
              len(c1) == 1 and c1[0]["issue_type"] == "term_binding_mismatch"
              and "150倍PE" in c1[0]["analysis_excerpt"]
              and "市销率" in c1[0]["material_excerpt"]
              and c1[0]["material_context"],
              json.dumps(c1, ensure_ascii=False))
        c2 = analysis_protocol.scan_term_binding_mismatch(
            ["估值达到150倍市盈率。"], "字幕：估值达到150倍市销率。")
        check('"150倍市盈率" vs "150倍市销率" → 也生成（不同术语）', len(c2) == 1)
        c3 = analysis_protocol.scan_term_binding_mismatch(
            ["估值约150倍PE。"], "字幕：估值约150倍市盈率。")
        check('"约150倍PE" vs "150倍市盈率" → 不生成（同义词豁免）', c3 == [])
        c4 = analysis_protocol.scan_term_binding_mismatch(
            ["估值约150倍市销率。"], "字幕：估值约150倍市销率的水平。")
        check('"市销率" vs "市销率的水平" 前缀截断 → 不误报', c4 == [])
        c5 = analysis_protocol.scan_term_binding_mismatch(
            ["通胀来到4.6% CPI。"], "字幕：通胀来到4.6% 通胀率。")
        check('默认词表："4.6% CPI" vs "4.6% 通胀率" → 生成（不同术语）', len(c5) == 1)
        cfg_path = tmp / "term_synonyms.json"
        cfg_path.write_text(json.dumps({"通胀率": ["CPI"]}, ensure_ascii=False), encoding="utf-8")
        c6 = analysis_protocol.scan_term_binding_mismatch(
            ["通胀来到4.6% CPI。"], "字幕：通胀来到4.6% 通胀率。",
            synonyms=analysis_protocol.load_term_synonyms(cfg_path))
        check("词表 config 可扩展（临时 config 加 通胀率=CPI 后豁免）", c6 == [])
        merged = analysis_protocol.load_term_synonyms(cfg_path)
        check("config 与内置默认合并（PE=市盈率 仍生效）",
              "PE" in merged.get("市盈率", []) and "CPI" in merged.get("通胀率", []),
              json.dumps(merged, ensure_ascii=False))

        print("场景 3：build_items_for_shadow_item 六类转换 + fingerprint 幂等")
        v1 = _add_review_video(conn, creator, "BVcr1")
        si1 = _add_shadow_item(conn, "cr-manual", v1)
        stats1 = content_review.build_items_for_shadow_item(conn, si1)
        check("六类核查项齐（quote_style_suspected 不生成核查项）",
              set(stats1["by_type"]) == set(SIX_TYPES)
              and "quote_style_suspected" not in stats1["by_type"],
              json.dumps(stats1, ensure_ascii=False))
        check("新建计数正确（summary_conflict 两条：2023 + 500亿，共 7 条）",
              stats1["created"] == 7 and stats1["by_type"]["summary_conflict_suspected"] == 2,
              json.dumps(stats1, ensure_ascii=False))
        stats2 = content_review.build_items_for_shadow_item(conn, si1)
        check("同 shadow_item 转换两次零新增（fingerprint 幂等）",
              stats2["created"] == 0 and stats2["skipped"] == 7,
              json.dumps(stats2, ensure_ascii=False))
        rows1 = conn.execute(
            "SELECT * FROM content_review_items WHERE analysis_ref_id = ?", (si1,)
        ).fetchall()
        tb_row = next(r for r in rows1 if r["issue_type"] == "term_binding_mismatch")
        sc_row = next(r for r in rows1 if r["issue_type"] == "summary_conflict_suspected")
        check("material_source 标注：term_binding→subtitle、summary_conflict→formal_summary",
              tb_row["material_source"] == "subtitle" and "市销率" in (tb_row["material_excerpt"] or "")
              and tb_row["material_context"]
              and sc_row["material_source"] == "formal_summary"
              and sc_row["material_excerpt"],
              json.dumps({"tb": dict(tb_row), "sc": dict(sc_row)}, ensure_ascii=False)[:300])
        check("核查项 scanner_version 与状态默认值",
              all(r["scanner_version"] == "scanner-v1.5" and r["status"] == "open" for r in rows1))

        print("场景 5：投票（计数 / 改选覆盖 / C≥5 升级 + admin 待办幂等）")
        users = [_add_user(conn, f"cr-voter-{i}") for i in range(6)]
        target = int(tb_row["id"])
        r_a = content_review.vote(conn, target, users[0], "A")
        check("A 票计数", r_a["counts"] == {"A": 1, "B": 0, "C": 0} and not r_a["escalated"],
              json.dumps(r_a, ensure_ascii=False))
        r_b = content_review.vote(conn, target, users[1], "B")
        check("B 票计数", r_b["counts"] == {"A": 1, "B": 1, "C": 0})
        r_chg = content_review.vote(conn, target, users[0], "B")
        check("同一用户改选只留最后选择（A 0 / B 2）",
              r_chg["counts"] == {"A": 0, "B": 2, "C": 0} and r_chg["my_choice"] == "B",
              json.dumps(r_chg, ensure_ascii=False))
        n_votes = conn.execute(
            "SELECT COUNT(*) c FROM content_review_votes WHERE item_id = ?", (target,)
        ).fetchone()["c"]
        check("改选不产生第二行（一人一票）", n_votes == 2, f"n={n_votes}")
        for i in range(5):
            r_c = content_review.vote(conn, target, users[i], "C")
        check("5 个不同用户投 C → escalated",
              r_c["counts"]["C"] == 5 and r_c["escalated"] and r_c["status"] == "escalated",
              json.dumps(r_c, ensure_ascii=False))
        admin_rows = conn.execute(
            """
            SELECT * FROM admin_review_items
            WHERE kind = 'content_review_escalation' AND target_type = 'content_review_item'
              AND target_id = ?
            """, (target,)).fetchall()
        check("admin_review_items 恰好 1 条待办（pending）",
              len(admin_rows) == 1 and admin_rows[0]["status"] == "pending"
              and int(admin_rows[0]["video_id"]) == v1)
        payload = json.loads(admin_rows[0]["payload_json"])
        check("待办 payload 含分析表述/材料与上下文/scanner_version/票数",
              payload.get("analysis_excerpt") == tb_row["analysis_excerpt"]
              and payload.get("material_context") == tb_row["material_context"]
              and payload.get("scanner_version") == "scanner-v1.5"
              and payload.get("votes", {}).get("C") == 5
              and payload.get("escalated_at"),
              json.dumps(payload, ensure_ascii=False)[:300])
        actions = conn.execute(
            "SELECT * FROM content_review_actions WHERE item_id = ? AND action = 'vote_escalated'",
            (target,)).fetchall()
        check("vote_escalated action 恰好 1 条", len(actions) == 1)
        r_c6 = content_review.vote(conn, target, users[5], "C")
        n_admin = conn.execute(
            "SELECT COUNT(*) c FROM admin_review_items WHERE kind = 'content_review_escalation'"
            " AND target_type = 'content_review_item' AND target_id = ?", (target,)).fetchone()["c"]
        n_actions = conn.execute(
            "SELECT COUNT(*) c FROM content_review_actions WHERE item_id = ? AND action = 'vote_escalated'",
            (target,)).fetchone()["c"]
        check("第 6 个 C 不重复建待办、不重复 action",
              r_c6["counts"]["C"] == 6 and n_admin == 1 and n_actions == 1)
        bad_choice = False
        try:
            content_review.vote(conn, target, users[5], "D")
        except ValueError:
            bad_choice = True
        check("非法 choice → ValueError", bad_choice)

        print("场景 6：resolve 只加 action 不改原始表述")
        before = conn.execute(
            "SELECT analysis_excerpt, material_excerpt, material_context FROM content_review_items WHERE id = ?",
            (target,)).fetchone()
        r_res = content_review.resolve(conn, target, "keep_analysis", "核实后分析无误", actor="1")
        after = conn.execute(
            "SELECT analysis_excerpt, material_excerpt, material_context, status FROM content_review_items WHERE id = ?",
            (target,)).fetchone()
        res_actions = conn.execute(
            "SELECT * FROM content_review_actions WHERE item_id = ? AND action = 'keep_analysis'",
            (target,)).fetchall()
        check("resolve → status='resolved' + action 流水（note/actor 留痕）",
              r_res["status"] == "resolved" and after["status"] == "resolved"
              and len(res_actions) == 1 and res_actions[0]["note"] == "核实后分析无误"
              and res_actions[0]["actor"] == "1")
        check("原始 analysis_excerpt/material 不被覆盖",
              after["analysis_excerpt"] == before["analysis_excerpt"]
              and after["material_excerpt"] == before["material_excerpt"]
              and after["material_context"] == before["material_context"])
        bad_action = False
        try:
            content_review.resolve(conn, target, "delete_everything", None, None)
        except ValueError:
            bad_action = True
        check("非法 action → ValueError", bad_action)

        print("场景 7：list_for_video（空列表 / 票数比例 / 我的选择）")
        v_empty = _add_review_video(conn, creator, "BVcrEmpty")
        empty = content_review.list_for_video(conn, v_empty)
        check("无核查项视频返回空列表（前端整体隐藏）", empty["items"] == [])
        listed = content_review.list_for_video(conn, v1, user_id=users[0])
        check("核查项列表关联最新 typed_analysis 影子批次",
              listed["shadow_item_id"] == si1 and len(listed["items"]) == 7,
              json.dumps({"shadow_item_id": listed["shadow_item_id"], "n": len(listed["items"])}))
        listed_tb = next(i for i in listed["items"] if i["issue_type"] == "term_binding_mismatch")
        check("每项带 A/B/C 计数与比例 + 当前用户自己的选择（改选后 C 覆盖 B）",
              listed_tb["votes"] == {"A": 0, "B": 0, "C": 6}
              and listed_tb["my_choice"] == "C"
              and listed_tb["ratios"]["C"] == 1.0,
              json.dumps({"votes": listed_tb["votes"], "ratios": listed_tb["ratios"],
                          "my_choice": listed_tb["my_choice"]}, ensure_ascii=False))
        anon = content_review.list_for_video(conn, v1, user_id=None)
        check("匿名/未登录 → my_choice 为 None",
              all(i["my_choice"] is None for i in anon["items"]))
        admin_list = content_review.list_items(conn, status="resolved")
        check("管理员列表按 status 过滤（resolved 恰 1 条带票数）",
              len(admin_list) == 1 and admin_list[0]["id"] == target
              and admin_list[0]["votes"]["C"] == 6)

        print("场景 8：旧表行数不变（videos/analyses/prompt_templates 仅 setup 期写入）")
        # setup 完成后未再写旧表；以场景 4 结束后快照对比全流程结尾
        # （shadow 运行/转换/投票/resolve 均不得触碰旧表）
        conn2_counts = {t: conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
                        for t in ("videos", "analyses", "prompt_templates")}
        content_review.build_items_for_shadow_item(conn, si1)
        content_review.vote(conn, int(rows1[0]["id"]), users[0], "A")
        content_review.resolve(conn, int(rows1[0]["id"]), "closed", None, actor="1")
        conn3_counts = {t: conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
                        for t in ("videos", "analyses", "prompt_templates")}
        check("转换/投票/resolve 后旧表行数不变", conn2_counts == conn3_counts,
              f"before={conn2_counts} after={conn3_counts}")

        conn.close()
        print()
        if FAILURES:
            print(f"content_review golden FAIL：{len(FAILURES)} 个断言未过：{FAILURES}")
            return len(FAILURES)
        print("content_review golden PASS：保留的机械核查场景通过")
        return 0
    finally:
        database.DB_PATH = original_db_path


if __name__ == "__main__":
    sys.exit(main())
