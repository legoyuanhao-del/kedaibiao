#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第四轮验收：按**已发布基线规则**跑整链（导出→传输→同步→读→周备→恢复）。

与前几轮的差别不是多写几条断言，而是判据来源换了：
  * 数据合同对齐现役 74 表（含 admin_sessions / account_* 登录态表）；
  * 动画选中直接调用基线 `freeze()` + `prepare_package()` 算当前来源绑定，
    只留 task.binding_json 等于该绑定、且按 (created_at,id) 最新的一件；
  * 读服务直读单条分析、字幕、附件、动画一律走基线可见规则与白名单；
  * 跨机传输只从导出目录取资源（源目录搬走后仍可完成）。

用例分组（对应《第四轮复核与固定接线要求》）：
  A 合同与水位   B 零传输   C 动画选中/权威清单   D 缺口   E 周备与恢复
  F 跨机与导出安全   G 挂载与入口顺序   H 周窗口   I 状态分账
  J 读服务边界   K 安全反例

测试入口指定隔离目录；需要 Node 复算绑定。
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parents[1]
SYNC = ROOT / "scripts" / "sync"
sys.path.insert(0, str(SYNC))
OUT_DIR = Path(os.environ["BILIUP_TEST_REPORT_DIR"])
OUT_DIR.mkdir(parents=True, exist_ok=True)
WORK = Path(os.environ["BILIUP_TEST_REPORT_DIR"]) / "work"

import baseline            # noqa: E402
import datalib             # noqa: E402
import export_bundle       # noqa: E402
import mirror_sync         # noqa: E402
import read_service        # noqa: E402
import statelib            # noqa: E402
import sync_once           # noqa: E402
import transfer            # noqa: E402
import weekly_backup       # noqa: E402
import mirrorlib as ml     # noqa: E402

RESULTS = []


