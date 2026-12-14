#!/usr/bin/env python3
"""Read-only, explicit-BV export. No network, models, migrations or fallback versions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from app.core.video_key import motion_identity
BVID = re.compile(r"BV[0-9A-Za-z]{10}(?:::[0-9A-Za-z_-]+)?", re.I)
VIDEO_FIELDS = ("id", "bvid", "page_number", "source_type", "parent_bvid", "part_title", "title", "creator_name", "creator_mid", "published_at", "duration", "url")
ANALYSIS_FIELDS = ("id", "video_id", "video_type", "prompt_template_id", "model_provider", "model_name", "created_at", "origin", "is_official", "version_status", "publication_status", "composition_id", "source_transcript_hash")


def fail(message):
    raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                fail(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda x: fail(f"non-finite JSON number: {x}"))


def load_source(args):
    if args.database:
        path = args.database.resolve(strict=True)
        # URI mode=ro and query_only both apply; BEGIN pins a consistent read transaction.
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            videos = [dict(row) for row in db.execute(
                "SELECT v.*, c.name AS creator_name, c.mid AS creator_mid FROM videos v LEFT JOIN creators c ON c.id=v.creator_id WHERE v.bvid=?", (args.bvid,))]
            if args.page is not None:
                videos = [v for v in videos if v.get("page_number") == args.page]
            if len(videos) != 1:
                fail(f"expected exactly one video for BV/page, found {len(videos)}; specify --page for multiple parts")
            video = videos[0]
            analyses = [dict(row) for row in db.execute("SELECT * FROM analyses WHERE video_id=?", (video["id"],))]
            source = {"kind": "sqlite-read-transaction", "path": str(path), "captured_at": utc_now(), "query_only": True,
                      "limitation": "local database transaction, not proof of production deployment or public visibility"}
            return {"video": video, "analyses": analyses}, source
    path = args.detail_json.resolve(strict=True)
    raw = path.read_bytes()
    detail = read_json(raw)
    if not isinstance(detail, dict) or not isinstance(detail.get("video"), dict):
        fail("detail JSON must contain a video object")
    manifest_path = args.source_manifest.resolve(strict=True)
    manifest = read_json(manifest_path.read_bytes())
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list) or any(not isinstance(x, dict) for x in manifest["items"]):
        fail("source manifest must contain an items list")
    if not manifest.get("origin") or not manifest.get("collected_at"):
        fail("source manifest requires origin and collected_at")
    datetime.fromisoformat(manifest["collected_at"].replace("Z", "+00:00"))
    matches = [item for item in manifest.get("items", []) if item.get("video_id") == detail.get("video", {}).get("id")]
    if len(matches) != 1 or matches[0].get("sha256") != sha(raw) or matches[0].get("bytes") != len(raw):
        fail("detail JSON does not match exactly one manifest SHA/size entry")
    return detail, {"kind": "frozen-detail-json", "path": str(path), "sha256": sha(raw),
                    "manifest_sha256": sha(manifest_path.read_bytes()), "origin": manifest["origin"],
                    "captured_at": manifest["collected_at"],
                    "limitation": "one saved detail response; not a DB transaction, not a fresh production/current-state check"}


def encode_components(components):
    return json.dumps(components, ensure_ascii=True, allow_nan=False)


def component_fingerprints(components):
    return batch_component_fingerprints([encode_components(components)])[0]


def batch_component_fingerprints(encoded_groups):
    # Execute the actual browser registry function in Node: JS UTF-16 sorting and number
    # serialization are intentionally not approximated with Python json.dumps(sort_keys=True).
    module = (ROOT / "web/src/utils/componentMotionRegistry.js").as_uri()
    code = """import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
