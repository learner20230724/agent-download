"""Resumable direct HTTP downloads. Resume only with a matching validator."""

import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from common import (
    Issue,
    atomic,
    plan,
    progress,
    require_engine,
    safe_name,
    space,
    verify,
)

SEGMENT = 4 * 1024**2


def segmented(url, tmp, ranges, token, total, threads, stop, index):
    """Use the pinned upstream scheduler, validating each response before it can write."""
    require_engine()
    from app import fastdl

    def open_part(address, headers):
        response = requests.get(address, headers=headers, stream=True, timeout=(12, 35))
        h = response.headers
        same = (
            h.get("ETag") == token
            and h.get("Content-Encoding", "identity") == "identity"
            and not h.get("Content-Type", "").lower().startswith("text/html")
        )
        valid = False
        if response.status_code == 206:
            span = re.fullmatch(r"bytes=(\d+)-(\d+)", headers.get("Range", ""))
            valid = bool(
                span and h.get("Content-Range") == f"bytes {span[1]}-{span[2]}/{total}"
            )
        elif response.status_code == 200:
            # The server may advertise ranges but always send the full file.
            valid = h.get("Content-Length") == str(total)
        if not same or not valid:
            response.close()
            raise fastdl.RangeUnsupported("文件版本或分段范围变化")
        return response.raw

    def report(done, size, speed):
        progress(
            index,
            "downloading",
            bytes=done,
            total=size,
            bytes_per_second=speed,
            threads=threads,
        )

    completed, _ = fastdl.saved_progress(str(tmp), str(ranges))
    space(tmp.parent, total - completed)
    try:
        fastdl.download(
            [url],
            {"If-Match": token, "Accept-Encoding": "identity"},
            str(tmp),
            open_part,
            connections=threads,
            state_path=str(ranges),
            min_split=SEGMENT,
            total_hint=total,
            on_progress=report,
            is_cancelled=stop,
        )
    except fastdl.Cancelled:
        raise Issue("已暂停，保留分段进度") from None
    except fastdl.RangeUnsupported:
        raise Issue("服务器返回的文件版本或分段范围变化，保留原有进度") from None
    except fastdl.DownloadFailed:
        raise Issue("分段传输中断，可继续此任务") from None


def finish(tmp, final, meta, total, threads):
    if total and tmp.stat().st_size != total:
        raise Issue("文件长度不符")
    tmp.rename(final)
    try:
        record = verify(final)
    except Exception:
        final.rename(tmp)
        meta.unlink(missing_ok=True)
        raise
    meta.unlink(missing_ok=True)
    return dict(files=[record], limits={"jobs": 1, "threads": threads})


def direct(url, folder, args, budget, index):
    tmp = folder / ".payload.part"
    meta = folder / ".resume.json"
    ranges = folder / ".payload.ranges"
    name = safe_name(unquote(Path(urlsplit(url).path).name) or "download.bin")
    final = folder / name
    if final in (meta, tmp, ranges):
        raise Issue("文件名冲突")
    if final.exists() and not args.probe:
        return dict(files=[verify(final)])
    headers = {"Accept-Encoding": "identity"}
    offset = 0
    if tmp.exists() and meta.exists() and not args.probe:
        old = json.loads(meta.read_text(encoding="utf8"))
        if old.get("segmented"):
            threads = min((budget or plan(folder))["threads"], old["total"] // SEGMENT)
            segmented(
                url,
                tmp,
                ranges,
                old["validator"],
                old["total"],
                threads,
                args.stop,
                index,
            )
            return finish(tmp, final, meta, old["total"], threads)
        if old["validator"] and tmp.stat().st_size:
            offset = tmp.stat().st_size
            headers.update({"Range": f"bytes={offset}-", "If-Range": old["validator"]})
    with requests.get(url, stream=True, headers=headers, timeout=(12, 35)) as r:
        if r.status_code not in (200, 206):
            raise Issue(f"下载服务器返回 HTTP {r.status_code}")
        if r.headers.get("Content-Type", "").lower().startswith("text/html"):
            raise Issue("链接返回网页，请核对访问权限或使用媒体解析")
        if r.headers.get("Content-Encoding", "identity") != "identity":
            raise Issue("请使用未经自动压缩的下载链接")
        total = int(r.headers.get("Content-Length", 0))
        token = r.headers.get("ETag", "")
        can_split = (
            total >= 2 * SEGMENT
            and r.status_code == 200
            and r.headers.get("Accept-Ranges", "").lower() == "bytes"
            and token.startswith('"')
            and token.endswith('"')
        )
        if not token or token.startswith("W/"):
            token = r.headers.get("Last-Modified", "")
        if r.status_code == 206:
            span = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", "")
            )
            if (
                not offset
                or not span
                or int(span[1]) != offset
                or token != old["validator"]
                or int(span[3]) != old["total"]
            ):
                raise Issue("文件版本或续传范围变化，保留原有进度")
            total = int(span[3])
        else:
            if offset and (token != old["validator"] or total != old["total"]):
                raise Issue("文件版本变化，保留原有进度")
            offset = 0
        if args.probe:
            return dict(
                name=name,
                bytes=total,
                mime=r.headers.get("Content-Type"),
                range_candidate=can_split,
            )
        if can_split:
            threads = min((budget or plan(folder))["threads"], total // SEGMENT)
            if threads > 1:
                r.close()
                atomic(meta, dict(total=total, validator=token, segmented=True))
                segmented(url, tmp, ranges, token, total, threads, args.stop, index)
                return finish(tmp, final, meta, total, threads)
        space(folder, total - offset)
        last = 0
        with tmp.open("ab" if offset else "wb") as f:
            atomic(meta, dict(total=total, validator=token))
            for block in r.iter_content(256 * 1024):
                if args.stop():
                    raise Issue("已暂停，保留可续传数据")
                f.write(block)
                if time.monotonic() - last >= 1:
                    progress(index, "downloading", bytes=f.tell(), total=total)
                    last = time.monotonic()
                    space(folder)
    return finish(tmp, final, meta, total, 1)
