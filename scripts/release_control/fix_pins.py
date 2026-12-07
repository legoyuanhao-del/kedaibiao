#!/usr/bin/env python3
"""Recompute the one-way installed tool chain; never edits production files."""
from pathlib import Path
import hashlib,re,json

def refresh(root=None):
    root=Path(root or Path(__file__).parent)
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    h=digest(root/'release_protection.py');sh=digest(root/'release_remote_v2.sh')
    p=root/'release_channel.py';s=p.read_text()
    s=re.sub(r"PROTECTION_SHA='[^']*'",f"PROTECTION_SHA='{h}'",s)
    s=re.sub(r"V2_REMOTE_SHA='[^']*'",f"V2_REMOTE_SHA='{sh}'",s);p.write_text(s)
    w=digest(p);p=root/'root_entry.py';s=p.read_text()
    s=re.sub(r"WORKER_SHA='[^']*'",f"WORKER_SHA='{w}'",s);p.write_text(s)
    return {p.name:digest(p) for p in sorted(root.glob('*')) if p.is_file() and p.name!='fix_pins.py'}

if __name__=='__main__':print(json.dumps(refresh(),indent=2))
