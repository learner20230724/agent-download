import hashlib
import json
import os
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import accounts
import cloud
import common
import download
import transfer


@pytest.fixture()
def server(monkeypatch):
    root = Path("out/fixture").resolve()
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("APPDATA", str(root))
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setattr(download, "STATE", root / "state")
    monkeypatch.setattr(cloud, "STATE", root / "state")
    monkeypatch.setattr(accounts, "STATE", root / "state")
    monkeypatch.setattr(download, "DEFAULT", root / "output")
    (root / "one.txt").write_bytes(b"public sample")
    (root / "false.pdf").write_bytes(b"<html>login</html>")
    (root / "index.html").write_text(
        '<title>Sample</title><video src="/film.mp4"></video>'
    )
    for i in (1, 2):
        Image.new("RGB", (1024, 720), (40, 60, i * 70)).save(root / f"{i}.png")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(root / "film.mp4"),
        ],
        check=True,
    )

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(root), **kw)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/range.bin":
                start = int(self.headers.get("Range", "bytes=0-")[6:-1])
                self.send_response(206 if start else 200)
                if start:
                    self.send_header("Content-Range", f"bytes {start}-999999/1000000")
                self.send_header("Content-Length", str(1000000 - start))
                self.send_header("ETag", '"fixture"')
                self.end_headers()
                self.wfile.write(b"Z" * (1000000 - start))
            else:
                super().do_GET()

    svc = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=svc.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{svc.server_port}"
    svc.shutdown()
    svc.server_close()


def run(*a):
    return download.run(download.parser().parse_args(a))


def test_batch(server):
    url = server + "/one.txt"
    result = run("get", url, url, server + "/false.pdf")
    assert len(result["results"]) == 2 and result["state"] == "failed"
    record = result["results"][0]["files"][0]
    assert record["sha256"] == hashlib.sha256(b"public sample").hexdigest()
    assert "error" in result["results"][1]
    assert run("status", result["job"]) == result
    assert run("resume", result["job"])["results"][0]["files"][0] == record


def test_share_text(monkeypatch):
    import io

    s = "分享链接\nhttps://pan.baidu.com/s/sample?x=1\n提取码：ab23"
    assert common.share_urls([s]) == ["https://pan.baidu.com/s/sample?x=1&pwd=ab23"]
    assert common.share_urls([s.replace("x=1", "pwd=xyz4")]) == [
        "https://pan.baidu.com/s/sample?pwd=xyz4"
    ]
    url = "https://example.org/archive.zip?x=abc%2B%2F&part=1"
    assert common.share_urls([url, url]) == [url]
    assert common.share_urls(["链接 " + url + " 提取码 ab23"]) == [url]
    with pytest.raises(common.Issue):
        common.share_urls(["这里没有分享"])
    monkeypatch.setattr(download, "STATE", Path("out/fixture/state").resolve())
    monkeypatch.setattr(download, "DEFAULT", Path("out/fixture/output").resolve())
    monkeypatch.setattr(download, "pan", lambda url, *a: {"parsed": url})
    monkeypatch.setattr(sys, "stdin", io.StringIO(s))
    assert run("probe", "--stdin")["results"][0]["parsed"].endswith("&pwd=ab23")


def test_douyin_share(server, monkeypatch):
    common.require_engine()
    from app.extractors import DouyinShareIE

    sample = {
        "desc": "虚构短片\n第二行说明",
        "author": {"nickname": "测试作者"},
        "video": {"duration": 4000},
    }
    formats = [
        {
            "url": server + "/film.mp4",
            "ext": "mp4",
            "format_id": "sample",
            "acodec": "aac",
            "vcodec": "h264",
            "width": 640,
            "height": 360,
        }
    ]
    page = SimpleNamespace(url="https://www.douyin.com/video/7000000000000000000")
    monkeypatch.setattr(
        DouyinShareIE, "_download_webpage_handle", lambda *a, **kw: ("sample", page)
    )
    monkeypatch.setattr(DouyinShareIE, "_fetch_item", lambda *a, **kw: sample)
    monkeypatch.setattr(DouyinShareIE, "_extract_formats", lambda *a, **kw: formats)
    result = run("get", "复制分享内容，打开 https://v.douyin.com/test123/ 查看短片。")
    assert result["state"] == "done", result
    files = result["results"][0]["files"]
    assert (
        files[0]["sha256"]
        == hashlib.sha256(Path("out/fixture/film.mp4").read_bytes()).hexdigest()
    )
    assert "第二行说明" in Path(files[-1]["path"]).read_text(encoding="utf8")


