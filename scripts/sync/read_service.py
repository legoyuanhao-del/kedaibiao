#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地只读读服务：读 mirror/current 代次，不执行任何任务。

边界（第四轮复核后收紧）：
- 只提供 GET；没有任务/计费/登录写入端点，POST 一律 405；数据库 `mode=ro`。
- **内容可见性**与现役一致：直接加载已发布基线的
  `public_analysis_visibility_sql` / `_visible_video_condition` / `_non_knowledge_condition`，
  直读单条分析、视频详情、字幕都走同一规则；只有列表过滤不算数。
- **文件路由只放行公开业务资源**：
    * 必须在本代次 manifest.fileManifest 里（本批真的收进来的文件）；
    * 只允许 `library/...`（且该路径是被公开可见视频的 artifacts 引用的）
      与 `motion/artifacts/<当前选中作品 key>/...`；
    * 数据库、导出清单、代次清单、状态账本、登录态、审计与恢复材料一律 404。
- **动画不裸发同源网页**：`/api/motion-player/<id>` 返回带 nonce CSP 的信封页，
  内容在 sandbox iframe 里加载；资源路由按基线 `security_headers` 的 CSP 下发，
  并拒绝 `Sec-Fetch-Dest: document`（直接当文档打开）。
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import mimetypes
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import baseline as baseline_mod
import datalib
import mirrorlib as ml

PLAYER_TEMPLATE = Path(__file__).with_name("motion_player.html")
from motion_player_pin import PLAYER_SHA256
# 这些名字出现在代次根就绝不下发：库、批次清单、状态账本、读服务握手
RESERVED_NAMES = {"app.db", "llm_calls.db", "bundle.json", "authority.json",
                  "manifest.json", "status.json", "gaps.json", "readers.json"}


