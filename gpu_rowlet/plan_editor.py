"""Review a one-shot training request. Only the explicit arm button starts waiting."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QWidget,
)

from .idle import format_filter, gpu_filter
from .log_view import LogView
from .plans import MAX_CARDS, PHASES, TrainingSpec, minutes_for
from .widgets import row, column, label, badge, button, icon, line, Dropdown


def note(text, c, tint="dim"):
    w = label(text, 13, 400, c[tint])
    w.setWordWrap(True)
    w.setMinimumWidth(0)
    return w


def field(title, control):
    box = column(gap=6)
    text = label(title, 13, 600)
    text.setBuddy(control)
    control.setAccessibleName(title)
    box.addWidget(text)
    box.addWidget(control)
    return box


def no_enter_submit(dialog):
    # Return while typing a name/path must never arm a remote shell command.
    for btn in dialog.findChildren(QPushButton):
        btn.setAutoDefault(False)
        btn.setDefault(False)


def scroll_body(root):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    panel = QWidget()
    panel.setObjectName("serverForm")
    box = column(panel, 14)
    box.setContentsMargins(0, 0, 7, 0)
    area.setWidget(panel)
    root.addWidget(area, 1)
    return area, box


class CardChoice(QWidget):
    """The numeric range remains available even when a machine is offline."""

    changed = Signal()

    def __init__(self, c):
        super().__init__()
        self.c = c
        self.chips = {}
        self._snapshot = None
        outer = column(self, 8)
        self.indices = QLineEdit()
        self.indices.setClearButtonEnabled(True)
        self.indices.setAccessibleName("显卡编号或范围")
        self.indices.setMaxLength(512)
        self.indices.textChanged.connect(self.sync)
        outer.addWidget(self.indices)
        self.choices = QWidget()
        self.grid = QGridLayout(self.choices)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        outer.addWidget(self.choices)

    def setup(self, status):
        snapshot = (
            tuple(
                (
                    g.index,
                    (
                        "空闲"
                        if g.index in status.idle_indices
                        else "未知" if g.index in status.unknown_indices else "使用中"
                    ),
                )
                for g in status.gpus[:16]
            )
            if status
            else ()
        )
        if snapshot == self._snapshot:
            return
        self._snapshot = snapshot
        for b in self.chips.values():
            self.grid.removeWidget(b)
            b.hide()
            b.deleteLater()
        self.chips = {}
        if snapshot:
            for n, (index, state) in enumerate(snapshot):
                hue = {"空闲": "green", "未知": "warn", "使用中": "blue"}[state]
                b = button(f"GPU {index}  {state}", lambda i=index: self.toggle(i), "flat", "dot", self.c[hue])
                b.setProperty("indicator", hue)
                b.setCheckable(True)
                b.setAutoDefault(False)
                b.setIconSize(QSize(14, 14))
                b.setFixedHeight(32)
                b.setMinimumWidth(78)
                b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                b.setStyleSheet(
                    "QPushButton {font-size:12px;padding:3px 0;border-radius:7px;"
                    "border:1px solid %(line)s;background:%(card)s;}"
                    "QPushButton:checked {border-color:%(green)s;background:%(pale)s;color:%(strong)s;}"
                    "QPushButton:hover {border-color:%(green)s;}" % self.c
                )
                b.setToolTip(f"GPU {index} · {state}")
                b.setAccessibleName(b.toolTip())
                self.grid.addWidget(b, n // 4, n % 4)
                self.chips[index] = b
        for i in range(4):
            self.grid.setColumnStretch(i, 1)
        self.choices.setVisible(bool(self.chips))
        self.sync()

    def toggle(self, index):
        try:
            current = set(self.value())
        except ValueError:
            current = set()
        current.symmetric_difference_update({index})
        self.indices.setText(format_filter(sorted(current)))

    def value(self):
        return gpu_filter(self.indices.text())

    def sync(self):
        try:
            values = set(self.value())
        except ValueError:
            values = set()
        for i, b in self.chips.items():
            b.setChecked(i in values)
            b.setIcon(
                icon("check", self.c["strong"]) if i in values else icon("dot", self.c[b.property("indicator")])
            )
        self.changed.emit()


class PlanEditor(QDialog):
    def __init__(self, parent, *, item=None, server=None, indices=(), readonly=False, duplicate=False):
        super().__init__(parent)
        self.dashboard = parent
        self.c = c = parent.c
        self.service = parent.queue
        self.readonly = readonly
        self.item = item
        self.editing = item.request_id if item and not duplicate else None
        self.saved = None
        self.duplicate = False
        self.servers = list(parent.fleet.servers)
        spec = item.spec if item else None
        if item:
            server = next((s for s in self.servers if item.bound_to(s)), None)
            indices = spec.indices
        heading = "任务详情" if readonly else "编辑自动训练" if self.editing else "新建自动训练"
        self.setWindowTitle(heading)
        self.setMinimumSize(465, 405)
        bounds = self.screen().availableGeometry()
        self.resize(min(656, bounds.width() - 38), min(680 if readonly else 704, bounds.height() - 55))
        root = column(self, 13)
        root.setContentsMargins(23, 20, 17, 18)
        header = row()
        header.addWidget(label(heading, 21, 700))
        header.addStretch()
        tip = PHASES[item.phase] if readonly else "演示 · 不执行命令" if parent.mock else "达标后自动运行一次"
        header.addWidget(badge(tip, c["pale"], c["strong"]))
        header.addSpacing(6)
        root.addLayout(header)
        self.logs = None
        if readonly and item.run_key and not parent.mock and server and server.enabled:
            self.output_button = button("查看最近输出", self.toggle_output, "flat", "tasks", c["strong"])
            self.output_button.setToolTip("仅在点击时请求这次运行的日志末尾")
            header.insertWidget(header.count() - 1, self.output_button)
            self.pages = QStackedWidget()
            root.addWidget(self.pages, 1)
            details = QWidget()
            self.pages.addWidget(details)
            self.logs = LogView(parent, item.request_id)
            self.pages.addWidget(self.logs)
            self.scroll, form = scroll_body(column(details, 0))
        else:
            self.scroll, form = scroll_body(root)
        names = row(gap=12)
        self.name = QLineEdit(spec.label if spec else "")
        self.name.setMaxLength(48)
        self.name.setPlaceholderText("例如  轨道检测 · 第 3 轮")
        names.addLayout(field("任务名称", self.name), 1)
        self.target = Dropdown(c)
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(8)
        self.target.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for s in self.servers:
            self.target.addItem(s.name + ("" if s.enabled else " · 已停用"), s.id)
        if server:
            self.target.setCurrentIndex(self.target.findData(server.id))
        elif item:
            self.target.addItem("原服务器已发生变更", -1)
            self.target.setCurrentIndex(self.target.count() - 1)
        else:
            self.target.setCurrentIndex(next((i for i, s in enumerate(self.servers) if s.enabled), -1))
        names.addLayout(field("服务器", self.target), 1)
        form.addLayout(names)
        if readonly:
            moment = datetime.fromtimestamp(item.created).strftime("%Y-%m-%d %H:%M")
            actual = ("  ·  已选 GPU " + format_filter(item.selected)) if item.selected else ""
            form.addWidget(note(f"{moment} 创建  ·  登录用户 {item.username}{actual}", c))
        form.addWidget(line())

        rule = row(gap=6)
        rule.addWidget(label("显卡条件", 14, 600))
        rule.addStretch()
        self.modes = QButtonGroup(self)
        fixed = not spec.count if spec else bool(indices)
        for i, text in enumerate(("任意 N 张", "指定卡号")):
            btn = button(text, self.sync_rule, "flat")
            btn.setCheckable(True)
            btn.setChecked(i == int(fixed))
            btn.setFixedWidth(87)
            if readonly:
                btn.hide()
            self.modes.addButton(btn, i)
            rule.addWidget(btn)
        form.addLayout(rule)
        self.count = QSpinBox()
        self.count.setRange(1, MAX_CARDS)
        self.count.setValue(spec.count if spec and spec.count else 1)
        self.count.setSuffix(" 张")
        self.count.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count.setFixedWidth(77)
        self.count.setAccessibleName("需要空闲的卡数")
        self.count.valueChanged.connect(self.sync_rule)
        self.cards = CardChoice(c)
        self.cards.indices.setText(format_filter(indices))
        self.cards.layout().removeWidget(self.cards.indices)
        bar = row(gap=8)
        self.step_down = button("−", self.count.stepDown)
        self.step_up = button("+", self.count.stepUp)
        for b, tip in ((self.step_down, "减少一张"), (self.step_up, "增加一张")):
            b.setFixedSize(34, 35)
            b.setStyleSheet("padding:0;font-size:18px;")
            b.setAccessibleName(tip)
            b.setAutoRepeat(True)
        for w in (self.step_down, self.count, self.step_up):
            bar.addWidget(w)
        bar.addWidget(self.cards.indices, 1)
        self.followed = button("套用关注卡", self.use_followed, "flat")
        bar.addWidget(self.followed)
        self.cards.layout().insertLayout(0, bar)
        form.addWidget(self.cards)
        self.cards.setVisible(not readonly)
        self.rule_hint = note("", c, "strong")
        form.addWidget(self.rule_hint)
        form.addWidget(line())

        self.directory = QLineEdit(spec.directory if spec else "")
        self.directory.setPlaceholderText("~/project  ·  留空使用登录用户的主目录")
        form.addLayout(field("服务器工作目录", self.directory))
        group = column(gap=6)
        tools = row()
        tools.addWidget(label("训练命令", 14, 600))
        tools.addWidget(label("Bash", 12, 500, c["dim"]))
        tools.addStretch()
        if not readonly:
            self.example = button("填入示例", self.fill_example, "flat", "tasks", c["strong"])
            self.example.setFixedHeight(26)
            self.example.setStyleSheet("font-size:12px;padding:2px 5px;")
            if spec:
                self.example.hide()
            tools.addWidget(self.example)
        group.addLayout(tools)
        self.command = QPlainTextEdit()
        self.command.setTabChangesFocus(True)
        self.command.setAccessibleName("训练命令")
        self.command.setPlainText(spec.command if spec else "")
        self.command.setStyleSheet(
            "QPlainTextEdit{font-family:Consolas,'Microsoft YaHei UI';font-size:14px;"
            "padding:9px;background:%(card)s;}" % c
        )
        self.command.setPlaceholderText("python -u train.py --epochs 100")
        self.command.setFixedHeight(137 if readonly else 126)
        group.addWidget(self.command, 1)
        if not readonly:
            self.command.textChanged.connect(lambda: self.example.setVisible(not self.command.toPlainText()))
            group.addWidget(
                note(
                    "请用前台命令。放羊负责后台运行、分配显卡并记录退出码。多卡数量可用 $FANGYANG_GPU_COUNT。",
                    c,
                )
            )
            group.addWidget(note("请勿在命令中填写密码或令牌。可在服务器环境中预先配置。", c))
        form.addLayout(group)
        if readonly:
            for control in (self.target, self.cards, self.count, self.followed, *self.modes.buttons()):
                control.setEnabled(False)
            for control in (self.name, self.directory, self.command):
                control.setReadOnly(True)
            if item.selected and item.phase != "demo":
                path = note("日志  " + item.log_path, c)
                path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                form.addWidget(path)
            if item.message:
                form.addWidget(note(item.message, c))
        form.addStretch(1)
        self.feedback = note("", c, "bad")
        self.feedback.setVisible(False)
        root.addWidget(self.feedback)
        bottom = row(gap=9)
        if readonly:
            if item.selected and item.phase != "demo":
                bottom.addWidget(
                    button("复制日志路径", lambda: self.copy_path(item.log_path), "", "copy", c["dim"])
                )
            bottom.addStretch()
            if item.phase in ("done", "failed", "demo"):
                bottom.addWidget(button("复制为新任务", self.repeat))
            bottom.addWidget(button("关闭", self.reject, "primary"))
        else:
            self.privacy = note(
                "命令仅保存在本次演示中。" if parent.mock else "本机加密保存。重启放羊后重新计时。", c
            )
            bottom.addWidget(self.privacy, 1)
            bottom.addWidget(button("取消", self.reject, "flat"))
            self.draft = button("保存草稿", lambda: self.commit(False))
            bottom.addWidget(self.draft)
            self.arm = button("加入等待", lambda: self.commit(True), "primary", "play")
            bottom.addWidget(self.arm)
        bottom.addSpacing(6)
        root.addLayout(bottom)
        self.cards.changed.connect(self.sync_rule)
        self.target.currentIndexChanged.connect(self.choose_server)
        parent.monitor.updated.connect(self.refresh_cards)
        self.choose_server()
        no_enter_submit(self)
        if not item:
            self.name.setFocus()

    def server(self):
        return next((s for s in self.servers if s.id == self.target.currentData()), None)

    def choose_server(self):
        s = self.server()
        self.followed.setVisible(bool(s and s.idle_gpus and not self.readonly))
        if not self.readonly:
            self.cards.setup(self.dashboard.data.get(s.id) if s else None)
        self.sync_rule()

    def refresh_cards(self, sid, status, error):
        if self.target.currentData() == sid and not self.readonly:
            self.cards.setup(status)

    def use_followed(self):
        s = self.server()
        if s:
            self.cards.indices.setText(format_filter(s.idle_gpus))

    def fill_example(self):
        if self.command.toPlainText():
            return
        n = self.count.value()
        if self.modes.checkedId() == 1:
            try:
                n = len(self.cards.value())
            except ValueError:
                n = 1
        self.command.setPlainText(
            'torchrun --standalone --nproc_per_node="$FANGYANG_GPU_COUNT" train.py'
            if n > 1
            else "python -u train.py --epochs 100"
        )
        self.command.setFocus()

    def sync_rule(self):
        if not hasattr(self, "rule_hint"):
            return
        s = self.server()
        fixed = self.modes.checkedId() == 1
        self.count.setVisible(not fixed)
        for b in (self.step_down, self.step_up):
            b.setVisible(not fixed and not self.readonly)
        self.cards.indices.setPlaceholderText(
            "点选卡号，或输入 0, 2-3" if fixed else "候选范围 · 留空表示所有显卡"
        )
        if not self.readonly:
            self.arm.setEnabled(bool(s and s.enabled and not self.service.error))
            self.draft.setEnabled(bool(s and not self.service.error))
        if self.readonly:
            summary = [self.item.spec.condition, self.item.threshold_text(s, self.dashboard.fleet)]
            if self.item.run_key:
                summary.append("记录器 PID " + self.item.run_key.partition("@")[0])
            if not s:
                summary.append("原服务器已变更")
            self.rule_hint.setText("   ·   ".join(part for part in summary if part))
            return
        if not s:
            self.rule_hint.setText("请选择要运行训练的服务器。")
            return
        if not s.enabled:
            self.rule_hint.setText("目标服务器已停用，当前只能保存草稿。")
            return
        minutes = minutes_for(s, self.dashboard.fleet)
        duration = f"连续空闲 {minutes} 分钟" if minutes else "空闲并复核通过"
        who = s.config.username or "SSH 用户"
        try:
            indices = self.cards.value()
        except ValueError:
            self.rule_hint.setText("请检查卡号范围，可用逗号分隔。")
            return
        n = len(indices) if fixed else self.count.value()
        if fixed and not n:
            self.rule_hint.setText("请选择至少一张卡。所有指定卡均达到空闲时长后才会启动。")
        elif indices and n > len(indices):
            self.rule_hint.setText("所需数量大于候选卡数，请增加候选卡或减少数量。")
        else:
            which = "指定的" if fixed else "候选范围内任意" if indices else "任意"
            condition = (
                f"{which} {n} 张卡均{duration}"
                if n > 1
                else (f"GPU {indices[0]} {duration}" if fixed else f"{which} 1 张卡{duration}")
            )
            self.rule_hint.setText(f"{condition}后，以 {who} 运行一次。")

    def copy_path(self, text):
        QApplication.clipboard().setText(text)
        self.feedback.setText("已复制服务器日志路径。")
        self.feedback.setStyleSheet(f"font-size:13px;color:{self.c['strong']};")
        self.feedback.show()

    def toggle_output(self):
        if self.logs is None:
            return
        if self.pages.currentWidget() == self.logs:
            self.pages.setCurrentIndex(0)
            self.output_button.setText("  查看最近输出")
        else:
            self.pages.setCurrentWidget(self.logs)
            self.output_button.setText("  返回详情")
            self.logs.load()

    def repeat(self):
        self.duplicate = True
        self.accept()

    def commit(self, arm):
        if self.readonly or self.saved:
            return
        try:
            server = self.server()
            if not server:
                raise ValueError("请选择服务器。")
            spec = TrainingSpec(
                self.name.text(),
                self.directory.text(),
                self.command.toPlainText(),
                self.cards.value(),
                0 if self.modes.checkedId() == 1 else self.count.value(),
            )
            self.saved = self.service.save(server, spec, arm=arm, editing=self.editing)
        except ValueError as exc:
            self.feedback.setText(str(exc))
            self.feedback.show()
            return
        self.accept()
