#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实数据合同：表分类、变更判据、引用归一化、应有恢复清单。

设计原则（对应管理复核 01a375b9 的根因）：
- 不是"当前样本里有哪些字段"，而是对真实库的**每一张表**归类。库里出现未分类
  的表 → 视为合同漂移，拒绝继续（fail-closed），而不是静默漏掉。
- 公开内容 / 账户账本 / 内部执行态 三类分开：
  * public  : 本地读服务要展示/下载的数据，变化必须触发同步；
  * operational: 账户、额度、账本、授权，恢复需要，变化也纳入水位（但本地不执行任务）；
  * ephemeral  : 任务队列、会话、审核队列、迁移批次等执行态；保留在库里供恢复，
                 但不作为本地内容更新判据（避免每分钟建任务导致空转换代）。
- 恢复"应有清单"由数据库引用（artifacts.path）+ 动画包 manifest.files 声明产生，
  再核文件是否存在；不得先扫现存目录再把它们当完整集合。

真实结构依据（第四轮复核后固定，见报告《第四轮返修报告》）：
- 采用的业务基线：phase1 工作树 HEAD `a01baf1e`（已发布后台基线 `55e64ecb`），
  建表语句见 `server/app/core/database.py`（含短信限流后 87 张合同表）。
- 本机 `data/app.db`（2026-11-03 旧库，66 张表）只是开发样本，**不是**现役证据；
  它缺 `admin_sessions`、`account_email_changes`、`account_security_operations`、
  `account_username_claims`、`ledger_entries`、`ledger_holds`、`login_attempts`。
- 合同必须覆盖完整现役基线，不能因为旧库里没有就不收；未知表直接拒绝。
- 登录态/账号材料（`*_sessions`、`account_*`、`users`、账本）属于恢复必需但
  **不可外发**的数据，读服务不得经文件路由暴露（见 SENSITIVE_TABLES）。
- `server/app/services/library.py`  register_artifact 写的是**绝对路径**

- 现实数据里存在两种历史部署根：
    /home/ubuntu/bili-learning-hub/data/library/...
    data/library/...
  统一按 `/data/` 锚点取相对路径，这就是"data 兼容壳"的真实映射。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

