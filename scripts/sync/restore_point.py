#!/usr/bin/env python3
"""将已验证周点恢复到独立新目录；从不覆盖当前库或生产数据。"""
import argparse
import json
import shutil
import tempfile
from pathlib import Path
import mirrorlib as ml


def restore(point, target, *, allowed_roots, allowed_mounts=None, allow_unverified_mount=False):
    point, target = Path(point).absolute(), Path(target).absolute()
    ml.require_mount_for_target(target, allowed_roots, allowed_mounts=allowed_mounts, allow_unverified=allow_unverified_mount)
    ml.assert_disjoint(point=point, target=target)
    if target.exists() or target.is_symlink():
        raise ValueError('恢复目标必须是新目录，禁止覆盖任何现役库')
    if any(p.is_symlink() for p in [point, *point.parents, *point.rglob('*')]):
        raise ValueError('恢复点包含软链')
    manifest = json.loads((point / ml.MANIFEST).read_bytes())
    if not isinstance(manifest, dict) or set(manifest.get('requiredDbs', [])) != set(ml.REQUIRED_DBS) or set(manifest.get('dbFingerprints', {})) != set(ml.REQUIRED_DBS):
        raise ValueError('恢复点必须包含准确双库')
    for name in manifest.get('fileManifest', {}):
        ml.safe_subpath(point, name)
    result = ml.restore_verify(point)
    if not result['ok']:
        raise ValueError('恢复点不完整：' + '; '.join(result['problems'][:5]))
    # Refuse links anywhere, including metadata not covered by fileManifest.
    if any(p.is_symlink() for p in [point, *point.parents, *point.rglob('*')]):
        raise ValueError('恢复点包含软链')
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.restore-', dir=target.parent))
    try:
        shutil.copytree(point, stage, dirs_exist_ok=True, symlinks=True)
        if any(p.is_symlink() for p in stage.rglob('*')):
            raise ValueError('复制期间出现软链')
        after = ml.restore_verify(stage)
        if not after['ok'] or (stage / ml.MANIFEST).read_bytes() != (point / ml.MANIFEST).read_bytes():
            raise ValueError('恢复复制后对账失败')
        # A hard link used as an exclusive reservation would be a partial destination.
        # The parent lock instead keeps cooperating restore calls single-writer.
        with ml.exclusive_lock(target.parent, 'restore'):
            if target.exists() or target.is_symlink():
                raise ValueError('恢复目标已被占用')
            stage.rename(target)
        return {'status': 'restored', 'target': str(target), 'verification': after}
    finally:
        if stage.exists(): shutil.rmtree(stage)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--point', type=Path, required=True)
    p.add_argument('--target', type=Path, required=True)
    p.add_argument('--allowed-root', action='append', required=True)
    p.add_argument('--allowed-mount', action='append', required=True)
    a = p.parse_args()
    print(json.dumps(restore(a.point, a.target, allowed_roots=a.allowed_root, allowed_mounts=a.allowed_mount)))
