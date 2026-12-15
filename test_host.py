"""Offline host and lightweight client checks, using only fictional accounts."""

import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import accounts
import cloud
import common
import download
import transfer

VIP = dict(provider="baidu", loggedIn=True, checked=True, expired=False, isVip=True)
READY = dict(jobs=3, threads=8, busy=False)


@pytest.fixture()
def home(monkeypatch):
    base = Path("out").absolute()
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as path:
        root = Path(path)
        for module in (common, download, cloud, accounts):
            monkeypatch.setattr(module, "STATE", root)
        monkeypatch.setattr(download, "DEFAULT", root / "downloads")
        monkeypatch.setenv("APPDATA", str(root))
        monkeypatch.setenv("AGENT_DOWNLOAD_HOME", str(root))
        monkeypatch.setenv("CODEX_HOME", str(root))
        yield root


@pytest.mark.parametrize(
    "change",
    [
        dict(provider="other"),
        dict(loggedIn=False),
        dict(checked=False),
        dict(expired=True),
        dict(isVip=False),
    ],
)
def test_account_gate(change):
    user = dict(VIP, **change)
    assert cloud.baidu_limits(user, READY, 20, 20) == (1, 1)
    assert cloud.baidu_limits(VIP, dict(READY, busy=True), 20, 20) == (1, 1)


def test_baidu_limits():
    assert cloud.baidu_limits(VIP, READY) == (2, 8)
    assert cloud.baidu_limits(VIP, dict(READY, jobs=1, threads=2)) == (1, 2)
    assert cloud.baidu_limits(VIP, READY, 20, 20) == (20, 20)
    assert cloud.baidu_limits(VIP, READY, 5, 12) == (5, 12)
    with pytest.raises(SystemExit):
        download.parser().parse_args(["get", "--baidu-files", "21"])


def test_verified_account_used_once():
    calls = []
    config = {}

    def call(method, **kw):
        calls.append(method)
        if method == "accounts":
            return [VIP]
        if method == "getSettings":
            return {"maxAutoRetries": 3, "keepSetting": True}
        if method == "saveSettings":
            config.update(kw["settings"])
            return config
        raise AssertionError(method)

    e = SimpleNamespace(call=call, challenged=False)
    assert cloud.configure(e, "baidu", READY, SimpleNamespace()) == {
        "jobs": 2,
        "threads": 8,
    }
    assert config == dict(
        maxConcurrent=2, connsPerTask=8, maxAutoRetries=0, keepSetting=True
    )
    assert calls == ["accounts", "getSettings", "saveSettings"]
    e.challenged = True
    assert cloud.configure(e, "baidu", READY, SimpleNamespace())["jobs"] == 1


def test_refresh_only_if_needed():
    calls = []

    def call(method, **params):
        calls.append(method)
        return VIP

    e = SimpleNamespace(call=call)
    assert cloud.account_view(e, "baidu", True, VIP) == VIP
    assert not calls
    assert cloud.account_view(e, "baidu", True, dict(VIP, checked=False)) == VIP
    assert calls == ["refreshAccount"]


def test_account_isolation_and_cleanup(home, monkeypatch):
    original = cloud.login_source("baidu")
    original.parent.mkdir(parents=True)
    original.write_bytes(b"sample-host")
    profile = cloud.login_dir("quark")
    profile.mkdir(parents=True)
    (profile / "accounts.dat").write_bytes(b"sample-secondary")
    assert cloud.login_source("quark") == original
    common.atomic(profile / "enabled", True)
    assert cloud.login_source("baidu") == original
    assert cloud.login_source("quark") == profile / "accounts.dat"
    task = home / "job"

    class Fake:
        def __init__(self, data, out, interactive, account_file, allow_stage):
            assert account_file == profile / "accounts.dat"
            assert not allow_stage
            assert not (data / "accounts.dat").exists()

        def close(self):
            pass

    monkeypatch.setattr(cloud, "Engine", Fake)
    with pytest.raises(common.Issue), cloud.engine(task, home, False, "quark"):
        raise common.Issue("sample failure")
    assert not (task / "accounts.dat").exists()
    assert original.read_bytes() == b"sample-host"
    assert (profile / "accounts.dat").read_bytes() == b"sample-secondary"


