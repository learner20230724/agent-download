"""Send work over an existing trusted SSH login. Client only needs Python 3.11+."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

COMMAND = "python .codex/skills/universal-downloader/scripts/run.py host"


def records(receipt):
    return [file for item in receipt["results"] for file in item.get("files", [])]


def host():
    from common import Issue
    from download import job_dir, parser, read, run

    req = json.loads(sys.stdin.buffer.readline(65537))
    action = req.get("action")
    if action == "get":
        if not isinstance(req["url"], str) or not req["url"].startswith(
            ("http://", "https://")
        ):
            raise Issue("链接格式错误")
        return run(parser().parse_args(["get", req["url"]]))
    key = req["job"]
    job = job_dir(key)
    if action in ("status", "pause", "resume"):
        return run(parser().parse_args([action, key]))
    if action != "read":
        raise Issue("未知请求")
    status = read(job / "state.json")
    if status["state"] != "done":
        raise Issue("任务尚未完成")
    index = req["index"]
    if type(index) != int or index < 0:
        raise Issue("文件序号错误")
    file = records(status)[index]
    folder = Path(read(job / "request.json")["out"]) / key
    path = Path(file["path"])
    if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
        raise Issue("文件路径不正确")
    with path.open("rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer, length=1048576)
    return None


def connect(target, req):
    if not re.fullmatch(
        r"[a-zA-Z0-9_\u4e00-\u9fff][a-zA-Z0-9_.@\u4e00-\u9fff-]*", target
    ):
        raise ValueError("请使用已配置的 SSH 主机别名")
    p = subprocess.Popen(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ServerAliveInterval=30",
            target,
            COMMAND,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    p.stdin.write((json.dumps(req) + "\n").encode())
    p.stdin.close()
    return p


def send(target, req):
    with connect(target, req) as p:
        data = p.stdout.read()
        if p.wait() or not data:
            if data:
                print(data.decode("utf8"))
            raise SystemExit("主机未完成请求，请核对 SSH 登录和任务编号")
        return json.loads(data)


def pull(target, status, folder):
    if status["state"] != "done":
        raise SystemExit("主机尚未完成任务")
    if not re.fullmatch("[0-9a-f]{24}", status["job"]):
        raise ValueError("任务编号不正确")
    folder = folder / status["job"]
    folder.mkdir(exist_ok=True, parents=True)
    for i, item in enumerate(records(status)):
        name = re.split(r"[/\\]", item["path"])[-1]
        dest = folder / f"{i + 1:03d}-{name}"
        tmp = dest.with_name(dest.name + ".part")
        if dest.exists():
            with dest.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"]:
                    continue
            raise FileExistsError(dest)
        with (
            connect(target, dict(action="read", job=status["job"], index=i)) as p,
            tmp.open("xb") as f,
        ):
            shutil.copyfileobj(p.stdout, f, length=1048576)
            code = p.wait()
        with tmp.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if code or digest != item["sha256"]:
            tmp.unlink()
            raise SystemExit("传输不完整，请重新取回")
        tmp.rename(dest)
    return folder


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("host")
    p.add_argument("action", choices=["get", "status", "pause", "resume", "pull"])
    p.add_argument("value")
    p.add_argument("--out", type=Path, default=Path.cwd())
    a = p.parse_args()
    req = dict(action="status" if a.action == "pull" else a.action)
    req["url" if a.action == "get" else "job"] = a.value
    status = send(a.host, req)
    if a.action == "pull":
        print(pull(a.host, status, a.out))
    else:
        print(json.dumps(status, ensure_ascii=False))
