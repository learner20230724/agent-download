"""Build an isolated Windows helper from a pinned, unmodified upstream Git tree."""

import hashlib
import io
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from common import ENGINE, PIN, ROOT, require_engine

VENV = ROOT / ".venv"
TOOLS = VENV / "toolchain"
ARCHIVE = "go1.27.5.windows-amd64.zip"
DIGEST = "d32fac0b088b92c35df5c230fd5e8a71f3b68c5196c5c53dd349cbcb989e1847"


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def compiler():
    local = TOOLS / "go/bin/go.exe"
    if local.is_file():
        return local
    if system := shutil.which("go"):
        version = subprocess.check_output([system, "version"], text=True)
        found = re.search(r"go(\d+)\.(\d+)", version)
        if found and tuple(map(int, found.groups())) >= (1, 27):
            return Path(system)
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit("请在此架构上先安装 Go 1.27 或更高版本")
    TOOLS.mkdir(parents=True, exist_ok=True)
    archive = TOOLS / ARCHIVE
    if not archive.is_file() or checksum(archive) != DIGEST:
        print("下载 Go 1.27.5 便携工具并核对 SHA-256", flush=True)
        with requests.get(
            f"https://go.dev/dl/{ARCHIVE}", stream=True, timeout=(20, 90)
        ) as r:
            r.raise_for_status()
            with archive.open("wb") as f:
                for block in r.iter_content(1048576):
                    f.write(block)
    if checksum(archive) != DIGEST:
        raise SystemExit("Go 便携包摘要不匹配")
    with zipfile.ZipFile(archive) as z:
        z.extractall(TOOLS)
    return local


def prepare(folder):
    require_engine()
    data = subprocess.check_output(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-C",
            str(ENGINE),
            "archive",
            "--format=tar",
            f"{PIN}:pan",
        ]
    )
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(folder, filter="data")
    subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "apply",
            "--no-index",
            "--unidiff-zero",
            "--whitespace=error",
            str(ROOT / "pan-agent.patch"),
        ],
        cwd=folder,
        check=True,
    )
    if not (folder / "internal/engine/agent.go").is_file():
        raise SystemExit("网盘隔离补丁没有应用")


def build():
    if os.name != "nt":
        raise SystemExit(
            "网盘主机请使用 Windows，其他电脑可运行 install_skill.py --host 主机别名"
        )
    if not VENV.is_dir():
        raise SystemExit("请先创建 .venv")
    go = compiler()
    env = dict(
        os.environ,
        CGO_ENABLED="0",
        GOWORK="off",
        GOTOOLCHAIN="local",
        GOCACHE=str(VENV / "go-cache"),
        GOPATH=str(VENV / "go-path"),
    )
    env.setdefault("GOMODCACHE", str(VENV / "agent-mod"))
    env.setdefault("GOMAXPROCS", "4")
    flags = ["-mod=readonly", "-trimpath", "-buildvcs=false"]
    target = VENV / "agent-pan.exe"
    with tempfile.TemporaryDirectory(prefix="agent-pan-") as temp:
        folder = Path(temp)
        prepare(folder)
        sums = checksum(folder / "go.sum")

        def run_go(*args):
            subprocess.run([str(go), *args], cwd=folder, env=env, check=True)

        run_go(
            "test",
            *flags,
            "-run",
            "^TestAgent",
            "./internal/account",
            "./internal/queue",
            "./internal/provider/baidu",
        )
        exe = target.with_name(f"agent-pan-{os.getpid()}.exe")
        run_go("build", *flags, "-ldflags=-s -w", "-o", str(exe), "./cmd/pan-engine")
        run_go("mod", "verify")
        if checksum(folder / "go.sum") != sums:
            raise SystemExit("依赖与上游 go.sum 不一致，原引擎保持不变")
        help_text = subprocess.check_output([str(exe), "-h"], stderr=subprocess.STDOUT)
        if not all(flag in help_text for flag in (b"-account-file", b"-allow-stage")):
            raise SystemExit("网盘组件缺少账号隔离参数")
        # Windows may still hold a just-exited executable open for a short time.
        for delay in (0.05, 0.15, 0.4, 1.0, 2.0, None):
            try:
                os.replace(exe, target)
                break
            except PermissionError as e:
                if e.winerror not in (5, 32) or delay is None:
                    raise
                time.sleep(delay)
    print("Agent Download · 网盘引擎", target.name, checksum(target))


if __name__ == "__main__":
    build()