def record(case: str, ok: bool, detail: str) -> None:
    RESULTS.append({"case": case, "pass": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {case} — {detail}")


@functools.lru_cache(maxsize=1)
def get_baseline() -> baseline.Baseline:
    return baseline.Baseline()


# ---------------------------------------------------------------------------
# 合成源：现有 74 表合同的子集 + 基线 SQL 真正引用到的表
# ---------------------------------------------------------------------------
DDL = {
    "videos": "id INTEGER PRIMARY KEY, bvid TEXT, page_number INTEGER DEFAULT 1, "
              "source_type TEXT DEFAULT 'part', parent_bvid TEXT, title TEXT, url TEXT, duration INTEGER, "
              "published_at TEXT, creator_id INTEGER, sub_category TEXT, "
              "sub_category_status TEXT, has_subtitle INTEGER DEFAULT 0",
    "creators": "id INTEGER PRIMARY KEY, name TEXT, mid TEXT",
    "creator_blocks": "mid TEXT PRIMARY KEY, status TEXT",
    "transcripts": "id INTEGER PRIMARY KEY, video_id INTEGER, source TEXT, language TEXT, "
                   "content_text TEXT, segments_json TEXT, created_at TEXT",
    "summaries": "id INTEGER PRIMARY KEY, video_id INTEGER, summary_type TEXT, model_provider TEXT, "
                 "model_name TEXT, content_markdown TEXT, content_json TEXT, "
                 "is_official INTEGER DEFAULT 0, publication_status TEXT DEFAULT 'published', "
                 "created_at TEXT",
    "analyses": "id INTEGER PRIMARY KEY, video_id INTEGER, video_type TEXT, "
                "prompt_template_id TEXT, model_provider TEXT, model_name TEXT, "
                "content_markdown TEXT, content_json TEXT, is_official INTEGER DEFAULT 0, "
                "publication_status TEXT DEFAULT 'published', "
                "version_status TEXT DEFAULT 'user', created_at TEXT",
    "artifacts": "id INTEGER PRIMARY KEY, video_id INTEGER, artifact_type TEXT, path TEXT, "
                 "format TEXT, title TEXT, updated_at TEXT",
    "motion_tasks": "id TEXT PRIMARY KEY, video_id INTEGER, status TEXT, mode TEXT, "
                    "binding_json TEXT, input_sha256 TEXT, input_json TEXT, "
                    "lease_id TEXT, lease_expires_at REAL, available_at REAL, "
                    "agent_id TEXT, attempt INTEGER, error_code TEXT, updated_at REAL, "
                    "created_at REAL",
    "motion_attempts": "id TEXT PRIMARY KEY, task_id TEXT, status TEXT",
    "motion_artifacts": "id TEXT PRIMARY KEY, task_id TEXT, status TEXT, storage_key TEXT, "
                        "title TEXT, manifest_json TEXT, binding_json TEXT, created_at REAL",
    "motion_agents": "id TEXT PRIMARY KEY, name TEXT",
    "users": "id INTEGER PRIMARY KEY, username TEXT",
    "credit_transactions": "id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL",
    "sessions": "id TEXT PRIMARY KEY, user_id INTEGER, created_at TEXT",
    "admin_sessions": "id TEXT PRIMARY KEY, token TEXT, created_at TEXT",
    "account_username_claims": "id INTEGER PRIMARY KEY, user_id INTEGER, username TEXT",
    "account_email_changes": "id INTEGER PRIMARY KEY, user_id INTEGER, email TEXT",
    "account_security_operations": "id INTEGER PRIMARY KEY, user_id INTEGER, action TEXT",
    "jobs": "id TEXT PRIMARY KEY, status TEXT",
    "prompt_templates": "id TEXT PRIMARY KEY, name TEXT",
    "knowledge_points": "id INTEGER PRIMARY KEY, title TEXT",
    "bv_merge_state": "bvid TEXT PRIMARY KEY, decision TEXT, updated_at REAL",
    "video_part_dispositions": "bvid TEXT, page_number INTEGER, disposition TEXT, "
                               "PRIMARY KEY(bvid,page_number)",
    "video_classifications": "id INTEGER PRIMARY KEY, video_id INTEGER, is_current INTEGER, "
                             "knowledge_status TEXT, created_at TEXT",
}


def _content_json(aid: int, status="completed", source_id=None, components=None) -> str:
    return json.dumps({"structure": {
        "status": status,
        "source_analysis_id": aid if source_id is None else source_id,
        "components": components if components is not None else
        [{"component_id": "c1", "kind": "logic", "title": "要点"}],
    }}, ensure_ascii=False)


def _analysis(aid, vid, markdown="分析正文", *, template="typed-writing:v1",
              is_official=1, version_status="current", publication_status="published",
              content_json=None):
    return {"id": aid, "video_id": vid, "markdown": markdown, "template": template,
            "is_official": is_official, "version_status": version_status,
            "publication_status": publication_status,
            "content_json": content_json if content_json is not None else _content_json(aid)}


def build_source(base: Path, *, videos=None, motions=None, artifacts=None,
                 extra_library=None,
                 path_prefix="/home/ubuntu/bili-learning-hub/data") -> Path:
    """videos: [{id,bvid,title,analyses:[...],non_knowledge,transcript,summary}]
    motions: [{id,key,created_at,files,video_id,binding:'current'|dict|None,status}]
    """
    base = Path(base)
    if base.exists():
        shutil.rmtree(base)
    (base / "library").mkdir(parents=True)
    con = sqlite3.connect(base / "app.db")
    for t, ddl in DDL.items():
        con.execute(f"CREATE TABLE {t} ({ddl})")
    con.execute("INSERT INTO creators(id,name,mid) VALUES(1,'测试UP','1001')")
    con.execute("INSERT INTO users(id,username) VALUES(1,'admin')")
    con.execute("INSERT INTO credit_transactions(user_id,amount) VALUES(1,10.0)")
    con.execute("INSERT INTO sessions(id,user_id,created_at) VALUES('s1',1,'2026-11-20')")
    con.execute("INSERT INTO admin_sessions(id,token,created_at) VALUES('as1','tok','2026-11-20')")
    con.execute("INSERT INTO jobs(id,status) VALUES('job-1','done')")
    con.execute("INSERT INTO prompt_templates(id,name) VALUES('typed-writing:v1','正式分析')")

    videos = videos or [{"id": 100, "bvid": "BV1aaaaaaaaa", "title": "样本视频",
                         "analyses": [_analysis(1, 100, "分析第一版")]}]
    bindings = {}
    for v in videos:
        vid = v["id"]
        con.execute("INSERT INTO videos(id,bvid,page_number,source_type,title,url,duration,"
                    "published_at,creator_id) VALUES(?,?,?,?,?,?,?,?,1)",
                    (vid, v.get("bvid", "BV1aaaaaaaaa"), v.get("page_number", 1),
                     v.get("source_type", "part"), v.get("title", "样本视频"),
                     f"https://b23.tv/{v.get('bvid', 'BV1aaaaaaaaa')}", 600, "2026-11-01"))
        con.execute("INSERT INTO transcripts(video_id,source,language,content_text,segments_json,"
                    "created_at) VALUES(?,?,?,?,?,?)",
                    (vid, "bilibili", "zh", v.get("transcript", "字幕第一版"),
                     '[{"start":0,"end":1,"text":"第一版"}]', "2026-11-20T10:00:00"))
        con.execute("INSERT INTO summaries(video_id,summary_type,model_provider,model_name,"
                    "content_markdown,content_json,is_official,publication_status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (vid, "full", "test", "m1", v.get("summary", "梳理第一版"), '{"v":1}',
                     v.get("summary_official", 1), v.get("summary_published", "published"),
                     "2026-11-20T11:00:00"))
        for a in v["analyses"]:
            con.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,"
                        "model_provider,model_name,content_markdown,content_json,is_official,"
                        "publication_status,version_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (a["id"], vid, "知识类", a["template"], "test", "m1", a["markdown"],
                         a["content_json"], a["is_official"], a["publication_status"],
                         a["version_status"], "2026-11-20T12:00:00"))
        if v.get("non_knowledge"):
            con.execute("INSERT INTO video_classifications(video_id,is_current,knowledge_status,"
                        "created_at) VALUES(?,1,'non_knowledge','2026-11-21')", (vid,))
        if v.get("hidden"):
            con.execute("UPDATE videos SET sub_category='非知识类', sub_category_status="
                        "'not_recommended' WHERE id=?", (vid,))
        con.commit()
        # 当前来源绑定：直接走基线 freeze()（含 legacy NULL 处理）
        try:
            bindings[vid] = get_baseline().freeze_binding(con, vid)
        except baseline.BaselineError:
            bindings[vid] = None

    for atype, fmt, name, data, vid in (artifacts or []):
        rel = f"library/测试UP/{name}"
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        con.execute("INSERT INTO artifacts(video_id,artifact_type,path,format,title) "
                    "VALUES(?,?,?,?,?)", (vid, atype, f"{path_prefix}/{rel}", fmt, atype))

    for rel, data in (extra_library or {}).items():
        p = base / "library" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    for m in motions or []:
        files = {}
        for name, data in m["files"].items():
            rel = f"motion/artifacts/{m['key']}/{name}"
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            files[name] = {"path": name, "bytes": len(data),
                           "sha256": hashlib.sha256(data).hexdigest()}
        manifest = json.dumps({"files": list(files.values())}, ensure_ascii=False)
        binding = m.get("binding", "current")
        if binding == "current":
            binding = bindings.get(m.get("video_id", videos[0]["id"]))
        body = json.dumps(binding, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")) if binding is not None else "null"
        con.execute("INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,input_sha256,"
                    "created_at) VALUES(?,?,?,?,?,?,?)",
                    (m["id"], m.get("video_id", videos[0]["id"]),
                     m.get("task_status", "integrated"), m.get("mode", "manual"), body,
                     "input-" + m["id"], m.get("created_at", 1000.0)))
        con.execute("INSERT INTO motion_attempts(id,task_id,status) VALUES(?,?,?)",
                    (f"att-{m['id']}", m["id"], "succeeded"))
        con.execute("INSERT INTO motion_artifacts(id,task_id,status,storage_key,title,"
                    "manifest_json,binding_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (m["id"], m["id"], m.get("status", "integrated"), m["key"],
                     m.get("title", "动画"), manifest, body, m.get("created_at", 1000.0)))
    con.commit()
    con.close()

    (base / "llm_calls.db").write_bytes(b"")
    c = sqlite3.connect(base / "llm_calls.db")
    c.execute("CREATE TABLE calls(id INTEGER PRIMARY KEY, model TEXT, tokens INTEGER)")
    c.execute("CREATE TABLE c4_stage_runs(id TEXT PRIMARY KEY)")
    c.execute("INSERT INTO calls(model,tokens) VALUES('m1',100)")
    c.commit(); c.close()
    return base


