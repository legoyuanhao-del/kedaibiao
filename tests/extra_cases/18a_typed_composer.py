#!/usr/bin/env python3
"""18A 补充：K8 转正视频进入类型化分析组合器时的「最细分类原则」隔离实证。

证明（不调 LLM，纯组合层）：
1. L1（待细分）/ L2 / L3 三种落点都能组合写作 pass——不压回二级、不强制叶节点、
   三级没有独立镜头不阻断；
2. 组合器用的是该视频当前分类的 node_id（composition 快照逐条对拍）；
3. 现役专题始终用一级学科；旧组合仍沿祖先链合并：L2 覆盖 L1 同 key、追加新 key，
   L3 无镜头时回溯 L1/L2；
4. 未转正的多P原料仍被门禁挡死（_merge_gate_check 409），进不了组合器。

用法：python3 tests/extra_cases/18a_typed_composer.py   （自建隔离库，不碰任何真实数据）
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))

from app.core import database  # noqa: E402

FIXTURE_DB = Path(tempfile.mkdtemp(prefix="k8a-composer-")) / "fixture.db"
database.DB_PATH = FIXTURE_DB
database.init_db()

from app.api.shared import _merge_gate_check, _raw_material_reason  # noqa: E402
from app.services import classification_v2, prompt_composer, prompt_modules, subject_writing  # noqa: E402
from fastapi import HTTPException  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def main() -> int:
    db = sqlite3.connect(FIXTURE_DB)
    from app.core.database import dict_factory
    db.row_factory = dict_factory
    db.execute("PRAGMA foreign_keys = ON")

    # ---- taxonomy：L1（带镜头）> L2（带镜头）> L3（无独立镜头）
    db.execute("INSERT INTO taxonomy_versions (version, status) VALUES ('v-test', 'published')")
    vid = int(db.execute("SELECT id FROM taxonomy_versions WHERE version='v-test'").fetchone()["id"])
    db.execute("INSERT INTO taxonomy_nodes (version_id, node_key, name, slug, parent_id, depth) VALUES (?,?,?,?,NULL,1)",
               (vid, "n1", "测试物理学科", "physics"))
    n1 = int(db.execute("SELECT id FROM taxonomy_nodes WHERE node_key='n1'").fetchone()["id"])
    db.execute("INSERT INTO taxonomy_nodes (version_id, node_key, name, slug, parent_id, depth) VALUES (?,?,?,?,?,2)",
               (vid, "n2", "测试簇", "n2", n1))
    n2 = int(db.execute("SELECT id FROM taxonomy_nodes WHERE node_key='n2'").fetchone()["id"])
    db.execute("INSERT INTO taxonomy_nodes (version_id, node_key, name, slug, parent_id, depth) VALUES (?,?,?,?,?,3)",
               (vid, "n3", "测试三级细分", "n3", n2))
    n3 = int(db.execute("SELECT id FROM taxonomy_nodes WHERE node_key='n3'").fetchone()["id"])

    db.execute("INSERT INTO analysis_types (type_id, name_zh, version) VALUES ('test_type', '测试类型', 'v1')")
    db.execute("INSERT INTO prompt_modules (layer, module_key, version, content, status) VALUES ('quality_rule','global',1,'质量规则文本','published')")
    skeleton = {"type_id": "test_type", "name_zh": "测试类型", "writing_mindset": ["观察点A"], "sections": []}
    db.execute("INSERT INTO prompt_modules (layer, module_key, version, content, status) VALUES ('type_skeleton','test_type',1,?,'published')",
               (json.dumps(skeleton, ensure_ascii=False),))
    db.execute("INSERT INTO prompt_modules (layer, module_key, version, content, status) VALUES ('component_protocol','global',1,'旧组件协议','published')")
    lens_n1 = {"objects": [{"key": "o1", "text": "L1对象"}], "boundaries": [{"key": "b1", "text": "L1边界"}]}
    lens_n2 = {"objects": [{"key": "o1", "text": "L2对象覆盖"}, {"key": "o2", "text": "L2新增"}],
               "evidence": [{"key": "e1", "text": "L2证据"}]}
    db.execute("INSERT INTO prompt_modules (layer, module_key, version, content, status) VALUES ('domain_lens','n1',1,?,'published')",
               (json.dumps(lens_n1, ensure_ascii=False),))
    db.execute("INSERT INTO prompt_modules (layer, module_key, version, content, status) VALUES ('domain_lens','n2',1,?,'published')",
               (json.dumps(lens_n2, ensure_ascii=False),))
    # 注意：n3  deliberately 没有独立镜头——三级无镜头必须不阻断、回溯祖先

    # ---- 视频：三个「K8 转正」（多P 已 decline 为 standalone）+ 一个未转正原料
    db.execute("INSERT INTO creators (mid, name) VALUES ('900009', '测试作者')")
    cid = int(db.execute("SELECT id FROM creators WHERE mid='900009'").fetchone()["id"])
    db.execute("INSERT INTO users (phone, role) VALUES ('a-importer', 'user')")
    uid = int(db.execute("SELECT id FROM users WHERE phone='a-importer'").fetchone()["id"])

    def add_part(bvid: str, page: int) -> int:
        cur = db.execute(
            """INSERT INTO videos (bvid, page_number, source_type, title, url, creator_id, duration, published_at, imported_by)
               VALUES (?,?,'part',?,?,?,600,'1780000000',?)""",
            (bvid, page, f"{bvid} 标题", f"https://www.bilibili.com/video/{bvid}?p={page}", cid, uid),
        )
        v = int(cur.lastrowid)
        db.execute("INSERT INTO transcripts (video_id, source, language, content_text, segments_json) VALUES (?,?,?,?,?)",
                   (v, "fixture", "zh-CN", f"{bvid} P{page} 字幕全文", "[]"))
        return v

    # K8 转正路径：多P → decline → 各分P standalone（与生产语义同一入口）
    def promote_multi_p(bvid: str, pages: int) -> list[int]:
        vids = [add_part(bvid, p) for p in range(1, pages + 1)]
        db.execute("INSERT INTO bv_merge_state (bvid, decision, decided_by) VALUES (?, 'declined', ?)", (bvid, uid))
        for p in range(1, pages + 1):
            db.execute("INSERT INTO video_part_dispositions (bvid, page_number, disposition, decided_by) VALUES (?,?,'standalone',?)",
                       (bvid, p, uid))
        return vids

    v_l1 = promote_multi_p("BV1pl1111111", 2)[0]
    v_l2 = promote_multi_p("BV1pl2222222", 2)[0]
    v_l3 = promote_multi_p("BV1pl3333333", 2)[0]
    raw_p1 = add_part("BV1pl4444444", 1)  # 未决定原料（还有个 P2 兄弟）
    add_part("BV1pl4444444", 2)

    # 当前生效分类：三个转正视频分别落 L1/L2/L3（分类本身不强制叶节点，set_classification 直接落）
    c_l1 = classification_v2.set_classification(db, v_l1, "knowledge", n1, "test_type", source="manual_correction", reason="落 L1 待细分")
    c_l2 = classification_v2.set_classification(db, v_l2, "knowledge", n2, "test_type", source="manual_correction", reason="落 L2")
    c_l3 = classification_v2.set_classification(db, v_l3, "knowledge", n3, "test_type", source="manual_correction", reason="落 L3（无独立镜头）")
    db.commit()

    cases = [
        ("L1 待细分落点", c_l1, n1, ["n1"], ["L1对象", "L1边界"]),
        ("L2 落点", c_l2, n2, ["n1", "n2"], ["L2对象覆盖", "L2新增", "L2证据", "L1边界"]),
        ("L3 落点（无独立镜头）", c_l3, n3, ["n1", "n2"], ["L2对象覆盖", "L2新增", "L2证据", "L1边界"]),
    ]
    for name, clf_id, expect_node, legacy_chain, legacy_text in cases:
        try:
            comp = prompt_composer.compose_typed_writing(db, clf_id, save=True)
            old = prompt_composer.compose_typed_analysis(db, clf_id, save=False)
        except Exception as exc:
            check(f"{name}：组合成功（不压深度/不要求叶子/不缺镜头不阻断）", False, f"{type(exc).__name__}: {exc}")
            continue
        check(f"{name}：组合成功（不压深度/不要求叶子/不缺镜头不阻断）", True)
        snap = db.execute(
            "SELECT classification_snapshot_json FROM prompt_compositions WHERE id=?",
            (comp["composition_id"],),
        ).fetchone()
        snap_node = json.loads(snap["classification_snapshot_json"])["node_id"] if snap else None
        check(f"{name}：组合器使用该视频当前 node_id={expect_node}（未压回二级）", snap_node == expect_node,
              f"snapshot node_id={snap_node}")
        chain = [m["module_key"] for m in comp["modules"] if m["layer"] == "domain_lens"]
        check(f"{name}：专题写作只取一级学科镜头", chain == ["n1"], f"participants={chain}")
        prompt = comp["final_prompt"]
        check(f"{name}：同一一级学科使用同样提示",
              all(t in prompt for t in (subject_writing.DISCIPLINE_CHECKS["physics"], "L1对象", "L1边界"))
              and not any(t in prompt for t in ("L2对象覆盖", "L2新增", "L2证据")))
        record = db.execute("SELECT * FROM video_classifications WHERE id=?", (clf_id,)).fetchone()
        base = subject_writing.writing_prompt(db, record["video_id"], record, board=None)
        expected = subject_writing.topic_prompt(base, subject_writing.contrast_examples(comp["transcript"].splitlines()))
        check(f"{name}：正式提示与共用写作输出逐字相同", prompt == expected)
        old_chain = [m["module_key"] for m in old["modules"] if m["layer"] == "domain_lens"]
        check(f"{name}：旧组合沿祖先链合并 {legacy_chain}", old_chain == legacy_chain)
        merged = prompt_modules.merge_domain_lens(db, expect_node)["merged"]
        check(f"{name}：旧镜头维持覆盖和追加规则",
              {text for category in merged.values() for text in category} == set(legacy_text))

    # ---- 未转正原料：门禁必须挡死（组合器根本轮不到被调用）
    reason = _raw_material_reason(db, raw_p1)
    check("未转正原料：_raw_material_reason 命中", reason is not None, reason or "")
    try:
        _merge_gate_check(db, raw_p1)
        check("未转正原料：_merge_gate_check 409", False, "未拦截")
    except HTTPException as exc:
        check("未转正原料：_merge_gate_check 409", exc.status_code == 409, f"status={exc.status_code}")
    # 原料上有分类也不放行：给原料 P1 落一条分类，门禁照旧（分类不是转正凭证）
    classification_v2.set_classification(db, raw_p1, "knowledge", n2, "test_type", source="mimo_classification", reason="原料上的分类")
    db.commit()
    try:
        _merge_gate_check(db, raw_p1)
        check("原料带现行分类仍被 409（分类不是转正凭证）", False, "未拦截")
    except HTTPException as exc:
        check("原料带现行分类仍被 409（分类不是转正凭证）", exc.status_code == 409, f"status={exc.status_code}")

    db.close()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