# ---------------------------------------------------------------------------
# 一、真实数据合同
# ---------------------------------------------------------------------------
# 每个类别：
#   key      : 类别名（进清单与水位）
#   purpose  : public | operational | ephemeral
#   tables   : 覆盖的真实表名
#   localUse : 本地消费方式（读服务/恢复/不消费）
#   change   : 变更判据（人读说明，同时决定是否纳入水位）
CATEGORIES = [
    {"key":"creator_blocks", "purpose":"operational", "localUse":"可见性判据，不公开申诉材料", "change":"UP主屏蔽与恢复", "tables":["creator_blocks","creator_block_audit"]},
    {"key":"redemption", "purpose":"operational", "localUse":"仅恢复，禁止公开", "change":"卡密及核销", "tables":["redemption_batches","redemption_codes","redemption_failures"]},
    {"key":"runtime_ops", "purpose":"operational", "localUse":"仅恢复", "change":"运营配置及名额", "tables":["runtime_ops_settings","runtime_daily_admissions","runtime_ops_audit"]},
    {"key":"feedback", "purpose":"operational", "localUse":"仅恢复，禁止公开",
     "change":"来信及已读状态", "tables":["user_feedback"]},
    {
        "key": "catalog", "purpose": "public", "localUse": "本地页面展示视频与UP主",
        "change": "行内容（标题/简介/分区/时长等）",
        "tables": ["videos", "creators", "creator_tags", "creator_domain_projection", "library_index"],
    },
    {
        "key": "transcript", "purpose": "public", "localUse": "读服务展示/下载字幕原文",
        "change": "字幕表 content_text / segments_json 等全文内容",
        "tables": ["transcripts", "library_transcript_search"],
    },
    {
        "key": "summary", "purpose": "public", "localUse": "读服务展示全文梳理",
        "change": "summaries 正文 content_markdown / content_json / 发布状态",
        "tables": ["summaries"],
    },
    {
        "key": "analysis", "purpose": "public", "localUse": "读服务展示专题分析（版本链）",
        "change": "analyses 正文 content_markdown / content_json / 版本与发布状态 / source_transcript_hash",
        "tables": ["analyses"],
    },
    {
        "key": "artifact_refs", "purpose": "public", "localUse": "读服务下载导出文件（字幕/笔记/快速总结）",
        "change": "artifacts.path / format / updated_at（引用变化即需重取文件）",
        "tables": ["artifacts"],
    },
    {
        "key": "knowledge", "purpose": "public", "localUse": "读服务展示知识点、概念、分类",
        "change": "知识点/概念/分类/分类树行内容",
        "tables": ["knowledge_points", "knowledge_point_concepts", "concepts",
                   "concept_aliases", "issues", "knowledge_point_analysis_links",
                   "knowledge_point_deletions", "taxonomy_versions", "taxonomy_nodes",
                   "node_coordinates", "analysis_types", "video_classifications"],
    },
    {
        "key": "prompts", "purpose": "public", "localUse": "读服务展示提示词与模板元信息",
        "change": "模板/模块/组合/策略行内容",
        "tables": ["prompt_templates", "prompts", "prompt_modules", "prompt_compositions",
                   "classifier_policies"],
    },
    {
        "key": "motion", "purpose": "public", "localUse": "读服务展示动画包；同步按选中规则取最新",
        "change": "任务状态/mode/binding、作品状态/manifest_json、尝试记录",
        "tables": ["motion_agents", "motion_tasks", "motion_attempts", "motion_artifacts"],
    },
    {
        "key": "accounts", "purpose": "operational",
        "localUse": "本地不执行任务；仅随库恢复，供审计/对账；不得经读服务外发",
        "change": "账户、额度、账本、授权、信任源、账号改名/邮箱/安全操作行内容",
        "tables": ["users", "credit_transactions", "ledger_entries", "ledger_holds",
                   "extension_authorizations", "creator_type_preferences",
                   "admin_trusted_sources", "account_audit", "account_email_changes",
                   "account_security_operations", "account_username_claims"],
    },
    {
        "key": "ephemeral", "purpose": "ephemeral",
        "localUse": "本地不消费；保留在库中供恢复，不触发本地换代；登录态不得外发",
        "change": "不作为内容判据（仅记录行数供批次指纹）",
        "tables": [
            "jobs", "job_typed_extraction_states", "backfill_state", "bv_merge_state",
            "video_merge_map", "video_part_dispositions", "sessions", "admin_sessions",
            "login_attempts", "phone_auth_attempts",
            "admin_review_items", "content_review_items", "content_review_votes",
            "content_review_actions", "j21_review_items", "j21_review_item_candidates",
            "knowledge_point_review_batches", "migration_batches", "migration_items",
            "shadow_batches", "shadow_items", "classification_candidates",
            "analysis_type_candidates", "type_gap_observations", "extraction_checks",
            "compare_annotations", "compare_drafts", "compare_runs", "comparisons",
            "prompt_results", "result_likes", "user_skeletons", "analysis_provenance",
            "knowledge_point_embeddings", "library_index_changes", "library_static_state",
        ],
    },
]

# 允许存在但无需分类的 SQLite 内部表 / FTS 影子表（按前缀识别）
INTERNAL_TABLE_PREFIXES = ("sqlite_", "knowledge_points_fts")

# 恢复必需、但**不得经读服务外发**的表（账号、登录态、账本、审计）。
# 读服务只按公开业务资源白名单回源，数据库文件本身任何情况都不外发。
SENSITIVE_TABLES = frozenset({
    "creator_blocks", "creator_block_audit",
    "runtime_ops_settings", "runtime_daily_admissions", "runtime_ops_audit",
    "redemption_batches", "redemption_codes", "redemption_failures",
    "user_feedback",
    "users", "credit_transactions", "ledger_entries", "ledger_holds",
    "extension_authorizations", "admin_trusted_sources", "account_audit",
    "account_email_changes", "account_security_operations", "account_username_claims",
    "sessions", "admin_sessions", "login_attempts", "phone_auth_attempts",
})

