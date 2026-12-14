"""Read-only batched playable index for list flags, filters and facets.

No per-card calls to motion endpoints, directory walks, or SQLite writes. DB rows
are read in batches. Source freezing/asset hashes run once per changed index;
unchanged requests only check declared file identities (not file contents).
"""
from collections import OrderedDict, defaultdict
from functools import lru_cache
from hashlib import sha256
import json
import pickle
from pathlib import Path
from threading import RLock
from fastapi import HTTPException
from app.services import motion_tasks as tasks, motion_packages as packages
from app.services import static_motion_registry as static
from app.services.version_chain import official_line_sql, public_analysis_visibility_sql

_lock = RLock()
_cached_views = OrderedDict()
_MAX_CACHED_VIEWS = 16


def _identity(path):
    try:
        s = path.lstat()
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode)
    except OSError:
        return None


@lru_cache(maxsize=16)
def _json_at(path, identity):
    if identity is None:
        return {}
    try:
        target = Path(path)
        if target.is_symlink(): return {}
        value = json.loads(target.read_bytes())
        return value if isinstance(value, dict) and _identity(target) == identity else {}
    except (OSError, ValueError):
        return {}


def playable_video_ids(db, scope=None):
    """Same public source + latest-current selection as motions/static-motions.

    A broken newest dynamic declaration never revives an older dynamic work.
    Independent valid static works remain available, as on the website.
    """
    if scope is not None and not scope:
        return frozenset()
    with _lock:
        store = static.data_root()
        package_root = packages.root()
        artifacts_root = package_root / 'artifacts'
        asset_root = static.asset_root()
        paths = {store, package_root, artifacts_root, asset_root}

        # Replacing a parent directory with a symlink must invalidate its children.
        # Each shared parent is visited once, even when thousands of files use it.
        def track(path, root):
            if not path.is_relative_to(root):
                paths.add(path)
                return
            while path not in paths:
                paths.add(path)
                path = path.parent

        registry_path, manifest_path = static.BINDINGS_PATH, static.MANIFEST_PATH
        for path in (registry_path, manifest_path, store / 'asset-inventory.json'):
            track(path, store)
        registry = _json_at(str(registry_path), _identity(registry_path))
        manifest = _json_at(str(manifest_path), _identity(manifest_path))
        static_ids = {e['videoId'] for e in (registry.get('entries') if isinstance(registry.get('entries'), list) else [])
                      if isinstance(e, dict) and type(e.get('videoId')) is int}
        if scope is not None:
            static_ids.intersection_update(scope)
        records = manifest.get('files', {})
        if static_ids and isinstance(records, dict):
            for name in records:
                if static.safe_name(name):
                    root = store if static.is_work(name) else asset_root
                    track(root / name, root)
        # Framework pins are part of form validation and must invalidate the index.
        paths.update(Path(__file__).parent.glob('motion_content_framework*.json'))
        subset = "AND t.video_id IN (SELECT value FROM json_each(?))" if scope is not None else ""
        values = (json.dumps(sorted(scope)),) if scope is not None else ()
        rows = db.execute(f"""SELECT a.*,t.video_id AS owner_video_id,t.input_json,t.input_sha256,
            t.binding_json AS task_binding,t.created_at AS task_created_at
            FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
            WHERE t.mode='manual' AND a.status='integrated' AND t.status='integrated'
            {subset} ORDER BY t.created_at DESC,t.id DESC""", values).fetchall()
        grouped = defaultdict(list)
        for row in rows:
            grouped[row['owner_video_id']].append(row)
            try:
                for entry in json.loads(row['manifest_json']).get('files', []):
                    name = entry.get('path')
                    if packages.path_ok(name):
                        track(artifacts_root / row['storage_key'] / name, package_root)
            except (ValueError, TypeError, AttributeError):
                pass
        candidates = sorted(static_ids | grouped.keys())
        if not candidates:
            return frozenset()
        # JSON parameter avoids a variable-count limit on large catalogues.
        args = (json.dumps(candidates),)
        videos = db.execute("""SELECT v.*,c.name AS creator_name,c.mid AS creator_mid
            FROM videos v LEFT JOIN creators c ON c.id=v.creator_id
            WHERE v.id IN (SELECT value FROM json_each(?)) ORDER BY v.id""", args).fetchall()
        analyses = db.execute(f"SELECT * FROM analyses a WHERE a.video_id IN (SELECT value FROM json_each(?)) AND {official_line_sql('a')} ORDER BY a.id", args).fetchall()
        qualified = db.execute(f"""SELECT a.id,a.video_id FROM analyses a JOIN videos v ON v.id=a.video_id
            WHERE v.id IN (SELECT value FROM json_each(?)) AND {public_analysis_visibility_sql('a','v')} ORDER BY a.id""", args).fetchall()
        signatures = tuple((str(p), _identity(p)) for p in sorted(paths))
        # The source can change in place, so hash the exact read snapshot. The
        # cache stores one digest per view, without retaining article/animation text.
        key = sha256(pickle.dumps((videos, analyses, qualified, rows, signatures), protocol=5)).digest()
        if key in _cached_views:
            _cached_views.move_to_end(key)
            return _cached_views[key]
        by_video, public = defaultdict(list), defaultdict(set)
        for a in analyses: by_video[a['video_id']].append(a)
        for a in qualified: public[a['video_id']].add(a['id'])
        exporter = tasks.exporter()
        queued = []
        bindings = {}

        def queue_fingerprints(components):
            result = []
            queued.append((exporter.encode_components(components), result))
            return result

        for video in videos:
            vid = video['id']
            try:
                bindings[vid] = tasks.freeze_rows(
                    video, by_video[vid], public[vid], fingerprint=queue_fingerprints
                )['binding']
            except (HTTPException, ValueError, TypeError, KeyError):
                continue
        if queued:
            groups = exporter.batch_component_fingerprints([source for source, _ in queued])
            for (_, result), fingerprints in zip(queued, groups, strict=True):
                result.extend(fingerprints)

        found = set()
        for vid, binding in bindings.items():
            dynamic = grouped[vid]
            inputs = {a['task_id']: a['input_json'] for a in dynamic}
            try:
                items = tasks.visible_from_rows(dynamic, binding, inputs.__getitem__)['items']
                if items:
                    selected = next(a for a in dynamic if a['id'] == items[0]['artifactId'])
                    files = json.loads(selected['manifest_json']).get('files', [])
                    base = artifacts_root / selected['storage_key']
                    # Valid form alone is not enough when scene/index bytes are missing.
                    if (files and not base.is_symlink() and all(isinstance(e, dict) and static._valid_file(base, e.get('path'), e) for e in files)):
                        found.add(vid)
            except (HTTPException, ValueError, TypeError, KeyError, OSError, AttributeError):
                pass
            if vid not in found and vid in static_ids:
                if static.inspect_static_motions(vid, binding)['items']:
                    found.add(vid)
        # Do not cache a view across files changing during validation.
        result = frozenset(found)
        if signatures == tuple((str(p), _identity(p)) for p in sorted(paths)):
            _cached_views[key] = result
            if len(_cached_views) > _MAX_CACHED_VIEWS:
                _cached_views.popitem(last=False)
        return result
