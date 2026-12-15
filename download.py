"""Agent Download CLI. Stdout carries receipts. Stderr carries progress."""

import argparse
import json
import os
import re
import shutil
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import psutil
import requests

from cloud import VerificationRequired, pan
from common import (
    DEFAULT,
    STATE,
    Issue,
    atomic,
    emit,
    plan,
    progress,
    require_engine,
    route,
    share_urls,
    space,
    verify,
)
from direct import direct
from media import media
from transfer import add_options


def parser():
    p = argparse.ArgumentParser(description="Agent Download · 解析、下载、核对成品")
    p.add_argument(
        "action",
        choices=[
            "doctor",
            "accounts",
            "login",
            "probe",
            "get",
            "status",
            "pause",
            "resume",
            "guide",
            "host",
        ],
    )
    p.add_argument("urls", nargs="*", metavar="URL_OR_ID")
    p.add_argument("--out", type=Path, default=DEFAULT)
    p.add_argument("--check", action="store_true", help="在线检查有登录记录的服务")
    opts = p.add_mutually_exclusive_group()
    opts.add_argument(
        "--skip-login", metavar="SERVICE", help="在本机登录引导中跳过指定平台"
    )
    opts.add_argument(
        "--restore-login", metavar="SERVICE", help="恢复指定平台的登录提示"
    )
    add_options(p)
    p.add_argument("--interactive", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--stdin", action="store_true")
    return p


def job_dir(key):
    if not re.fullmatch("[0-9a-f]{24}", key):
        raise Issue("任务编号不正确")
    return STATE / key


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


@contextmanager
def lock(path, stop):
    # OS releases the lock on process exit, including unexpected interruption.
    with path.open("a+b") as f:
        if not f.tell():
            f.write(b"0")
            f.flush()
        f.seek(0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                if stop():
                    raise Issue("已取消排队") from None
                time.sleep(0.4)
        yield


def doctor(folder):
    require_engine()
    from importlib.metadata import version

    from app import bilibili, core, site_login

    core.yt()
    result = dict(
        engine="2.8.1",
        yt_dlp=version("yt-dlp"),
        ffmpeg=bool(shutil.which("ffmpeg")),
        ffprobe=bool(shutil.which("ffprobe")),
        site_logins=len(site_login.status()),
        bilibili_saved=Path(bilibili.COOKIE_PATH).is_file(),
        budget=plan(folder),
    )
    from accounts import clouds

    with lock(STATE / "check.lock", lambda: False):
        accounts, info = clouds(False, folder, diagnose=True)
    result.update(info)
    result["saved_logins"] = [
        k for k, v in accounts.items() if v["state"] in ("ok", "saved")
    ]
    return result


def check_done(result):
    for item in result.get("files", []):
        f = Path(item["path"])
        if (
            not f.is_file()
            or f.stat().st_size != item["bytes"]
            or verify(f)["sha256"] != item["sha256"]
        ):
            raise Issue("已完成的文件发生变化，请重新创建下载任务")


def run(a):
    STATE.mkdir(exist_ok=True, parents=True, mode=0o755 if os.name == "nt" else 0o700)
    if a.skip_login or a.restore_login:
        if a.action != "accounts":
            raise Issue("请使用 accounts 设置登录提示")
        from accounts import set_prompt

        with lock(STATE / "preferences.lock", lambda: False):
            return set_prompt(a.skip_login or a.restore_login, skip=bool(a.skip_login))
    if a.action in ("accounts", "login"):
        from accounts import login, report

        if a.action == "login":
            with lock(STATE / "login.lock", lambda: True):
                return login(a.urls, a.check)
        with lock(STATE / "check.lock", lambda: False):
            return report(a.check)
    if a.action == "doctor":
        a.out.mkdir(exist_ok=True, parents=True)
        return doctor(a.out)
    if a.action == "host":
        from transfer import host

        return host()
    if a.action == "guide":
        url = input("粘贴一条下载链接，直接回车退出引导\n").strip()
        if not url:
            return dict(state="退出引导")
        emit(**run(parser().parse_args(["probe", url])))
        if input("输入 y 下载，直接回车退出引导\n").lower() != "y":
            return dict(state="退出引导")
        a.action = "get"
        a.urls = [url]
    if a.action in ("status", "pause", "resume"):
        if len(a.urls) != 1:
            raise Issue("需提供一个任务编号")
        job = job_dir(a.urls[0])
        if not (job / "state.json").is_file():
            raise Issue("找不到该任务")
        prev = read(job / "state.json")
        if a.action == "status":
            if prev["state"] == "running" and not psutil.pid_exists(prev["pid"]):
                prev["state"] = "interrupted"
            if prev["state"] == "running" and (job / "progress.json").exists():
                prev["progress"] = read(job / "progress.json")
            return prev
        if a.action == "pause":
            if prev["state"] == "running":
                (job / "stop").touch()
            return dict(
                job=job.name,
                state="pause_requested"
                if prev["state"] == "running"
                else prev["state"],
            )
        if prev["state"] == "running" and psutil.pid_exists(prev["pid"]):
            raise Issue("任务仍在运行")
        opts = read(job / "request.json")
        opts["interactive"] = a.interactive
        for name in ("baidu_files", "baidu_connections"):
            opts[name] = getattr(a, name) or opts.get(name)
        opts["allow_stage"] = a.allow_stage or opts["allow_stage"]
        opts["yuanbao"] = a.yuanbao or opts["yuanbao"]
        opts["browser"] = a.browser or opts["browser"]
        opts["out"] = Path(opts["out"])
        a = argparse.Namespace(**opts)
    else:
        if a.stdin:
            a.urls.append(sys.stdin.read())
        if not a.urls:
            raise Issue("缺少下载链接")
        a.urls = share_urls(a.urls)
        if not a.urls:
            raise Issue("缺少下载链接")
        for url in a.urls:
            route(url, a.mode)
        job = job_dir(uuid.uuid4().hex[:24])
        job.mkdir()
        a.out = a.out.resolve()
        atomic(job / "request.json", dict(vars(a), out=str(a.out)))
    a.probe = a.action == "probe"
    if a.interactive is None:
        a.interactive = os.name == "nt" and not any(
            os.environ.get(k)
            for k in ("SSH_CONNECTION", "SSH_CLIENT", "AGENT_DOWNLOAD_HEADLESS", "CI")
        )
    a.job = job.name
    a.stop = (job / "stop").exists
    with lock(job / "run.lock", lambda: True):
        (job / "stop").unlink(missing_ok=True)
        receipt = dict(job=a.job, pid=os.getpid(), state="running", results=[])
        status = job / "state.json"
        atomic(status, receipt)
        progress.path = job / "progress.json"
        progress(0, "running", job=a.job)
        for i, url in enumerate(a.urls, 1):
            cached = job / f"{i}.json"
            kind = route(url, a.mode)
            dest = (job / "probe" if a.probe else a.out / a.job) / f"{i:03d}"

            def work(dest=dest, url=url, kind=kind, i=i):
                dest.mkdir(parents=True, exist_ok=True)
                space(dest)
                budget = {} if kind == "file" else plan(dest)
                if kind == "file":
                    progress(i, "opening_file", kind=kind)
                elif kind == "pan":
                    progress(i, "opening_share", kind=kind)
                else:
                    progress(
                        i,
                        "starting",
                        kind=kind,
                        jobs=budget["jobs"],
                        threads=budget["threads"],
                    )
                return dict(
                    item=i,
                    kind=kind,
                    **{"media": media, "page": media, "file": direct, "pan": pan}[kind](
                        url, dest, a, budget, i
                    ),
                )

            try:
                if a.stop():
                    break
                if cached.exists():
                    result = read(cached)
                    check_done(result)
                else:
                    with lock(
                        STATE
                        / (
                            "pan.lock"
                            if kind == "pan"
                            else "media.lock"
                            if kind != "file"
                            else "files.lock"
                        ),
                        a.stop,
                    ):
                        if a.stop():
                            break
                        result = work()
                    atomic(cached, result)
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, (KeyboardInterrupt, VerificationRequired)):
                    (job / "stop").touch()
                    if isinstance(exc, VerificationRequired):
                        receipt["needs_verification"] = True
                msg = (
                    str(exc)
                    if isinstance(exc, Issue)
                    else "网络传输中断，请继续此任务"
                    if isinstance(exc, requests.RequestException)
                    else f"操作未完成 ({type(exc).__name__})"
                )
                result = dict(item=i, kind=kind, error=msg)
                if os.environ.get("AGENT_DOWNLOAD_DEBUG") == "1":
                    import traceback

                    traceback.print_exc()
            receipt["results"].append(result)
            atomic(status, receipt)
            if "error" in result and kind == "pan":
                break
        failed = any("error" in x for x in receipt["results"]) or len(
            receipt["results"]
        ) != len(a.urls)
        receipt["state"] = "paused" if a.stop() else "failed" if failed else "done"
        atomic(status, receipt)
        progress.path = None
        return receipt


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        stream.reconfigure(encoding="utf8")
    try:
        result = run(parser().parse_intermixed_args())
        if result is not None:
            emit(**result)
            if result.get("state") in ("failed", "paused", "interrupted"):
                sys.exit(1)
    except (Exception, KeyboardInterrupt) as exc:
        if os.getenv("AGENT_DOWNLOAD_DEBUG") == "1":
            raise
        emit(
            state="failed",
            error=str(exc) if isinstance(exc, Issue) else type(exc).__name__,
        )
        sys.exit(1)
