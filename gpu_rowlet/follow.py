"""Quick per-server subscription editor, independent of SSH credentials."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QButtonGroup, QDialog, QLineEdit

from .idle import MAX_MINUTES, format_filter
from .plan_editor import CardChoice, field, no_enter_submit, note, scroll_body
from .widgets import badge, button, column, label, row


class FollowDialog(QDialog):
    def __init__(self, parent, server, *, index=None):
        super().__init__(parent)
        self.dashboard = parent
        self.server = server
        self.index = index
        c = parent.c
        self.setWindowTitle("关注显卡")
        bounds = self.screen().availableGeometry()
        self.setMinimumSize(448, 350)
        self.resize(min(548, bounds.width() - 38), min(438, bounds.height() - 52))
        root = column(self, 15)
        root.setContentsMargins(22, 20, 16, 19)
        head = row()
        head.addWidget(label("关注显卡", 21, 700))
        head.addStretch()
        name = badge(server.name[:26], c["pale"], c["strong"])
        name.setToolTip(server.name)
        head.addWidget(name)
        head.addSpacing(7)
        root.addLayout(head)
        self.scroll, form = scroll_body(root)
        mode = row()
        self.modes = QButtonGroup(self)
        for i, text in enumerate(("全部显卡", "只关注所选")):
            b = button(text, self.sync, "flat")
            b.setCheckable(True)
            b.setFixedWidth(110)
            self.modes.addButton(b, i)
            b.setChecked(bool(i) == bool(server.idle_gpus))
            mode.addWidget(b)
        mode.addStretch()
        if index is not None:
            mode.addWidget(button(f"只选 GPU {index}", self.only_current))
        form.addLayout(mode)
        self.cards = CardChoice(c)
        self.cards.indices.setPlaceholderText("点选关注的显卡，或输入编号，例如 0, 2-3")
        self.cards.indices.setText(format_filter(server.idle_gpus))
        self.cards.setup(parent.data.get(server.id))
        parent.monitor.updated.connect(self.refresh_cards)
        form.addWidget(self.cards)
        self.duration = QLineEdit("" if server.idle_minutes is None else str(server.idle_minutes))
        self.duration.setValidator(QIntValidator(0, MAX_MINUTES, self.duration))
        self.duration.setClearButtonEnabled(True)
        default = parent.fleet.idle_minutes
        fallback = f"{default} 分钟" if default else "立即提醒"
        self.duration.setPlaceholderText("跟随全局 · " + fallback)
        form.addLayout(field("连续空闲时长（分钟）", self.duration))
        form.addWidget(
            note("留空跟随全局，填 0 则空闲后立即提醒。此时长也用于该服务器的自动训练，训练任务单独选卡。", c)
        )
        text = (
            "启动时已空闲的卡也会计时。" if parent.fleet.initial_idle else "当前仅在使用中的卡转为空闲后提醒。"
        )
        if not parent.fleet.idle_alerts:
            text = "全局显卡空闲提醒已关闭，可在偏好设置中开启。"
        form.addWidget(note(text, c, "strong" if parent.fleet.idle_alerts else "warn"))
        form.addStretch(1)
        self.error = note("", c, "bad")
        self.error.hide()
        root.addWidget(self.error)
        bottom = row()
        bottom.addStretch()
        bottom.addWidget(button("取消", self.reject))
        self.save_btn = button("保存关注", self.save, "primary", "bell")
        bottom.addWidget(self.save_btn)
        bottom.addSpacing(6)
        root.addLayout(bottom)
        no_enter_submit(self)
        self.sync()

    def sync(self):
        self.cards.setVisible(self.modes.checkedId() == 1)
        self.error.hide()

    def refresh_cards(self, sid, status, error):
        if sid == self.server.id:
            self.cards.setup(status)

    def only_current(self):
        self.cards.indices.setText(str(self.index))
        self.modes.button(1).setChecked(True)
        self.sync()

    def save(self):
        try:
            chosen = self.modes.checkedId() == 1
            indices = self.cards.value() if chosen else ()
            if chosen and not indices:
                raise ValueError("请至少选择一张显卡，或选择「全部显卡」。")
            duration = self.duration.text().strip()
            if duration and not duration.isdecimal():
                raise ValueError("请填写整数分钟。")
            server = replace(self.server, idle_gpus=indices, idle_minutes=int(duration) if duration else None)
            if self.server not in self.dashboard.fleet.servers:
                raise ValueError("服务器已变更，请重新打开关注设置。")
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        servers = [server if s == self.server else s for s in self.dashboard.fleet.servers]
        if self.dashboard.change(servers=servers):
            self.accept()
