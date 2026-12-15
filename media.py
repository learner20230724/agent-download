"""Bridge to link-downloader v2.8.1. Keep raw extractor data inside this process."""

import threading
import time
from pathlib import Path

from common import Issue, domain, match, progress, require_engine, space, verify


def select(options, args):
    if args.audio:
        options = [o for o in options if o.kind == "audio"]
    elif args.images:
        options = [o for o in options if o.format == "gallery"]
    elif args.height:
        options = [o for o in options if o.kind == "video" and o.res == args.height]
    if not options:
        raise Issue("没有符合要求的画质或资源类型")
    return options[0]


def caption(v, folder):
    body = (v.info.get("description") or "").strip()
    if not body:
        return None
    path = folder / "文案.txt"
    title = v.title.strip()
    fields = [title if title != body and title != v.url else "", v.uploader, body]
    text = "\n\n".join(s for s in fields if s) + "\n"
    if path.exists() and path.read_text(encoding="utf8") != text:
        raise Issue("文案文件已存在且内容不同")
    path.write_text(text, encoding="utf8")
    return verify(path)


def discover(url, dynamic):
    from app import page_sniff as ps

    cookies = {}
    try:
        _, resources = ps.sniff_static(url)
    except ps.SniffError:
        if not dynamic:
            raise Issue("静态解析失败，可用 --browser 在本机加载网页") from None
        resources = []
    if not resources and dynamic:
        sn, cookies = ps.sniff_dynamic(url)
        resources = sn.resources
    usable = [r for r in ps.ordered(resources) if not r.protected]
    if any(not r.small for r in usable):
        usable = [r for r in usable if not r.small]
    if not usable:
        raise Issue("没有找到可下载的媒体，动态网页可用 --browser")
    return [(r.url, ps.extra_for(r, cookies.get(r.key))) for r in usable]


