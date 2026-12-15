"""Resumable direct HTTP downloads. Resume only with a matching validator."""

import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from common import Issue, atomic, progress, safe_name, space, verify


def direct(url, folder, args, budget, index):
    tmp = folder / ".payload.part"
    meta = folder / ".resume.json"
    name = safe_name(unquote(Path(urlsplit(url).path).name) or "download.bin")
    final = folder / name
    if final in (meta, tmp):
        raise Issue("文件名冲突")
    if final.exists() and not args.probe:
        return dict(files=[verify(final)])
    headers = {"Accept-Encoding": "identity"}
    offset = 0
    if tmp.exists() and meta.exists() and not args.probe:
        old = json.loads(meta.read_text(encoding="utf8"))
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
            offset = 0
        if args.probe:
            return dict(name=name, bytes=total, mime=r.headers.get("Content-Type"))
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
    return dict(files=[record])
