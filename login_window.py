"""Local-only guide using the upstream sign-in dialogs."""

from app import bili_dialog, browser, config, gui, login_ui, pan, pan_ui, site_login
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from cloud import EXE, LOGIN_IDS, login_dir
from common import DEFAULT, atomic

LABEL = {
    "none": "未登录",
    "bad": "登录失效",
    "saved": "已保存",
    "ok": "已验证",
    "skipped": "本次跳过",
    "not_installed": "未安装组件",
    "busy": "专用窗口正在使用",
}


def log_in_pan(parent, key):
    """Use an isolated data directory: signing in must not start the desktop download queue."""
    profile = login_dir(key)
    profile.mkdir(parents=True, exist_ok=True)
    original = pan.DATA_DIR, pan.OLD_PANDL_DIR, pan.engine_path
    pan.DATA_DIR = pan.OLD_PANDL_DIR = str(profile)
    pan.engine_path = lambda: str(EXE)
    adapter = pan.Engine(parent)
    try:
        adapter.start(str(DEFAULT))
        if adapter.proc is None:
            return "none"
        dialog = pan_ui.QRLoginDialog(parent, adapter, key)
        for btn in dialog.findChildren(QPushButton):
            if "粘贴凭证" in btn.text():
                btn.hide()
            if btn.text() == "取消":
                btn.setText("返回")
        accepted = dialog.exec()
        account = dialog.account or {}
        if accepted and account.get("loggedIn") and account.get("provider") == key:
            atomic(profile / "enabled", True)
            return "ok"
        return "none"
    finally:
        adapter.stop()
        pan.DATA_DIR, pan.OLD_PANDL_DIR, pan.engine_path = original
        adapter.deleteLater()


def sign_in(parent, key):
    if key in LOGIN_IDS:
        return log_in_pan(parent, key)
    if key == "bilibili.com":
        return "ok" if bili_dialog.BiliLoginDialog(parent).exec() else "none"
    if browser.profile_processes():
        return "busy"
    dialog = login_ui.LoginDialog(parent, site_login.get(key), config.Settings.load())
    if dialog.exec() == "ok" and dialog.login:
        return dialog.login.state
    return "none"


class Guide(QWidget):
    def __init__(self, states, selected):
        super().__init__()
        self.states = states
        self.pending = selected or [
            k
            for k, v in states.items()
            if v["state"] in ("none", "bad") and v.get("prompt", True)
        ]
        self.current = None
        self.active = False
        self.results = {}
        self.setWindowTitle("通用下载 · 主机登录")
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start)
        self.resize(580, 314)
        self.setMinimumWidth(530)
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(15)
        self.count = QLabel()
        box.addWidget(self.count)
        self.title = QLabel()
        self.title.setStyleSheet("font-size:26px;font-weight:600")
        heading = QHBoxLayout()
        box.addLayout(heading)
        heading.addWidget(self.title, 1)
        self.choice = QComboBox()
        self.choice.activated.connect(self.choose)
        self.choice.setMinimumWidth(160)
        heading.addWidget(self.choice)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.PlainText)
        box.addWidget(self.hint)
        box.addStretch(1)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        box.addWidget(self.info)
        row = QHBoxLayout()
        box.addLayout(row)
        self.exit = QPushButton("退出引导")
        self.exit.clicked.connect(self.close)
        self.skip = QPushButton("跳过此平台")
        self.skip.clicked.connect(self.advance)
        self.go = QPushButton("打开官方登录")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.start)
        row.addWidget(self.exit)
        row.addStretch(1)
        row.addWidget(self.skip)
        row.addWidget(self.go)
        self.update_view()

    def choose(self, index):
        self.timer.stop()
        if index > 0:
            self.pending.insert(0, self.pending.pop(index))
            self.update_view()

    def update_view(self):
        self.current = self.pending[0] if self.pending else None
        key = self.current
        self.choice.clear()
        self.choice.addItem("切换平台")
        for k in self.pending[1:]:
            self.choice.addItem(self.states[k]["name"])
        self.choice.setVisible(len(self.pending) > 1)
        self.go.setVisible(bool(key))
        self.skip.setVisible(bool(key))
        self.count.setText(f"待处理 {len(self.pending)} 个平台  ·  登录信息保存在本机")
        if not key:
            self.title.setText("本轮登录结束")
            self.hint.setText(
                "已保存或验证 "
                + str(sum(s in ("saved", "ok") for s in self.results.values()))
                + " 个，跳过 "
                + str(sum(s == "skipped" for s in self.results.values()))
                + " 个。"
            )
            self.exit.setText("完成")
            self.info.clear()
            return
        self.title.setText(self.states[key]["name"])
        if key in LOGIN_IDS or key == "bilibili.com":
            self.hint.setText(
                "在授权页确认后，回到此处查看结果。"
                if key == "pikpak"
                else "打开二维码，用对应的手机应用扫码并确认。成功后自动进入下一项。"
            )
        else:
            self.hint.setText(
                "在专用浏览器中选择登录。扫码或完成网站授权，看到自己的头像后关掉这个窗口。保存成功会自动进入下一项。"
            )
        self.info.setText("退出后保留已完成的登录。")

    def advance(self, state="skipped"):
        if self.active or not self.current:
            return
        self.timer.stop()
        self.results[self.current] = state if isinstance(state, str) else "skipped"
        self.pending.pop(0)
        self.update_view()

    def start(self):
        if self.active or not self.current or not self.isVisible():
            return
        self.timer.stop()
        key = self.current
        self.active = True
        self.info.setText("正在准备登录…")
        try:
            state = sign_in(self, key)
        except Exception:
            self.info.setText("登录窗口未能打开，请检查网络或关闭正在使用的专用窗口。")
            return
        finally:
            self.active = False
        if state in ("ok", "saved"):
            self.advance(state)
            self.info.setText(self.states[key]["name"] + " · " + LABEL[state])
            if self.current:
                self.timer.start(1200)
        else:
            self.info.setText(LABEL.get(state, "未完成") + "。可以重试或跳过此平台。")

    def closeEvent(self, event):
        if self.active:
            event.ignore()
            return
        self.timer.stop()
        event.accept()


def show(states, selected):
    browser.prefer(config.Settings.load().login_browser)
    app = QApplication.instance() or gui.setup_app(["Agent Download"])
    guide = Guide(states, selected)
    guide.show()
    guide.raise_()
    guide.activateWindow()
    if guide.current:
        guide.timer.start(450)
    app.exec()
    return dict(results=guide.results, remaining=guide.pending)
