"""Install only the skill launcher and instructions. Keep runtime and outputs separate."""

import argparse
import json
import os
import shutil
from pathlib import Path

root = Path(__file__).resolve().parent
p = argparse.ArgumentParser()
p.add_argument("--out", type=Path)
a = p.parse_args()
src = root / "skills" / "universal-downloader"
dst = Path(os.getenv("CODEX_HOME", Path.home() / ".codex")) / "skills" / src.name
conf = dst / "local.json"
if dst.exists() and (
    not conf.is_file()
    or json.loads(conf.read_text(encoding="utf8")).get("root") != str(root)
):
    raise SystemExit("已有同名技能，请先核对路径")
if not (root / ".venv").is_dir():
    raise SystemExit("请先创建 .venv 环境")
opts = (
    json.loads(conf.read_text(encoding="utf8"))
    if conf.exists()
    else dict(root=str(root))
)
if a.out:
    opts["out"] = str(a.out.resolve())
for file in ["SKILL.md", "agents/openai.yaml", "scripts/run.py"]:
    (dst / file).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / file, dst / file)
conf.write_text(json.dumps(opts), encoding="utf8")
print(dst)
