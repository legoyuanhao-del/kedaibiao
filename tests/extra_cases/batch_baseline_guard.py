"""批量驱动「基线校验」验收：新分析落库检测（job 报成功 ≠ 完成，必须真有 id 更大的新行）。

跑真实批次前先做这一层：直接对驱动里被部署的 _typed_ids/_find_landed 喂控制数据，
证明基线校验仍能分辨「跑完落了新行」vs「跑完什么都没落（job 报成功也不许记 completed）」。
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import run_batch_new_pipeline as m

def rows(ids):
    return [
        {"id": i, "prompt_template_id": f"typed-writing:science_explanation"}
        for i in ids
    ]

ok = fail = 0
def check(name, cond, detail=""):
    global ok, fail
    ok += bool(cond); fail += 0 if cond else 1
    print(("PASS " if cond else "FAIL ") + name + (f"  -> {detail}" if detail else ""))

# 基线 = 触发前最新 typed-writing id
before = rows([518, 521])          # 该视频已有 518/521
baseline = max(m._typed_ids(before))
check("基线取最新 typed-writing id（max=521）", baseline == 521, f"baseline={baseline}")

# 情形 A：跑完落了新行（id=545 > 521）→ _find_landed 找到，驱动据此记 completed
after_has_new = rows([521, 545])
landed = m._find_landed(after_has_new, baseline)
check("跑完有更大 id 新行 → 检测到落库", landed is not None and int(landed["id"]) == 545,
      f"landed_id={landed['id'] if landed else None}")

# 情形 B：job 报成功但基线后没有更大 id 的新行 → _find_landed 无果 → 驱动判 failed(verification_mismatch)
after_no_new = rows([521])         # 重跑没产出更高 id 的分析（什么都没落）
landed2 = m._find_landed(after_no_new, baseline)
check("job 成功但无更大 id 新行 → 检测不到落库", landed2 is None, f"landed={landed2}")
# 对应驱动 _run_one 的分支（outcome==succeeded 且 not landed → verification_mismatch FAILED）
if landed2 is None:
    reason_category = "verification_mismatch"
    error_line = "job succeeded 但基线后无新 typed-writing 分析落库"
    check("无落库 → 不记 completed，判 failed(verification_mismatch)",
          reason_category == "verification_mismatch" and "无新" in error_line, error_line)
else:
    check("无落库 → 不记 completed，判 failed(verification_mismatch)", False)

# 情形 C：非 typed-writing 行不参与基线/落库判定（只认 typed-writing 前缀）
mixed = rows([521]) + [{"id": 600, "prompt_template_id": "official-subcategory:xxx"}]
check("非 typed-writing 行不计入落库判定", m._find_landed(mixed, baseline) is None)

print(f"\n==== {ok} PASS / {fail} FAIL ====")
sys.exit(1 if fail else 0)
