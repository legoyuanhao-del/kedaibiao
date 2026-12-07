"""骨架「说不」第 1 步（最重要）实跑验证：生产判定路径 _maybe_classify_v2 把 type_gap 存成观察记录。

构造一条 stage1 返回非 null type_gap 的判定（LLM 用 mock），跑完整两阶段判定链，
断言 type_gap_observations 里确实落了一条观察（含 video_id/缺口描述/落点 analysis_type_id/策略版本）。

独立临时 DB，不触生产 data/app.db。
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import app.core.database as dbmod

TMP = tempfile.mkdtemp(prefix="typegap_prod_")
DB_FILE = Path(TMP) / "app.db"
dbmod.DB_PATH = DB_FILE
print(f"[setup] temp db = {DB_FILE}")
dbmod.init_db()

# 播种最小可用环境
with dbmod.get_db() as db:
    db.execute(
        "INSERT INTO taxonomy_versions (id, version, status, published_at) VALUES (1, 'v1', 'published', CURRENT_TIMESTAMP)"
    )
    db.execute(
        "INSERT INTO taxonomy_nodes (id, version_id, node_key, name, slug, parent_id, depth, content_status) "
        "VALUES (100, 1, 'N001', '计算机', 'computer', NULL, 1, 'active')"
    )
    db.execute(
        "INSERT INTO analysis_types (type_id, name_zh, scope, status, version) "
        "VALUES ('practical_demo', '实操演示', 'general', 'active', 'v1')"
    )
    db.execute(
        "INSERT INTO classifier_policies (version, content, status) VALUES (9, '现网策略 v9 正文（含 type_gap 字段）', 'published')"
    )
    db.execute(
        "INSERT INTO videos (id, bvid, title, url, category) VALUES (10, 'BV-prod1', '生产路径测试视频', 'https://x/10', '科技')"
    )
    db.execute(
        "INSERT INTO summaries (video_id, summary_type, is_official, content_markdown) "
        "VALUES (10, 'formal', 1, '这是一段标准化总结文本……')"
    )

# mock LLM：第一次调用返回 stage1（带 type_gap），第二次返回 stage2
from app.api.routes_analysis import analysis as analysis_mod

calls = []
STAGE1_RAW = (
    '{"knowledge_status":"knowledge","node_id":100,"analysis_type_id":"practical_demo",'
    '"content_features":[],"confidence":0.8,"reason":"这是一条真实结构缺口",'
    '"taxonomy_gap":null,"type_gap":{"structure":"程序生成骨架","reason":"现有分析类型覆盖不到程序生成演示类内容"}}'
)
STAGE2_RAW = '{"chosen_node_id":100,"confidence":0.7,"reason":"在候选树里选中节点","gap":null}'

async def fake_chat_completion(prompt, task="classification", temperature=0.2, model=None):
    calls.append(task)
    if len(calls) == 1:
        return STAGE1_RAW, None  # 第 1 次 = stage1（带 type_gap）
    return STAGE2_RAW, None      # 第 2+ 次 = stage2 或其他

analysis_mod.chat_completion = fake_chat_completion

from app.services import classifier_v2

async def main():
    r1 = await analysis_mod._maybe_classify_v2(10, job_id=None, force=False)
    r2 = await analysis_mod._maybe_classify_v2(10, job_id=None, force=True)
    return r1, r2

result, result2 = asyncio.run(main())
print("[result]", result)

ok = fail = 0
def check(name, cond, detail=""):
    global ok, fail
    ok += bool(cond) or 0
    fail += 0 if cond else 1
    print(("PASS " if cond else "FAIL ") + name + (f"  -> {detail}" if detail else ""))

# 断言：判定完成
check("仅一级学科应待细分", result.get("status") == "pending", str(result.get("status")))

# 断言：type_gap 观察已落库
with dbmod.get_db() as db:
    rows = db.execute("SELECT * FROM type_gap_observations WHERE video_id = 10").fetchall()
print("[obs]", [(r["structure"], r["reason"], r["analysis_type_id"], r["classifier_policy_version"]) for r in rows])
check("type_gap 观察落库 1 条", len(rows) == 1, f"n={len(rows)}")
check("观察记录缺口描述正确", rows and rows[0]["structure"] == "程序生成骨架", rows[0]["structure"] if rows else "")
check("观察记录理由正确", rows and rows[0]["reason"].startswith("现有分析类型覆盖不到"), rows[0]["reason"] if rows else "")
check("观察记录带落点 analysis_type_id", rows and rows[0]["analysis_type_id"] == "practical_demo", rows[0]["analysis_type_id"] if rows else "")
check("观察记录带策略版本", rows and rows[0]["classifier_policy_version"] == 9, str(rows[0]["classifier_policy_version"]) if rows else "")

# 再跑一次（重判去重）：同结构不应新增行
with dbmod.get_db() as db:
    n2 = db.execute("SELECT COUNT(*) FROM type_gap_observations WHERE video_id = 10 AND structure = '程序生成骨架'").fetchone()["COUNT(*)"]
check("重判（force）不新增同结构观察（去重）", n2 == 1, f"n={n2}")

print(f"\n==== {ok} PASS / {fail} FAIL ====")
sys.exit(1 if fail else 0)