class Env:
    def __init__(self, base: Path, *, create=True):
        self.base = base
        self.source = base / "source"
        self.export = base / "export"
        self.cache = base / "cache"
        self.root = base / "root"
        if create:
            self.root.mkdir(parents=True, exist_ok=True)

    def refresh(self, force_db=False):
        ex = export_bundle.build(self.source, self.export,
                                 allow_partial_schema=True, allowed_mounts=None)
        tr = transfer.run(self.export, self.cache, force_db=force_db)
        return ex, tr

    def sync(self, **kw):
        return mirror_sync.run(self.cache, self.root, allowed_roots=[self.root],
                               allow_unverified_mount=True, **kw)

    def weekly(self, week=None, **kw):
        return weekly_backup.run(self.cache, self.root, week=week,
                                 allowed_roots=[self.root],
                                 allow_unverified_mount=True, **kw)


def gens(root: Path) -> list[str]:
    m = root / "mirror"
    return sorted(p.name for p in m.iterdir()
                  if p.is_dir() and p.name.startswith("gen-")) if m.is_dir() else []


def _http(port: int, path: str, method="GET", headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{quote(path, safe='/?&=')}",
                                 method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


# ---------------------------------------------------------------------------
def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    print(f"执行现场: {WORK}；基线规则指纹={get_baseline().fingerprint[:16]}")

    # ===== A. 合同与内容水位 =====
    env = Env(WORK / "a")
    build_source(env.source,
                 artifacts=[("transcript", "md", "原文_BV1xx_transcript.md", b"TRANSCRIPT-FILE", 100),
                            ("quick_summary", "md", "速览_BV1xx.md", b"QUICK", 100),
                            ("video_note", "md", "笔记_BV1xx.md", b"NOTE", 100)],
                 motions=[{"id": "art-1", "key": "sk-1", "created_at": 1000.0,
                           "files": {"index.html": b"<h1>v1</h1>", "app.js": b"console.log(1)"}}])
    ex, tr = env.refresh()
    r1 = env.sync()
    mani1 = ml.current_manifest(env.root / "mirror")
    record("A0 整链首轮同步（现役合同）",
           r1["result"] == "changed" and len(mani1["dbFingerprints"]) == 2
           and r1["selected"] == ["art-1"],
           f"导出 {ex['files']} 件/{ex['assetBytes']}B、传输 {tr['filesCopied']} 件、"
           f"选中 {r1['selected']}、双库 {sorted(mani1['dbFingerprints'])}")

    c = sqlite3.connect(env.source / "app.db")
    audit = datalib.audit_contract(c)
    c.close()
    record("A1 现役登录态表（admin_sessions）被合同接收",
           audit["unknown"] == [] and "admin_sessions" in audit["present"],
           f"present={len(audit['present'])} unknown={audit['unknown']} "
           f"absent={len(audit['absent'])}（合同表 {audit['contractTables']}）")
    record("A2 合同自检（无重复分类 / 敏感表已登记 / 表数=基线）",
           datalib.contract_selfcheck() == [],
           f"selfcheck={datalib.contract_selfcheck()}，表数={len(datalib.TABLE_TO_CATEGORY)}")

    def edit(sql, params=()):
        cc = sqlite3.connect(env.source / "app.db")
        cc.execute(sql, params); cc.commit(); cc.close()

    edit("UPDATE transcripts SET content_text='字幕第二版' WHERE video_id=100")
    env.refresh(); r2 = env.sync()
    m2 = ml.current_manifest(env.root / "mirror")
    record("A3 字幕表修改触发同步", r2["result"] == "changed"
           and "transcript" in m2["contentWatermark"]["categories"], f"result={r2['result']}")

    edit("UPDATE summaries SET content_markdown='梳理第二版' WHERE video_id=100")
    env.refresh(); r3 = env.sync()
    record("A4 全文梳理修改触发同步", r3["result"] == "changed", f"result={r3['result']}")

    edit("UPDATE analyses SET content_markdown='分析第二版' WHERE video_id=100")
    env.refresh(); r4 = env.sync()
    record("A5 专题正文修改触发同步", r4["result"] == "changed", f"result={r4['result']}")

    cc = sqlite3.connect(env.source / "app.db")
    cc.execute("CREATE TABLE future_feature(id INTEGER PRIMARY KEY, payload TEXT)")
    cc.execute("INSERT INTO future_feature(payload) VALUES('x')")
    cc.commit(); cc.close()
    try:
        export_bundle.build(env.source, WORK / "a" / "export-drift",
                            allow_partial_schema=True)
        drift_rejected = False
    except datalib.ContractDrift:
        drift_rejected = True
    cc = sqlite3.connect(env.source / "app.db")
    cc.execute("DROP TABLE future_feature"); cc.commit(); cc.close()
    record("A6 未分类表拒绝同步（合同漂移）", drift_rejected,
           "unknown table → ContractDrift，不静默漏同步")

    # ===== B. 无变化 0 传输 =====
    before = gens(env.root)
    ex, tr = env.refresh()
    r5 = env.sync()
    after = gens(env.root)
    record("B1 无变化 0 业务字节且不新生代次",
           tr["bytesRead"] == 0 and tr["filesCopied"] == 0 and tr["dbCopied"] == []
           and r5["result"] == "nochange" and before == after,
           f"bytesRead={tr['bytesRead']} result={r5['result']} 代次数={len(after)}")

    # ===== C. 动画选中与权威清单（基线规则）=====
    # C1 同 binding 多次任务 → 取最新
    env2 = Env(WORK / "c1")
    build_source(env2.source, motions=[
        {"id": "z-old", "key": "sk-old", "created_at": 1000.0,
         "files": {"index.html": b"OLD"}},
        {"id": "a-new", "key": "sk-new", "created_at": 2000.0,
         "files": {"index.html": b"NEW"}},
    ])
    env2.refresh(); rc1 = env2.sync()
    record("C1 同来源多次发布取最新一件", rc1["selected"] == ["a-new"],
           f"selected={rc1['selected']}（UUID 倒序不参与排序）")

    # C2 同视频新旧来源 binding → 只留当前来源
    env2b = Env(WORK / "c2")
    build_source(env2b.source,
                 videos=[{"id": 100, "bvid": "BV1bbbbbbbbb", "title": "换版视频",
                          "analyses": [_analysis(1, 100, "旧版正文")]}],
                 motions=[{"id": "art-old", "key": "sk-old-src", "created_at": 1000.0,
                           "files": {"index.html": b"OLDSRC"}}])
    # 来源换版：旧版转 superseded，新版成为当前公开官方来源
    cc = sqlite3.connect(env2b.source / "app.db")
    with cc:
        cc.execute("UPDATE analyses SET version_status='superseded' WHERE id=1")
        cc.execute("INSERT INTO analyses(id,video_id,video_type,prompt_template_id,"
                   "model_provider,model_name,content_markdown,content_json,is_official,"
                   "publication_status,version_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (2, 100, "知识类", "typed-writing:v1", "test", "m1", "新版正文",
                    _content_json(2), 1, "published", "current", "2026-11-21T12:00:00"))
    cc.close()
    con_b = sqlite3.connect(f"file:{env2b.source / 'app.db'}?mode=ro", uri=True)
    try:
        new_binding = get_baseline().freeze_binding(con_b, 100)
    finally:
        con_b.close()
    new_body = json.dumps(new_binding, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    new_file = b"NEW"
    cc = sqlite3.connect(env2b.source / "app.db")
    with cc:
        cc.execute("INSERT INTO motion_tasks(id,video_id,status,mode,binding_json,input_sha256,"
                   "created_at) VALUES('art-new',100,'integrated','manual',?,?,2000.0)",
                   (new_body, "i-new"))
        cc.execute("INSERT INTO motion_artifacts(id,task_id,status,storage_key,title,"
                   "manifest_json,binding_json,created_at) VALUES("
                   "'art-new','art-new','integrated','sk-new-src','动画',?,?,2000.0)",
                   (json.dumps({"files": [{"path": "index.html", "bytes": len(new_file),
                                           "sha256": hashlib.sha256(new_file).hexdigest()}]}),
                    new_body))
    cc.commit(); cc.close()
    p = env2b.source / "motion/artifacts/sk-new-src/index.html"
    p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(new_file)
    env2b.refresh(); rc2 = env2b.sync()
    auth2 = json.loads((env2b.cache / "authority.json").read_text(encoding="utf-8"))
    excluded_rules = {x["id"]: x["reason"] for x in auth2["excludedByRule"]}
    record("C2 同视频新旧来源只留当前来源一件",
           rc2["selected"] == ["art-new"] and excluded_rules.get("art-old") == "binding-not-current",
           f"selected={rc2['selected']}，排除={excluded_rules}")

    # C3 M3发布契约：未经过源端启动迁移的 NULL 不能凭空当 published。
    # 实际启动归一旧 NULL 的兼容已在 test_m3_contract 验证；同步不擅改源快照。
    env3 = Env(WORK / "c3")
    build_source(env3.source,
                 videos=[{"id": 100, "bvid": "BV1ccccccccc", "title": "legacy",
                          "analyses": [_analysis(1, 100, "老数据正文",
                                                 publication_status=None)]}],
                 motions=[{"id": "art-null", "key": "sk-null",
                           "files": {"index.html": b"NULL"}}])
    env3.refresh(); rc3 = env3.sync()
    record("C3 未归一发布状态不选动画（M3当前正式契约）", rc3["selected"] == [],
           f"selected={rc3['selected']}")

    # C4 非知识视频 / 未发布来源 → 不选，且如实记录原因
    env4 = Env(WORK / "c4")
    build_source(env4.source,
                 videos=[{"id": 100, "bvid": "BV1ddddddddd", "title": "非知识",
                          "non_knowledge": True,
                          "analyses": [_analysis(1, 100, "非知识正文")]},
                         {"id": 200, "bvid": "BV1eeeeeeeee", "title": "草稿",
                          "analyses": [_analysis(2, 200, "草稿正文",
                                                 publication_status="draft")]}],
                 motions=[{"id": "art-nk", "key": "sk-nk", "video_id": 100,
                           "files": {"index.html": b"NK"}},
                          {"id": "art-dr", "key": "sk-dr", "video_id": 200,
                           "files": {"index.html": b"DR"}}])
    env4.refresh()
    auth4 = json.loads((env4.cache / "authority.json").read_text(encoding="utf-8"))
    env4.sync()
    reasons = {x["videoId"]: x["reason"] for x in auth4["sourceNotReady"]}
    record("C4 非知识/未发布来源不选动画并记原因",
           auth4["selected"] == [] and 100 in reasons and 200 in reasons,
           f"selected={auth4['selected']} reasons={reasons}")

    # C5 撤回作品退出可见集
    env5 = Env(WORK / "c5")
    build_source(env5.source,
                 motions=[{"id": "art-w", "key": "sk-w", "files": {"index.html": b"W"}},
                          {"id": "art-with", "key": "sk-withdrawn", "status": "withdrawn",
                           "created_at": 3000.0, "files": {"index.html": b"WX"}}])
    env5.refresh(); rc5 = env5.sync()
    record("C5 撤回作品不进入选中", rc5["selected"] == ["art-w"],
           f"selected={rc5['selected']}")

    # C6 坏内容声明（structure 未完成）→ 不选
    env6 = Env(WORK / "c6")
    build_source(env6.source,
                 videos=[{"id": 100, "bvid": "BV1fffffffff", "title": "坏结构",
                          "analyses": [_analysis(1, 100, "正文",
                                                 content_json=_content_json(1, status="draft"))]}],
                 motions=[{"id": "art-bad", "key": "sk-bad",
                           "files": {"index.html": b"BAD"}}])
    env6.refresh()
    auth6 = json.loads((env6.cache / "authority.json").read_text(encoding="utf-8"))
    env6.sync()
    record("C6 坏内容声明（structure 未完成）不选并记原因",
           auth6["selected"] == [] and auth6["sourceNotReady"]
           and "structure is not completed" in auth6["sourceNotReady"][0]["reason"],
           f"reason={auth6['sourceNotReady'][0]['reason'] if auth6['sourceNotReady'] else None}")

    # C7/C8/C9 权威清单校验（基于 C2 的批次：selected=[art-new]，库内仍有 art-old）
    auth = auth2
    for name, mutate, expect in [
        ("C7 权威清单 snapshotId 不符被拒",
         lambda a: a.update({"snapshotId": "0" * 64}), "batch"),
        ("C8 权威清单同视频多件被拒",
         lambda a: a.update({"selected": ["art-new", "art-old"],
                             "bindingByArtifact": {**a["bindingByArtifact"],
                                                   "art-old": a["bindingByArtifact"]["art-new"]}}),
         "same-video"),
        ("C9 基线规则指纹不一致被拒",
         lambda a: a.update({"ruleFingerprint": "deadbeef"}), "rule"),
    ]:
        bad = json.loads(json.dumps(auth))
        mutate(bad)
        path = WORK / f"{name.split()[0]}.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        try:
            env2b.sync(authority_path=path)
            rejected, msg = False, ""
        except ml.AuthorityError as exc:
            rejected, msg = True, str(exc)
        ok = rejected and any(k in msg for k in (
            {"batch": ("批次",), "same-video": ("同一视频", "不可用作品"),
             "rule": ("基线规则指纹",)}[expect]))
        record(name, ok, f"{msg[:80]}")

    # ===== D. 缺口与周备拒绝 =====
    env7 = Env(WORK / "d")
    build_source(env7.source,
                 artifacts=[("transcript", "md", "原文_transcript.md", b"ATTACH", 100),
                            ("video_note", "md", "笔记.md", b"NOTE", 100)],
                 motions=[{"id": "art-d", "key": "sk-d",
                           "files": {"index.html": b"<h1>d</h1>", "app.js": b"JS"}}])
    (env7.source / "library/测试UP/笔记.md").unlink()
    (env7.source / "motion/artifacts/sk-d/app.js").unlink()
    ex7, tr7 = env7.refresh()
    record("D1 导出前文件丢失被列为缺口",
           (not ex7["complete"]) and ex7["refGaps"] == 2,
           f"complete={ex7['complete']} gaps={ex7['refGaps']}: "
           + " | ".join(g.split("（")[0] for g in ex7["gapSamples"]))
    try:
        env7.weekly(week="2026-W47"); weekly_blocked = False
    except RuntimeError as exc:
        weekly_blocked = "拒绝生成新的完整恢复点" in str(exc)
    record("D2 缺口时周备拒绝声称完整", weekly_blocked
           and not (env7.root / "weekly" / "2026-W47" / "meta.json").is_file(),
           "抛错且无 status=complete 的恢复点")
    try:
        env7.sync(); lib_gap_rejected = False
    except RuntimeError as exc:
        lib_gap_rejected = "源端附件引用缺失" in str(exc)
    record("D3 附件引用缺失不发布镜像", lib_gap_rejected, "保留上一版，等源端恢复")

    # ===== E. 周备与恢复复核 =====
    env8 = Env(WORK / "e")
    build_source(env8.source,
                 artifacts=[("transcript", "md", "原文.md", b"ATTACH-1", 100),
                            ("video_note", "md", "笔记.md", b"NOTE-1", 100)],
                 motions=[{"id": "art-e", "key": "sk-e",
                           "files": {"index.html": b"<h1>e</h1>", "app.js": b"JS-E"}}])
    env8.refresh(); re8 = env8.weekly(week="2026-W46")
    point = env8.root / "weekly" / "2026-W46"
    record("E1 周备生成并完整恢复验证",
           re8["result"] == "created" and re8["restore"]
           and (point / "llm_calls.db").is_file()
           and (point / "library/测试UP/笔记.md").is_file()
           and (point / "motion/artifacts/sk-e/app.js").is_file(),
           f"fileCount={re8['fileCount']} dbs={re8['dbs']}")
    (point / "llm_calls.db").unlink()
    rv = ml.restore_verify(point)
    record("E2 同周复核发现副库被删", (not rv["ok"]) and any(
        "llm_calls.db" in x for x in rv["problems"]), f"{rv['problems'][:2]}")
    again = env8.weekly(week="2026-W46")
    record("E3 检出不完整后按源重建", again["result"] == "created"
           and (point / "llm_calls.db").is_file() and ml.restore_verify(point)["ok"],
           "重建后完整，未用 restoreVerified 掩盖")
    other = WORK / "other.db"
    cc = sqlite3.connect(other); cc.execute("CREATE TABLE t(x)")
    cc.execute("INSERT INTO t VALUES(1)"); cc.commit(); cc.close()
    shutil.copy2(other, point / "app.db")
    rv2 = ml.restore_verify(point)
    record("E4 同周复核识别主库被替换", (not rv2["ok"]) and any(
        "不是当时冻结的那份数据" in x for x in rv2["problems"]), f"{rv2['problems'][:2]}")
    env8.weekly(week="2026-W46")
    (point / "library/测试UP/笔记.md").unlink()
    rv3 = ml.restore_verify(point)
    record("E5 同周复核发现附件被删", (not rv3["ok"]) and any(
        "笔记.md" in x for x in rv3["problems"]), f"{rv3['problems'][:2]}")
    env8.weekly(week="2026-W46")

    # ===== F. 跨机传输与导出安全 =====
    env9 = Env(WORK / "f")
    build_source(env9.source,
                 artifacts=[("video_note", "md", "跨机笔记.md", b"CROSS-MACHINE", 100)],
                 motions=[{"id": "art-x", "key": "sk-x",
                           "files": {"index.html": b"<h1>x</h1>", "app.js": b"JS-X"}}])
    ex9 = export_bundle.build(env9.source, env9.export, allow_partial_schema=True)
    moved = env9.source.with_name("source-offline")
    os.rename(env9.source, moved)          # 模拟搬到另一台机器：原绝对路径不可读
    try:
        tr9 = transfer.run(env9.export, env9.cache, force_db=True)
        cross_ok, cross_detail = True, f"bytesRead={tr9['bytesRead']} 件={tr9['filesCopied']}"
    except Exception as exc:
        cross_ok, cross_detail = False, f"{type(exc).__name__}: {exc}"
    finally:
        os.rename(moved, env9.source)
    rec_ok = False
    if cross_ok:
        cache_note = env9.cache / "library/测试UP/跨机笔记.md"
        cache_motion = env9.cache / "motion/artifacts/sk-x/index.html"
        rec_ok = cache_note.is_file() and cache_note.read_bytes() == b"CROSS-MACHINE" \
            and cache_motion.is_file() and cache_motion.read_bytes() == b"<h1>x</h1>"
    record("F1 跨机传输（源目录不可读）仍能取到附件与动画",
           cross_ok and rec_ok, cross_detail + "；导出目录自带 files/ 资源")

    # F2 导出目录被改动（批次内文件被替换）→ 传输必须拒绝
    export_bundle.build(env9.source, env9.export, allow_partial_schema=True)
    (env9.export / "files/library/测试UP/跨机笔记.md").write_bytes(b"TAMPERED-EXPORT")
    try:
        # 空缓存强制从导出目录取资源，才能暴露"批次内被替换"
        transfer.run(env9.export, env9.base / "cache-f2", force_db=True)
        tamper_rejected = False
        tamper_msg = "未抛错"
    except RuntimeError as exc:
        tamper_rejected = "与导出清单不符" in str(exc)
        tamper_msg = str(exc)[:80]
    record("F2 导出批次内资源被改动时传输拒绝", tamper_rejected, tamper_msg)

    # F3 冻结后又改源（复制期变化）→ 导出必须拒绝，不能把半新半旧当合格批次
    export_bundle.build(env9.source, env9.export, allow_partial_schema=True)
    orig_copy = export_bundle._copy_asset

    def racing_copy(src, dst, expect):
        if src.name == "跨机笔记.md":
            src.write_bytes(b"RACED-DURING-EXPORT")
        return orig_copy(src, dst, expect)

    export_bundle._copy_asset = racing_copy
    try:
        export_bundle.build(env9.source, env9.export, allow_partial_schema=True)
        race_rejected, race_msg = False, "未抛错"
    except RuntimeError as exc:
        race_rejected = "导出过程中变化" in str(exc)
        race_msg = str(exc)[:90]
    finally:
        export_bundle._copy_asset = orig_copy
    record("F3 复制期间源文件变化被拒（冻结清单逐件核）", race_rejected, race_msg)

    # F4 导出目录 = 源根 / 源根祖先 → 写之前就拒绝，源数据必须完好
    db_before = hashlib.sha256((env9.source / "app.db").read_bytes()).hexdigest()
    try:
        export_bundle.build(env9.source, env9.source, allow_partial_schema=True)
        self_export_rejected = False
    except RuntimeError as exc:
        self_export_rejected = "拒绝" in str(exc)
    try:
        export_bundle.build(env9.source, env9.source.parent, allow_partial_schema=True)
        ancestor_rejected = False
    except RuntimeError as exc:
        ancestor_rejected = "拒绝" in str(exc)
    db_after = hashlib.sha256((env9.source / "app.db").read_bytes()).hexdigest()
    record("F4 导出目录等于/包含源根时先拒绝且源数据完好",
           self_export_rejected and ancestor_rejected and db_before == db_after,
           f"self={self_export_rejected} ancestor={ancestor_rejected} 源库未变={db_before == db_after}")

    # ===== G. 挂载与入口顺序 =====
    try:
        mirror_sync.run(env9.cache, env9.root, allowed_roots=[env9.root],
                        allowed_mounts=["/Volumes/definitely-not-mounted"])
        mount_rejected = False
    except RuntimeError as exc:
        mount_rejected = "挂载" in str(exc)
    record("G1 未挂载/错挂载点被拒", mount_rejected, "登记挂载点校验失败即拒绝")

    try:
        mirror_sync.run(env9.cache, env9.root, allowed_roots=[env9.root])
        unverified_rejected = False
    except RuntimeError as exc:
        unverified_rejected = "allow-unverified" in str(exc) or "allowed-mount" in str(exc)
    record("G2 生产必须显式挂载白名单", unverified_rejected, "未给 --allowed-mount 且未显式测试标记 → 拒绝")

    stage = env9.root / "mirror" / ".stage-sync"
    stage.mkdir(parents=True)
    try:
        mirror_sync.run(stage, env9.root, allowed_roots=[env9.root],
                        allow_unverified_mount=True)
        overlap_rejected = False
    except RuntimeError:
        overlap_rejected = True
    record("G3 源与暂存/镜像重叠被拒", overlap_rejected, "源恰为镜像暂存目录时先删输入的风险已封堵")

    env10 = Env(WORK / "g", create=False)
    try:
        sync_once.hourly(mode="file", root=env10.root, cache=env10.cache,
                         export_dir=env10.export, allowed_roots=[env10.root],
                         allowed_mounts=["/Volumes/definitely-not-mounted"],
                         data=env9.source, allow_partial=True)
        entry_rejected = False
    except RuntimeError as exc:
        entry_rejected = "挂载" in str(exc)
    record("G4 入口在挂载校验失败时不创建任何目录",
           entry_rejected and not env10.root.exists() and not env10.export.exists()
           and not env10.cache.exists(),
           f"root存在={env10.root.exists()} export存在={env10.export.exists()}")

    mount_point = ml.mount_identity(env8.root)["mountPoint"]
    if ml.mount_identity(env8.root)["isMount"]:
        env8.refresh()
        rm = mirror_sync.run(env8.cache, env8.root, allowed_roots=[env8.root],
                             allowed_mounts=[mount_point])
        mani = ml.current_manifest(env8.root / "mirror")
        record("G5 真实挂载点校验通过并记录",
               rm["result"] in ("changed", "nochange")
               and mani["mount"]["verified"] is True
               and mani["mount"]["mountPoint"] == mount_point,
               f"mountPoint={mount_point}")
    else:
        record("G5 真实挂载点校验通过并记录", False,
               f"执行现场未在独立挂载卷（{mount_point}）")

    # ===== H. 五周窗口 / ISO53 =====
    env11 = Env(WORK / "h")
    build_source(env11.source)
    env11.refresh()
    for w in ["2026-W44", "2026-W45", "2026-W46", "2026-W47", "2026-W48"]:
        env11.weekly(week=w)
    gaps = statelib.compute_gaps(env11.root / "weekly", "2026-W48", 5)
    record("H1 五周窗口与 ISO53",
           statelib.prev_week_key("2027-W01") == "2026-W53"
           and gaps["complete"] and len(gaps["present"]) == 5,
           f"2027-W01 上一层={statelib.prev_week_key('2027-W01')}")
    for w in ["2026-W44", "2026-W45"]:
        shutil.rmtree(env11.root / "weekly" / w)
    gaps2 = statelib.compute_gaps(env11.root / "weekly", "2026-W48", 5)
    record("H2 离线漏周如实显示缺口", set(gaps2["missing"]) == {"2026-W44", "2026-W45"}
           and not gaps2["complete"], f"missing={gaps2['missing']}")

    # ===== I. 状态分账 =====
    for _ in range(2):
        statelib.record_check(env11.root, scope="hourly", ok=False, watermark=None,
                              content_changed=False, kind="hourly", error="模拟失败")
    statelib.record_check(env11.root, scope="weekly", ok=True, watermark="w",
                          content_changed=False, kind="weekly-new", week="2026-W48")
    st = statelib.load_status(env11.root)
    from sync_status import build as build_status
    shown = build_status(env11.root)
    record("I1 周备成功不清零小时失败", st["hourly"]["consecutiveFailures"] == 2
           and shown["stale"] and shown["needsAttention"],
           f"hourly 失败={st['hourly']['consecutiveFailures']}")

    # ===== J. 读服务边界 =====
    env12 = Env(WORK / "j")
    build_source(env12.source,
                 videos=[{"id": 100, "bvid": "BV1jjjjjjjjj", "title": "公开视频",
                          "analyses": [_analysis(1, 100, "公开分析正文")]},
                         {"id": 200, "bvid": "BV1kkkkkkkkk", "title": "候选视频",
                          "analyses": [_analysis(2, 200, "未发布候选正文",
                                                 publication_status="draft")]},
                         {"id": 300, "bvid": "BV1lllllllll", "title": "非知识视频",
                          "non_knowledge": True,
                          "analyses": [_analysis(3, 300, "非知识正文")]}],
                 artifacts=[("transcript", "md", "原文_J.md", b"ATTACH-J", 100)],
                 motions=[{"id": "art-j", "key": "sk-j",
                           "files": {"index.html": b"<h1>J1</h1>", "app.js": b"JS-J"}}],
                 extra_library={"测试UP/孤儿.md": b"ORPHAN"})
    env12.refresh(); env12.sync()
    httpd, reader = read_service.make_server(env12.root, port=0)
    reader.start()
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        code, body, _ = _http(port, "/healthz")
        health = json.loads(body)
        _, body_v, _ = _http(port, "/api/videos/100")
        detail = json.loads(body_v)
        art_rel = next(a["path"] for a in detail["artifacts"] if a["available"])
        code_f, body_f, _ = _http(port, "/files/" + art_rel)
        code_p, body_p, _ = _http(port, "/api/videos", method="POST")
        record("J1 读服务输出正文/字幕/附件",
               code == 200 and health["ok"]
               and detail["analyses"][0]["content_markdown"] == "公开分析正文"
               and detail["transcript"]["content_text"] == "字幕第一版"
               and body_f == b"ATTACH-J",
               f"health={health['generation']} 附件={art_rel}")
        record("J2 读服务拒绝写入/任务", code_p == 405, f"POST → {code_p}")

        code_a, _, _ = _http(port, "/api/analyses/2")
        _, body_200, _ = _http(port, "/api/videos/200")
        d200 = json.loads(body_200) if body_200 else {}
        record("J3 未发布候选分析不外发",
               code_a == 404 and d200.get("analyses") == [],
               f"analyses/2={code_a} 视频200分析数={len(d200.get('analyses') or [])}")

        code_db, _, _ = _http(port, "/files/app.db")
        code_auth, _, _ = _http(port, "/files/authority.json")
        code_mani, _, _ = _http(port, "/files/manifest.json")
        record("J4 数据库与批次清单不可下载",
               code_db == 404 and code_auth == 404 and code_mani == 404,
               f"app.db={code_db} authority.json={code_auth} manifest.json={code_mani}")

        code_orphan, _, _ = _http(port, "/files/library/测试UP/孤儿.md")
        code_rawmotion, _, _ = _http(port, "/files/motion/artifacts/sk-j/index.html")
        code_trav1, _, _ = _http(port, "/files/library/../../app.db")
        code_trav2, _, _ = _http(port, "/api/motion-assets/art-j/../../app.db")
        code_unknown, _, _ = _http(port, "/api/motion-assets/not-selected/index.html")
        record("J5 孤儿/裸动画/路径绕过/未选中作品均不可取",
               code_orphan == 404 and code_rawmotion in (403, 404)
               and code_trav1 == 404 and code_trav2 == 404 and code_unknown == 404,
               f"孤儿={code_orphan} 裸动画={code_rawmotion} 越权1={code_trav1} "
               f"越权2={code_trav2} 未选中={code_unknown}")

        code_nk, body_nk, _ = _http(port, "/api/videos/300")
        code_nkt, _, _ = _http(port, "/api/transcripts/300")
        nk = json.loads(body_nk) if code_nk == 200 else {}
        record("J6 非知识视频正文不下发",
               code_nkt == 404 and nk.get("contentAvailable") is False
               and nk.get("analyses") == [] and nk.get("transcript") is None,
               f"detail={code_nk} contentAvailable={nk.get('contentAvailable')} transcript={code_nkt}")

        code_pl, body_pl, hdr_pl = _http(port, "/api/motion-player/art-j")
        code_doc, _, _ = _http(port, "/api/motion-assets/art-j/index.html",
                               headers={"Sec-Fetch-Dest": "document"})
        code_as, body_as, hdr_as = _http(port, "/api/motion-assets/art-j/index.html")
        record("J7 动画走固定沙箱播放器，不裸发同源文档",
               code_pl == 200 and "Content-Security-Policy" in hdr_pl
               and code_doc == 403 and code_as == 200
               and body_as == b"<h1>J1</h1>"
               and "sandbox" in hdr_as.get("Content-Security-Policy", ""),
               f"player={code_pl} 文档打开={code_doc} 资源={code_as}")

        cc = sqlite3.connect(env12.source / "app.db")
        cc.execute("UPDATE analyses SET content_markdown='公开分析第二版' WHERE id=1")
        cc.commit(); cc.close()
        env12.refresh(); env12.sync()
        _, body_v2, _ = _http(port, "/api/videos/100")
        detail2 = json.loads(body_v2)
        record("J8 换代后无需重启读到新内容",
               detail2["analyses"][0]["content_markdown"] == "公开分析第二版"
               and detail2["generation"] != detail["generation"],
               f"{detail['generation']} → {detail2['generation']}")
    finally:
        reader.stop()
        httpd.shutdown()
        httpd.server_close()

    # ===== 汇总 =====
    passed = sum(1 for r in RESULTS if r["pass"])
    bl = get_baseline()
    summary = {
        "version": "v5-baseline-chain",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "workdir": str(WORK),
        "baseline": {"commit": datalib.BASELINE_COMMIT,
                     "release": datalib.BASELINE_RELEASE,
                     "ruleFingerprint": bl.fingerprint,
                     "sourceHashes": bl.sourceHashes,
                     "registryHash": bl.registryHash},
        "total": len(RESULTS), "passed": passed, "failed": len(RESULTS) - passed,
        "cases": RESULTS,
        "covers": {
            "review4_P1_1_baseline_and_contract": ["A0", "A1", "A2", "A6", "C1", "C2",
                                                   "C3", "C4", "C5", "C6"],
            "review4_P1_2_authority_same_batch": ["C7", "C8", "C9"],
            "review4_P1_3_read_scope": ["J3", "J4", "J5", "J6", "J7"],
            "review4_P1_4_cross_machine_assets": ["F1", "F2", "F3"],
            "review4_P1_5_entry_safety_order": ["F4", "G1", "G2", "G3", "G4"],
            "content_watermark": ["A3", "A4", "A5", "B1"],
            "restore_expected_set": ["D1", "D2", "D3", "E1", "E2", "E3", "E4", "E5"],
            "week_window_status": ["H1", "H2", "I1"],
            "read_service_chain": ["J1", "J2", "J8"],
        },
        "notCovered": [
            "生产 VPS ssh 受限出口实连（未连生产；本地只验 file 模式与清单协议）",
            "生产全量库整链（fixture 为合同表子集，需 --allow-partial-schema）",
            "线上 launcher/端口替换（本轮不切换线上服务与定时任务）",
        ],
    }
    (OUT_DIR / "fixture-results-v5.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(RESULTS)} 通过；证据: {OUT_DIR / 'fixture-results-v5.json'}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