def test_prompt_preferences(home):
    def cli(*args):
        return download.run(download.parser().parse_args(args))

    assert cli("accounts", "--skip-login", "quark") == {
        "service": "quark",
        "prompt": False,
    }
    assert accounts.skipped() == {"quark"}
    states = {key: {"name": key} for key in accounts.catalog()}
    assert list(states)[:2] == ["douyin.com", "xiaohongshu.com"]
    assert accounts.resolve(["xhs", "douyin", "xhs", "quark"], states) == [
        "xiaohongshu.com",
        "douyin.com",
        "quark",
    ]
    cli("accounts", "--restore-login", "quark")
    assert not accounts.skipped()
    with pytest.raises(common.Issue):
        cli("accounts", "--skip-login", "unknown")
    assert accounts.public_state(dict(VIP, expired=True)) == "bad"
    assert accounts.public_state(dict(VIP, checked=False)) == "saved"
    assert accounts.public_state(VIP) == "ok"


@pytest.mark.parametrize(
    "interactive,answer", [(False, ""), (True, ""), (True, "typed-by-person")]
)
def test_verification(monkeypatch, interactive, answer):
    e = object.__new__(cloud.Engine)
    e.pending = True
    e.handling = False
    e.challenged = False
    e.interactive = interactive
    e.item = 1
    calls = []
    prompts = []

    def respond(req):
        prompts.append(req["id"])
        return answer

    def call(method, **kw):
        calls.append(method)
        if method == "pendingCaptchas":
            return [{"id": "demo"}]
        if method == "getSettings":
            return {"maxConcurrent": 4}
        if method == "saveSettings":
            assert kw["settings"] == {"maxConcurrent": 1, "maxAutoRetries": 0}
        elif method == "submitCaptcha":
            assert kw == {"id": "demo", "code": answer}

    monkeypatch.setattr(cloud, "ask_person", respond)
    monkeypatch.setattr(e, "call", call)
    if answer:
        e.handle_verification()
        assert calls.count("submitCaptcha") == 1
    else:
        with pytest.raises(cloud.VerificationRequired):
            e.handle_verification()
        assert "submitCaptcha" not in calls
    assert prompts == (["demo"] if interactive else [])
    assert not e.handling and e.challenged


def test_nested_verification_one_answer(monkeypatch):
    e = object.__new__(cloud.Engine)
    e.p = SimpleNamespace(stdin=io.BytesIO())
    e.q = queue.Queue()
    e.replies = {}
    e.i = 0
    e.item = 1
    e.interactive = True
    e.challenged = e.handling = e.pending = False
    for msg in [
        {"event": "captcha"},
        {"event": "captcha"},
        {"id": 2, "result": [{"id": "sample"}]},
        {"id": 3, "result": {"maxConcurrent": 1}},
        {"id": 1, "result": {"ok": True}},
        {"id": 4, "result": None},
        {"id": 5, "result": []},
    ]:
        e.q.put(msg)
    monkeypatch.setattr(cloud, "ask_person", lambda _: "entered")
    assert e.call("openShare") == {"ok": True}
    calls = [json.loads(s)["method"] for s in e.p.stdin.getvalue().splitlines()]
    assert calls.count("submitCaptcha") == 1
    assert not e.replies and not e.pending


def test_remote_verification_receipt(home, monkeypatch):
    def pan(url, folder, a, *args):
        assert not a.interactive
        raise cloud.VerificationRequired("请在主机继续")

    monkeypatch.setattr(download, "pan", pan)
    r = transfer.host(dict(action="get", urls=["https://pan.baidu.com/s/example"]))
    assert r["state"] == "paused" and r["needs_verification"]
    assert transfer.host(dict(action="status", job=r["job"])) == r
    monkeypatch.setattr(
        download, "pan", lambda url, folder, a, *x: {"interactive": a.interactive}
    )
    resumed = download.run(
        download.parser().parse_args(["resume", r["job"], "--interactive"])
    )
    assert resumed["state"] == "done" and resumed["results"][0]["interactive"]


