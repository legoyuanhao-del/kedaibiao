"""Validate affected animation candidates when the catalogue writer updates them."""
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from fastapi import HTTPException

from app.services import motion_tasks as tasks, motion_packages as packages
from app.services import static_motion_registry as static
from app.services.version_chain import official_line_sql, public_analysis_visibility_sql


def _identity(path):
    try:
        result = path.lstat()
        return (result.st_dev, result.st_ino, result.st_size, result.st_mtime_ns, result.st_ctime_ns, result.st_mode)
    except OSError:
        return None


@lru_cache(maxsize=8)
def _registry_at(path, identity):
    if identity is None:
        return {}
    try:
        if path.is_symlink():
            return {}
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) and _identity(path) == identity else {}
    except (OSError, ValueError):
        return {}


def _static_video_ids():
    registry = _registry_at(static.BINDINGS_PATH, _identity(static.BINDINGS_PATH))
    entries = registry.get("entries")
    if registry.get("schema") != "component-motion-bindings/v1" or not isinstance(entries, list):
        return set()
    return {entry["videoId"] for entry in entries if isinstance(entry, dict) and type(entry.get("videoId")) is int}


def static_source_state():
    """Cheap change detector for separately deployed static files and runtime pins."""
    runtime = [
        static.asset_root(),
        *sorted(Path(__file__).parent.glob("motion_content_framework*.json")),
    ]
    registry = [static.BINDINGS_PATH, static.MANIFEST_PATH, static.data_root() / "asset-inventory.json"]
    signatures = []
    for group in (runtime, registry):
        identities = [(str(path), _identity(path)) for path in group]
        signatures.append(sha256(json.dumps(identities).encode()).hexdigest())
    return json.dumps(signatures), _static_video_ids()


def playable_video_ids(db, scope):
    """Use the same current-source binding and newest selection as motion detail.

    A broken newest dynamic declaration never revives an older dynamic work.
    Independent valid static works remain available, as on the website.
    """
    if not scope:
        return frozenset()
    static_ids = _static_video_ids() & scope
    args = (json.dumps(sorted(scope)),)
    rows = db.execute("""SELECT a.*,t.video_id AS owner_video_id,t.input_json,t.input_sha256,
        t.binding_json AS task_binding,t.created_at AS task_created_at
        FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
        WHERE t.mode='manual' AND a.status='integrated' AND t.status='integrated'
          AND t.video_id IN (SELECT value FROM json_each(?))
        ORDER BY t.created_at DESC,t.id DESC""", args).fetchall()
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["owner_video_id"]].append(row)
    candidates = sorted(static_ids | grouped.keys())
    if not candidates:
        return frozenset()
    args = (json.dumps(candidates),)
    videos = db.execute("""SELECT v.*,c.name AS creator_name,c.mid AS creator_mid
        FROM videos v LEFT JOIN creators c ON c.id=v.creator_id
        WHERE v.id IN (SELECT value FROM json_each(?)) ORDER BY v.id""", args).fetchall()
    analyses = db.execute(f"""SELECT * FROM analyses a WHERE a.video_id IN (SELECT value FROM json_each(?))
        AND {official_line_sql('a')} ORDER BY a.id""", args).fetchall()
    qualified = db.execute(f"""SELECT a.id,a.video_id FROM analyses a JOIN videos v ON v.id=a.video_id
        WHERE v.id IN (SELECT value FROM json_each(?))
        AND {public_analysis_visibility_sql('a','v')} ORDER BY a.id""", args).fetchall()
    by_video, public = defaultdict(list), defaultdict(set)
    for row in analyses:
        by_video[row["video_id"]].append(row)
    for row in qualified:
        public[row["video_id"]].add(row["id"])
    exporter = tasks.exporter()
    queued = []
    bindings = {}

    def queue_fingerprints(components):
        result = []
        queued.append((exporter.encode_components(components), result))
        return result

    for video in videos:
        vid = video["id"]
        try:
            bindings[vid] = tasks.freeze_rows(
                video, by_video[vid], public[vid], fingerprint=queue_fingerprints
            )["binding"]
        except (HTTPException, ValueError, TypeError, KeyError):
            continue
    if queued:
        groups = exporter.batch_component_fingerprints([source for source, _ in queued])
        for (_, result), fingerprints in zip(queued, groups, strict=True):
            result.extend(fingerprints)

    found = set()
    artifacts_root = packages.root() / "artifacts"
    for vid, binding in bindings.items():
        dynamic = grouped[vid]
        inputs = {row["task_id"]: row["input_json"] for row in dynamic}
        try:
            items = tasks.visible_from_rows(dynamic, binding, inputs.__getitem__)["items"]
            if items:
                selected = next(row for row in dynamic if row["id"] == items[0]["artifactId"])
                files = json.loads(selected["manifest_json"]).get("files", [])
                base = artifacts_root / selected["storage_key"]
                if files and not base.is_symlink() and all(
                    isinstance(entry, dict) and static._valid_file(base, entry.get("path"), entry)
                    for entry in files
                ):
                    found.add(vid)
        except (HTTPException, ValueError, TypeError, KeyError, OSError, AttributeError):
            pass
        if vid not in found and vid in static_ids and static.inspect_static_motions(vid, binding)["items"]:
            found.add(vid)
    return frozenset(found)
