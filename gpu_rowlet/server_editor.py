"""Qt server editor. New passwords go to separate versioned credentials."""

from __future__ import annotations

from dataclasses import replace
from ipaddress import IPv6Address
from pathlib import Path
from threading import Thread
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config import default_config
from .credentials import delete_password, get_password, set_password
from .fleet import Server
from .idle import MAX_MINUTES, DEFAULT_MINUTES, gpu_filter, format_filter
from .ssh_client import SshGpuClient


def _stage_password(server: Server, password: str) -> Server:
    # A service can be shared by multiple profiles, even for the same account.
    # Keep the previous version valid until (and after) the fleet file commits.
    service = f"gpu-rowlet-monitor:v2:{server.id}:{uuid4().hex}"
    key = server.config.credential_key
    if get_password(service, key) is not None:
        raise ValueError("新凭据标识已存在，未更改原密码，请重试。")
    try:
        set_password(service, key, password)
        if get_password(service, key) != password:
            raise ValueError("系统凭据回读校验失败，原密码仍保留。")
    except Exception:
        delete_password(service, key)
        raise
    return replace(server, config=replace(server.config, credential_service=service))


def _apply(server: Server, password: str, save: bool, mock: bool) -> tuple[Server, str]:
    """Run away from the GUI thread. Never include a password in the result."""
    if mock:
        return server, "模拟连接成功，未访问服务器或系统凭据。"
    cfg = server.config
    if cfg.auth_method == "key":
        if (not save or server.enabled) and not (cfg.identity_file and cfg.identity_file.is_file()):
            raise ValueError("找不到 SSH 私钥，请选择本机上的私钥文件。")
    elif save:
        if password:
            server = _stage_password(server, password)
        elif server.enabled and not get_password(cfg.credential_service, cfg.credential_key):
            raise ValueError("此地址、端口和账号没有已存凭据，请填写密码。")
    if save:
        return server, ""

    response = SshGpuClient(cfg).test_connection(password=password or None)
    if response.returncode != 0:
        detail = (response.stderr or response.stdout).strip()
        if any(
            marker in detail.lower()
            for marker in (
                "不符",
                "指纹已变",
                "host key mismatch",
                "host key for server",
                "host identification has changed",
            )
        ):
            raise ValueError("警告：主机指纹已改变，可能存在冒充风险。已停止连接，请联系管理员核实。")
        if "authentication failed" in detail.lower():
            raise ValueError("登录失败，请检查登录账号和认证信息。")
        raise ValueError(detail or "未能查询 GPU，请检查服务器上的 nvidia-smi。")
    count = sum(line.startswith("GPU ") for line in response.stdout.splitlines())
    if not count:
        raise ValueError("SSH 已连接，但没有检测到 NVIDIA 显卡。")
    return server, f"连接成功，检测到 {count} 张 NVIDIA 显卡。"


class _Request(QObject):
    """Outlive a dismissed dialog until the read-only connection test returns."""

    finished = Signal(object, bool, str, bool)

    def run(self, server: Server, password: str, save: bool, mock: bool) -> None:
        try:
            server, message = _apply(server, password, save, mock)
        except Exception as exc:
            message = str(exc) or "操作失败，请检查连接设置。"
            if password:
                message = message.replace(password, "***")
            self.finished.emit(server, save, message, False)
        else:
            self.finished.emit(server, save, message, True)


