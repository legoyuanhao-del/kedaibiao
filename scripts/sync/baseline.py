#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""已发布业务基线：权威可见规则与动画选中规则的唯一来源。

为什么不是"再写一份等价 SQL"：
- 管理复核（第四轮）明确指出，同步侧此前把**近似 SQL** 当成权威规则，
  导致同一视频新旧来源动画同时被选中、非知识/隐藏/撤回作品进入本地。
- 本项目已发布的消费端规则在 `server/app/services/version_chain.py` 的
  `official_line_sql` / `public_analysis_visibility_sql`，以及
  `server/app/api/shared.py` 的 `_visible_video_condition` /
  `_non_knowledge_condition`；动画选中在 `server/app/services/motion_tasks.py`
  的 `visible_motions()`（内部先 `freeze()` 取当前来源绑定，再按绑定等值取最新一件）。
- 因此这里**直接加载基线源码里的这些函数**（AST 取函数体 + 受控 exec，
  不引入 FastAPI 等运行时依赖，不改写 SQL 文本），并把加载到的源码指纹写进
  导出清单。基线改名/改签名 → 立即失败，不静默降级。

动画绑定的计算同样不重写：`freeze()` 通过
`scripts/export_component_motion_input.py::prepare_package` 产出 binding，
该函数依赖 node + `web/src/utils/componentMotionRegistry.js` 的
`canonicalStringify`（JS UTF-16 排序与数字序列化不可用 Python 近似）。
本模块直接 import 该脚本调用同一函数；缺 node/缺文件 → 失败，不做近似。
"""
from __future__ import annotations

import ast
import builtins
import hashlib
import importlib.util
import json
import os
import sqlite3
import types
from datetime import datetime, timezone
from pathlib import Path

import datalib

VERSION_CHAIN = "server/app/services/version_chain.py"
SHARED = "server/app/api/shared.py"
CLASSIFICATION = "server/app/services/classification_v2.py"
MOTION_TASKS = "server/app/services/motion_tasks.py"
PRESENTATION = "server/app/services/motion_presentation.py"
CONTENT_FORM = "server/app/services/motion_content_form.py"
CONTENT_FORM_CONTRACT = "server/app/services/motion_content_framework.json"
EXPORT_SCRIPT = "scripts/export_component_motion_input.py"
REGISTRY = "web/src/utils/componentMotionRegistry.js"
STATIC_REGISTRY = "server/app/services/static_motion_registry.py"

VERSION_CHAIN_FUNCS = ("current_official_sql", "official_line_sql", "public_analysis_visibility_sql")
SHARED_FUNCS = ("_creator_allowed_condition", "_known_multipart_condition", "_part_promoted_condition",
                "_visible_video_condition", "_non_knowledge_condition")

# 规则指纹必须覆盖"实际决定能不能播"的全部依赖：选中规则、可播校验、框架合同
FINGERPRINT_FILES = (VERSION_CHAIN, SHARED, CLASSIFICATION, MOTION_TASKS, PRESENTATION,
                     CONTENT_FORM, CONTENT_FORM_CONTRACT, "server/app/services/motion_content_framework_v2.json", "server/app/services/motion_content_framework_history.json", EXPORT_SCRIPT, STATIC_REGISTRY, "server/app/core/video_key.py")


class BaselineError(RuntimeError):
    """基线源码不可用/结构变化/绑定无法复算 → 拒绝产出权威结果。"""


def _repo_root(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("BILIUP_REPO")
    if env:
        return Path(env).resolve()
    return Path(__file__).resolve().parents[2]


def _extract(path: Path, names: tuple[str, ...], ns: dict) -> dict:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    keep, found = [], set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            keep.append(node); found.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "OFFICIAL_LINE_PREFIXES":
                    try:
                        ns["OFFICIAL_LINE_PREFIXES"] = ast.literal_eval(node.value)
                    except ValueError:
                        pass
    missing = [n for n in names if n not in found]
    if missing:
        raise BaselineError(f"{path} 缺少基线函数: {', '.join(missing)}"
                            "（基线已改动，同步侧须重新对齐，不得降级为近似 SQL）")
    mod = ast.Module(body=keep, type_ignores=[])
    code = compile(ast.fix_missing_locations(mod), str(path), "exec")
    exec(code, ns)  # noqa: S102 - 只执行从本仓库基线文件里取出的函数定义
    return ns


def _stub_import(shared_ns: dict):
    real_import = builtins.__import__

    def _imp(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app.api.shared" or name.startswith("app.api.shared."):
            return types.SimpleNamespace(**{k: shared_ns[k] for k in SHARED_FUNCS})
        if name in ("app", "app.api") and fromlist:
            return types.SimpleNamespace()
        return real_import(name, globals, locals, fromlist, level)

    return _imp


class Baseline:
    """加载好的基线规则集合。`fingerprint` 用于把规则版本写进导出清单。"""

    def __init__(self, root: Path | None = None):
        self.root = _repo_root(root)
        vc = self.root / VERSION_CHAIN
        sh = self.root / SHARED
        for p in (vc, sh, self.root / EXPORT_SCRIPT):
            if not p.is_file():
                raise BaselineError(f"基线文件不存在: {p}（BILIUP_REPO 指错了工作树？）")
        classification_ns = _extract(self.root / CLASSIFICATION, ("non_knowledge_sql",), {
            "__name__": "baseline_classification", "__builtins__": vars(builtins)})
        def shared_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "app.services.classification_v2":
                return types.SimpleNamespace(non_knowledge_sql=classification_ns["non_knowledge_sql"])
            return builtins.__import__(name, globals, locals, fromlist, level)
        shared_ns = _extract(sh, SHARED_FUNCS, {"__name__": "baseline_shared",
            "__builtins__": dict(vars(builtins), __import__=shared_import)})
        # 函数对象的 __builtins__ 在定义时固定，必须在 exec 之前装好桩导入
        vc_ns = _extract(vc, VERSION_CHAIN_FUNCS, {
            "__name__": "baseline_version_chain",
            "__builtins__": dict(vars(builtins), __import__=_stub_import(shared_ns)),
        })
        vc_ns.setdefault("OFFICIAL_LINE_PREFIXES", ())
        self._vc = vc_ns
        self._shared = shared_ns
        # 可播校验：直接加载基线自身的纯函数模块（无 FastAPI/DB 依赖），不重写判据
        self._presentation = self._load_pure(PRESENTATION, "validate", "presentation")
        self._content_form = self._load_pure(CONTENT_FORM, "validate", "content-form")
        self.sourceHashes = {}
        for rel in FINGERPRINT_FILES:
            p = self.root / rel
            if not p.is_file():
                raise BaselineError(f"基线文件不存在: {p}（可播校验依赖缺失，拒绝产出）")
            self.sourceHashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        # Public framework bytes affect static playability and belong to the rule version.
        for p in sorted((self.root / 'web/public/component-motion').rglob('*')):
            if p.is_file(): self.sourceHashes[p.relative_to(self.root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        path = self.root / STATIC_REGISTRY
        tree = ast.parse(path.read_text(), filename=str(path))
        # Only inject the data config constant; execute the original registry functions unchanged.
        tree.body = [n for n in tree.body if not (isinstance(n, ast.ImportFrom) and n.module == 'app.core.config')]
        ns = {'__file__': str(path), '__name__':'sync_static_registry', 'DATA_DIR': self.root / 'data'}
        exec(compile(ast.fix_missing_locations(tree), str(path), 'exec'), ns)
        self.static = types.SimpleNamespace(**ns)
        registry = self.root / REGISTRY
        self.registryHash = (hashlib.sha256(registry.read_bytes()).hexdigest()
                             if registry.is_file() else None)
        self.officialPrefixes = tuple(vc_ns.get("OFFICIAL_LINE_PREFIXES") or ())
        self.fingerprint = hashlib.sha256(json.dumps(
            {**self.sourceHashes, REGISTRY: self.registryHash},
            sort_keys=True).encode()).hexdigest()

    def _load_pure(self, rel: str, func: str, label: str):
        """加载基线中的纯校验模块；函数改名/签名丢了就直接失败，不降级。"""
        path = self.root / rel
        if not path.is_file():
            raise BaselineError(f"基线 {label} 模块不存在: {path}")
        key = f"baseline_pure_{label.replace('-', '_')}_{hashlib.sha256(str(path).encode()).hexdigest()[:8]}"
        spec = importlib.util.spec_from_file_location(key, path)
        if spec is None or spec.loader is None:
            raise BaselineError(f"无法加载基线 {label} 模块: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not callable(getattr(module, func, None)):
            raise BaselineError(f"基线 {label} 模块缺 {func}(): {path}")
        return module

    # --- 基线 SQL 片段 ---------------------------------------------------
    def official_line_sql(self, alias: str = "a") -> str:
        return self._vc["official_line_sql"](alias)

    def public_analysis_sql(self, alias: str = "a", video_alias: str = "v") -> str:
        return self._vc["public_analysis_visibility_sql"](alias, video_alias)

    def video_visible_sql(self, alias: str = "v") -> str:
        return self._shared["_visible_video_condition"](alias)

    def non_knowledge_sql(self, alias: str = "v") -> str:
        return self._shared["_non_knowledge_condition"](alias)

    def content_video_sql(self, alias: str = "v") -> str:
        """视频本身可对外提供正文：可见 且 非非知识。"""
        return f"({self.video_visible_sql(alias)}) AND NOT ({self.non_knowledge_sql(alias)})"

    # --- freeze() 的等价入口：当前公开官方来源 -----------------------------
    def _exporter(self):
        path = self.root / EXPORT_SCRIPT
        key = f"baseline_export_{self.sourceHashes[EXPORT_SCRIPT][:12]}"
        mod = importlib.util.spec_from_file_location(key, path)
        if mod is None or mod.loader is None:
            raise BaselineError(f"无法加载导出脚本: {path}")
        module = importlib.util.module_from_spec(mod)
        mod.loader.exec_module(module)
        return module

    def freeze_binding(self, con: sqlite3.Connection, video_id: int) -> dict:
        """复刻 `motion_tasks.freeze()`：返回当前来源绑定；来源不合格时抛 BaselineError。

        与基线唯一的差别是输入来源（这里是只读快照连接，基线是请求内连接），
        取数语句、legacy NULL 处理与 `prepare_package` 调用完全一致。
        """
        con.row_factory = sqlite3.Row
        video = con.execute(
            "SELECT v.*, c.name AS creator_name, c.mid AS creator_mid FROM videos v "
            "LEFT JOIN creators c ON c.id=v.creator_id WHERE v.id=?", (video_id,)).fetchone()
        if video is None:
            raise BaselineError("video unavailable")
        public = con.execute(
            f"SELECT a.id FROM analyses a JOIN videos v ON v.id=a.video_id "
            f"WHERE v.id=? AND {self.public_analysis_sql('a', 'v')}", (video_id,)).fetchall()
        if not public:
            raise BaselineError("current public official source unavailable")
        rows = con.execute(
            f"SELECT * FROM analyses a WHERE video_id=? AND {self.official_line_sql('a')}",
            (video_id,)).fetchall()
        qualified = {r["id"] for r in public}
        out = []
        for row in rows:
            item = dict(row)
            if item["id"] in qualified and item.get("publication_status") is None:
                item["publication_status"] = "published"   # 与基线一致：仅输入副本生效
            out.append(item)
        detail = {"video": dict(video), "analyses": out}
        source = {"kind": "sync-export-sqlite-read-transaction",
                  "captured_at": datetime.now(timezone.utc).isoformat(),
                  "query_only": True,
                  "limitation": "read-only snapshot; current official public source at capture"}
        try:
            pkg = self._exporter().prepare_package(
                detail, source, video["bvid"], video["page_number"])
        except (ValueError, OSError) as exc:
            raise BaselineError(f"{type(exc).__name__}: {exc}") from None
        return pkg["binding"]

    # --- visible_motions() 的可播校验（presentation / contentForm）------------
    def validate_playable(self, manifest: dict, artifact_binding: dict,
                          read, source: dict | None) -> dict:
        """复刻 `visible_motions()` 对单件成品的校验与失败行为。

        基线逻辑（phase1 `motion_tasks.py:393-404`）：
          - manifest.presentation 存在时校验，失败**吞掉**（presentation=None），
            并不阻止播放；
          - manifest 含 contentForm 时，用 presentation + 包内文件 + 冻结 input_json
            校验，任何 ValueError/TypeError/KeyError/OSError → HTTP 409，整个视频
            不可播（不是回落到旧件）。
        这里保持同样的顺序与异常集合；不可播时抛 BaselineError 让调用方排除该视频。
        """
        presentation = None
        if manifest.get("presentation") is not None:
            try:
                presentation = self._presentation.validate(
                    manifest["presentation"], artifact_binding)
            except (ValueError, TypeError):
                presentation = None
        content_form = None
        if "contentForm" in manifest:
            if source is None:
                raise BaselineError("content-form: 缺少冻结输入/包目录，无法校验（fail-closed）")
            try:
                content_form = self._content_form.validate(
                    manifest["contentForm"], presentation, read, source)
            except (ValueError, TypeError, KeyError, OSError) as exc:
                raise BaselineError(f"content-form: {exc}") from None
        return {"presentation": presentation, "contentForm": content_form}


def package_reader(data_root: Path, storage_key: str, hook=None):
    """包内文件读取器：只允许读该作品目录内的相对路径（拒绝越权/软链逃逸）。

    hook(storage_key, rel, data)：可播校验每读到一个包内文件就回调一次。
    用途是把"这次判定到底依赖了哪些文件内容"记录下来（投影回执），
    复用时按同样的相对路径+摘要复核，不必重跑基线校验；判据仍是基线自己读的。
    """
    root = (Path(data_root) / "motion" / "artifacts" / storage_key).resolve()

    def read(name: str) -> bytes:
        rel = Path(str(name))
        if rel.is_absolute() or ".." in rel.parts:
            raise OSError(f"非法包内路径: {name!r}")
        p = (root / rel).resolve()
        if p != root and root not in p.parents:
            raise OSError(f"包内路径逃逸: {name!r}")
        if p.is_symlink() or not p.is_file():
            raise OSError(f"包内文件不可读: {name!r}")
        data = p.read_bytes()
        if hook is not None:
            hook(storage_key, rel.as_posix(), data)
        return data

    return read


def projection_from_con(con: sqlite3.Connection, baseline: Baseline,
                        data_root: Path | None = None, read_hook=None) -> dict:
    """候选可见集合：逐视频按基线规则只留一件动画 + 当前公开分析 id。

    与基线 `visible_motions(video_id)` 一致：
      1) 视频必须存在当前公开官方来源（否则该视频无动画可看）；
      2) 只取 manual + task/artifact 均 integrated；
      3) 只取 task.binding_json == 当前来源绑定；
      4) 同组按 (created_at DESC, id DESC) 取最新一件 → 每视频最多一件；
      5) **对该件做 presentation / contentForm 可播校验**（基线 409 的同一判据）：
         声明被改、文字与冻结来源不符、包内文件缺失/被换 → 该视频不可播，
         不选它，也不回落到旧件（正式网站此时同样什么都不播）。

    data_root：包资源所在根（源数据根 / 本地缓存根 / 代次根）。
    仅在成品声明了 contentForm 时才需要读包；缺 contentForm 的旧包行为不变。
    """
    con.row_factory = sqlite3.Row
    motion, not_ready, excluded = [], [], []
    # input_json 是 contentForm 校验的冻结来源；老库没有该列时按 NULL 处理（有声明即不可播）
    task_cols = {r[1] for r in con.execute("PRAGMA table_info(motion_tasks)")}
    input_sel = "t.input_json" if "input_json" in task_cols else "NULL AS input_json"
    videos = [r[0] for r in con.execute(
        "SELECT DISTINCT t.video_id FROM motion_tasks t "
        "JOIN motion_artifacts a ON a.task_id=t.id AND a.status='integrated' "
        "WHERE t.status='integrated' AND t.mode='manual' ORDER BY t.video_id")]
    for vid in videos:
        rows = con.execute(
            "SELECT a.id, a.task_id, a.storage_key, a.title, a.manifest_json, a.binding_json, "
            f"       a.created_at, t.input_sha256, {input_sel}, "
            "       t.binding_json AS task_binding, t.created_at AS task_created_at "
            "FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id "
            "WHERE t.video_id=? AND t.mode='manual' AND a.status='integrated' "
            "  AND t.status='integrated' "
            "ORDER BY t.created_at DESC, t.id DESC", (vid,)).fetchall()
        if not rows:
            continue
        try:
            binding = baseline.freeze_binding(con, vid)
        except BaselineError as exc:
            not_ready.append({"videoId": vid, "reason": str(exc),
                              "candidateArtifacts": [r["id"] for r in rows]})
            continue
        chosen = None
        for r in rows:
            try:
                task_binding = json.loads(r["task_binding"])
            except (TypeError, ValueError):
                task_binding = None
            if task_binding != binding:
                excluded.append({"id": r["id"], "videoId": vid, "reason": "binding-not-current"})
                continue
            if chosen is not None:
                excluded.append({"id": r["id"], "videoId": vid,
                                 "reason": "superseded-by-later-release"})
                continue
            chosen = r
        if chosen is None:
            not_ready.append({"videoId": vid, "reason": "no artifact on current binding",
                              "candidateArtifacts": [r["id"] for r in rows]})
            continue
        # 可播校验：与 visible_motions 对首件成品的处理一致
        try:
            manifest = json.loads(chosen["manifest_json"] or "{}")
            if not isinstance(manifest, dict):
                raise BaselineError("manifest 不是对象")
            try:
                artifact_binding = json.loads(chosen["binding_json"] or "null")
            except (TypeError, ValueError):
                artifact_binding = None
            source = None
            if "contentForm" in manifest:
                source = json.loads(chosen["input_json"] or "null")
                if not isinstance(source, dict):
                    raise BaselineError("content-form: 冻结 input_json 缺失/不可解析")
            playable = baseline.validate_playable(
                manifest, artifact_binding,
                package_reader(data_root, chosen["storage_key"], hook=read_hook)
                if data_root else None,
                source)
        except BaselineError as exc:
            not_ready.append({"videoId": vid, "reason": str(exc),
                              "candidateArtifacts": [chosen["id"]],
                              "notPlayable": True})
            excluded.append({"id": chosen["id"], "videoId": vid,
                             "reason": "not-playable"})
            continue
        motion.append({
            "id": chosen["id"], "taskId": chosen["task_id"],
            "storageKey": chosen["storage_key"], "title": chosen["title"],
            "videoId": vid, "createdAt": chosen["task_created_at"],
            "binding": chosen["task_binding"],
            "inputSha256": chosen["input_sha256"],
            "manifestFiles": _parse_manifest(chosen["manifest_json"]),
            "contentFormValidated": playable["contentForm"] is not None,
        })
    motion.sort(key=lambda m: m["id"])
    analyses = [
        {"id": r[0], "videoId": r[1]} for r in con.execute(
            f"SELECT a.id, a.video_id FROM analyses a JOIN videos v ON v.id=a.video_id "
            f"WHERE {baseline.public_analysis_sql('a', 'v')} ORDER BY a.id")]
    inflight = {
        "motion_producing": con.execute(
            "SELECT COUNT(*) FROM motion_tasks WHERE status IN ({})".format(
                ",".join("?" for _ in datalib.MOTION_INFLIGHT_STATUSES)),
            datalib.MOTION_INFLIGHT_STATUSES).fetchone()[0],
        "motion_withdrawn": con.execute(
            "SELECT COUNT(*) FROM motion_artifacts WHERE status='withdrawn'").fetchone()[0],
        "analysis_superseded": con.execute(
            "SELECT COUNT(*) FROM analyses WHERE version_status='superseded'").fetchone()[0],
    }
    return {"motionArtifacts": motion, "analyses": analyses, "inflightAudit": inflight,
            "sourceNotReady": not_ready, "excludedByRule": excluded,
            "ruleFingerprint": baseline.fingerprint}


def _parse_manifest(manifest_json: str | None) -> list[dict]:
    if not manifest_json:
        return []
    try:
        obj = json.loads(manifest_json)
    except (TypeError, ValueError):
        return []
    out = []
    for f in obj.get("files", []) if isinstance(obj, dict) else []:
        if isinstance(f, dict) and isinstance(f.get("path"), str) and f["path"]:
            out.append({"path": f["path"], "bytes": f.get("bytes"), "sha256": f.get("sha256")})
    return out
