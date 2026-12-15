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
MAX_REQUEST = 65536
STREAM_HEADER = b"ADL1\n"
FLAGS = (
    "audio",
    "images",
    "all",
    "subs",
    "cover",
    "no_text",
    "browser",
    "yuanbao",
    "allow_stage",
)
NUMBERS = ("height", "baidu_files", "baidu_connections")
ACTIONS = ("get", "probe", "status", "pause", "resume", "doctor")


def add_options(p):
    """Options that can be used on either side of a connection."""
    p.add_argument("--baidu-files", type=int, choices=range(1, 21), metavar="1..20")
    p.add_argument(
        "--baidu-connections", type=int, choices=range(1, 21), metavar="1..20"
    )
    p.add_argument("--mode", choices=["auto", "file", "media", "page"], default="auto")
    opts = p.add_mutually_exclusive_group()
    opts.add_argument("--audio", action="store_true")
    opts.add_argument("--images", action="store_true")
    opts.add_argument("--height", type=int)
    opts = p.add_mutually_exclusive_group()
    opts.add_argument("--all", action="store_true")
    opts.add_argument("--pick", type=lambda s: [int(i) for i in s.split(",")])
    for key in FLAGS[3:]:
        p.add_argument("--" + key.replace("_", "-"), action="store_true")


def valid_host(name):
    return bool(
        re.fullmatch(r"[a-zA-Z0-9_\u4e00-\u9fff][a-zA-Z0-9_.@\u4e00-\u9fff-]*", name)
    )


def option_args(opts):
    """Accept only typed values. Paths and CLI actions are never client options."""
    if not isinstance(opts, dict) or opts.keys() - {*FLAGS, *NUMBERS, "mode", "pick"}:
        raise ValueError
    args = []
    for name, val in opts.items():
        flag = "--" + name.replace("_", "-")
        if name in FLAGS and val is True:
            args.append(flag)
        elif name in NUMBERS and type(val) is int and val > 0:
            args.extend([flag, str(val)])
        elif name == "mode" and val in ("auto", "file", "media", "page"):
            args.extend([flag, val])
        elif (
            name == "pick"
            and isinstance(val, list)
            and val
            and all(type(i) is int and i > 0 for i in val)
        ):
            args.extend([flag, ",".join(map(str, val))])
        else:
            raise ValueError
    return args


def records(receipt):
    return [file for item in receipt["results"] for file in item.get("files", [])]


def host(req=None):
    from common import Issue
    from download import job_dir, parser, read, run

    if req is None:
        line = sys.stdin.buffer.readline(MAX_REQUEST + 1)
        if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
            raise Issue("请求不完整或过长，请分批提交")
        req = json.loads(line)
    if not isinstance(req, dict):
        raise Issue("请求格式错误")
    action = req.get("action")
    if action not in ("read", "stream"):
        if action not in ACTIONS:
            raise Issue("未知请求")
        try:
            args = parser().parse_args(
                [action, "--no-interactive", *option_args(req.get("options", {}))]
            )
        except (ValueError, SystemExit):
            raise Issue("下载参数不正确") from None
        if action == "doctor":
            info = run(args)
            return {
                k: info[k]
                for k in ("engine", "ffmpeg", "ffprobe", "share_detection", "budget")
                if k in info
            }
        if action in ("get", "probe"):
            urls = req.get("urls", [req.get("url")])
            if (
                not isinstance(urls, list)
                or not urls
                or not all(isinstance(v, str) and v.strip() for v in urls)
            ):
                raise Issue("请提供链接或分享内容")
            args.urls = urls
        else:
            if not isinstance(req.get("job"), str):
                raise Issue("请提供任务编号")
            args.urls = [req["job"]]
        return run(args)
    key = req.get("job")
    if not isinstance(key, str):
        raise Issue("请提供任务编号")
    job = job_dir(key)
    status = read(job / "state.json")
    if status["state"] != "done":
        raise Issue("任务尚未完成")
    parts = [[req.get("index"), 0]] if action == "read" else req.get("parts")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 1000:
        raise Issue("文件列表错误")
    items = records(status)
    folder = Path(read(job / "request.json")["out"]) / key
    files = {}
    for part in parts:
        if (
            not isinstance(part, list)
            or len(part) != 2
            or not all(type(v) is int for v in part)
        ):
            raise Issue("文件列表格式错误")
        index, offset = part
        if index in files or not 0 <= index < len(items):
            raise Issue("文件序号错误")
        item = items[index]
        path = Path(item["path"])
        if (
            folder.is_symlink()
            or path.is_symlink()
            or not path.is_file()
            or not path.resolve().is_relative_to(folder.resolve())
            or path.stat().st_size != item["bytes"]
            or not 0 <= offset <= item["bytes"]
        ):
            raise Issue("文件或续传位置不正确")
        files[index] = (path, offset)
    if action == "stream":
        sys.stdout.buffer.write(STREAM_HEADER)
    try:
        for path, offset in files.values():
            with path.open("rb") as f:
                f.seek(offset)
                shutil.copyfileobj(f, sys.stdout.buffer, length=1048576)
    except OSError:
        # No JSON can be appended to a partial binary stream.
        raise SystemExit(1) from None
    return None