def _label(text: str, *, muted: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty("muted", muted)
    return widget


def _number(value: int, minimum: int, maximum: int, suffix: str = "") -> QSpinBox:
    widget = QSpinBox()
    widget.setRange(minimum, maximum)
    widget.setValue(value)
    widget.setSuffix(suffix)
    widget.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return widget


class ServerEditor(QDialog):
    def __init__(self, server: Server | None, parent: QWidget | None = None, mock: bool = False):
        super().__init__(parent)
        self.mock = mock
        self.server_id = server.id if server else uuid4().hex
        self.result_server: Server | None = None
        # The caller can remove exactly this entry if writing the fleet file fails.
        self.created_credential: tuple[str, str] | None = None
        self._request: _Request | None = None
        self._saving = False
        self.setWindowTitle("编辑服务器" if server else "添加服务器")
        cfg = self.config = server.config if server else default_config()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        header = QHBoxLayout()
        title = _label(self.windowTitle())
        title.setStyleSheet("font-size: 21px; font-weight: 600;")
        header.addWidget(title, 1)
        self.enabled = QCheckBox("启用监控")
        self.enabled.setChecked(server.enabled if server else True)
        header.addWidget(self.enabled)
        layout.addLayout(header)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        self.form = QWidget()
        self.form.setObjectName("serverForm")
        scroll.setWidget(self.form)
        self.form.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(scroll, 1)
        grid = QGridLayout(self.form)
        grid.setContentsMargins(0, 2, 8, 2)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        for col in range(6):
            grid.setColumnStretch(col, 1)

        def field(row: int, col: int, span: int, text: str, control: QWidget) -> None:
            column = QVBoxLayout()
            column.setSpacing(5)
            label = _label(text, muted=True)
            label.setBuddy(control)
            control.setAccessibleName(text)
            column.addWidget(label)
            column.addWidget(control)
            grid.addLayout(column, row, col, 1, span)

        self.name = QLineEdit(server.name if server else "")
        self.name.setPlaceholderText("默认使用主机地址")
        self.host = QLineEdit(cfg.host)
        self.host.setPlaceholderText("IP 地址或域名")
        self.port = _number(cfg.port, 1, 65535)
        field(0, 0, 2, "服务器名称", self.name)
        field(0, 2, 3, "主机地址", self.host)
        field(0, 5, 1, "端口", self.port)
        self.username = QLineEdit(cfg.username)
        self.username.setPlaceholderText("SSH 用户名")
        auth_bar = QWidget()
        options = QHBoxLayout(auth_bar)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(4)
        self.auth = QButtonGroup(self)
        for i, (method, label) in enumerate((("key", "SSH 私钥"), ("password", "账号密码"))):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setProperty("kind", "flat")
            self.auth.addButton(button, i)
            button.setChecked(method == cfg.auth_method)
            options.addWidget(button, 1)
        field(1, 0, 3, "登录账号", self.username)
        field(1, 3, 3, "认证方式", auth_bar)

        self.auth_label = _label("", muted=True)
        self.key = QLineEdit(str(cfg.identity_file or ""))
        self.key.setPlaceholderText("选择 SSH 私钥文件")
        self.key.setAccessibleName("SSH 私钥路径")
        self.browse = QPushButton("浏览…")
        self.browse.setAutoDefault(False)
        self.browse.clicked.connect(self._browse)
        self.password = QLineEdit()
        self.password.setAccessibleName("登录密码")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("留空复用此账号已保存的系统凭据")
        self.reveal = QPushButton("显示")
        self.reveal.setCheckable(True)
        self.reveal.setAutoDefault(False)
        self.reveal.toggled.connect(self._reveal)
        credential = QVBoxLayout()
        credential.setSpacing(5)
        credential.addWidget(self.auth_label)
        controls = QHBoxLayout()
        controls.setSpacing(10)
        controls.addWidget(self.key, 1)
        controls.addWidget(self.browse)
        controls.addWidget(self.password, 1)
        controls.addWidget(self.reveal)
        credential.addLayout(controls)
        grid.addLayout(credential, 2, 0, 1, 6)

        rules = _label("监控规则")
        rules.setStyleSheet("font-size: 16px; font-weight: 600; padding-top: 5px;")
        grid.addWidget(rules, 3, 0, 1, 6)
        self.owner = QLineEdit(server.owner if server and server.owner != cfg.username else "")
        self.owner.setPlaceholderText("留空使用登录账号")
        self.poll = _number(cfg.poll_interval_seconds, 5, 86400, " 秒")
        self.util = _number(cfg.idle_util_threshold, 0, 100, " %")
        self.memory = _number(cfg.idle_memory_threshold_mb, 0, 1048576, " MiB")
        field(4, 0, 3, "「我的训练」所属用户", self.owner)
        field(4, 3, 3, "刷新间隔", self.poll)
        field(5, 0, 3, "空闲时的利用率上限", self.util)
        field(5, 3, 3, "空闲时的显存占用上限", self.memory)
        inherited = getattr(getattr(parent, "fleet", None), "idle_minutes", DEFAULT_MINUTES)
        minutes = server.idle_minutes if server else None
        self.idle_minutes = QLineEdit("" if minutes is None else str(minutes))
        self.idle_minutes.setValidator(QIntValidator(0, MAX_MINUTES, self.idle_minutes))
        self.idle_minutes.setPlaceholderText("跟随全局 · " + (f"{inherited} 分钟" if inherited else "立即提醒"))
        self.idle_minutes.setClearButtonEnabled(True)
        self.idle_gpus = QLineEdit(format_filter(server.idle_gpus) if server else "")
        self.idle_gpus.setPlaceholderText("全部显卡 · 例如 0, 2-3")
        self.idle_gpus.setClearButtonEnabled(True)
        field(6, 0, 3, "连续空闲时长（分钟）", self.idle_minutes)
        field(6, 3, 3, "关注的 GPU 编号（留空为全部）", self.idle_gpus)
        hint = _label("无计算进程且两项指标均在上限内时开始计时。时长留空跟随全局，填 0 立即提醒。", muted=True)
        hint.setWordWrap(True)
        grid.addWidget(hint, 7, 0, 1, 6)
        grid.setRowStretch(8, 1)

        self.status = _label("", muted=True)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        self.test = QPushButton("模拟测试" if mock else "测试连接")
        self.test.clicked.connect(lambda: self._submit(False))
        self.test.setAutoDefault(False)
        self.cancel = QPushButton("取消")
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        self.save = QPushButton("保存")
        self.save.setProperty("kind", "primary")
        self.save.setDefault(True)
        self.save.clicked.connect(self.accept)
        footer.addWidget(self.test)
        footer.addStretch()
        footer.addWidget(self.cancel)
        footer.addWidget(self.save)
        layout.addLayout(footer)
        self.auth.idClicked.connect(self._sync_auth)
        for entry in (self.key, self.password):
            entry.textChanged.connect(self._reset_status)
        self.host.textChanged.connect(self._endpoint_changed)
        self.username.textChanged.connect(self._endpoint_changed)
        self.port.valueChanged.connect(self._endpoint_changed)
        self._sync_auth()
        self.name.setFocus()
        available = self.screen().availableGeometry()
        self.resize(min(626, available.width() - 24), min(685, available.height() - 70))

    def _sync_auth(self) -> None:
        use_key = self.auth.checkedId() == 0
        self.auth_label.setText("私钥路径" if use_key else "登录密码")
        self.key.setVisible(use_key)
        self.browse.setVisible(use_key)
        self.password.setVisible(not use_key)
        self.reveal.setVisible(not use_key)
        self.reveal.setChecked(False)
        self._reset_status()

    def _reset_status(self) -> None:
        if self.mock:
            self.status.setText("演示模式仅使用模拟数据，不会连接服务器或访问系统凭据。")
        elif self.auth.checkedId() == 0:
            self.status.setText("首次连接前，请在终端通过 SSH 核对服务器指纹。")
        else:
            self.status.setText("点击保存后，新密码将存入系统凭据库。测试连接不会更改密码。")

    def _endpoint_changed(self) -> None:
        # A typed test password belongs only to the endpoint where it was entered.
        self.password.clear()
        self.reveal.setChecked(False)
        self._reset_status()

    def _reveal(self, visible: bool) -> None:
        self.reveal.setText("隐藏" if visible else "显示")
        self.password.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 SSH 私钥", str(Path.home() / ".ssh"))
        if path:
            self.key.setText(path)

    def _server(self) -> Server:
        host = self.host.text().strip()
        login = self.username.text().strip()
        owner = self.owner.text().strip()
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if not host or any(c.isspace() or c in "/\\@" for c in host):
            raise ValueError("请填写主机地址，端口和登录账号需分开填写。")
        if ":" in host:
            try:
                IPv6Address(host)
            except ValueError:
                raise ValueError("请单独填写端口，或输入有效的 IPv6 地址。") from None
        if not login or any(c.isspace() for c in login):
            raise ValueError("请填写 SSH 登录账号。")
        if any(c.isspace() for c in owner):
            raise ValueError("请填写单个任务用户名，或留空使用登录账号。")
        method = "key" if self.auth.checkedId() == 0 else "password"
        path = self.key.text().strip()
        config = replace(
            self.config,
            host=host,
            port=self.port.value(),
            username=login,
            auth_method=method,
            identity_file=Path(path).expanduser().absolute() if method == "key" and path else None,
            poll_interval_seconds=self.poll.value(),
            idle_util_threshold=self.util.value(),
            idle_memory_threshold_mb=self.memory.value(),
        )
        minutes = self.idle_minutes.text().strip()
        if minutes and (not minutes.isdecimal() or len(minutes) > 5):
            raise ValueError(f"连续空闲时长请填 0 到 {MAX_MINUTES} 的整数，或留空跟随全局。")
        return Server(
            self.server_id,
            self.name.text().strip() or host,
            config,
            self.enabled.isChecked(),
            owner,
            idle_minutes=int(minutes) if minutes else None,
            idle_gpus=gpu_filter(self.idle_gpus.text()),
        )

    def accept(self) -> None:
        self._submit(True)

    def reject(self) -> None:
        if not self._saving:
            self._request = None
            self.password.clear()
            super().reject()

    def _submit(self, save: bool) -> None:
        if self._request is not None:
            return
        self.reveal.setChecked(False)
        try:
            server = self._server()
        except (ValueError, RuntimeError) as exc:
            self.status.setText(str(exc))
            return
        password = self.password.text() if server.config.auth_method == "password" else ""
        self._saving = save
        self.status.setText("正在保存…" if save else "正在检查 SSH 和 NVIDIA 显卡…")
        self.form.setEnabled(False)
        self.enabled.setEnabled(False)
        self.cancel.setEnabled(not save)
        self.save.setEnabled(False)
        self.test.setEnabled(False)
        self._request = _Request()
        self._request.finished.connect(self._finish, Qt.ConnectionType.QueuedConnection)
        Thread(
            target=self._request.run,
            args=(server, password, save, self.mock),
            name="rowlet-server-editor",
            daemon=True,
        ).start()

    @Slot(object, bool, str, bool)
    def _finish(self, server: Server, save: bool, message: str, success: bool) -> None:
        if self._request is None or self.sender() is not self._request:
            return
        self._request = None
        self._saving = False
        self.form.setEnabled(True)
        self.enabled.setEnabled(True)
        self.cancel.setEnabled(True)
        self.save.setEnabled(True)
        self.test.setEnabled(True)
        if success and save:
            self.result_server = server
            if server.config.credential_service != self.config.credential_service:
                self.created_credential = (server.config.credential_service, server.config.credential_key)
            self.password.clear()
            super().accept()
        else:
            summary = " ".join(message.split())
            self.status.setText(summary if len(summary) <= 128 else summary[:127] + "…")
