"""Local JSON-lines client for pan-engine. One process owns a private queue."""

import base64
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from common import DESKTOP, ROOT, STATE, Issue, atomic, progress, space, verify
from media import choose

EXE = Path(os.getenv("PAN_ENGINE", ROOT / ".venv" / "pan-engine.exe"))
if not EXE.exists() and "PAN_ENGINE" not in os.environ:
    EXE = DESKTOP / "_internal" / "pan-engine.exe"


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
    tk.Label(win, text="下载已暂停，请输入图中的验证码", padx=22, pady=10).pack()
    tk.Label(win, image=pic).pack()
    value = tk.Entry(win)
    value.pack(pady=8)
    value.focus_set()
    answer = []

    def done(*_):
        answer.append(value.get().strip())
        win.destroy()

    value.bind("<Return>", done)
    tk.Button(win, text="验证并继续", command=done).pack()
    tk.Button(win, text="暂停任务", command=win.destroy).pack(pady=8)
    win.after(160000, win.destroy)
    win.mainloop()
    return answer[0] if answer else ""


class Engine:
    def __init__(self, data, out, interactive):
        if not EXE.is_file():
            raise Issue("未找到 pan-engine，请配置 PAN_ENGINE")
        self.p = subprocess.Popen(
            [
                str(EXE),
                "-data",
                str(data),
                "-download",
                str(out),
                "-app-version",
                "2.8.1",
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
                if not self.interactive:
                    raise Issue("网盘需要人工验证，请在主机用 --interactive 继续")
                for cap in self.call("pendingCaptchas") or []:
                    code = ask_person(cap)
                    if not code:
                        raise Issue("已暂停验证")
                    self.call("submitCaptcha", id=cap["id"], code=code)
        reply = self.replies.pop(key)
        if reply.get("error"):
            reason = reply["error"]
            raise Issue(
                "网盘登录已失效，请在桌面软件重新登录"
                if "登录" in reason
                else "网盘操作失败，请检查分享有效期和权限"
            )
        return reply.get("result")


@contextmanager
def engine(data, out, interactive=False):
    data.mkdir(parents=True, exist_ok=True, mode=0o755 if os.name == "nt" else 0o700)
    original = (
        Path(os.getenv("APPDATA", Path.home()))
        / "VideoDownloader"
        / "pan"
        / "accounts.dat"
    )
    local = data / "accounts.dat"
    if original.is_file():
        shutil.copyfile(original, local)
    try:
        e = Engine(data, out, interactive)
        try:
            yield e
        finally:
            e.close()
    finally:
        local.unlink(missing_ok=True)


def pan(url, folder, args, budget, index):
    data = STATE / "pan" / args.job / str(index)
    with engine(data, folder, args.interactive) as e:
        links = e.call("detect", text=url).get("shares") or []
        if len(links) != 1:
            raise Issue("请提供一个网盘分享链接")
        link = links[0]
        baidu = link["provider"] == "baidu"
        cfg = e.call("getSettings")
        cfg.update(
            maxConcurrent=1 if baidu else budget["jobs"],
            connsPerTask=1 if baidu else budget["threads"],
            maxAutoRetries=0,
        )
        e.call("saveSettings", settings=cfg)
        tasks = e.call("listTasks") or []
        receipt = data / "accepted.json"
        if tasks:
            if not receipt.exists() or sorted(t["id"] for t in tasks) != sorted(
                json.loads(receipt.read_text())
            ):
                raise Issue("上次加入队列未完整确认，请核对后新建任务")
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
        return dict(files=files)
