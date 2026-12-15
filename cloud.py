"""Local JSON-lines client for pan-engine. One process owns a private queue."""

import base64
import json
import os
import queue
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from common import (
    BAIDU,
    ROOT,
    STATE,
    Issue,
    atomic,
    domain,
    match,
    progress,
    space,
    verify,
)
from media import choose

EXE = Path(os.getenv("PAN_ENGINE", ROOT / ".venv" / "agent-pan.exe"))

LOGIN_IDS = ("baidu", "quark", "pan123", "pikpak")


class VerificationRequired(Issue):
    pass


def provider_of(url):
    host = domain(url)
    for name, hosts in (
        ("baidu", BAIDU),
        ("quark", ("quark.cn",)),
        ("mega", ("mega.nz", "mega.io", "mega.co.nz")),
        ("pikpak", ("mypikpak.net", "mypikpak.com")),
    ):
        if match(host, hosts):
            return name
    return "pan123"


def login_dir(provider):
    if provider not in LOGIN_IDS:
        raise Issue("不支持此网盘登录")
    return STATE / "logins" / provider


def login_source(provider):
    if provider in LOGIN_IDS:
        extra = login_dir(provider)
        if (extra / "enabled").is_file() and (extra / "accounts.dat").is_file():
            return extra / "accounts.dat"
    return (
        Path(os.getenv("APPDATA", Path.home()))
        / "VideoDownloader"
        / "pan"
        / "accounts.dat"
    )


def baidu_limits(account, budget, jobs=None, threads=None):
    verified = (
        account.get("provider") == "baidu"
        and account.get("loggedIn")
        and account.get("checked")
        and not account.get("expired", True)
        and account.get("isVip")
    )
    if not verified or budget.get("busy"):
        return (1, 1)
    return (
        min(20, jobs or min(2, budget["jobs"])),
        min(20, threads or min(8, budget["threads"])),
    )


def account_view(e, provider, check=False, account=None):
    if account is None:
        account = next(
            (x for x in e.call("accounts") or [] if x["provider"] == provider), {}
        )
    if check and account.get("loggedIn") and not account.get("checked"):
        try:
            account = e.call("refreshAccount", provider=provider, force=False)
        except VerificationRequired:
            raise
        except Issue:
            account = dict(account, checked=False)
    return account


def configure(e, provider, budget, args):
    jobs, threads = budget["jobs"], budget["threads"]
    if provider == "baidu":
        # openShare already checks the account. Reuse that result when available.
        account = account_view(e, provider, True)
        if account.get("expired"):
            raise Issue("百度网盘登录已过期，请在主机重新扫码")
        jobs, threads = baidu_limits(
            account,
            budget,
            getattr(args, "baidu_files", None),
            getattr(args, "baidu_connections", None),
        )
    if e.challenged:
        jobs = 1
    cfg = e.call("getSettings")
    cfg.update(maxConcurrent=jobs, connsPerTask=threads, maxAutoRetries=0)
    saved = e.call("saveSettings", settings=cfg)
    if not saved or any(
        saved.get(k) != cfg[k]
        for k in ("maxConcurrent", "connsPerTask", "maxAutoRetries")
    ):
        raise Issue("网盘引擎未应用并发设置")
    return dict(jobs=jobs, threads=threads)


def ask_person(challenge):
    import io
    import tkinter as tk

    from PIL import Image, ImageTk

    image = Image.open(
        io.BytesIO(base64.b64decode(challenge["image"].split(",", 1)[1]))
    )
    win = tk.Tk()
    win.title("网盘验证")
    pic = ImageTk.PhotoImage(image)
    win.attributes("-topmost", True)
    tk.Label(win, text="百度网盘需要验证，输入后自动继续", padx=22, pady=10).pack()
    tk.Label(win, image=pic).pack()
    value = tk.Entry(win)
    value.pack(pady=8)
    value.focus_set()
    answer = []

    def done(*_):
        code = value.get().strip()
        if not code:
            return
        answer.append(code)
        win.destroy()

    value.bind("<Return>", done)
    win.bind("<Escape>", lambda _: win.destroy())
    tk.Button(win, text="验证并继续", command=done).pack()
    tk.Button(win, text="暂停任务", command=win.destroy).pack(pady=8)
    win.after(160000, win.destroy)
    win.mainloop()
    return answer[0] if answer else ""


