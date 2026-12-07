#!/usr/bin/env python3
"""只读核验 M4 迁移清单；发布前调用，不搬文件、不写库。"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath


def verify(root):
    root = Path(root).absolute()
    if any(p.is_symlink() for p in [root, *root.parents]):
        raise ValueError('静态资产根不可为软链')
    index = root / 'asset-inventory.json'
    if index.is_symlink():
        raise ValueError('清单不可为软链')
    inventory = json.loads(index.read_bytes())
    if not isinstance(inventory, dict) or inventory.get('schema') != 'static-motion-assets/v1':
        raise ValueError('迁移清单格式错误')
    files = inventory.get('files')
    if not isinstance(files, dict) or not {'bindings.json', 'manifest-j28.json', 'player.html'} <= files.keys():
        raise ValueError('迁移清单不完整')
    for name, spec in files.items():
        rel = PurePosixPath(name)
        if rel.is_absolute() or any(p in ('', '.', '..') for p in name.split('/')):
            raise ValueError('清单路径越界')
        path = root
        for part in rel.parts:
            path /= part
            if path.is_symlink():
                raise ValueError('资源不可为软链：' + name)
        raw = path.read_bytes()
        if not isinstance(spec, dict) or spec != {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}:
            raise ValueError('迁移资源指纹不符：' + name)
    return {'status': 'verified', 'files': len(files), 'inventorySha256': hashlib.sha256(index.read_bytes()).hexdigest()}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data', type=Path, required=True)
    print(json.dumps(verify(p.parse_args().data)))
