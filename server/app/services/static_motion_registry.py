"""静态成品登记与文件校验：与前端共读绑定，实际可播放性以已构建站点为准。"""
from __future__ import annotations
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import os
from app.core.config import DATA_DIR

ROOT = Path(__file__).resolve().parents[3]
def data_root():
    return Path(os.environ.get('BLIH_STATIC_MOTION_DIR', str(DATA_DIR / 'motion/static')))

BINDINGS_PATH = data_root() / 'bindings.json'
# Both historical manifests are immutable data; J28 is the current registry contract.
MANIFEST_PATH = data_root() / 'manifest-j28.json'
# 公共框架必须有真实构建；作品由独立数据路由提供。
def asset_root():
    return ROOT / 'web/dist/component-motion'

SHA256 = re.compile(r'^[0-9a-f]{64}$')
REQUIRED_SHARED = {'player.html', 'runtime/om-engine.js', 'runtime/player-bridge.js',
                   'runtime/om.js', 'vendor/gsap.min.js', 'fonts/fonts.css'}

def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

@lru_cache(maxsize=256)
def _file_sha256(path, identity):
    """按实际文件身份缓存摘要；文件替换/改写/消失后绝不沿用旧成功。"""
    target = Path(path)
    try:
        with target.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        return digest if _identity(target.stat()) == identity else None
    except OSError:
        return None

def _valid_file(root, name, record):
    if not isinstance(name, str) or not isinstance(record, dict):
        return False
    if not safe_name(name): return False
    relative = PurePosixPath(name)
    if relative.is_absolute() or any(part in ('', '.', '..') for part in relative.parts):
        return False
    if not SHA256.fullmatch(str(record.get('sha256') or '')) or type(record.get('bytes')) is not int:
        return False
    try:
        path = root
        for part in relative.parts:
            path = path / part
            if path.is_symlink():
                return False
        if not path.is_file():
            return False
        info = path.stat()
        return info.st_size == record['bytes'] and _file_sha256(str(path), _identity(info)) == record['sha256']
    except OSError:
        return False

