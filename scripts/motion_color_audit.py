"""Advisory literal-color audit using the exact runtime palette, never a second color algorithm."""
from pathlib import Path
import json
import subprocess

def audit_scene(path):
    here=Path(__file__).resolve().parent
    palette=here/'framework/palette-rules.js' if (here/'framework').is_dir() else here.parent/'web/public/component-motion/runtime/palette-rules.js'
    result=subprocess.run(['node',str(here/'motion_color_audit.mjs'),str(Path(path).resolve()),str(palette)],capture_output=True,text=True,timeout=20,check=True)
    return json.loads(result.stdout)
