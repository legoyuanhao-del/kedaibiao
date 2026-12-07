"""骨架「说不」type_gap 上报机制 · 验收脚本（构造数据，独立临时 DB，不触生产 data/app.db）。

覆盖（对应任务书 §6）：
  1. 有缺口 → 落 type_gap_observations，aggregate/端点能读到
  2. 无缺口（type_gap null / structure 空）→ 不产生任何记录（无空壳）
  3. 数量边界 0/1/2：0 观察 → 端点空不报错；1 条视频 → 确认被拒（400）；2 条 → 成功写 analysis_type_candidates
  4. 重复判定去重：同 video + 同 structure 幂等（更新不新增）
  5. 权限：聚合/确认端点 匿名 401、普通用户 403、admin 200
  6. K5 无回归：route_suspicious_no_fit 仍可写 classification_candidates、端点可读
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import app.core.database as dbmod

# 先用独立临时 DB，再 import 任何会初始化业务表的模块。
TMP = tempfile.mkdtemp(prefix="typegap_accept_")
DB_FILE = Path(TMP) / "app.db"
dbmod.DB_PATH = DB_FILE
print(f"[setup] temp db = {DB_FILE}")

dbmod.init_db()  # 建全量 schema（含 type_gap_observations 迁移 + analysis_type_candidates.admin_note 列）

from fastapi import HTTPException
from app.services import classifier_v2
from app.api import shared
from app.api.routes_admin.correction import (
    list_type_gap_observations,
    confirm_type_gap_candidate,
    list_type_gap_candidates,
    review_type_gap_candidate,
    dismiss_type_gap_observation,
)
from app.services import classifier_v2 as cv2  # noqa

ok = 0
fail = 0
def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  -> {detail}" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  -> {detail}" if detail else ""))

def with_user(user):
    shared._set_request_user(user)

ADMIN = {"id": 1, "phone": "13800000001", "role": "admin"}
NORMAL = {"id": 2, "phone": "13800000002", "role": "user"}

# ---- 播种视频（videos 表，minimal 字段够 FK 用）----
with dbmod.get_db() as db:
    db.execute("INSERT INTO users (id, role) VALUES (1, 'admin'), (2, 'user')")
    db.execute("INSERT INTO videos (id, bvid, title, url) VALUES (1, 'BV-test1', '视频一', 'https://x/1')")
    db.execute("INSERT INTO videos (id, bvid, title, url) VALUES (2, 'BV-test2', '视频二', 'https://x/2')")
    db.execute("INSERT INTO videos (id, bvid, title, url) VALUES (3, 'BV-test3', '视频三', 'https://x/3')")

# ===== 1. 有缺口 → 落库 & 可聚合 =====
with dbmod.get_db() as db:
    oid1 = classifier_v2.record_type_gap_observation(
        db, 1, structure="程序生成型教程", reason="属于代码生成的演示类内容", analysis_type_id="practical_demo",
        classifier_policy_version=9,
    )
    oid2 = classifier_v2.record_type_gap_observation(
        db, 2, structure="程序生成型教程", reason="同样缺这个骨架", analysis_type_id="operations_documentary",
        classifier_policy_version=9,
    )
check("1.1 有缺口落库（video1）返回 observation id", oid1 is not None, f"oid1={oid1}")
with dbmod.get_db() as db:
    rows = db.execute("SELECT * FROM type_gap_observations").fetchall()
check("1.2 表里有 2 条观察", len(rows) == 2, f"rows={len(rows)}")
with dbmod.get_db() as db:
    agg = classifier_v2.aggregate_type_gap_observations(db)
aggr = {a["structure"]: a for a in agg}
check("1.3 aggregate 按结构归组、count=2（不同视频）",
      aggr.get("程序生成型教程", {}).get("count") == 2,
      json.dumps(agg, ensure_ascii=False))

# ===== 2. 无缺口 → 不产生记录 =====
before = 0
with dbmod.get_db() as db:
    before = db.execute("SELECT COUNT(*) FROM type_gap_observations").fetchone()["COUNT(*)"]
none_id = classifier_v2.record_type_gap_observation(db, 3, structure="", reason="")
with dbmod.get_db() as db:
    after = db.execute("SELECT COUNT(*) FROM type_gap_observations").fetchone()["COUNT(*)"]
check("2.1 structure 空（无缺口）不落库、无空壳", none_id is None and after == before,
      f"before={before}, after={after}, none_id={none_id}")

# ===== 3. 数量边界 0 / 1 / 2 =====
# 3.0：孤立视频（无观察）确认应被拒
with_user(ADMIN)
try:
    confirm_type_gap_candidate({"video_ids": [3], "structure": "孤例骨架", "reason": ""})
    check("3.0 无观察的 1 条视频确认被拒", False, "没抛错")
except HTTPException as e:
    check("3.0 无观察的 1 条视频确认被拒(400)", e.status_code == 400, str(e.detail))

# 3.1：只有 1 条观察（video1 单独确认）→ 被拒（ValueError → 400）
try:
    confirm_type_gap_candidate({"video_ids": [1], "structure": "程序生成型教程", "reason": ""})
    check("3.1 仅 1 条视频确认被拒", False, "没抛错")
except HTTPException as e:
    check("3.1 仅 1 条视频确认被拒(400)", e.status_code == 400, str(e.detail))

# 3.2：2 条不同视频 → 确认成功写 analysis_type_candidates
res = confirm_type_gap_candidate({"video_ids": [1, 2], "structure": "程序生成型教程", "reason": "确实缺一个骨架"})
check("3.2 2 条视频确认成功", res.get("ok") and res.get("candidate_id"), json.dumps(res, ensure_ascii=False))
with dbmod.get_db() as db:
    crows = db.execute("SELECT * FROM analysis_type_candidates").fetchall()
check("3.2b analysis_type_candidates 有 1 条 pending", len(crows) == 1 and crows[0]["status"] == "pending", f"rows={len(crows)}")
can_id = crows[0]["id"] if crows else None

# 3.0b：聚合端点 0 观察时应返回空而不报错（用 video3 无观察：构造一个全新结构测 distinct）
with_user(ADMIN)
list_all = list_type_gap_observations(status="all")
check("3.3 端点(status=all)返回 items 列表", isinstance(list_all.get("items"), list), f"total={list_all.get('total')}")
# 空观察场景：清空后查 pending
with dbmod.get_db() as db:
    db.execute("DELETE FROM type_gap_observations")
empty_res = list_type_gap_observations(status="pending")
check("3.4 0 观察 → 端点空不报错", list_all.get("total", -1) >= 0 and empty_res.get("items") == [],
      f"pending items={empty_res.get('items')}")

# ===== 4. 重复判定去重：同 video + 同 structure 幂等 =====
with dbmod.get_db() as db:
    classifier_v2.record_type_gap_observation(db, 1, structure="重复骨架", reason="v1")
    classifier_v2.record_type_gap_observation(db, 1, structure="重复骨架", reason="v2 重判再次报同样缺口")
    n1 = db.execute("SELECT COUNT(*) FROM type_gap_observations WHERE video_id=1 AND structure='重复骨架'").fetchone()["COUNT(*)"]
    r1 = db.execute("SELECT reason FROM type_gap_observations WHERE video_id=1 AND structure='重复骨架'").fetchone()["reason"]
check("4.1 同视频同结构重复判定只 1 行", n1 == 1, f"n={n1}")
check("4.2 重复判定更新覆盖（reason 取新值）", r1.startswith("v2 重判"), r1)

# ===== 5. 权限 =====
# 5.0 匿名 → 401
shared._set_request_user(None)
try:
    list_type_gap_observations()
    check("5.0 匿名访问聚合被拒", False, "没抛错")
except HTTPException as e:
    check("5.0 匿名访问聚合 401", e.status_code == 401, str(e.status_code))
# 5.1 普通用户 → 403
with_user(NORMAL)
try:
    list_type_gap_observations()
    check("5.1 普通用户访问聚合被拒", False, "没抛错")
except HTTPException as e:
    check("5.1 普通用户访问聚合 403", e.status_code == 403, str(e.status_code))
# 5.2 admin → 200（可读）
with_user(ADMIN)
try:
    r = list_type_gap_observations()
    check("5.2 admin 读聚合 200", "items" in r, "")
except HTTPException as e:
    check("5.2 admin 读聚合 200", False, f"status={e.status_code} detail={e.detail}")
# 5.3 确认端点同样仅 admin：普通用户写 → 403
with_user(NORMAL)
try:
    confirm_type_gap_candidate({"video_ids": [1, 2], "structure": "x", "reason": ""})
    check("5.3 普通用户确认被拒", False, "没抛错")
except HTTPException as e:
    check("5.3 普通用户确认 403", e.status_code == 403, str(e.status_code))

# ===== 6. 端到端（admin 视角，用刚才聚合的观察）=====
with_user(ADMIN)
# 重建观察：video1/2 同结构（见 3.2 已 confirm，但 3.4 清过表，需重造）
with dbmod.get_db() as db:
    classifier_v2.record_type_gap_observation(db, 1, structure="骨架A", reason="缺", analysis_type_id="t1")
    classifier_v2.record_type_gap_observation(db, 2, structure="骨架A", reason="缺", analysis_type_id="t2")
obs = list_type_gap_observations(status="pending")
groupA = next((g for g in obs["items"] if g["structure"] == "骨架A"), None)
check("6.1 端点聚合含 骨架A, count=2, confirmable", groupA and groupA["count"] == 2 and groupA["confirmable"],
      json.dumps(groupA, ensure_ascii=False) if groupA else "无")
# 6.2 确认端点写候选
res2 = confirm_type_gap_candidate({"video_ids": [1, 2], "structure": "骨架A", "reason": ""})
check("6.2 端点确认写候选", res2.get("ok") and res2.get("candidate_id"))
canlist = list_type_gap_candidates(status="pending")
check("6.3 候选列表读到刚确认的候选", any(c["id"] == res2["candidate_id"] for c in canlist["items"]),
      f"candidates={[c['id'] for c in canlist['items']]}")
# 6.4 标记已处理（review → accepted）后 pending 列表不再含它
review_type_gap_candidate(res2["candidate_id"], {"status": "accepted"})
canlist2 = list_type_gap_candidates(status="pending")
check("6.4 标记已处理后不再 pending", not any(c["id"] == res2["candidate_id"] for c in canlist2["items"]))
# 6.5 dismiss 观察
oidA = groupA["videos"][0]["observation_id"]
dismiss_type_gap_observation(oidA, {"note": "人工看过"})
obs2 = list_type_gap_observations(status="pending")
check("6.5 dismiss 后 pending 不含该观察", all(oidA != v["observation_id"] for g in obs2["items"] for v in g["videos"]))
obsAll = list_type_gap_observations(status="all")
check("6.6 status=all 仍能看到已处理观察", any(oidA == v["observation_id"] for g in obsAll["items"] for v in g["videos"]))

# ===== 7. K5 无回归 =====
with dbmod.get_db() as db:
    sid = classifier_v2.route_suspicious_no_fit(db, 3, signal="no_fit_no_gap", reason="空答可疑", raw_snippet="{}")
    k5rows = db.execute("SELECT * FROM classification_candidates WHERE kind='suspicious_no_fit'").fetchall()
check("7.1 K5 route_suspicious_no_fit 仍可写 classification_candidates", sid is not None and len(k5rows) == 1, f"id={sid}")
from app.api.routes_admin.correction import list_suspicious_no_fit_candidates
with_user(ADMIN)
k5list = list_suspicious_no_fit_candidates(status="all")
check("7.2 K5 可疑候选端点读得到（无回归）", any(i["signal"] == "no_fit_no_gap" for i in k5list["items"]),
      f"items={len(k5list['items'])}")

print(f"\n==== {ok} PASS / {fail} FAIL ====")
sys.exit(1 if fail else 0)