# ---------------------------------------------------------------------------
# 一·二、内容水位 vs 执行态：哪些列/表不参与"是否需要同步"的判断
# ---------------------------------------------------------------------------
# 为什么单独一层：
#   motion_tasks / motion_attempts 属于 public 类别（本地要展示动画），但同一行里
#   既有"成品身份"（status、binding、artifact_id、input_sha256…），也有 agent 心跳
#   写入的租约/进度字段。租约每几分钟续一次，若整行进内容水位，就会出现
#   "没人发布任何东西，却每小时重传两份数据库"，直接违反 PRD 第 4 节。
# 约束（不做的事）：
#   - **不删任何行、不改快照**：完整库仍含全部表全部列，周备仍整库捕获；
#   - 只影响 content / operational 摘要（即 contentId → 是否传输），
#     批次指纹 snapshotId 仍用全表全列，避免"用排除列掩盖批次不一致"。
#   - 值 None = 该表整表不计入内容摘要（纯执行进度表）。
CONTENT_EXCLUDE = {
    # 任务行：保留 id/video_id/bvid/page/mode/input*/binding/status/artifact_id/created_at
    "motion_tasks": ("agent_id", "attempt", "lease_id", "lease_expires_at",
                     "available_at", "error_code", "updated_at"),
    # 尝试记录只是"谁在第几次领到、何时过期"的进度流水
    "motion_attempts": None,
    # Search projection repeats source transcript text, whose own hash already
    # participates in the watermark. The full snapshot still checks all rows.
    "library_transcript_search": None,
}

# 现役任务状态全集：逐个对过 server/app/services/motion_tasks.py（基线 a01baf1e）——
#   create_task 插入 queued；claim/claim_next 置 leased（另写 motion_attempts.status='leased'）；
#   heartbeat phase 置 leased/producing/produced；retry_or_stop 置 retry_wait/failed/
#   execution_unknown；failure/invalidate_source 置 execution_unknown/superseded；
#   resolve_execution 置 retry_wait/cancelled；integrate 置 integrated。
# 这份清单是"哪些行已经形成可用完成内容"的唯一判据来源，不由测试样本决定。
MOTION_TASK_STATUSES = ("queued", "retry_wait", "leased", "producing", "produced",
                        "uploaded", "validating", "execution_unknown",
                        "integrated", "failed", "superseded", "cancelled")
MOTION_TERMINAL_STATUSES = ("integrated", "failed", "superseded", "cancelled")
# 成品行状态（motion_artifacts）：integrated 可见，withdrawn 已撤回。
# 与任务状态分开列，是因为 withdraw_artifact 只改成品行，任务行仍停在 integrated。
MOTION_ARTIFACT_STATUSES = ("integrated", "withdrawn")

# 在途任务状态：这些行还没有产出任何用户可见内容，**整行**不计入内容水位。
# 为什么按行排除而不是按列：
#   领取（leased）、等待重试（retry_wait）、执行结果待定（execution_unknown）、
#   以及 produced/uploaded/validating（包已完成但尚未 integrate，站点仍不展示）
#   这些迁移由 agent 抢单/心跳产生，与"完成内容"无关；只看列排除，仍会因为 status
#   变了而重传两份库（第六轮复核规格轴 + 第七轮复核 P2 实测：真实领取状态 leased
#   漏在集合外，queued→leased→producing 一次就传了两次库）。
#   一旦行进入终态（integrated/failed/superseded/cancelled），整行重新计入 ——
#   此时成品记录、可见性与失败结论才真正变化。
MOTION_INFLIGHT_STATUSES = ("queued", "retry_wait", "leased", "producing",
                            "produced", "uploaded", "validating",
                            "execution_unknown")
CONTENT_ROW_FILTER = {
    "motion_tasks": ("status NOT IN ({ph})", MOTION_INFLIGHT_STATUSES),
}

# 采用的业务基线（写进导出清单，便于对账"按哪一版规则/结构"）
BASELINE_COMMIT = "a01baf1e"
BASELINE_RELEASE = "55e64ecb"
BASELINE_TABLE_COUNT = 87
LIBRARY_INDEX_TABLES = frozenset({
    "library_index", "library_index_changes", "library_static_state", "library_transcript_search",
})

