#!/usr/bin/env python3
"""Copy a pre-M4 component-motion directory to data and cold archive before code rollout.

Never deletes source, overwrites different bytes, or modifies a database.
"""
import argparse
import hashlib
import json
from pathlib import Path

def preserve(source, destinations):
    source=Path(source).resolve(); destinations=[Path(p).resolve() for p in destinations]
    if any(d==source or d.is_relative_to(source) or source.is_relative_to(d) for d in destinations):
        raise ValueError('source/destination overlap')
    records={}
    for path in sorted(source.rglob('*')):
        if path.is_symlink(): raise ValueError('source symlink')
        if path.is_file():
            name=path.relative_to(source).as_posix()
            if name=='asset-inventory.json': continue
            raw=path.read_bytes();records[name]={'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}
    if not {'bindings.json','manifest-j28.json','player.html'}<=records.keys(): raise ValueError('not a pre-M4 asset set')
    inventory=(json.dumps({'schema':'static-motion-assets/v1','files':records},ensure_ascii=False,indent=2)+'\n').encode()
    # Check all destinations before the first write; never replace old data silently.
    for dest in destinations:
        for name,expected in records.items():
            p=dest/name
            if any(x.is_symlink() for x in [p,*p.parents]): raise ValueError('destination symlink')
            if p.exists() and hashlib.sha256(p.read_bytes()).hexdigest()!=expected['sha256']: raise ValueError('different existing asset: '+name)
        index=dest/'asset-inventory.json'
        if index.exists() and json.loads(index.read_bytes()).get('files')!=records: raise ValueError('different inventory')
    for dest in destinations:
        for name,expected in records.items():
            p=dest/name;p.parent.mkdir(parents=True,exist_ok=True)
            if not p.exists(): p.write_bytes((source/name).read_bytes())
            raw=p.read_bytes()
            if {'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}!=expected: raise ValueError('copy verification: '+name)
        index=dest/'asset-inventory.json'
        if not index.exists(): index.write_bytes(inventory)
    return {'files':len(records),'bytes':sum(v['bytes'] for v in records.values()),'destinations':len(destinations)}
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--archive',type=Path,required=True);a=p.parse_args()
    print(json.dumps(preserve(a.source,[a.data,a.archive])))