@pytest.mark.parametrize(
    "req",
    [
        {"action": "host"},
        {"action": "login"},
        {"action": "accounts"},
        {"action": "get", "urls": ["--interactive"], "options": {"out": "elsewhere"}},
        {
            "action": "get",
            "url": "https://example.org",
            "options": {"interactive": True},
        },
        {"action": "get", "url": "https://example.org", "options": {"mode": "--out"}},
        {"action": "resume", "job": "../outside"},
        {"action": "pause", "job": False},
        {"action": "get", "url": "https://example.org", "options": {"baidu_files": 21}},
        {"action": "get", "url": "https://example.org", "options": {"height": True}},
        {"action": "get", "url": "https://example.org", "options": {"pick": [0]}},
    ],
)
def test_unknown_request(home, req):
    with pytest.raises(common.Issue):
        transfer.host(req)


def test_client_options(home, monkeypatch, capsys):
    submitted = []

    def send(host, req):
        submitted.append((host, req))
        return {"state": "done"}

    monkeypatch.setattr(transfer, "send", send)
    monkeypatch.setattr(
        sys, "stdin", io.StringIO("示例分享 https://example.org/sample.txt")
    )
    assert (
        transfer.main(["example-host", "get", "--images", "--pick", "2,1", "--stdin"])
        == 0
    )
    name, req = submitted[0]
    assert name == "example-host" and req["urls"][0].startswith("示例分享")
    assert req["options"] == {"images": True, "pick": [2, 1], "mode": "auto"}
    assert json.loads(capsys.readouterr().out)["state"] == "done"
    with pytest.raises(ValueError):
        transfer.connect("-bad", {})
    with pytest.raises(ValueError):
        transfer.connect("example-host", {"urls": ["x" * transfer.MAX_REQUEST]})


def test_client_install(home):
    def install(*args):
        return subprocess.run(
            [sys.executable, "install_skill.py", *args],
            capture_output=True,
            env=os.environ,
        )

    assert install("--host", "example-host").returncode == 0
    assert install("--host", "example-host").returncode == 0
    assert install("--host", "another-host").returncode != 0
    assert install().returncode != 0
    skill = home / "skills" / "universal-downloader"
    assert json.loads((skill / "local.json").read_text()) == {"host": "example-host"}
    assert not (skill / ".venv").exists()
    assert (skill / "scripts" / "transfer.py").read_bytes() == Path(
        "transfer.py"
    ).read_bytes()
    test = subprocess.run(
        [sys.executable, str(skill / "scripts" / "run.py"), "--help"],
        cwd=home,
        capture_output=True,
    )
    assert test.returncode == 0 and b"pull" in test.stdout


def test_corrupt_transfer_is_cleaned(home, monkeypatch):
    item = dict(path="example.txt", bytes=5, sha256="0" * 64)
    status = {"job": "a" * 24, "state": "done", "results": [{"files": [item]}]}

    def send(*args):
        return subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys;sys.stdout.buffer.write(b'ADL1\\nwrong')",
            ],
            stdout=subprocess.PIPE,
        )

    monkeypatch.setattr(transfer, "connect", send)
    with pytest.raises(SystemExit):
        transfer.pull("local", status, home)
    assert not list((home / status["job"]).iterdir())


