"""Install the verified Windows component from upstream's 2.8.1 portable release."""

import hashlib
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

URL = "https://github.com/MoyerZhang-Claude/link-downloader/releases/download/v2.8.1/LinkDownloader-2.8.1-windows.zip"
SHA = "57d6576e4388d4e5cfd3f82852d6d613da40181f83c0aeae57f80a7632cff5c4"
SIZE = 141493974
STEP = 4 * 1024**2
ROOT = Path(__file__).resolve().parent
cache = ROOT / "out" / "release"


def fetch(start, url):
    end = min(SIZE, start + STEP) - 1
    dest = cache / str(start)
    if dest.exists() and dest.stat().st_size == end - start + 1:
        return dest
    for attempt in range(6):
        try:
            with requests.get(
                url, headers={"Range": f"bytes={start}-{end}"}, timeout=(20, 70)
            ) as response:
                if (
                    response.status_code == 206
                    and response.headers.get("Content-Range")
                    == f"bytes {start}-{end}/{SIZE}"
                    and len(response.content) == end - start + 1
                ):
                    dest.write_bytes(response.content)
                    return dest
        except requests.RequestException:
            pass
        time.sleep(min(8, 2**attempt))
    raise SystemExit("下载中断，重新运行可继续已完成的分段")


def main():
    cache.mkdir(parents=True, exist_ok=True)
    bundle = cache / "verified.zip"
    if not bundle.exists():
        with requests.get(URL, stream=True, timeout=30) as r:
            url = r.url
        with ThreadPoolExecutor(6) as pool, (cache / "partial").open("wb") as out:
            for part in pool.map(lambda i: fetch(i, url), range(0, SIZE, STEP)):
                out.write(part.read_bytes())
        os.replace(cache / "partial", bundle)
    with bundle.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA:
            raise SystemExit("文件摘要不符，停止安装。请移走 out/release 后重试")
    with zipfile.ZipFile(bundle) as z:
        [name] = [n for n in z.namelist() if n.endswith("_internal/pan-engine.exe")]
        target = ROOT / ".venv" / "pan-engine.exe"
        target.write_bytes(z.read(name))
        print("pan-engine 2.8.1 release", target)


if __name__ == "__main__":
    main()