def inspect_static_motions(video_id, binding, *, assets_root=None, data_dir=None, framework_root=None):
    """区分没有旧成品、有效成品、以及已有成品但资源待修复，避免修复再收费。"""
    store = Path(data_dir) if data_dir is not None else data_root()
    bindings_path = store / 'bindings.json' if data_dir is not None else BINDINGS_PATH
    manifest_path = store / 'manifest-j28.json' if data_dir is not None else MANIFEST_PATH
    serve = lambda name: served_file(name, data_dir=store, framework_root=framework_root)
    if not isinstance(binding, dict):
        return {'items': [], 'availability': 'none'}
    if bindings_path == store / 'bindings.json' and serve('bindings.json') is None:
        return {'items': [], 'availability': 'unknown'}
    try:
        registry = json.loads(bindings_path.read_text(encoding='utf-8'))
        if not isinstance(registry, dict) or registry.get('schema') != 'component-motion-bindings/v1' or not isinstance(registry.get('entries'), list):
            raise ValueError('invalid static binding registry')
    except (OSError, ValueError, TypeError):
        # 登记不可读时无法证明目标没有旧成品，收费申请必须保守停止。
        return {'items': [], 'availability': 'unknown'}
    try:
        fingerprints = {item['componentId']: item['sha256'] for item in binding.get('components', [])}
        hits = []
        for entry in registry['entries']:
            if (not isinstance(entry, dict) or entry.get('videoId') != int(video_id)
                    or entry.get('analysisId') != binding.get('analysisId')
                    or entry.get('articleSha256') != binding.get('articleSha256')
                    or entry.get('status') not in ('published', 'verified-local')
                    or entry.get('playerPath') not in (
                        f'/component-motion/player.html?article={int(video_id)}&embed=1',
                        *(['/component-motion/standard-player.html?article=258&embed=1'] if int(video_id)==258 else []))):
                continue
            components = entry.get('components')
            if (not isinstance(components, list) or not components
                    or any(not isinstance(c, dict) or not c.get('componentId')
                           or not SHA256.fullmatch(str(c.get('sha256') or ''))
                           or fingerprints.get(c['componentId']) != c['sha256'] for c in components)):
                continue
            hits.append(entry)
        if not hits:
            return {'items': [], 'availability': 'none'}
        if manifest_path == store / 'manifest-j28.json' and serve('manifest-j28.json') is None:
            return {'items': [], 'availability': 'unavailable'}
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        files = manifest.get('files') if isinstance(manifest, dict) else None
        if not isinstance(files, dict):
            raise ValueError('invalid static asset manifest')
        root = Path(assets_root) if assets_root is not None else Path(framework_root) if framework_root is not None else asset_root()
        standard = int(video_id)==258 and hits[0].get('transport')=='standard-scene'
        article = 'standard-258/' if standard else f'articles/{int(video_id)}/'
        required = ({'standard-player.html', 'runtime/j28-standard.js', 'vendor/three.core.min.js',
                     'vendor/three.module.min.js'} | {article+n for n in ('scene.js','entry.js','config.js','scene.css')}) if standard else REQUIRED_SHARED | {article + name for name in ('index.html', 'data.js', 'scene.js')}
        selected_files = {name: record for name, record in files.items()
                          if name.startswith(article) or name.startswith(('runtime/', 'fonts/', 'vendor/')) or name in ('player.html','standard-player.html',f'presentations/{int(video_id)}.json')}
        # The optional single-root override is used by isolated registry consumers.
        single_root = assets_root is not None or bindings_path.parent != store
        def available(name, record):
            location = root if single_root or not is_work(name) else store
            return (_valid_file(location, name, record)
                    and (single_root or not is_work(name) or serve(name) is not None))
        if not required.issubset(selected_files) or not all(available(name, record) for name, record in selected_files.items()):
            return {'items': [], 'availability': 'unavailable'}
        return {'items': hits, 'availability': 'ready'}
    except (OSError, ValueError, TypeError, KeyError):
        return {'items': [], 'availability': 'unavailable'}

def matching_static_motions(video_id, binding, *, assets_root=None):
    """与前端同一登记：三层来源匹配且实际站点资源完整，才返回可播放条目。"""
    return inspect_static_motions(video_id, binding, assets_root=assets_root)['items']


WORK_PREFIXES = ('articles/', 'presentations/', 'standard-258/', 'pilot/')
WORK_INDEXES = {'bindings.json', 'manifest.json', 'manifest-j28.json', 'runtime/dynamic-player-bridge.js'}

def is_work(name):
    return name in WORK_INDEXES or name.startswith(WORK_PREFIXES)

def safe_name(name):
    return (isinstance(name, str) and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,239}', name))
            and all(part not in ('', '.', '..') for part in name.split('/')))

def served_file(name, *, data_dir=None, framework_root=None):
    """Data files must be pinned in the migrated inventory. Never fall through to SPA."""
    if not safe_name(name):
        return None
    store = Path(data_dir) if data_dir is not None else data_root()
    root = store if is_work(name) else Path(framework_root) if framework_root is not None else asset_root()
    if is_work(name):
        try:
            index = store / 'asset-inventory.json'
            if index.is_symlink(): return None
            inventory = json.loads(index.read_text())
            if not isinstance(inventory, dict) or inventory.get('schema') != 'static-motion-assets/v1': return None
            if not isinstance(inventory.get('files'), dict): return None
            record = inventory['files'].get(name)
            if not _valid_file(root, name, record): return None
        except (OSError, ValueError, TypeError, KeyError):
            return None
    else:
        # Common framework only; no application source, metadata or arbitrary data.
        if not (name in ('player.html','standard-player.html') or name.startswith(('runtime/','fonts/','vendor/','licenses/'))):
            return None
        target = root
        for part in name.split('/'):
            target = target / part
            if target.is_symlink(): return None
        if not target.is_file(): return None
    if root.is_symlink(): return None
    return root / name