def test_resume_gallery_in_one_session(home, monkeypatch):
    data = [b"first-file", b"second-file", b"third-file"]
    items = [
        dict(
            path=f"demo{i}.txt",
            bytes=len(block),
            sha256=hashlib.sha256(block).hexdigest(),
        )
        for i, block in enumerate(data)
    ]
    status = {"job": "a" * 24, "state": "done", "results": [{"files": items}]}
    requests = []

    def send(host, req):
        assert req["action"] == "stream"
        requests.append(req["parts"])
        body = b"".join(data[i][n:] for i, n in req["parts"])
        if len(requests) == 1:
            body = body[: len(data[0]) + 3]
        payload = transfer.STREAM_HEADER + body
        return subprocess.Popen(
            [sys.executable, "-c", f"import sys;sys.stdout.buffer.write({payload!r})"],
            stdout=subprocess.PIPE,
        )

    monkeypatch.setattr(transfer, "connect", send)
    with pytest.raises(SystemExit):
        transfer.pull("local", status, home)
    dest = transfer.pull("local", status, home)
    transfer.pull("local", status, home)
    assert requests == [[[0, 0], [1, 0], [2, 0]], [[1, 3], [2, 0]]]
    assert [p.read_bytes() for p in sorted(dest.iterdir())] == data


@pytest.fixture
def big(home):
    from direct import SEGMENT

    data = bytes(range(253)) * (2 * SEGMENT // 253 + 1)
    meta = dict(
        ranges=[], size=len(data), tag='"demo"', digest=hashlib.sha256(data).hexdigest()
    )

    class Parts(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            token = meta["tag"]
            requested = self.headers.get("Range")
            if requested:
                start, end = map(int, requested[6:].split("-"))
                meta["ranges"].append((start, end, self.headers.get("If-Match")))
                if meta.get("change"):
                    token = '"changed"'
                self.send_response(206)
                claimed = start + 1 if meta.get("wrong") else start
                self.send_header("Content-Range", f"bytes {claimed}-{end}/{len(data)}")
            else:
                start, end = 0, len(data) - 1
                self.send_response(200)
            self.send_header("ETag", token)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end + 1 - start))
            self.end_headers()
            try:
                self.wfile.write(data[start : end + 1])
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Parts)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/big.bin", meta, data
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "threads,strong,expected", [(8, True, 2), (1, True, 1), (8, False, 1)]
)
def test_large_file_ranges(home, big, threads, strong, expected):
    import direct

    url, meta, _ = big
    if not strong:
        meta["tag"] = 'W/"demo"'
    result = direct.direct(
        url,
        home,
        SimpleNamespace(stop=lambda: False, probe=False),
        {"threads": threads},
        1,
    )
    assert result["files"][0]["sha256"] == meta["digest"]
    assert result["limits"]["threads"] == expected
    if expected > 1:
        assert len(meta["ranges"]) >= 3
        assert all(v[2] == '"demo"' for v in meta["ranges"])
    else:
        assert not meta["ranges"]


@pytest.mark.parametrize("failure", ["change", "wrong"])
def test_range_version_and_offset_must_match(home, big, failure):
    import direct

    url, meta, _ = big
    meta[failure] = True
    with pytest.raises(common.Issue, match="范围变化"):
        direct.direct(
            url,
            home,
            SimpleNamespace(stop=lambda: False, probe=False),
            {"threads": 4},
            1,
        )
    assert not (home / "big.bin").exists()


def test_resumed_sparse_file(home, big):
    import direct

    url, meta, data = big
    chunk = direct.SEGMENT
    common.atomic(
        home / ".resume.json",
        dict(validator=meta["tag"], total=len(data), segmented=True),
    )
    common.atomic(
        home / ".payload.ranges",
        dict(total=len(data), segments=[[chunk, len(data), 0]]),
    )
    with (home / ".payload.part").open("wb") as f:
        f.write(data[:chunk])
        f.truncate(len(data))
    record = direct.direct(
        url, home, SimpleNamespace(stop=lambda: False, probe=False), {"threads": 2}, 1
    )
    assert record["files"][0]["sha256"] == meta["digest"]
    # Without a MIME header upstream also checks the first 512 bytes for a login page.
    assert [(a, b) for a, b, _ in meta["ranges"] if a < chunk] == [(0, 0), (0, 511)]
    assert any(a == chunk for a, _, _ in meta["ranges"])
    assert not (home / ".payload.ranges").exists()
