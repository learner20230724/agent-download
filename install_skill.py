"""Install only the skill launcher and instructions. Keep runtime and outputs separate."""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from transfer import valid_host

root = Path(__file__).resolve().parent
p = argparse.ArgumentParser()
mode = p.add_mutually_exclusive_group()
mode.add_argument("--out", type=Path, help="主机的默认下载位置")
mode.add_argument("--host", help="只安装轻量客户端，使用已配置的 SSH 主机别名")
a = p.parse_args()
if a.host is not None:
    if not valid_host(a.host):
        p.error("请指定已配置的 SSH 主机别名")
    if sys.version_info < (3, 11) or not shutil.which("ssh"):
        p.error("客户端需要 Python 3.11 或更高版本和 SSH")
src = root / "skills" / "universal-downloader"
dst = Path(os.getenv("CODEX_HOME", Path.home() / ".codex")) / "skills" / src.name
conf = dst / "local.json"
opts = dict(host=a.host) if a.host else dict(root=str(root))
if dst.exists():
    saved = json.loads(conf.read_text(encoding="utf8")) if conf.is_file() else {}
    if not all(saved.get(k) == v for k, v in opts.items()):
        raise SystemExit("已有同名技能，请先核对安装角色、主机名和路径")
    opts = saved
if not a.host and not (root / ".venv").is_dir():
    raise SystemExit("请先创建 .venv 环境")
if a.out:
    opts["out"] = str(a.out.resolve())
for file in ["SKILL.md", "agents/openai.yaml", "scripts/run.py"]:
    (dst / file).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / file, dst / file)
if a.host:
    shutil.copy2(root / "transfer.py", dst / "scripts" / "transfer.py")
conf.write_text(json.dumps(opts), encoding="utf8")
print(dst)