const {canonicalStringify}=await import(process.argv[1]);
const groups=JSON.parse(readFileSync(0,'utf8'));
const fingerprint=c=>({componentId:c.component_id,
sha256:createHash('sha256').update(canonicalStringify(c),'utf8').digest('hex')});
console.log(JSON.stringify(groups.map(items=>items.map(fingerprint))));"""
    result = subprocess.run(["node", "--input-type=module", "-e", code, module],
                            input="[" + ",".join(encoded_groups) + "]", text=True,
                            capture_output=True, check=True)
    return read_json(result.stdout)


def prepare_package(detail, source, bvid, page=None, *, fingerprint=None):
    video = detail.get("video") or {}
    if not BVID.fullmatch(str(video.get("bvid", ""))) or video.get("bvid") != bvid:
        fail("missing or mismatched BV identity")
    if page is not None and video.get("page_number") != page:
        fail("page identity mismatch")
    for key in ("id", "title", "creator_name", "published_at", "page_number"):
        if video.get(key) in (None, ""):
            fail(f"video metadata missing: {key}")
    rows = detail.get("analyses")
    if not isinstance(rows, list) or any(not isinstance(a, dict) for a in rows):
        fail("analyses list missing; will not fall back to analysis or historical records")
    current = [a for a in rows if a.get("is_official") == 1 and a.get("version_status") == "current"]
    if len(current) != 1:
        fail(f"expected exactly one current official analysis, found {len(current)}")
    analysis = current[0]
    if analysis.get("publication_status") != "published":
        fail("current official analysis is not published")
    if not isinstance(analysis.get("id"), int) or analysis.get("video_id") != video["id"]:
        fail("analysis/video identity mismatch")
    article = analysis.get("content_markdown")
    if not isinstance(article, str) or not article.strip():
        fail("official article missing")
    content = analysis.get("content_json")
    content = read_json(content) if isinstance(content, str) else content
    if not isinstance(content, dict):
        fail("official structured JSON missing")
    structure = content.get("structure") or {}
    if not isinstance(structure, dict):
        fail("structure must be an object")
    if structure.get("status") != "completed":
        fail("structure is not completed")
    if structure.get("source_analysis_id") != analysis["id"]:
        fail("structure source_analysis_id mismatch or missing")
    components = structure.get("components")
    if not isinstance(components, list) or not components:
        fail("components missing or empty")
    ids = [c.get("component_id") if isinstance(c, dict) else None for c in components]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        fail("component identities missing or duplicated")
    binding = {"analysisId": analysis["id"], "articleSha256": sha(article.encode("utf-8")),
               "components": (fingerprint or component_fingerprints)(components)}
    return {**motion_identity(video), "schema": "component-motion-input/v1", "exported_at": utc_now(), "source": source,
            "video": {k: video.get(k) for k in VIDEO_FIELDS},
            "analysis": {**{k: analysis.get(k) for k in ANALYSIS_FIELDS}, "content_markdown": article, "content_json": content},
            "binding": binding,
            "limitations": ["Current/published refer to the captured source only.", "Animation components must be selected from this frozen binding; do not regenerate fingerprints to bypass changed sources."]}


def write_package(package, output):
    output = output.resolve()
    report_root = (ROOT / "data/reports").resolve()
    if not output.is_relative_to(report_root) or output == report_root:
        fail("output must be a new directory inside this project's data/reports/")
    if output.exists():
        fail("output already exists; frozen packages are never overwritten")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".motion-input-", dir=output.parent))
    try:
        (stage / "input.json").write_text(json.dumps(package, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        (stage / "article.md").write_bytes(package["analysis"]["content_markdown"].encode("utf-8"))
        (stage / "components.json").write_text(json.dumps(package["analysis"]["content_json"]["structure"]["components"], ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        manifest = {p.name: {"sha256": sha(p.read_bytes()), "bytes": p.stat().st_size} for p in stage.iterdir()}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        # mkdir(exist_ok=False) reserves the destination; never replace an existing package.
        output.mkdir()
        try:
            for p in stage.iterdir():
                os.rename(p, output / p.name)
        except BaseException:
            shutil.rmtree(output)
            raise
    finally:
        shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bvid", required=True)
    parser.add_argument("--page", type=int)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--database", type=Path)
    group.add_argument("--detail-json", type=Path)
    parser.add_argument("--source-manifest", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if not BVID.fullmatch(args.bvid):
        parser.error("invalid BV identity")
    if args.detail_json and not args.source_manifest:
        parser.error("--detail-json requires --source-manifest with capture provenance")
    try:
        detail, source = load_source(args)
        package = prepare_package(detail, source, args.bvid, args.page)
        write_package(package, args.out)
        print(json.dumps({"status": "exported", "bvid": args.bvid, "analysisId": package["binding"]["analysisId"], "output": str(args.out.resolve())}, ensure_ascii=False))
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