def connect(target, req):
    if not valid_host(target):
        raise ValueError("请使用已配置的 SSH 主机别名")
    data = (json.dumps(req, ensure_ascii=False) + "\n").encode()
    if len(data) > MAX_REQUEST:
        raise ValueError("请求过长，请分批提交")
    p = subprocess.Popen(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "ServerAliveInterval=30",
            target,
            COMMAND,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    p.stdin.write(data)
    p.stdin.close()
    return p


def send(target, req):
    with connect(target, req) as p:
        data = p.stdout.read()
        code = p.wait()
        if data and code in (0, 1):
            try:
                reply = json.loads(data)
                if isinstance(reply, dict) and (
                    not code
                    or reply.get("state") in ("paused", "interrupted", "failed")
                ):
                    return reply
            except (ValueError, UnicodeError):
                pass
        raise SystemExit("主机未完成请求，请核对 SSH 登录和主机技能安装")


def local_file(folder, i, item):
    name = re.split(r"[/\\]", item["path"])[-1]
    if not name or ":" in name or "\0" in name:
        raise ValueError("文件名不正确")
    return folder / f"{i + 1:03d}-{name}"


def receive(stream, tmp, dest, item, offset):
    digest = hashlib.sha256()
    with tmp.open("r+b" if offset else "xb") as f:
        if offset:
            if (
                tmp.is_symlink()
                or tmp.stat().st_nlink != 1
                or tmp.stat().st_size != offset
            ):
                raise SystemExit("续传文件发生变化")
            digest = hashlib.file_digest(f, "sha256")
            f.seek(offset)
        while f.tell() < item["bytes"]:
            block = stream.read(min(1048576, item["bytes"] - f.tell()))
            if not block:
                raise SystemExit("取回中断，再次运行 pull 可继续")
            f.write(block)
            digest.update(block)
    if digest.hexdigest() != item["sha256"]:
        tmp.unlink()
        raise SystemExit("文件摘要不匹配，请重新取回")
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    tmp.rename(dest)


def pull(target, status, folder):
    if status["state"] != "done":
        raise SystemExit("主机尚未完成任务")
    if not re.fullmatch("[0-9a-f]{24}", status["job"]):
        raise ValueError("任务编号不正确")
    folder = folder / status["job"]
    if folder.is_symlink():
        raise ValueError("任务目录不能是符号链接")
    folder.mkdir(exist_ok=True, parents=True)
    pending = []
    needed = 0
    for i, item in enumerate(records(status)):
        if (
            not re.fullmatch("[a-f0-9]{64}", item["sha256"])
            or type(item["bytes"]) is not int
            or item["bytes"] <= 0
        ):
            raise ValueError("文件回执不正确")
        dest = local_file(folder, i, item)
        if dest.is_symlink():
            raise FileExistsError(dest)
        if dest.exists():
            with dest.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"]:
                    continue
            raise FileExistsError(dest)
        tmp = folder / f".{i:03d}-{item['sha256']}.part"
        if (
            tmp.is_symlink()
            or tmp.exists()
            and (not tmp.is_file() or tmp.stat().st_nlink != 1)
        ):
            raise FileExistsError(tmp)
        offset = tmp.stat().st_size if tmp.exists() else 0
        if offset > item["bytes"]:
            raise ValueError("本地续传文件大于目标文件")
        if not offset and tmp.exists():
            tmp.unlink()
        needed += item["bytes"] - offset
        pending.append((i, offset, tmp, dest, item))
    if shutil.disk_usage(folder).free < needed:
        raise SystemExit("客户端磁盘空间不足")
    for start in range(0, len(pending), 1000):
        batch = pending[start : start + 1000]
        parts = [[n, offset] for n, offset, *_ in batch]
        with connect(
            target, dict(action="stream", job=status["job"], parts=parts)
        ) as p:
            if p.stdout.read(len(STREAM_HEADER)) != STREAM_HEADER:
                raise SystemExit("主机没有返回文件流，请核对主机版本和文件状态")
            for _, offset, tmp, dest, item in batch:
                receive(p.stdout, tmp, dest, item, offset)
            if p.stdout.read(1) or p.wait():
                raise SystemExit("主机文件流异常，请重新核对任务")
    return folder


def main(argv=None):
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("host")
    p.add_argument("action", choices=(*ACTIONS, "pull"))
    p.add_argument("values", nargs="*")
    p.add_argument("--out", type=Path, help="在客户端保存下载结果")
    p.add_argument("--stdin", action="store_true")
    add_options(p)
    a = p.parse_intermixed_args(argv)
    req = dict(action="status" if a.action == "pull" else a.action)
    if a.action in ("get", "probe"):
        if a.stdin:
            a.values.append(sys.stdin.read())
        if not a.values:
            p.error("请提供链接或分享内容")
        req["urls"] = a.values
    elif a.action != "doctor":
        if len(a.values) != 1 or not re.fullmatch("[0-9a-f]{24}", a.values[0]):
            p.error("需提供一个有效的任务编号")
        req["job"] = a.values[0]
    if a.action in ("get", "probe", "resume"):
        req["options"] = {
            k: getattr(a, k)
            for k in (*FLAGS, *NUMBERS, "mode", "pick")
            if getattr(a, k) is not None and getattr(a, k) is not False
        }
    if a.out and a.action not in ("get", "resume", "pull"):
        p.error("只有下载、继续和取回任务时可以指定本地目录")
    status = send(a.host, req)
    if (a.action == "pull" or a.out) and status.get("state") == "done":
        folder = pull(a.host, status, (a.out or Path.cwd()).resolve())
        for i, item in enumerate(records(status)):
            item["path"] = str(local_file(folder, i, item))
        status["local_folder"] = str(folder)
    print(json.dumps(status, ensure_ascii=False))
    return int(
        status.get("state") in ("failed", "paused", "interrupted")
        or a.action == "pull"
        and status.get("state") != "done"
    )


if __name__ == "__main__":
    raise SystemExit(main())
