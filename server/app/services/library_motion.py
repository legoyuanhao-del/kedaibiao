"""Read-only batched playable index for list flags, filters and facets.

No per-card calls to motion endpoints, directory walks, or SQLite writes. DB rows
are read in batches. Source freezing/asset hashes run once per changed index;
unchanged requests only check declared file identities (not file contents).
"""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
from threading import RLock
from fastapi import HTTPException
from app.services import motion_tasks as tasks, motion_packages as packages
from app.services import static_motion_registry as static
from app.services.version_chain import official_line_sql, public_analysis_visibility_sql

_lock = RLock()
_cached_key = None
_cached_ids = frozenset()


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


def playable_video_ids(db):
    """Same public source + latest-current selection as motions/static-motions.

    A broken newest dynamic declaration never revives an older dynamic work.
    Independent valid static works remain available, as on the website.
    """
    global _cached_key, _cached_ids
    with _lock:
        store = static.data_root()
        paths = {store, packages.root() / 'artifacts'}
        registry_path, manifest_path = static.BINDINGS_PATH, static.MANIFEST_PATH
        for path in (registry_path, manifest_path, store / 'asset-inventory.json'):
            paths.add(path)
        registry = _json_at(str(registry_path), _identity(registry_path))
        manifest = _json_at(str(manifest_path), _identity(manifest_path))
        static_ids = {e['videoId'] for e in (registry.get('entries') if isinstance(registry.get('entries'), list) else [])
                      if isinstance(e, dict) and type(e.get('videoId')) is int}
        records = manifest.get('files', {})
        if isinstance(records, dict):
            for name in records:
                if static.safe_name(name):
                    paths.add((store if static.is_work(name) else static.asset_root()) / name)
        # Framework pins are part of form validation and must invalidate the index.
        paths.update(Path(__file__).parent.glob('motion_content_framework*.json'))
        rows = db.execute("""SELECT a.*,t.video_id AS owner_video_id,t.input_json,t.input_sha256,
            t.binding_json AS task_binding,t.created_at AS task_created_at
            FROM motion_artifacts a JOIN motion_tasks t ON t.id=a.task_id
            WHERE t.mode='manual' AND a.status='integrated' AND t.status='integrated'
            ORDER BY t.created_at DESC,t.id DESC""").fetchall()
        grouped = defaultdict(list)
        for row in rows:
            grouped[row['owner_video_id']].append(row)
            try:
                for entry in json.loads(row['manifest_json']).get('files', []):
                    name = entry.get('path')
                    if packages.path_ok(name): paths.add(packages.root() / 'artifacts' / row['storage_key'] / name)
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
        # Include every parent identity so replacing a directory with a symlink
        # cannot keep a previously valid child verdict.
        for path in list(paths):
            boundary = store if path.is_relative_to(store) else packages.root() if path.is_relative_to(packages.root()) else static.asset_root()
            for parent in path.parents:
                if not parent.is_relative_to(boundary): break
                paths.add(parent)
        signatures = tuple((str(p), _identity(p)) for p in sorted(paths))
        key = (tasks.encoded([videos, analyses, qualified, rows]), signatures)
        if key == _cached_key:
            return _cached_ids
        by_video, public = defaultdict(list), defaultdict(set)
        for a in analyses: by_video[a['video_id']].append(a)
        for a in qualified: public[a['video_id']].add(a['id'])
        found = set()
        for video in videos:
            vid = video['id']
            try:
                binding = tasks.freeze_rows(video, by_video[vid], public[vid])['binding']
            except (HTTPException, ValueError, TypeError, KeyError):
                continue
            dynamic = grouped[vid]
            inputs = {a['task_id']: a['input_json'] for a in dynamic}
            try:
                items = tasks.visible_from_rows(dynamic, binding, inputs.__getitem__)['items']
                if items:
                    selected = next(a for a in dynamic if a['id'] == items[0]['artifactId'])
                    files = json.loads(selected['manifest_json']).get('files', [])
                    base = packages.root() / 'artifacts' / selected['storage_key']
                    # Valid form alone is not enough when scene/index bytes are missing.
                    if (files and not base.is_symlink() and all(isinstance(e, dict) and static._valid_file(base, e.get('path'), e) for e in files)):
                        found.add(vid)
            except (HTTPException, ValueError, TypeError, KeyError, OSError, AttributeError):
                pass
            if vid not in found and vid in static_ids:
                if static.inspect_static_motions(vid, binding)['items']:
                    found.add(vid)
        # Do not cache a view across files changing during validation.
        if signatures == tuple((str(p), _identity(p)) for p in sorted(paths)):
            _cached_key, _cached_ids = key, frozenset(found)
        return frozenset(found)