def test_range(server):
    from direct import direct

    args = download.parser().parse_args(["get"])
    args.probe = False
    dest = download.DEFAULT / "range"
    dest.mkdir(exist_ok=True, parents=True)
    (dest / ".payload.part").write_bytes(b"Z" * 400000)
    common.atomic(dest / ".resume.json", dict(validator='"fixture"', total=1000000))
    args.stop = lambda: False
    (dest / "range.bin").unlink(missing_ok=True)
    rec = direct(server + "/range.bin", dest, args, {}, 1)["files"][0]
    assert rec["sha256"] == hashlib.sha256(b"Z" * 1000000).hexdigest()


@pytest.mark.parametrize(
    "mode,path,extra",
    [
        ("media", "film.mp4", []),
        ("page", "index.html", []),
        ("media", "film.mp4", ["--audio"]),
    ],
)
def test_media(server, mode, path, extra):
    result = run("get", server + "/" + path, "--mode", mode, *extra)
    assert result["state"] == "done", result
    rec = result["results"][0]["files"][0]
    streams = [x["codec_type"] for x in rec["streams"]]
    assert "audio" in streams and ("video" in streams) == (not extra)


def test_gallery(server, monkeypatch):
    common.require_engine()
    from app.extractors import XiaoHongShuNoteIE

    note_id = "a" * 24
    note = {
        "title": "样例",
        "desc": "第一段\n第二段",
        "user": {"nickname": "样例作者"},
        "imageList": [{"urlDefault": server + f"/{n}.png"} for n in (1, 2)],
    }
    page = "window.__INITIAL_STATE__=" + json.dumps(
        {"note": {"noteDetailMap": {note_id: {"note": note}}}}
    )
    monkeypatch.setattr(XiaoHongShuNoteIE, "_download_webpage", lambda *a, **kw: page)
    result = run("get", "https://www.xiaohongshu.com/explore/" + note_id)
    assert result["state"] == "done", result
    files = result["results"][0]["files"]
    assert (
        len(files) == 3
        and Path(files[-1]["path"]).read_text(encoding="utf8")
        == "样例\n\n样例作者\n\n第一段\n第二段\n"
    )
    assert [f["pixels"] for f in files[:-1]] == [(1024, 720)] * 2
    picked = run(
        "get",
        "https://www.xiaohongshu.com/explore/" + note_id,
        "--pick",
        "2",
        "--no-text",
    )
    single = picked["results"][0]["files"]
    assert len(single) == 1 and single[0]["sha256"] == files[1]["sha256"]


def test_playlist_and_subtitles(server, monkeypatch):
    common.require_engine()
    from app import core

    folder = Path("out/fixture")
    (folder / "words.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n测试字幕\n", encoding="utf8"
    )
    extract = core.extract

    def fixture(opts, url, *args, **kwargs):
        if url == server + "/collection":
            return {
                "_type": "playlist",
                "title": "样例合集",
                "entries": [
                    {
                        "_type": "url",
                        "url": server + "/film.mp4?item=" + str(i),
                        "id": str(i),
                        "title": str(i),
                    }
                    for i in (1, 2)
                ],
            }
        info = extract(opts, url, *args, **kwargs)
        info["subtitles"] = {"zh": [{"url": server + "/words.srt", "ext": "srt"}]}
        return info

    monkeypatch.setattr(core, "extract", fixture)
    result = run("get", server + "/collection", "--all", "--subs")
    assert result["state"] == "done", result
    item = result["results"][0]
    assert (
        item["subtitles"]
        and len([f for f in item["files"] if f["path"].endswith(".srt")]) == 2
    )


def test_gates(server):
    assert run("get", "https://weixin.qq.com/sph/Fake")["state"] == "failed"
    assert cloud.baidu_limits({}, common.plan(".")) == (1, 1)
    assert common.route("https://pan.baidu.com/s/test") == "pan"
    assert common.route("https://pan.baidu.com.invalid/download.txt") == "file"
    with pytest.raises(common.Issue):
        run("get", "file:///tmp/test")
    with pytest.raises(common.Issue):
        run("status", "../x")


def test_pan_stop(server, monkeypatch):
    from contextlib import contextmanager

    calls = []

    class Stub:
        def call(self, method, **kw):
            calls.append(method)
            if method == "detect":
                return {"shares": [{"provider": "baidu"}]}
            if method == "getSettings":
                return {}
            if method == "saveSettings":
                assert kw["settings"] == dict(
                    maxConcurrent=1, connsPerTask=1, maxAutoRetries=0
                )
            if method == "openShare":
                raise common.Issue("需要人工验证")

    @contextmanager
    def stub(*a):
        yield Stub()

    monkeypatch.setattr(cloud, "engine", stub)
    result = run(
        "get", "https://pan.baidu.com/s/first", "https://pan.baidu.com/s/second"
    )
    assert calls.count("openShare") == 1 and "addShareTasks" not in calls
    assert result["state"] == "failed" and "验证" in result["results"][0]["error"]


