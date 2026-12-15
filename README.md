# Agent Download

把抖音、小红书的整段分享文字交给智能体，即可保存视频或图集和可获取的正文。还支持普通文件、音频、字幕、合集、网页媒体和网盘分享。智能体可以在本机执行，也能把任务交给一台有账号和存储空间的下载主机。

已经有下载主机时，直接看[接入另一台电脑](#接入另一台电脑)。其他智能体可使用[命令行](#选择下载内容)或[标准输入输出接口](#标准输入输出接口)。

## 设置下载主机

在项目根目录执行以下命令。主机使用 Python 3.12、Git、FFmpeg 和 FFprobe。桌面软件可以保持关闭。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe setup_engine.py
.venv\Scripts\python.exe download.py doctor
.venv\Scripts\python.exe download.py guide
```

在引导中粘贴链接，查看解析结果，输入 y 保存。两步都能按回车退出。macOS 和 Linux 可以用 `python3.12` 和 `.venv/bin/python` 运行媒体与直链下载。

Windows 主机需要网盘或扫码登录时，在同一个目录补充安装。

```powershell
.venv\Scripts\python.exe setup_pan.py
.venv\Scripts\python.exe -m pip install -r requirements-login.txt
.venv\Scripts\python.exe download.py accounts --check
.venv\Scripts\python.exe download.py login
```

网盘构建使用上游 2.8.1 的固定提交和 [隔离补丁](pan-agent.patch)，先运行账号、队列和转存测试，再安装到虚拟环境。需要 Go 1.27 或更高版本。Windows x64 缺少编译器时，安装程序会下载并校验 [Go 1.27.5 便携包](https://go.dev/dl/)。

Codex 主机运行 `.venv\Scripts\python.exe install_skill.py`，可附加 `--out 目录`。项目目录需要保留。新会话中可以直接发抖音、小红书的作品链接，或点名 `$universal-downloader`。其他智能体在虚拟环境中使用下列命令。

## 选择下载内容

| 需求 | 命令 |
|---|---|
| 查看画质、分集或网盘根目录 | `python download.py probe "URL"` |
| 下载视频或图集并附带原文 | `python download.py get "URL" --out "素材"` |
| 只取静态图片及文案 | `python download.py get "URL" --images` |
| 仅音频 | `python download.py get "URL" --audio` |
| 指定短边画质、附带可用字幕和封面 | `python download.py get "URL" --height 1080 --subs --cover` |
| 选择合集或网盘目录中的第 1、3 项 | `python download.py get "URL" --pick 1,3` |
| 按列表下载全部 | `python download.py get "URL" --all` |
| 网页内嵌视频 | `python download.py get "URL" --mode page` |
| 需要网页播放器加载 | `python download.py get "URL" --mode page --browser` |
| 下载文件直链 | `python download.py get "URL" --mode file` |
| 输入整段分享文案、带提取码的百度分享或多条链接 | `python download.py get --stdin` |
| 已核验的百度会员手动指定并发 | `python download.py get "URL" --baidu-files 4 --baidu-connections 8` |
| 查看任务、暂停、继续 | `python download.py status 编号`、`pause 编号`、`resume 编号` |

资源有正文时，标题、作者和正文写入同目录的文案.txt。可用 `--no-text` 关闭。视频默认选上游首选画质，图集默认保存全部可用图片。多个候选资源先列出再选。直播请使用桌面录制入口。

回执中的 job 是任务编号。state 为 done 时，检查 results 各项的 files，每个文件带路径、长度和 SHA-256。音视频还会检查媒体流，常见图片检查可读性。批次中有失败项时退出码为 1，保留已完成项。恢复时重新核对已完成文件，普通直链只有服务器支持同版本分段读取时才能接续。暂停会保留已下载部分。输出默认在用户下载目录下的 AgentDownload，按任务编号和输入顺序分开存放。

## 账号和资源占用

媒体核心复用当前用户在链接解析下载器中的登录。网盘引擎只读使用本机加密账号文件。刷新结果仅在当前引擎进程中生效。各任务队列与桌面软件分开保存。扫码补充的网盘登录保存在主机用户目录下，单独用于对应平台。

| 操作 | 主机命令 |
|---|---|
| 查看本机记录，或在线核验已保存的登录 | `python download.py accounts` 或 `accounts --check` |
| 从抖音、小红书开始，依次打开缺少登录的平台 | `python download.py login` |
| 只处理指定平台 | `python download.py login douyin xhs baidu` |
| 以后跳过某平台，或恢复提示 | `python download.py accounts --skip-login 服务名` 或 `accounts --restore-login 服务名` |

在官方窗口扫码或授权，按提示关闭专用浏览器。完成后进入下一项，可切换平台、跳过或退出。检查结果的 `ok` 表示在线验证通过，`saved` 表示已保存但尚未核验，`bad` 表示登录失效，`none` 表示未找到记录。部分平台只能在实际解析作品时确认可用性。

- 开始和继续任务时，根据处理器、可用内存、磁盘空间和物理网卡速率选择并发上限。批次链接按顺序解析，媒体合集和网盘文件可并行。持续高负载、内存或空间紧张时降到一个文件一条连接。
- 直链文件达到 8 MiB，且服务器声明支持分段并提供强版本标识时，自动选择最多八条连接。每段核对版本和字节范围，恢复时使用分段进度。小文件、无法核对版本或不支持分段的服务器使用单连接。
- 百度会员经在线核验后默认最多同时两个文件，每个最多八条连接。手动设置两项均支持 1 到 20。未核验和非会员按单文件单连接处理。队列关闭自动重试。实际连接数和速度取决于文件大小、分段支持和服务端响应。
- 平台要求验证时，主机桌面会弹窗，输入后继续。远程任务返回 `needs_verification` 时，在主机桌面执行 `python download.py resume 编号 --interactive`。同一队列出现验证后，后续文件按单文件调度。
- 需要临时转存时，加 `--allow-stage` 允许当次任务转存到网盘的 AgentDownload 临时目录并清理对应文件。引擎不扫描其他队列的临时文件。微信视频号使用 `--yuanbao` 时，链接会交给腾讯元宝解析。
- 链接、提取码和续传信息保存在主机用户目录 `.agent-download`，可用 `AGENT_DOWNLOAD_HOME` 指定私有目录。敏感链接通过标准输入传入。资料同步时排除任务目录、登录文件和成品。

## 接入另一台电脑

主机安装上述全局技能。客户端使用 Python 3.11 或更新版本和已验证主机身份、能用密钥登录的 SSH 别名。主机 SSH 登录后的默认目录需为用户主目录，且可运行 `python`。以下以 `my-host` 为例，Windows 客户端将 `python3` 换成 `python`。

```sh
python3 transfer.py my-host doctor
python3 transfer.py my-host get "URL"
python3 transfer.py my-host status 任务编号
python3 transfer.py my-host pull 任务编号 --out ./files
```

在项目根目录执行 `python3 install_skill.py --host my-host`，即可把轻量客户端安装到 Codex。客户端独立运行，安装后可移走源码目录。新会话直接使用同样的下载指令，下载核心和平台登录保留在主机。

- `get` 等待主机完成下载，文件默认保存在主机。任务编号随进度发回，可在另一终端执行 `status`、`pause` 或 `resume`。连接中断后用编号查状态，按需继续。
- `get --out 本地目录` 下载后自动取回，也可稍后执行 `pull 编号 --out 本地目录`。取回会合并发送文件请求，按主机回执校验每个文件。中断后重复取回，跳过已核对的文件，从剩余位置续传。

## 标准输入输出接口

执行 `python download.py host`，向标准输入写入一行 UTF-8 JSON 并换行。每次进程处理一个请求。例如先解析以下虚构的文件地址。

```json
{"action":"probe","urls":["https://example.org/sample.pdf"],"options":{"mode":"file"}}
```

把 `action` 改成 `get` 可下载。管理任务使用 `{"action":"status","job":"任务编号"}`，也可换成 `pause`、`resume`。进度写入标准错误，回执从标准输出读取。每次请求最多 64 KiB。客户端只传链接、选项和任务编号。主机限定保存位置，文件取回以任务回执为准。

## 验证与版本

用虚拟环境安装 pytest，再运行 `python -m pytest -q test_download.py test_host.py`。测试使用本地合成短片、虚构图文笔记、模拟断点和子进程传输。缺少可选网盘组件时跳过引擎测试。

媒体适配器固定到 [MoyerZhang-Claude/link-downloader v2.8.1](https://github.com/MoyerZhang-Claude/link-downloader/tree/55027f1f05deae12796dea7dd0111db15f23f673)，通过 Python 调用解析、网页资源发现和下载管理模块，网盘通过逐行 JSON 调用。升级时核对 common.py 的提交、setup_engine.py 的标签、pan-agent.patch 的改动和 requirements.txt，重新构建并测试。

## 许可与致谢

本项目采用 [GNU 通用公共许可证第 3 版](LICENSE)。上游链接解析下载器 Copyright (C) 2026 MoyerZhang-Claude。感谢原作者提供平台解析器、桌面媒体下载核心与网盘引擎。上游源码和二进制组件由安装步骤获取。yt-dlp、FFmpeg、curl_cffi 等依赖各自保留其许可。
