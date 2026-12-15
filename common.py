"""Host policy, receipts and file verification."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psutil

ROOT = Path(__file__).resolve().parent
ENGINE = (
    ROOT / ".engine" if (ROOT / ".engine").is_dir() else ROOT.parent / "link-downloader"
)
PIN = "55027f1f05deae12796dea7dd0111db15f23f673"
DESKTOP = Path(os.getenv("LOCALAPPDATA", Path.home())) / "Programs" / "链接解析下载器"
STATE = Path(os.getenv("AGENT_DOWNLOAD_HOME", Path.home() / ".agent-download"))
DEFAULT = Path(
    os.getenv("AGENT_DOWNLOAD_DIR", Path.home() / "Downloads" / "AgentDownload")
)
BAIDU = ("pan.baidu.com", "yun.baidu.com")
PAN = (
    *BAIDU,
    "pan.quark.cn",
    "123pan.com",
    "123684.com",
    "123865.com",
    "123912.com",
    "123592.com",
    "123952.com",
    "123pan.cn",
    "mega.nz",
    "mega.co.nz",
    "mega.io",
    "mypikpak.com",
    "mypikpak.net",
)
FILES = set(
    "pdf zip rar 7z tar gz xz png jpg jpeg bmp webp gif svg avif txt md csv json xml doc docx xls xlsx ppt pptx epub apk exe dmg iso bin whl".split()
)


class Issue(Exception):
    pass


def domain(url):
    u = urlsplit(url)
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or u.username is not None
        or any(ord(c) < 32 for c in url)
    ):
        raise Issue("请输入完整的 HTTP 或 HTTPS 链接")
    return u.hostname.lower().rstrip(".")


def match(host, suffixes):
    return any(host == d or host.endswith("." + d) for d in suffixes)


def route(url, mode="auto"):
    h = domain(url)
    if match(h, PAN):
        return "pan"
    if mode != "auto":
        return mode
    return "file" if Path(urlsplit(url).path).suffix[1:].lower() in FILES else "media"


def plan(folder):
    cpus = os.cpu_count() or 1
    free = shutil.disk_usage(folder).free
    interfaces = psutil.net_if_stats()
    virtual = re.compile(
        r"loopback|tailscale|vethernet|vpn|virtual|^lo$|^utun|docker|^tun|^tap|^br-|^veth",
        re.I,
    )
    mbps = max(
        (
            n.speed
            for name, n in interfaces.items()
            if n.isup and not virtual.search(name) and 0 < n.speed <= 10000
        ),
        default=0,
    )
    # A single short spike while loading the engine shouldn't slow the entire job.
    busy = free < 5 * 2**30 or psutil.virtual_memory().available < 1536 * 2**20
    if not busy and psutil.cpu_percent(interval=0.10) > 82:
        busy = psutil.cpu_percent(interval=0.45) > 82
    jobs = 1 if busy else min(4, max(1, cpus // 4), 3 if mbps >= 500 else 2)
    threads = (
        1 if busy else min(8, cpus, 8 if mbps >= 1000 else 4 if mbps >= 100 else 2)
    )
    return dict(jobs=jobs, threads=threads, free=free, link_mbps=mbps, busy=busy)


def share_urls(lines):
    """Preserve exact URLs. Use the upstream text parser for pasted share messages."""
    result = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if re.fullmatch(r"https?://[^\s]+", line, re.I) and not re.search(
            r"[，。！；）】]$", line
        ):
            urls = [line]
        else:
            require_engine()
            from app.core import extract_urls

            urls = extract_urls(line)
            if not urls:
                raise Issue("未找到链接，请粘贴完整分享内容")
            codes = re.findall(
                r"提取码\s*[:：]?\s*([a-zA-Z0-9]{4})(?![a-zA-Z0-9])", line
            )
            if len(urls) == len(codes) == 1 and match(domain(urls[0]), BAIDU):
                parsed = urlsplit(urls[0])
                if "pwd" not in parse_qs(parsed.query, keep_blank_values=True):
                    query = (
                        (parsed.query + "&" if parsed.query else "") + "pwd=" + codes[0]
                    )
                    urls[0] = parsed._replace(query=query).geturl()
        for url in urls:
            domain(url)
            result[url] = None
    return list(result)


def space(folder, size=0):
    if shutil.disk_usage(folder).free < max(0, size or 0) + 256 * 2**20:
        raise Issue("可用空间不足，已保留 256 MiB 余量")


def emit(**obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def atomic(path, obj):
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
    for delay in (0.03, 0.1, 0.3, None):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or delay is None:
                raise
            time.sleep(delay)


def verify(path, media=False):
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise Issue("没有生成有效文件")
    item = dict(path=str(path.resolve()), bytes=path.stat().st_size)
    with path.open("rb") as f:
        header = f.read(512).strip().lower()
        if header.startswith((b"<!doctype html", b"<html")):
            raise Issue("返回了网页，未得到目标文件")
        if path.suffix.lower() == ".pdf" and b"%pdf-" not in header:
            raise Issue("PDF 文件头不匹配")
        f.seek(0)
        item["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    ext = path.suffix.lower()
    if ext in (".jpeg", ".jpg", ".png", ".webp", ".gif", ".bmp"):
        from PIL import Image

        with Image.open(path) as img:
            item["pixels"] = img.size
            img.verify()
    elif media or ext in (
        ".mp4",
        ".mov",
        ".webm",
        ".mkv",
        ".mp3",
        ".aac",
        ".flac",
        ".m4a",
        ".opus",
        ".wav",
        ".ogg",
    ):
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=60,
        )
        if r.returncode:
            raise Issue("媒体文件无法读取")
        probe = json.loads(r.stdout)
        if not probe.get("streams"):
            raise Issue("文件没有媒体流")
        item.update(probe)
    return item


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:130]
    return (
        "_" + name
        if not name
        or re.fullmatch(r"(?i)(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", name)
        else name
    )


def require_engine():
    if not (ENGINE / "app/core.py").is_file():
        raise Issue("请先运行 python setup_engine.py")
    pin = subprocess.check_output(
        ["git", "-C", str(ENGINE), "rev-parse", "HEAD"], text=True
    ).strip()
    if pin != PIN:
        raise Issue("下载核心版本不符，请核对 2.8.1 提交")
    if str(ENGINE) not in sys.path:
        sys.path.insert(0, str(ENGINE))
    if not shutil.which("ffprobe") and (DESKTOP / "ffmpeg").is_dir():
        os.environ["PATH"] = str(DESKTOP / "ffmpeg") + os.pathsep + os.environ["PATH"]


_progress_lock = threading.Lock()


def progress(i, state, **data):
    update = dict(item=i, state=state, **data)
    with _progress_lock:
        if getattr(progress, "path", None):
            atomic(progress.path, update)
        print(json.dumps(update, ensure_ascii=False), file=sys.stderr, flush=True)