class Engine:
    def __init__(self, data, out, interactive, account_file, allow_stage):
        if not EXE.is_file():
            raise Issue("请先在下载主机运行 python setup_pan.py")
        self.p = subprocess.Popen(
            [
                str(EXE),
                "-data",
                str(data),
                "-download",
                str(out),
                "-app-version",
                "2.8.1",
                "-account-file",
                str(account_file),
                *(["-allow-stage"] if allow_stage else []),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.q = queue.Queue()
        self.replies = {}
        self.i = 0
        self.interactive = interactive
        self.challenged = False
        self.handling = False
        self.pending = False
        self.item = 0

        def read():
            try:
                for line in self.p.stdout:
                    self.q.put(json.loads(line))
            finally:
                self.q.put(None)

        threading.Thread(target=read, daemon=True).start()

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=12)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            self.p.wait()

    def call(self, method, **params):
        self.i += 1
        key = self.i
        self.p.stdin.write(
            (json.dumps(dict(id=key, method=method, params=params)) + "\n").encode()
        )
        self.p.stdin.flush()
        deadline = time.monotonic() + 210
        while key not in self.replies:
            try:
                msg = self.q.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise Issue("网盘引擎响应超时") from None
            if not msg or msg.get("event") == "fatal":
                raise Issue("网盘引擎未能启动或已退出")
            if "id" in msg:
                self.replies[msg["id"]] = msg
            if msg.get("event") == "captcha":
                self.pending = True
                if not self.handling:
                    self.handle_verification()
                    deadline = time.monotonic() + 210
        reply = self.replies.pop(key)
        if reply.get("error"):
            reason = reply["error"]
            raise Issue(
                "网盘登录已失效，请在桌面软件重新登录"
                if "登录" in reason
                else "网盘操作失败，请检查分享有效期和权限"
            )
        return reply.get("result")

    def handle_verification(self):
        self.handling = True
        try:
            while self.pending:
                self.pending = False
                requests = self.call("pendingCaptchas") or []
                if not requests:
                    continue
                if not self.challenged:
                    self.challenged = True
                    cfg = self.call("getSettings")
                    if cfg["maxConcurrent"] > 1:
                        self.call(
                            "saveSettings",
                            settings=dict(cfg, maxConcurrent=1, maxAutoRetries=0),
                        )
                for cap in requests:
                    progress(self.item, "verification_required")
                    if not self.interactive:
                        raise VerificationRequired("网盘需要验证，请在主机继续此任务")
                    try:
                        code = ask_person(cap)
                    except (ImportError, OSError, RuntimeError) as exc:
                        raise VerificationRequired("请在主机桌面继续验证") from exc
                    if not code:
                        raise VerificationRequired("已保留任务，继续时再验证")
                    try:
                        self.call("submitCaptcha", id=cap["id"], code=code)
                    except Issue as exc:
                        raise VerificationRequired(
                            "验证未完成，已保留当前任务"
                        ) from exc
                    progress(self.item, "checking")
        finally:
            self.handling = False


@contextmanager
def engine(data, out, interactive=False, provider=None, allow_stage=False):
    data.mkdir(parents=True, exist_ok=True, mode=0o755 if os.name == "nt" else 0o700)
    original = login_source(provider)
    local = data / "accounts.dat"
    if local.resolve() == original.resolve():
        raise Issue("任务与账号目录必须分开")
    e = Engine(data, out, interactive, original, allow_stage)
    try:
        yield e
    except (KeyboardInterrupt, VerificationRequired):
        e.handling = True
        if e.p.poll() is None:
            e.call("pauseAll")
        raise
    finally:
        e.close()


def pan(url, folder, args, budget, index):
    data = STATE / "pan" / args.job / str(index)
    provider = provider_of(url)
    with engine(data, folder, args.interactive, provider, args.allow_stage) as e:
        e.item = index
        links = e.call("detect", text=url).get("shares") or []
        if len(links) != 1:
            raise Issue("请提供一个网盘分享链接")
        link = links[0]
        if provider != link["provider"]:
            raise Issue("网盘链接与账号类型不匹配")
        tasks = e.call("listTasks") or []
        receipt = data / "accepted.json"
        if tasks:
            if not receipt.exists() or sorted(t["id"] for t in tasks) != sorted(
                json.loads(receipt.read_text())
            ):
                raise Issue("上次加入队列未完整确认，请核对后新建任务")
            limits = configure(e, provider, budget, args)
            progress(index, "configured", **limits)
            for t in tasks:
                if t["status"] in ("failed", "paused"):
                    e.call("resume", id=t["id"])
        else:
            info = e.call("openShare", link=link, pwd=link.get("pwd", ""))
            if info.get("needPassword"):
                raise Issue("请检查网盘提取码")
            entries = info.get("entries") or []
            if args.probe:
                return dict(
                    provider=link["provider"],
                    entries=[
                        {k: x[k] for k in ("name", "size", "isDir")} for x in entries
                    ],
                    blocked=bool(info.get("downloadNote")),
                )
            if info.get("downloadNote"):
                raise Issue("网盘要求登录或授权")
            if not entries:
                raise Issue("分享目录为空")
            entries = choose(entries, args)
            sid = info["sessionId"]
            sizes = [x["size"] for x in entries if not x["isDir"]]
            if link["provider"] in ("baidu", "quark", "pikpak"):
                note = e.call(
                    "stageNote",
                    sessionId=sid,
                    sizes=sizes,
                    folders=len(entries) - len(sizes),
                )
                if note.get("warn"):
                    raise Issue("网盘空间或登录状态不满足要求")
                if note.get("text") and not args.allow_stage:
                    raise Issue("需要临时转存和清理网盘文件，授权后使用 --allow-stage")
            space(folder, sum(max(0, v) for v in sizes))
            limits = configure(e, provider, budget, args)
            progress(index, "configured", **limits)
            result = e.call(
                "addShareTasks", sessionId=sid, entries=entries, saveDir=str(folder)
            )
            tasks = result.get("added") or []
            if not tasks or result.get("errors"):
                e.call("pauseAll")
                raise Issue("网盘部分文件未加入队列，已暂停")
            atomic(receipt, [t["id"] for t in tasks])
        wanted = {t["id"] for t in tasks}
        while True:
            tasks = e.call("listTasks") or []
            if {t["id"] for t in tasks} != wanted:
                raise Issue("任务列表发生变化")
            if args.stop() or any(t["status"] in ("failed", "paused") for t in tasks):
                e.call("pauseAll")
                if any("--allow-stage" in (t.get("error") or "") for t in tasks):
                    raise Issue(
                        "该文件需要临时转存并清理，确认后用 resume 任务编号 --allow-stage 继续"
                    )
                raise Issue("网盘队列已暂停，请核对登录状态和文件权限后继续")
            if all(t["status"] == "completed" for t in tasks):
                break
            progress(
                index,
                "downloading",
                bytes=sum(t["downloaded"] for t in tasks),
                total=sum(t["size"] for t in tasks),
            )
            time.sleep(1)
        files = []
        for t in tasks:
            path = Path(t["filePath"])
            if not path.resolve().is_relative_to(folder.resolve()):
                raise Issue("文件不在任务目录")
            item = verify(path)
            if t["size"] >= 0 and item["bytes"] != t["size"]:
                raise Issue("网盘文件长度不符")
            files.append(item)
        return dict(files=files, limits=limits, verification=e.challenged)