def media(url, folder, args, budget, index):
    require_engine()
    from app import config, core, explain

    if match(domain(url), ("weixin.qq.com",)) and not args.yuanbao:
        raise Issue("视频号解析会把链接发给腾讯元宝，确认后使用 --yuanbao")
    s = config.Settings.load()
    s.max_concurrent = budget["jobs"]
    s.connections = s.fragment_threads = budget["threads"]
    s.cloud_upload = s.auto_core_update = s.save_danmaku = s.embed_subs = False
    s.embed_cover = False
    s.save_subs = args.subs
    s.filename_template = "title_id"
    s.subfolder = "none"
    s.codec_preference = "best"
    log = lambda *_: None
    parser = core.Parser(lambda: s, log)
    items = []
    lists = []

    def parse(link, extra=None, expand=False):
        domain(link)
        errors = []
        parser._run(
            link,
            lambda _, v: items.append(v),
            lambda _, msg, raw: errors.append((msg, raw)),
            lambda _, col: lists.append(col),
            probe=expand,
            extra=extra,
        )
        if errors:
            msg, raw = errors[0]
            why = explain.explain(link, msg, raw, s, core.login_saved, log)
            if not extra and why.act == explain.SNIFF:
                found = discover(link, args.browser)
                if len(found) > 1 and not (args.all or args.probe or args.pick):
                    raise Issue("网页有多个媒体，请先 probe，再以 --pick 选择")
                for address, meta in found:
                    parse(address, meta)
            else:
                raise Issue(
                    "需要登录或更新登录状态"
                    if why.act in ("login", "again")
                    else "平台解析失败，请核对链接、访问权限和网络"
                )

    if args.mode == "page":
        for address, meta in discover(url, args.browser):
            parse(address, meta)
    else:
        parse(url, expand=args.all or args.probe or bool(args.pick))
    if (
        len(items) == 1
        and items[0].collection
        and (args.all or args.probe or args.pick)
    ):
        col = items[0].collection
        if col.get("entries"):
            lists.append(col)
        elif col.get("lazy") and (args.all or args.pick):
            parse(col["lazy"])
    entries = [e for col in lists for e in (col.get("entries") or [])]
    if args.probe:
        return dict(
            items=[
                dict(
                    title=v.title,
                    platform=v.platform,
                    caption=bool(v.info.get("description")),
                    images=len(v.info.get("vd_gallery") or []),
                    options=[o.label for o in v.options],
                )
                for v in items
            ],
            episodes=[e.get("title") for e in entries],
        )
    gallery_pick = None
    if entries and (not items or args.all or args.pick):
        chosen = choose(entries, args)
        items.clear()
        for e in chosen:
            before = len(items)
            parse(e["url"])
            if before == len(items):
                raise Issue("合集内有尚未解析的分集")
    elif len(items) == 1 and args.pick and core.is_gallery(items[0].info):
        choose(items[0].info["vd_gallery"], args)
        gallery_pick = tuple(sorted(set(args.pick)))
    elif len(items) > 1 or args.pick:
        items[:] = choose(items, args)
    if not items:
        raise Issue("没有解析到资源")
    if any(v.info.get("is_live") for v in items):
        raise Issue("直播需要限定录制时间，请使用桌面录制入口")
    signal = threading.Event()
    last = {}

    def update(task):
        if time.monotonic() - last.get(task.id, 0) > 1:
            progress(
                index,
                task.status,
                part=task.id,
                bytes=task.downloaded,
                total=task.total,
            )
            last[task.id] = time.monotonic()
        signal.set()

    manager = core.DownloadManager(lambda: s, update, log)
    manager.GALLERY_WORKERS = min(manager.GALLERY_WORKERS, budget["threads"])
    tasks = []
    for n, v in enumerate(items, 1):
        dest = folder / f"{n:03d}" if len(items) > 1 else folder
        dest.mkdir(parents=True, exist_ok=True)
        task = core.DownloadTask(
            v, select(v.options, args), str(dest), save_cover=args.cover
        )
        task.save_subs = args.subs
        if task.option.kind == "gallery":
            task.pick = gallery_pick
        task.save_danmaku = False
        tasks.append(task)
    space(folder, sum(t.estimated_size() or 0 for t in tasks))
    try:
        for task in tasks:
            manager.add(task)
        while manager._running or any(t.status == core.QUEUED for t in tasks):
            signal.wait(1)
            signal.clear()
            if args.stop():
                raise Issue("任务已暂停，可用同一任务编号继续")
    except (KeyboardInterrupt, Issue):
        for t in tasks:
            if t.status in (core.RUNNING, core.QUEUED):
                manager.pause(t)
        while manager._running:
            time.sleep(0.15)
        raise
    records = []
    for t in tasks:
        dest = Path(t.out_dir)
        if t.status not in (core.DONE, core.EXISTS) or not t.filepath:
            raise Issue("下载未完成，可用同一任务编号继续")
        primary = Path(t.filepath).resolve()
        if not primary.is_relative_to(dest.resolve()) or not primary.exists():
            raise Issue("缺少目标文件")
        if t._frag.missing:
            raise Issue("媒体缺片，请重新下载")
        media_files = []
        for path in sorted(dest.rglob("*")):
            if (
                not path.is_file()
                or path.name == "文案.txt"
                or path.suffix in (".part", ".ytdl", ".tmp")
            ):
                continue
            if not path.resolve().is_relative_to(dest.resolve()):
                raise Issue("文件不在任务目录")
            rec = verify(path, path == primary and t.option.kind in ("audio", "video"))
            if (
                path == primary
                and t.option.kind in ("video", "audio")
                and not any(x["codec_type"] == t.option.kind for x in rec["streams"])
            ):
                raise Issue("成品缺少所选媒体流")
            media_files.append(rec)
        if not media_files:
            raise Issue("没有找到已下载文件")
        if t.option.kind == "gallery" and len(media_files) < len(
            t.pick or t.video.info.get("vd_gallery") or []
        ):
            raise Issue("图片没有全部保存")
        records.extend(media_files)
        if not args.no_text:
            sidecar = caption(t.video, dest)
            if sidecar:
                records.append(sidecar)
    return dict(
        files=records,
        subtitles=any(
            Path(x["path"]).suffix in (".srt", ".ass", ".vtt") for x in records
        ),
    )


def choose(entries, args):
    if args.pick:
        if any(n < 1 or n > len(entries) for n in args.pick):
            raise Issue("序号超出列表范围")
        return [entries[n - 1] for n in dict.fromkeys(args.pick)]
    if len(entries) > 1 and not args.all:
        raise Issue("包含多个项目，请先 probe，然后用 --pick 选择或 --all 全部下载")
    return entries