class Reader:
    def __init__(self, root: Path, *, readers_ttl: int = 900, interval: int = 10,
                 repo_root=None):
        self.root = Path(root).resolve()
        self.mirror = self.root / "mirror"
        self.readers_ttl = readers_ttl
        self.interval = interval
        self.id = f"{socket.gethostname()}:{os.getpid()}:{int(time.time())}"
        self._active: dict[str, int] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._hb: threading.Thread | None = None
        self.baseline = baseline_mod.Baseline(repo_root)

    # --- 代次与数据库 -------------------------------------------------------
    def generation(self) -> Path | None:
        return ml.current_generation(self.mirror)

    def manifest(self) -> dict | None:
        return ml.current_manifest(self.mirror)

    @contextlib.contextmanager
    def db(self):
        gen = self.generation()
        if gen is None:
            raise RuntimeError("尚无可用镜像代次")
        with self._pin(gen.name):
            con = sqlite3.connect(f"file:{gen / 'app.db'}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                yield con, gen
            finally:
                con.close()

    @contextlib.contextmanager
    def _pin(self, gen_name: str):
        with self._lock:
            self._active[gen_name] = self._active.get(gen_name, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                self._active[gen_name] = max(0, self._active.get(gen_name, 1) - 1)

    # --- 握手：让 prune 不删在读代次 ---------------------------------------
    def _write_handshake(self) -> None:
        gen = self.generation()
        if gen is None:
            return
        with self._lock:
            gens = {gen.name} | {g for g, n in self._active.items() if n > 0}
        path = self.mirror / ml.READERS
        lock = self.mirror / ".lock-readers"
        try:
            with open(lock, "a+") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    data = {"readers": []}
                    if path.is_file():
                        try:
                            data = json.loads(path.read_text(encoding="utf-8"))
                        except (ValueError, OSError):
                            data = {"readers": []}
                    rows = [r for r in data.get("readers", []) if r.get("id") != self.id]
                    for g in sorted(gens):
                        rows.append({"id": self.id, "pid": os.getpid(), "generation": g,
                                     "heartbeatAt": time.time()})
                    data["readers"] = rows
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
                    os.replace(tmp, path)
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    def _unregister(self) -> None:
        path = self.mirror / ml.READERS
        lock = self.mirror / ".lock-readers"
        try:
            with open(lock, "a+") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    if path.is_file():
                        data = json.loads(path.read_text(encoding="utf-8"))
                        data["readers"] = [r for r in data.get("readers", [])
                                           if r.get("id") != self.id]
                        tmp = path.with_suffix(".tmp")
                        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
                        os.replace(tmp, path)
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except (OSError, ValueError):
            pass

    @property
    def protected(self) -> set[str]:
        return ml.live_readers(self.mirror, self.readers_ttl)

    def start(self) -> None:
        self._write_handshake()

        def loop():
            while not self._stop.wait(self.interval):
                self._write_handshake()
        self._hb = threading.Thread(target=loop, daemon=True)
        self._hb.start()

    def stop(self) -> None:
        self._stop.set()
        self._unregister()


def _row(r: sqlite3.Row) -> dict:
    return {k: r[k] for k in r.keys()}


class Handler(BaseHTTPRequestHandler):
    reader: Reader
    server_version = "BiliMirrorReader/2.0"

    def log_message(self, *args):
        pass

    # --- 工具 ---------------------------------------------------------------
    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, ctype: str, headers: dict | None = None):
        if not path.is_file():
            return self._json({"error": "not found"}, 404)
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _html(self, html: str, headers: dict):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _guard(self) -> bool:
        m = self.reader.manifest()
        if m is None:
            self._json({"error": "镜像未就绪", "retry": True}, 503)
            return False
        return True

    def do_POST(self):
        self._json({"error": "本服务只读，不接受写入/任务执行", "readOnly": True}, 405)

    do_PUT = do_DELETE = do_PATCH = do_POST

    # --- 路由 ---------------------------------------------------------------
    def do_GET(self):
        u = urlparse(self.path)
        parts = [unquote(p) for p in u.path.split("/") if p]
        q = parse_qs(u.query)
        try:
            if parts[:1] == ["healthz"]:
                m = self.reader.manifest()
                gen = self.reader.generation()
                return self._json({
                    "ok": m is not None,
                    "generation": gen.name if gen else None,
                    "snapshotId": (m or {}).get("snapshotId"),
                    "generatedAt": (m or {}).get("generatedAt"),
                    "readOnly": True, "writeEndpoints": [],
                    "protectedGenerations": sorted(self.reader.protected),
                })
            if parts[:1] == ["api"] and parts[1:2] == ["status"]:
                from sync_status import build as build_status
                return self._json(build_status(self.reader.root))
            if parts[:1] == ['component-motion']:
                if not self._guard(): return
                return self._static_asset('/'.join(parts[1:]), q)
            if len(parts)==4 and parts[:2]==['api','videos'] and parts[3]=='static-motions':
                if not self._guard(): return
                with self.reader.db() as (con,gen):
                    return self._json(self._static_entries(con,gen,int(parts[2])))
            if parts[:1] == ["api"] and parts[1:2] == ["videos"]:
                if not self._guard():
                    return
                if len(parts) == 2:
                    return self._videos(q)
                return self._video_detail(int(parts[2]))
            if parts[:1] == ["api"] and parts[1:2] == ["analyses"] and len(parts) == 3:
                if not self._guard():
                    return
                return self._analysis(int(parts[2]))
            if parts[:1] == ["api"] and parts[1:2] == ["transcripts"] and len(parts) == 3:
                if not self._guard():
                    return
                return self._transcript(int(parts[2]))
            if parts[:1] == ["api"] and parts[1:2] == ["motion-player"] and len(parts) == 3:
                if not self._guard():
                    return
                return self._motion_player(parts[2])
            if parts[:1] == ["api"] and parts[1:2] == ["motion-assets"] and len(parts) >= 4:
                if not self._guard():
                    return
                return self._motion_asset(parts[2], "/".join(parts[3:]))
            if parts[:1] == ["files"] and len(parts) >= 2:
                if not self._guard():
                    return
                return self._public_file("/".join(parts[1:]))
            return self._json({"error": "not found"}, 404)
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)
        except RuntimeError as exc:
            return self._json({"error": str(exc)}, 503)
        except (sqlite3.Error, OSError) as exc:
            return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    # --- 可见性工具 ---------------------------------------------------------
    @property
    def bl(self) -> baseline_mod.Baseline:
        return self.reader.baseline

    def _content_video(self, con, vid: int) -> bool:
        return con.execute(f"SELECT 1 FROM videos v WHERE v.id=? AND {self.bl.content_video_sql('v')}",
                           (vid,)).fetchone() is not None

    # --- 内容 ---------------------------------------------------------------
    def _videos(self, q):
        limit = min(200, max(1, int((q.get("limit") or ["50"])[0])))
        offset = max(0, int((q.get("offset") or ["0"])[0]))
        with self.reader.db() as (con, gen):
            indexed = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='view' AND name='library_current'"
            ).fetchone()
            if indexed:
                rows = con.execute(
                    """SELECT id,bvid,title,duration,published_at,transcript_count AS transcripts,
                              published_summary_count AS summaries,has_analysis AS analyses
                       FROM library_current WHERE public_visible=1 AND non_knowledge=0
                       ORDER BY id LIMIT ? OFFSET ?""",
                    (limit, offset),
                ).fetchall()
            else:
                # Retained snapshots are immutable and predate the index.
                pub = self.bl.public_analysis_sql("a", "v")
                rows = con.execute(
                    f"""SELECT v.id, v.bvid, v.title, v.duration, v.published_at,
                              (SELECT COUNT(*) FROM transcripts t WHERE t.video_id=v.id) AS transcripts,
                              (SELECT COUNT(*) FROM summaries s WHERE s.video_id=v.id
                                 AND s.publication_status='published') AS summaries,
                              (SELECT COUNT(*) FROM analyses a WHERE a.video_id=v.id AND {pub}) AS analyses
                       FROM videos v WHERE {self.bl.content_video_sql('v')}
                       ORDER BY v.id LIMIT ? OFFSET ?""",
                    (limit, offset),
                ).fetchall()
        return self._json({"generation": gen.name, "count": len(rows),
                           "items": [_row(r) for r in rows]})

    def _video_detail(self, vid: int):
        bl = self.bl
        with self.reader.db() as (con, gen):
            v = con.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
            if v is None:
                return self._json({"error": "视频不存在"}, 404)
            deliverable = self._content_video(con, vid)
            if not con.execute(
                    f"SELECT 1 FROM videos v WHERE v.id=? AND {bl.video_visible_sql('v')}",
                    (vid,)).fetchone():
                return self._json({"error": "视频不可见（未转正原料/已隐藏）"}, 404)
            t = None
            summaries, analyses, arts = [], [], []
            if deliverable:
                t = con.execute(
                    "SELECT id, source, language, content_text, segments_json, created_at "
                    "FROM transcripts WHERE video_id=? ORDER BY id DESC LIMIT 1", (vid,)).fetchone()
                summaries = con.execute(
                    "SELECT id, summary_type, model_provider, model_name, content_markdown, "
                    "content_json, is_official, publication_status, created_at FROM summaries "
                    "WHERE video_id=? AND publication_status='published' ORDER BY id DESC",
                    (vid,)).fetchall()
                analyses = con.execute(
                    f"SELECT a.id, a.video_type, a.prompt_template_id, a.content_markdown, "
                    f"a.content_json, a.version_status, a.is_official, a.publication_status, "
                    f"a.created_at FROM analyses a JOIN videos v ON v.id=a.video_id "
                    f"WHERE a.video_id=? AND {bl.public_analysis_sql('a', 'v')} "
                    f"ORDER BY a.id DESC", (vid,)).fetchall()
                arts = con.execute(
                    "SELECT id, artifact_type, format, path, title FROM artifacts "
                    "WHERE video_id=? ORDER BY artifact_type, format", (vid,)).fetchall()
            else:
                summaries = []
        art_out = []
        for a in arts:
            rel = datalib.ref_to_rel(a["path"])
            art_out.append({"id": a["id"], "type": a["artifact_type"], "format": a["format"],
                            "title": a["title"], "path": rel,
                            "available": bool(rel and (gen / rel).is_file())})
        return self._json({
            "generation": gen.name, "video": _row(v),
            "contentAvailable": deliverable,
            "transcript": _row(t) if t else None,
            "summaries": [_row(r) for r in summaries],
            "analyses": [_row(r) for r in analyses],
            "artifacts": art_out,
        })

    def _analysis(self, aid: int):
        bl = self.bl
        with self.reader.db() as (con, gen):
            r = con.execute(
                f"SELECT a.* FROM analyses a JOIN videos v ON v.id=a.video_id "
                f"WHERE a.id=? AND {bl.public_analysis_sql('a', 'v')}", (aid,)).fetchone()
        if r is None:
            return self._json({"error": "分析不存在或不可公开"}, 404)
        return self._json({"generation": gen.name, "analysis": _row(r)})

    def _transcript(self, vid: int):
        with self.reader.db() as (con, gen):
            r = con.execute(
                "SELECT id, content_text, segments_json, created_at FROM transcripts "
                "WHERE video_id=? ORDER BY id DESC LIMIT 1", (vid,)).fetchone()
            if r is None:
                return self._json({"error": "无字幕"}, 404)
            if not self._content_video(con, vid):
                return self._json({"error": "该视频正文不可公开"}, 404)
        return self._json({"generation": gen.name, "transcript": _row(r)})

    # --- 文件路由：白名单 ---------------------------------------------------
    def _static_entries(self, con, gen, vid):
        try: binding=self.bl.freeze_binding(con,vid)
        except baseline_mod.BaselineError: return {'items':[], 'availability':'none'}
        return self.bl.static.inspect_static_motions(vid,binding,
            data_dir=gen/'motion/static',framework_root=self.bl.root/'web/public/component-motion')

    def _static_asset(self, name, q):
        registry=self.bl.static
        if not registry.safe_name(name): return self._json({'error':'not found'},404)
        with self.reader.db() as (con,gen):
            vid=None
            try:
                if name.startswith('articles/'): vid=int(name.split('/')[1])
                elif name.startswith('presentations/'): vid=int(Path(name).stem)
                elif name.startswith('standard-258/'): vid=258
                elif name.startswith('pilot/'): vid=69
                elif name in ('player.html','standard-player.html'): vid=int(q.get('article',[''])[0])
                elif registry.is_work(name) and name!='runtime/dynamic-player-bridge.js':
                    return self._json({'error':'not found'},404)
            except (ValueError,IndexError): return self._json({'error':'not found'},404)
            if vid is not None and not self._static_entries(con,gen,vid)['items']:
                return self._json({'error':'static motion not current'},404)
            path=registry.served_file(name,data_dir=gen/'motion/static',
                                     framework_root=self.bl.root/'web/public/component-motion')
            if path is None: return self._json({'error':'not found'},404)
            if registry.is_work(name):
                declared=(json.loads((gen/'manifest.json').read_text()).get('fileManifest') or {}).get('motion/static/'+name)
                if not declared or hashlib.sha256(path.read_bytes()).hexdigest()!=declared['sha256']:
                    return self._json({'error':'asset mismatch'},404)
            return self._send_file(path,mimetypes.guess_type(name)[0] or 'application/octet-stream',
                {'X-Content-Type-Options':'nosniff','Cache-Control':'no-store',
                 'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"})

    def _selected_key(self, gen: Path, key: str) -> dict | None:
        m = self.reader.manifest() or {}
        for art in (m.get("projection") or {}).get("motionArtifacts", []):
            if str(art.get("storageKey")) == str(key):
                return art
        return None

    def _public_file(self, rel: str):
        gen = self.reader.generation()
        if gen is None:
            return self._json({"error": "镜像未就绪", "retry": True}, 503)
        norm = datalib.ref_to_rel(rel) if not rel.startswith("motion/") else rel
        if not norm:
            return self._json({"error": "not found"}, 404)
        parts = Path(norm).parts
        if any(p in RESERVED_NAMES for p in parts) or norm.lower().endswith((".db", ".db-wal", ".db-shm")):
            return self._json({"error": "not found"}, 404)
        m = self.reader.manifest() or {}
        if norm not in (m.get("fileManifest") or {}):
            return self._json({"error": "not found"}, 404)   # 本批没收进来的文件不下发
        if norm.startswith("motion/"):
            bits = norm.split("/")
            if len(bits) < 3 or bits[1] != "artifacts" or self._selected_key(gen, bits[2]) is None:
                return self._json({"error": "not found"}, 404)
            return self._json({"error": "动画请走 /api/motion-assets"}, 403)
        if not norm.startswith("library/"):
            return self._json({"error": "not found"}, 404)
        # 必须被公开可见视频的 artifacts 真实引用，否则不下发（孤立/未发布文件也算）
        with self.reader.db() as (con, _gen):
            ok = self._artifact_referenced(con, norm)
        if not ok:
            return self._json({"error": "not found"}, 404)
        path = ml.safe_subpath(gen, norm)
        return self._send_file(path, mimetypes.guess_type(str(path))[0] or "application/octet-stream",
                               {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    def _artifact_referenced(self, con, norm: str) -> bool:
        rows = con.execute("SELECT video_id, path FROM artifacts").fetchall()
        for r in rows:
            if datalib.ref_to_rel(r["path"]) != norm:
                continue
            if self._content_video(con, r["video_id"]):
                return True
        return False

    # --- 动画：固定安全播放器边界 -------------------------------------------
    def _player_headers(self, origin: str, entry: str, nonce: str) -> dict:
        csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
               f"frame-src {entry}; connect-src 'none'; object-src 'none'; base-uri 'none'; "
               f"form-action 'none'; worker-src 'none'; frame-ancestors 'self'; "
               f"sandbox allow-scripts allow-same-origin")
        return {"Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}

    def _motion_player(self, artifact_id: str):
        gen = self.reader.generation()
        art = None
        for a in ((self.reader.manifest() or {}).get("projection") or {}).get("motionArtifacts", []):
            if str(a["id"]) == str(artifact_id):
                art = a
                break
        if art is None:
            return self._json({"error": "动画不存在或未选中"}, 404)
        if not PLAYER_TEMPLATE.is_file() or \
                hashlib.sha256(PLAYER_TEMPLATE.read_bytes()).hexdigest() != PLAYER_SHA256:
            return self._json({"error": "播放器模板缺失或被改动，已拒绝"}, 500)
        origin = f"http://{self.headers.get('Host', '127.0.0.1')}"
        entry = f"{origin}/api/motion-assets/{artifact_id}/index.html"
        nonce = secrets.token_urlsafe(24)
        html = (PLAYER_TEMPLATE.read_text(encoding="utf-8")
                .replace("__SCRIPT_NONCE__", nonce)
                .replace("__ORIGIN_JSON__", json.dumps(origin))
                .replace("__ENTRY_JSON__", json.dumps(entry)))
        return self._html(html, self._player_headers(origin, entry, nonce))

    def _motion_asset(self, artifact_id: str, asset_path: str):
        if self.headers.get("Sec-Fetch-Dest") == "document":
            return self._json({"error": "动画须经隔离播放器打开"}, 403)
        art = None
        for a in ((self.reader.manifest() or {}).get("projection") or {}).get("motionArtifacts", []):
            if str(a["id"]) == str(artifact_id):
                art = a
                break
        if art is None:
            return self._json({"error": "动画不存在或未选中"}, 404)
        declared = {f["path"] for f in (art.get("manifestFiles") or [])}
        if asset_path not in declared:
            return self._json({"error": "not found"}, 404)
        gen = self.reader.generation()
        rel = f"motion/artifacts/{art['storageKey']}/{asset_path}"
        path = ml.safe_subpath(gen, rel)
        origin = f"http://{self.headers.get('Host', '127.0.0.1')}"
        package = f"{origin}/api/motion-assets/{artifact_id}/"
        csp = (f"default-src 'none'; script-src {package}; style-src {package} 'unsafe-inline'; "
               f"img-src {package}; font-src {package}; media-src {package}; connect-src 'none'; "
               f"object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none'; "
               f"worker-src 'none'; frame-ancestors 'self'; sandbox allow-scripts")
        return self._send_file(path, mimetypes.guess_type(asset_path)[0] or "application/octet-stream",
                               {"Content-Security-Policy": csp,
                                "X-Content-Type-Options": "nosniff",
                                "Referrer-Policy": "no-referrer",
                                "Cache-Control": "no-store",
                                "Access-Control-Allow-Origin": "*",
                                "Cross-Origin-Resource-Policy": "cross-origin"})


def make_server(root: Path, host: str = "127.0.0.1", port: int = 0,
                readers_ttl: int = 900, repo_root=None) -> tuple[ThreadingHTTPServer, Reader]:
    reader = Reader(root, readers_ttl=readers_ttl, repo_root=repo_root)
    handler = type("BoundHandler", (Handler,), {"reader": reader})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd, reader


def serve(root: Path, host: str = "127.0.0.1", port: int = 8787,
          readers_ttl: int = 900, repo_root=None) -> None:
    httpd, reader = make_server(root, host, port, readers_ttl, repo_root)
    reader.start()
    try:
        httpd.serve_forever()
    finally:
        reader.stop()
        httpd.server_close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--readers-ttl", type=int, default=900)
    ap.add_argument("--repo", default=None)
    args = ap.parse_args()
    print(f"只读读服务: http://{args.host}:{args.port}  root={args.root}")
    serve(Path(args.root), args.host, args.port, args.readers_ttl, args.repo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