def test_episodes():
    from media import choose

    a = download.parser().parse_args(["get", "--pick", "3,1,3"])
    assert choose(["a", "b", "c"], a) == ["c", "a"]
    with pytest.raises(common.Issue):
        choose(["a", "b"], a)
    assert choose(["a", "b"], download.parser().parse_args(["get", "--all"])) == [
        "a",
        "b",
    ]


def test_pause_resume(server, monkeypatch):
    original = download.direct

    def interrupt(url, folder, args, budget, index):
        assert run("status", args.job)["state"] == "running"
        assert run("pause", args.job)["state"] == "pause_requested"
        return original(url, folder, args, budget, index)

    monkeypatch.setattr(download, "direct", interrupt)
    r = run("get", server + "/range.bin")
    assert r["state"] == "paused"
    monkeypatch.setattr(download, "direct", original)
    assert run("resume", r["job"])["state"] == "done"


@pytest.mark.skipif(not cloud.EXE.is_file(), reason="optional pan-engine")
def test_engine(server):
    dest = download.DEFAULT / "engine"
    with cloud.engine(dest, dest) as e:
        link = e.call("detect", text="https://pan.baidu.com/s/1example?pwd=1234")[
            "shares"
        ][0]
        assert link["pwd"] == "1234" and link["provider"] == "baidu"
        cfg = e.call("getSettings")
        cfg.update(maxConcurrent=1, connsPerTask=1, maxAutoRetries=0)
        e.call("saveSettings", settings=cfg)
        assert e.call("getSettings")["maxConcurrent"] == 1


def test_transfer(server, monkeypatch):
    def local(target, req):
        p = subprocess.Popen(
            [sys.executable, "skills/universal-downloader/scripts/run.py", "host"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env=dict(
                os.environ,
                AGENT_DOWNLOAD_HOME=str(download.STATE),
                AGENT_DOWNLOAD_DIR=str(download.DEFAULT),
            ),
        )
        p.stdin.write((json.dumps(req) + "\n").encode())
        p.stdin.close()
        return p

    monkeypatch.setattr(transfer, "connect", local)
    receipt = transfer.send("local", dict(action="get", url=server + "/one.txt"))
    assert receipt["state"] == "done"
    status = transfer.send("local", dict(action="status", job=receipt["job"]))
    assert status == receipt
    path = transfer.pull("local", status, download.DEFAULT / "client")
    assert (path / "001-one.txt").read_bytes() == b"public sample"
    assert transfer.pull("local", status, download.DEFAULT / "client") == path
    bad = transfer.send("local", dict(action="get", urls=[server + "/false.pdf"]))
    assert bad["state"] == "failed" and bad["job"]
    bad = transfer.send("local", dict(action="get", urls=["--out=a"]))
    assert bad["state"] == "failed"
    assert not (download.DEFAULT / "a").exists()


def test_limits(monkeypatch):
    from types import SimpleNamespace as NS

    monkeypatch.setattr(
        common.psutil,
        "net_if_stats",
        lambda: dict(
            Tailscale=NS(speed=4294, isup=True), WLAN=NS(speed=2402, isup=True)
        ),
    )
    monkeypatch.setattr(
        common.psutil, "virtual_memory", lambda: NS(available=8 * 2**30)
    )
    monkeypatch.setattr(common.shutil, "disk_usage", lambda _: NS(free=50 * 2**30))
    monkeypatch.setattr(common.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(common.psutil, "cpu_percent", lambda interval: 5)
    assert common.plan(".")["link_mbps"] == 2402
    assert common.plan(".")["jobs"] == 3 and common.plan(".")["threads"] == 8
    monkeypatch.setattr(common.psutil, "cpu_percent", lambda interval: 95)
    assert common.plan(".")["jobs"] == 1 and common.plan(".")["threads"] == 1
    samples = iter([92, 15])
    monkeypatch.setattr(common.psutil, "cpu_percent", lambda interval: next(samples))
    assert not common.plan(".")["busy"]
    monkeypatch.setattr(
        common.psutil, "virtual_memory", lambda: NS(available=512 * 2**20)
    )
    assert common.plan(".")["busy"]