TABLE_TO_CATEGORY = {t: c["key"] for c in CATEGORIES for t in c["tables"]}
CATEGORY_BY_KEY = {c["key"]: c for c in CATEGORIES}
PUBLIC_KEYS = [c["key"] for c in CATEGORIES if c["purpose"] == "public"]
OPERATIONAL_KEYS = [c["key"] for c in CATEGORIES if c["purpose"] == "operational"]
REQUIRED_RESTORE_DBS = ("app.db", "llm_calls.db")
DATA_DBS = ("app.db", "llm_calls.db")


class ContractDrift(RuntimeError):
    """库里出现未纳入合同分类的表 → 拒绝，避免静默漏同步。"""


def is_internal_table(name: str) -> bool:
    return any(name.startswith(p) for p in INTERNAL_TABLE_PREFIXES)


def list_tables(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name")]


def audit_contract(con: sqlite3.Connection) -> dict:
    """返回合同覆盖审计。unknown 非空即漂移；absent 说明该库没有该表（空库/小样本）。"""
    present = [t for t in list_tables(con) if not is_internal_table(t)]
    unknown = [t for t in present if t not in TABLE_TO_CATEGORY]
    absent = [t for t in TABLE_TO_CATEGORY if t not in present]
    return {"present": present, "unknown": unknown, "absent": absent,
            "contractTables": len(TABLE_TO_CATEGORY)}


def assert_contract_covered(con: sqlite3.Connection, allow_partial: bool = False) -> dict:
    audit = audit_contract(con)
    if audit["unknown"]:
        raise ContractDrift(
            "数据库出现未纳入数据合同的表，拒绝同步（先补 datalib.CATEGORIES）: "
            + ", ".join(audit["unknown"]))
    missing = list(audit["absent"])
    # 手机登录之前的完整快照没有限流表和两个用户字段。迁移了一半的库不能当作旧版。
    if "users" in audit["present"]:
        identity = {"phone_identity_hash", "phone_masked"}
        columns = {r[1] for r in con.execute("PRAGMA table_info(users)")}
        if not columns.intersection(identity) and "phone_auth_attempts" in missing:
            missing.remove("phone_auth_attempts")
        elif not identity.issubset(columns) or "phone_auth_attempts" in missing:
            raise ContractDrift("手机登录结构不完整，拒绝同步")
    # A fully pre-index snapshot remains restorable. An incomplete index
    # schema is not a legitimate older snapshot.
    if LIBRARY_INDEX_TABLES.issubset(missing):
        missing = [name for name in missing if name not in LIBRARY_INDEX_TABLES]
    if missing and not allow_partial:
        raise ContractDrift(
            "数据库缺少合同表，无法确认是全量库: " + ", ".join(missing[:10])
            + (" ..." if len(missing) > 10 else ""))
    return audit


# ---------------------------------------------------------------------------
# 二、摘要计算
# ---------------------------------------------------------------------------
def _table_columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [(r[1], (r[2] or "").upper()) for r in con.execute(f'PRAGMA table_info("{table}")')]


def _value_bytes(v) -> bytes:
    if v is None:
        return b"\x00"
    if isinstance(v, bytes):
        return b"b:" + hashlib.sha256(v).hexdigest().encode() + b":" + str(len(v)).encode()
    if isinstance(v, str):
        return b"s:" + v.encode("utf-8", "surrogatepass")
    return b"n:" + str(v).encode()


def table_digest(con: sqlite3.Connection, table: str,
                 exclude: tuple[str, ...] = (),
                 where: tuple[str, tuple] | None = None) -> tuple[str, int]:
    """整表逐行摘要（按 rowid 稳定顺序），返回 (sha256, 行数)。

    exclude：只对**内容水位**使用的列级排除（如租约、心跳时间）。
    where：只对内容水位使用的行级过滤（如 motion_tasks 的在途行）。
    表结构本身仍计入 schema_digest，不会被排除掉。
    """
    cols = _table_columns(con, table)
    kept = [(name, _t) for name, _t in cols if name not in exclude]
    h = hashlib.sha256()
    h.update(table.encode())
    h.update(b"\x00")
    for name, _type in kept:
        h.update(name.encode() + b"\x1e")
    clause, params = ("", ())
    if where is not None:
        clause, params = f" WHERE {where[0]}", tuple(where[1])
    n = 0
    select = ", ".join(f'"{name}"' for name, _t in kept) if kept else "rowid"
    try:
        cur = con.execute(f'SELECT rowid, {select} FROM "{table}"{clause} ORDER BY rowid',
                          params)
        has_rowid = True
    except sqlite3.Error:
        cur = con.execute(f'SELECT {select} FROM "{table}"{clause}', params)
        has_rowid = False
    for row in cur:
        n += 1
        for v in (row[1:] if has_rowid else row):
            h.update(_value_bytes(v))
            h.update(b"\x1f")
        h.update(b"\x1e")
    return h.hexdigest(), n


def schema_digest(con: sqlite3.Connection) -> str:
    h = hashlib.sha256()
    for name, sql in con.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"):
        h.update(f"{name}\x00{sql or ''}\x1e".encode())
    return h.hexdigest()


def category_digests(con: sqlite3.Connection) -> dict:
    """按类别算摘要（全表全列）；缺表记 absent（不伪造空摘要）。

    这份结果用于**快照完整性/批次指纹**，不受 CONTENT_EXCLUDE 影响。
    """
    out = {}
    for cat in CATEGORIES:
        per_table, table_rows, rows, absent = {}, {}, 0, []
        for t in cat["tables"]:
            if not _table_exists(con, t):
                absent.append(t)
                continue
            try:
                d, n = table_digest(con, t)
            except sqlite3.Error as exc:
                raise ContractDrift(f"读取合同表失败 {t}: {exc}") from None
            per_table[t] = d
            table_rows[t] = n
            rows += n
        blob = json.dumps(per_table, sort_keys=True).encode()
        out[cat["key"]] = {
            "purpose": cat["purpose"],
            "tables": per_table,
            "tableRows": table_rows,
            "absentTables": absent,
            "rows": rows,
            "digest": hashlib.sha256(blob).hexdigest(),
        }
    return out


def content_view_categories(con: sqlite3.Connection, full: dict) -> dict:
    """内容水位视角的类别摘要：只排除执行态列/在途行，其余与全量摘要一致。

    只额外扫 motion_tasks / motion_attempts 这两张小表，不重复全库扫描。
    """
    over: dict[str, tuple[str, int] | None] = {}
    row_filters = {}
    for t, excl in CONTENT_EXCLUDE.items():
        if not _table_exists(con, t):
            over[t] = None
            continue
        if excl is None:
            over[t] = None
            continue
        rf = CONTENT_ROW_FILTER.get(t)
        where = None
        if rf:
            template, values = rf
            where = (template.format(ph=",".join("?" for _ in values)), values)
            row_filters[t] = {"where": where[0], "params": list(values)}
        d, n = table_digest(con, t, exclude=tuple(excl), where=where)
        over[t] = (d, n)
    out = {}
    for cat in CATEGORIES:
        base = full[cat["key"]]
        per_table, table_rows, rows = {}, {}, 0
        for t in cat["tables"]:
            if t not in base["tables"]:
                continue
            if t in over:
                v = over[t]
                if v is None:
                    continue
                per_table[t] = v[0]
                table_rows[t] = v[1]
                rows += v[1]
                continue
            per_table[t] = base["tables"][t]
            table_rows[t] = base["tableRows"][t]
            rows += base["tableRows"][t]
        blob = json.dumps(per_table, sort_keys=True).encode()
        out[cat["key"]] = {
            "purpose": cat["purpose"], "tables": per_table, "tableRows": table_rows,
            "absentTables": base["absentTables"], "rows": rows,
            "digest": hashlib.sha256(blob).hexdigest(),
            "excludedTables": sorted(t for t in cat["tables"]
                                     if t in over and over[t] is None),
            "excludedColumns": {t: list(CONTENT_EXCLUDE[t]) for t in cat["tables"]
                                if t in over and CONTENT_EXCLUDE[t] is not None},
            "excludedRowStates": {t: row_filters[t] for t in cat["tables"]
                                  if t in over and t in row_filters},
        }
    return out


def _table_exists(con: sqlite3.Connection, table: str) -> bool:
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def row_counts(con: sqlite3.Connection) -> dict:
    out = {}
    for t in list_tables(con):
        try:
            out[t] = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        except sqlite3.Error:
            out[t] = -1
    return out


def content_watermark(con: sqlite3.Connection) -> dict:
    """公开内容水位：字幕/梳理/分析正文/动画/知识点/文件引用都在内。"""
    fp = fingerprints(con)
    return {"digest": fp["content"], "categories": fp["publicCategories"]}


def operational_watermark(con: sqlite3.Connection) -> dict:
    fp = fingerprints(con)
    return {"digest": fp["operational"], "categories": fp["operationalCategories"]}


def content_fingerprint(con: sqlite3.Connection) -> str:
    """内容批次指纹（权威清单绑定用）。

    刻意**不含**执行态行数：jobs/sessions 每分钟变化，不应让"同一批内容"失效。
    但包含表结构与全部公开内容/账户账本类别摘要——旧清单配新库必被拒。
    """
    return fingerprints(con)["contentFingerprint"]


def fingerprints(con: sqlite3.Connection) -> dict:
    """一次读库算全部指纹，避免多次全表扫描。

    两组摘要刻意分开：
    - `categories`（全表全列）→ snapshotId / 批次指纹：快照完整性判据；
    - `contentCategories`（排除租约/心跳/尝试流水）→ content/operational 水位：
      决定"有没有完成内容变化"，是 contentId、是否传输、权威清单 snapshotId 的依据。
    """
    cats = category_digests(con)
    cv = content_view_categories(con, cats)
    schema = schema_digest(con)
    public = {k: cv[k]["digest"] for k in PUBLIC_KEYS}
    oper = {k: cv[k]["digest"] for k in OPERATIONAL_KEYS}
    content = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()
    operational = hashlib.sha256(json.dumps(oper, sort_keys=True).encode()).hexdigest()
    content_fp = hashlib.sha256(json.dumps(
        {"schema": schema, "public": public, "operational": oper},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    counts = row_counts(con)
    snapshot_id = hashlib.sha256(json.dumps(
        {"schema": schema, "categories": {k: v["digest"] for k, v in cats.items()},
         "rowCounts": counts},
        sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {
        "content": content, "operational": operational,
        "contentFingerprint": content_fp, "snapshotId": snapshot_id,
        "publicCategories": public, "operationalCategories": oper,
        "categories": cats, "contentCategories": cv,
        "schemaDigest": schema, "rowCounts": counts,
    }


def batch_fingerprint(con: sqlite3.Connection) -> dict:
    """批次指纹：权威清单与数据库快照必须同批的依据。

    组成 = 合同表结构摘要 + 全部类别摘要（含 ephemeral 各表行数）+ 全表行数。
    客户端在本地快照上重算，必须与导出端 snapshotId 相同。
    """
    fp = fingerprints(con)
    return {"snapshotId": fp["snapshotId"], "schemaDigest": fp["schemaDigest"],
            "rowCounts": fp["rowCounts"], "categories": fp["categories"]}


# ---------------------------------------------------------------------------
# 三、引用归一化（data 兼容壳）
# ---------------------------------------------------------------------------
_DATA_ANCHOR = re.compile(r"(?:^|/)data/(.+)$")


def ref_to_rel(value: str | None) -> str | None:
    """把库里保存的绝对路径归一成相对 data 根的路径。

    支持历史部署根（/home/ubuntu/bili-learning-hub/data/...、
    /Users/.../AI Project/biliup/data/...）与相对路径（library/...）。
    无法归一的返回 None（调用方必须记为缺口，不能当已完成）。
    """
    if not value:
        return None
    p = str(value).strip().replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    if p.startswith("library/") or p.startswith("motion/"):
        rel = p
    else:
        m = _DATA_ANCHOR.search(p)
        if not m:
            return None
        rel = m.group(1)
    rel = rel.strip("/")
    if not rel or rel.startswith("..") or "/../" in rel:
        return None
    return rel


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_restore_refs(con: sqlite3.Connection, data_root: Path) -> dict:
    """恢复应有清单：由数据库引用与动画包声明产生，不扫目录当完整集合。

    返回 {"required": {rel: {...}}, "optional": {rel: {...}}, "gaps": [...]}。
    required = DB 声明必须存在的文件（缺失/坏字节都是缺口）。
    optional = 未被引用但确实存在的 library 文件（一并备份，但不作为完整性判据）。
    """
    required: dict[str, dict] = {}
    gaps: list[str] = []
    referenced: set[str] = set()

    # 1) artifacts.path —— 真实库里是历史绝对路径，经 data 锚点归一
    try:
        rows = con.execute("SELECT id, artifact_type, format, path FROM artifacts").fetchall()
    except sqlite3.Error as exc:
        gaps.append(f"读取 artifacts 失败: {exc}")
        rows = []
    for rid, atype, fmt, path in rows:
        rel = ref_to_rel(path)
        if rel is None:
            gaps.append(f"artifacts#{rid} 路径不可归一: {path!r}")
            continue
        if not rel.startswith("library/"):
            gaps.append(f"artifacts#{rid} 路径不在 data/library 下: {rel}")
            continue
        if rel in required:
            continue
        spec = _ref_spec(data_root / rel)
        if spec is None:
            gaps.append(f"引用文件缺失: {rel}（artifacts#{rid} {atype}/{fmt}）")
            continue
        required[rel] = {**spec, "source": "artifacts", "ref": f"artifacts#{rid}"}
        referenced.add(rel)

    # 2) 动画包 manifest.files —— 逐资源核声明，包目录存在不算完整
    try:
        arts = con.execute(
            "SELECT id, storage_key, status, manifest_json FROM motion_artifacts").fetchall()
    except sqlite3.Error as exc:
        gaps.append(f"读取 motion_artifacts 失败: {exc}")
        arts = []
    for aid, key, status, manifest_json in arts:
        files = parse_manifest_files(manifest_json)
        if not files:
            gaps.append(f"动画作品 {aid} manifest.files 为空/不可解析")
            continue
        for f in files:
            rel = f"motion/artifacts/{key}/{f['path']}"
            if rel in required:
                continue
            spec = _ref_spec(data_root / rel)
            if spec is None:
                gaps.append(f"动画资源缺失: {rel}（作品 {aid}/{status} 声明）")
                continue
            if f.get("sha256") and spec["sha256"] != f["sha256"]:
                gaps.append(f"动画资源摘要不符: {rel}（声明 {f['sha256'][:12]}≠实际 {spec['sha256'][:12]}）")
                continue
            if f.get("bytes") is not None and spec["bytes"] != f["bytes"]:
                gaps.append(f"动画资源字节不符: {rel}（声明 {f['bytes']}≠实际 {spec['bytes']}）")
                continue
            required[rel] = {**spec, "source": "motion", "ref": f"motion_artifacts#{aid}"}

    # M4 historical static works are a separately pinned data asset set.
    # No directory scan can substitute for the inventory; missing declared bytes block a full backup.
    static = data_root / 'motion/static'
    if static.exists():
        try:
            index = static / 'asset-inventory.json'
            if any(p.is_symlink() for p in [index,*index.parents]): raise ValueError('static inventory symlink')
            inventory = json.loads(index.read_text())
            assert isinstance(inventory,dict) and inventory.get('schema') == 'static-motion-assets/v1' and isinstance(inventory.get('files'), dict)
            required['motion/static/asset-inventory.json'] = {**_ref_spec(index), 'source':'static-motion','ref':'inventory'}
            for name, expected in inventory['files'].items():
                if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,239}',name) or any(p in ('','.','..') for p in name.split('/')):
                    raise ValueError('invalid static path')
                path = static / name
                if any(p.is_symlink() for p in [path,*path.parents]): raise ValueError('static symlink')
                actual = _ref_spec(path)
                if actual != expected:
                    gaps.append('静态动画资源缺失或摘要不符: '+name)
                else:
                    required['motion/static/'+name] = {**actual,'source':'static-motion','ref':name}
        except (OSError, ValueError, TypeError, AssertionError):
            gaps.append('静态动画资产清单缺失或损坏')

    # 3) 未被引用但存在的 library 文件：随备但不作完整性判据（显式标注 optional）
    optional: dict[str, dict] = {}
    lib = data_root / "library"
    if lib.is_dir():
        for p in lib.rglob("*"):
            if p.is_file() and not p.is_symlink():
                rel = str(p.relative_to(data_root))
                if rel in required or rel in optional:
                    continue
                spec = _ref_spec(p)
                if spec:
                    optional[rel] = {**spec, "source": "orphan", "ref": "未被DB引用"}

    return {"required": required, "optional": optional, "gaps": gaps,
            "referenced": sorted(referenced)}


def _ref_spec(path: Path) -> dict | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        st = path.stat()
        return {"bytes": st.st_size, "sha256": _sha256_file(path)}
    except OSError:
        return None


def parse_manifest_files(manifest_json: str | None) -> list[dict]:
    if not manifest_json:
        return []
    try:
        obj = json.loads(manifest_json)
    except (ValueError, TypeError):
        return []
    out = []
    for f in obj.get("files", []) if isinstance(obj, dict) else []:
        if isinstance(f, dict) and isinstance(f.get("path"), str) and f["path"]:
            out.append({"path": f["path"], "bytes": f.get("bytes"), "sha256": f.get("sha256")})
    return out


def simple_db_digest(con: sqlite3.Connection) -> str:
    """非主库（如 llm_calls.db）的逻辑摘要：结构 + 各表逐行摘要。

    SQLite 快照文件字节不保证跨次稳定（页布局/freelist 差异），
    判断"是不是同一份数据"必须用逻辑摘要，不能比文件字节。
    """
    h = hashlib.sha256(schema_digest(con).encode())
    for t in list_tables(con):
        if is_internal_table(t):
            continue
        d, n = table_digest(con, t)
        h.update(f"{t}\x00{d}\x00{n}\x1e".encode())
    return h.hexdigest()


def contract_selfcheck() -> list[str]:
    """合同自检：分类无重复、敏感表都在合同内、表数与基线声明一致时返回空列表。"""
    problems = []
    seen = {}
    for c in CATEGORIES:
        for t in c["tables"]:
            if t in seen:
                problems.append(f"{t} 同时属于 {seen[t]} 与 {c['key']}")
            seen[t] = c["key"]
    for t in sorted(SENSITIVE_TABLES):
        if t not in seen:
            problems.append(f"敏感表未纳入合同: {t}")
    if len(seen) != BASELINE_TABLE_COUNT:
        problems.append(f"合同表数 {len(seen)} ≠ 基线声明 {BASELINE_TABLE_COUNT}")
    problems += motion_status_selfcheck()
    return problems


def motion_status_selfcheck() -> list[str]:
    """任务状态集合自洽：在途 + 终态 = 全集，互不重叠，且不含臆造状态。"""
    problems = []
    inflight, terminal = set(MOTION_INFLIGHT_STATUSES), set(MOTION_TERMINAL_STATUSES)
    dup = inflight & terminal
    if dup:
        problems.append("任务状态同时被当作在途与终态: " + ", ".join(sorted(dup)))
    total = set(MOTION_TASK_STATUSES)
    miss = (inflight | terminal) - total
    if miss:
        problems.append("状态集合含未登记状态: " + ", ".join(sorted(miss)))
    unused = total - inflight - terminal
    if unused:
        problems.append("现役状态未分类（在途/终态）: " + ", ".join(sorted(unused)))
    return problems


def contract_doc() -> str:
    """人读的数据合同表（表/类别→用途→变更判据→消费方式）。"""
    lines = ["| 类别 | 表 | 用途 | 变更判据 | 本地消费 |", "|---|---|---|---|---|"]
    for c in CATEGORIES:
        lines.append(f"| {c['key']} | {', '.join(c['tables'])} | {c['purpose']} | "
                     f"{c['change']} | {c['localUse']} |")
    return "\n".join(lines)
