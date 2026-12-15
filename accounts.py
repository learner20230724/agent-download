"""Local account health and sign-in. Only service-level facts leave these functions."""

import json
import os
import re

from cloud import EXE, LOGIN_IDS, account_view, baidu_limits, engine, login_source
from common import DEFAULT, STATE, Issue, atomic, plan, require_engine

FIRST = (
    "douyin.com",
    "xiaohongshu.com",
    "quark",
    "pan123",
    "tencent.com",
    "weibo.com",
    "pikpak",
)
NAMES = {
    "baidu": "百度网盘",
    "quark": "夸克网盘",
    "pan123": "123 云盘",
    "pikpak": "PikPak",
    "bilibili.com": "哔哩哔哩",
    "tencent.com": "腾讯元宝（视频号）",
}


def public_state(a):
    if not a.get("loggedIn"):
        return "none"
    if a.get("expired"):
        return "bad"
    return "ok" if a.get("checked") else "saved"


def clouds(check, folder, *, diagnose=False):
    if not EXE.is_file():
        return {}, {}
    groups = {}
    for provider in LOGIN_IDS:
        groups.setdefault(login_source(provider), []).append(provider)
    rows = {}
    diagnostics = {}
    for i, providers in enumerate(groups.values()):
        with engine(STATE / "check" / str(i), folder, False, providers[0]) as e:
            if diagnose and not i:
                diagnostics["pan"] = e.call("ping")
                diagnostics["share_detection"] = bool(
                    e.call("detect", text="https://pan.baidu.com/s/1example?pwd=1234")[
                        "shares"
                    ]
                )
            saved = {a["provider"]: a for a in e.call("accounts") or []}
            for provider in providers:
                a = saved.get(provider, {})
                if check and a.get("loggedIn"):
                    a = account_view(e, provider, True, a)
                row = {"state": public_state(a)}
                if provider == "baidu" and a.get("loggedIn"):
                    # Upstream may append an expiry date. Retain only a recognized membership label.
                    tier = re.match(
                        r"^(超级会员|会员)(?: V[0-9]{1,2})?", a.get("vip", "")
                    )
                    if tier:
                        row["membership"] = tier[0]
                    if check:
                        jobs, threads = baidu_limits(a, plan(folder))
                        row["limits"] = dict(jobs=jobs, threads=threads)
                rows[provider] = row
    return rows, diagnostics


def catalog():
    from app import site_login

    return dict.fromkeys(
        [*FIRST, *[s.key for s in site_login.SITES], "baidu", "bilibili.com"]
    )


def skipped():
    path = STATE / "login-skip.json"
    return set(json.loads(path.read_text(encoding="utf8"))) if path.is_file() else set()


def set_prompt(service, skip):
    require_engine()
    from app import login_check

    key = resolve(
        [service],
        {k: {"name": NAMES.get(k, login_check.name_of(k))} for k in catalog()},
    )[0]
    prefs = skipped()
    if skip:
        prefs.add(key)
    else:
        prefs.discard(key)
    atomic(STATE / "login-skip.json", sorted(prefs))
    return dict(service=key, prompt=not skip)


def report(check=False):
    require_engine()
    from app import config, core, login_check, site_login

    cfg = config.Settings.load()
    folder = DEFAULT if DEFAULT.is_dir() else STATE
    pan_rows, _ = clouds(check, folder)
    entries = {}
    saved = site_login.status()
    disabled = skipped()
    for key in catalog():
        if key in LOGIN_IDS:
            row = pan_rows.get(key, dict(state="not_installed"))
        else:
            state = "saved" if key in saved or core.login_saved(key) else "none"
            if check and state == "saved":
                state = login_check.check(key, cfg, saved=True).state
            row = dict(state=state)
        entries[key] = dict(name=NAMES.get(key, login_check.name_of(key)), **row)
        if key in disabled:
            entries[key]["prompt"] = False
    return dict(services=entries)


def resolve(services, states):
    lookup = {key.split(".")[0]: key for key in states}
    lookup.update({v["name"].lower(): k for k, v in states.items()})
    lookup.update(
        {
            "xhs": "xiaohongshu.com",
            "bili": "bilibili.com",
            "123": "pan123",
            "weixin": "tencent.com",
        }
    )
    selected = list(dict.fromkeys(lookup.get(k.lower(), k.lower()) for k in services))
    if any(key not in states for key in selected):
        raise Issue("未知服务，请先用 accounts 查看平台列表")
    return selected


def login(services, check=False):
    if os.name != "nt" or os.environ.get("SSH_CONNECTION"):
        raise Issue("请在 Windows 下载主机桌面打开登录向导")
    require_engine()
    try:
        from login_window import show
    except ModuleNotFoundError as e:
        raise Issue("请先安装 requirements-login.txt 中的界面组件") from e
    from download import lock

    with lock(STATE / "check.lock", lambda: False):
        states = report(check)["services"]
    return show(states, resolve(services, states))
