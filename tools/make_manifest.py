#!/usr/bin/env python3
"""저장소의 파일 목록과 sha256으로 manifest.json을 만든다.  python3 tools/make_manifest.py [메모]"""
import hashlib, json, sys
from pathlib import Path
R = Path(__file__).resolve().parent.parent
APP = ["mj_editor.py", "mj_scenario.py", "mj_import.py", "mj_update.py", "mj_keymap.py", "mj_keycodes.json", "mj_typing.py"]
files = {n: hashlib.sha256((R / n).read_bytes()).hexdigest() for n in APP}
for p in sorted((R / "keymaps").glob("*.vil")):
    files["keymaps/" + p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
m = {"version": (R / "VERSION").read_text().strip(), "notes": " ".join(sys.argv[1:]), "files": files}
(R / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n")
print(m["version"], len(files), "files")
