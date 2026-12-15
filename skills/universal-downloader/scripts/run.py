"""Resolve the local virtual environment without storing machine details in source."""

import json
import os
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve()
config = here.parent.parent / "local.json"
settings = json.loads(config.read_text(encoding="utf8")) if config.is_file() else {}
if "host" in settings:
    from transfer import main

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf8")
    raise SystemExit(main([settings["host"], *sys.argv[1:]]))
root = Path(settings.get("root", here.parents[3]))
python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
if "out" in settings:
    os.environ.setdefault("AGENT_DOWNLOAD_DIR", settings["out"])
if not python.exists():
    raise SystemExit("请在 agent-download 安装依赖并运行 install_skill.py")
raise SystemExit(
    subprocess.call([str(python), str(root / "download.py"), *sys.argv[1:]])
)
