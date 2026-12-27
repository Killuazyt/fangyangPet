"""Training queue cards. Never paint a command or a connection string in the list."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from .plans import HISTORY, PHASES, gpu_names
from .widgets import badge, button, column, icon, label, panel, row, Dropdown
from .plan_editor import note


def short(text, width, size=14, weight=400, color=None):
    w = label("", size, weight, color)
    w.ensurePolished()
    w.setText(w.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width))
    w.setToolTip(text)
    w.setMinimumWidth(0)
    w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    return w


class QueueView(QWidget):
    PAGE_SIZE = 12

    def __init__(self, dashboard):
        super().__init__()
        self.dashboard = dashboard
        self.service = dashboard.queue
        self.c = c = dashboard.c
        self.live = []
        self._signature = None
        self._small = False
        self._criteria = None
        self.page_index = 0
        self.cards = {}
        outer = column(self, 12)
        tools = row(gap=6)
        self.filters = QButtonGroup(self)
        for i, s in enumerate(("全部", "待处理", "已结束")):
            b = button(s, self.populate, "flat")
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFixedWidth(68)
            self.filters.addButton(b, i)
            tools.addWidget(b)
        tools.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索任务或服务器")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(246)
        self.search.setMinimumWidth(128)
        self.search.textChanged.connect(lambda _: self.populate())
        tools.addWidget(self.search, 1)
        outer.addLayout(tools)
        details = row()
        self.summary = note("", c)
        details.addWidget(self.summary, 1)
        self.pager = QWidget()
        nav = row(self.pager, 5)
        self.previous = button("上一页", lambda: self.turn(self.page_index - 1), "flat")
        self.next_page = button("下一页", lambda: self.turn(self.page_index + 1), "flat")
        self.pages = Dropdown(c)
        self.pages.setAccessibleName("自动训练页码")
        self.pages.setToolTip("跳到指定页")
        self.pages.setFixedWidth(99)
        self.pages.activated.connect(self.turn)
        for widget in (self.previous, self.pages, self.next_page):
            nav.addWidget(widget)
        details.addWidget(self.pager)
        self.pager.hide()
        outer.addLayout(details)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)

    def showEvent(self, e):
        super().showEvent(e)
        self.populate()

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._small = self.width() < 735
        self.populate()

    def tick(self):
        now = self.service.clock()
        for token, text, progress in self.live:
            current = self.service.clocks.get(token)
            if current is None:
                continue
            state = current.progress
            text.setText(state.caption(now))
            if state.deadline is None or state.since is None:
                value = round(100 * len(state.candidates) / max(1, state.needed))
            else:
                value = min(
                    100, max(0, round(100 * (now - state.since) / max(1, state.deadline - state.since)))
                )
            progress.setValue(value)
            hint = current.detail(now)
            progress.setToolTip(hint)
            text.setToolTip(hint)
            progress.setAccessibleDescription(hint)

    def turn(self, index):
        if 0 <= index < self.pages.count():
            self.page_index = index
            self.populate()
            self.scroll.verticalScrollBar().setValue(0)

    def reveal(self, token):
        """After an explicit save, show the new task even if a filter hid it."""
        with QSignalBlocker(self.search):
            self.search.clear()
        self.filters.button(0).setChecked(True)
        self.populate(target=token)
        QTimer.singleShot(0, self, lambda: self._scroll_to(token))

    def _scroll_to(self, token):
        if token in self.cards:
            self.scroll.ensureWidgetVisible(self.cards[token], 0, 8)

    def populate(self, *, target=None):
        c = self.c
        query = self.search.text().strip().casefold()
        mode = self.filters.checkedId()
        visible = []
        for p in self.service.plans:
            if mode == 1 and p.phase in HISTORY or mode == 2 and p.phase not in HISTORY:
                continue
            if query and query not in f"{p.server_name} {p.spec.label} {p.spec.condition}".casefold():
                continue
            visible.append(p)
        visible.sort(key=lambda p: (p.phase in HISTORY, p.phase in ("draft", "paused")))
        n = len(visible)
        # Filter the entire queue, then materialize just one page. The scheduler
        # and action buttons always use stable request IDs, never row numbers.
        criteria = (mode, query)
        reset = self._criteria != criteria
        if reset:
            self._criteria = criteria
            self.page_index = 0
        if target:
            pos = next((i for i, p in enumerate(visible) if p.request_id == target), 0)
            self.page_index = pos // self.PAGE_SIZE
        pages = max(1, (n + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        if self.page_index >= pages:
            self.page_index = pages - 1
            reset = True
        first = self.page_index * self.PAGE_SIZE
        visible = visible[first : first + self.PAGE_SIZE]
        self.pager.setVisible(pages > 1)
        if self.pages.count() != pages:
            self.pages.clear()
            self.pages.addItems([f"{i + 1} / {pages}" for i in range(pages)])
        self.pages.setCurrentIndex(self.page_index)
        self.previous.setEnabled(self.page_index > 0)
        self.next_page.setEnabled(self.page_index + 1 < pages)
        counts = self.service.count
        if self.service.error:
            self.summary.setText(self.service.error)
            self.summary.setStyleSheet(f"color:{c['bad']};font-size:13px;")
        else:
            message = (
                "演示不会提交命令。" if self.dashboard.mock else "等待时请保持放羊运行，关闭窗口可回到桌宠。"
            )
            self.summary.setToolTip(message)
            suffix = "" if self._small and pages > 1 else "      " + message
            count_label = f"匹配 {n} 个任务" if query or mode else f"{n} 个任务"
            pending = f"{counts} 个等待或提交中"
            if query or mode:
                pending = "全队列 " + pending
            self.summary.setText(f"{count_label}    ·    {pending}{suffix}" if self.service.plans else "")
        self.summary.setVisible(bool(self.service.plans or self.service.error))
        for w in (*self.filters.buttons(), self.search):
            w.setVisible(bool(self.service.plans))
        signature = (
            tuple(visible),
            self._small,
            bool(self.service.plans),
            tuple(self.service.verifying(p.request_id) for p in visible),
            self.service.error,
            self.service.fleet.idle_minutes,
            tuple((s.id, s.idle_minutes, s.enabled) for s in self.service.fleet.servers),
        )
        if self._signature != signature:
            self._signature = signature
            self.live = []
            self.cards = {}
            body = QWidget()
            stack = column(body, 12)
            stack.setContentsMargins(0, 1, 3, 1)
            if not visible:
                stack.addWidget(self.empty(bool(self.service.plans)), 1)
            else:
                for p in visible:
                    self.cards[p.request_id] = self.card(p)
                    stack.addWidget(self.cards[p.request_id])
                stack.addStretch()
            bar = self.scroll.verticalScrollBar()
            before = bar.value()
            old = self.scroll.takeWidget()
            self.scroll.setWidget(body)
            bar.setValue(before)
            if old:
                old.deleteLater()
        if reset:
            self.scroll.verticalScrollBar().setValue(0)
        self.tick()
        if self.isVisible() and self.live:
            self.timer.start()
        else:
            self.timer.stop()

    def empty(self, filtered):
        c = self.c
        centered = Qt.AlignmentFlag.AlignHCenter
        frame, box = panel(23, 12)
        box.addStretch()
        mark = label("")
        mark.setPixmap(icon("chip", c["strong"]).pixmap(30, 30))
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(60, 60)
        mark.setStyleSheet(f"background:{c['pale']};border-radius:20px;")
        box.addWidget(mark, 0, centered)
        box.addWidget(
            label("没有匹配的任务" if filtered else "等显卡空下来，自动开始训练", 19, 600), 0, centered
        )
        if filtered:
            text = "切换筛选条件或清空搜索内容。"
        elif not self.service.fleet.servers:
            text = "请先添加服务器，再为训练选择显卡。"
        else:
            text = "选择指定卡号或任意几张卡。每张卡都达到空闲时长后，\n放羊会再次复核，然后只运行一次你的训练命令。"
        hint = note(text, c)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(hint)
        if not filtered and not self.service.error:
            box.addSpacing(5)
            if self.service.fleet.servers:
                box.addWidget(button("新建自动训练", self.dashboard.open_plan, "primary", "add"), 0, centered)
            else:
                box.addWidget(button("添加服务器", self.dashboard.edit, "primary", "add"), 0, centered)
        box.addStretch()
        return frame

    def card(self, p):
        c = self.c
        frame, box = panel(17, 10)
        frame.setAccessibleName(f"{p.spec.label} · {p.server_name} · {PHASES[p.phase]}")
        top = row(gap=10)
        shade, tint = (
            ("pale", "strong")
            if p.phase in ("waiting", "done", "demo")
            else (
                ("info", "blue")
                if p.phase in ("running", "sending")
                else (
                    ("blush", "bad")
                    if p.phase in ("failed", "error")
                    else ("soft", "warn") if p.phase in ("unknown", "paused") else ("hover", "dim")
                )
            )
        )
        top.addWidget(badge(PHASES[p.phase], c[shade], c[tint]))
        top.addWidget(short(p.spec.label, 180 if self._small else 350, 16, 600), 1)
        token = p.request_id
        readonly = p.phase not in ("draft", "paused", "error")
        if p.phase == "waiting":
            top.addWidget(
                button(
                    "暂停",
                    lambda: self.service.pause(token),
                    "",
                    "pause",
                    c["strong"],
                    "暂停等待，之后可以编辑或移除任务",
                )
            )
        elif p.phase in ("running", "unknown") and not self.service.mock:
            verifying = self.service.verifying(token)
            check = button("核对中" if verifying else "核对结果", lambda: self.service.verify(token))
            server = self.service.server(p.server_id)
            check.setEnabled(not verifying and p.bound_to(server) and server.enabled and not self.service.error)
            top.addWidget(check)
        if readonly:
            top.addWidget(button("详情", lambda: self.inspect_plan(token, True)))
        else:
            top.addWidget(
                button("编辑并排队", lambda: self.inspect_plan(token, False), "", "edit", c["strong"])
            )
        if p.phase not in ("waiting", "running", "sending"):
            top.addWidget(button("", lambda: self.remove_plan(token), "flat", "trash", c["dim"], "移除任务"))
        box.addLayout(top)
        summary = row()
        glyph = label("")
        glyph.setPixmap(icon("server", c["dim"]).pixmap(16, 16))
        summary.addWidget(glyph)
        which = gpu_names(p.selected) if p.selected else p.spec.condition
        server = self.service.server(p.server_id)
        detail = p.server_name + "   ·   " + which
        duration = p.threshold_text(server, self.service.fleet)
        if duration:
            detail += "   ·   " + duration
        if p.run_key:
            detail += "   ·   PID " + p.run_key.partition("@")[0]
        summary.addWidget(short(detail, 455 if self._small else 675, 13, 500, c["dim"]), 1)
        box.addLayout(summary)
        if p.phase == "waiting":
            status = row(gap=15)
            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setFixedHeight(6)
            progress.setTextVisible(False)
            progress.setStyleSheet(
                "QProgressBar{background:%(track)s;border:0;border-radius:3px;}"
                "QProgressBar::chunk{background:%(green)s;border-radius:3px;}" % c
            )
            status.addWidget(progress, 1)
            message = label("等待采样", 13, 500, c["strong"])
            status.addWidget(message)
            self.live.append((token, message, progress))
            box.addLayout(status)
        elif p.message or p.phase == "sending":
            box.addWidget(
                note(
                    p.message or "正在服务器上重新检查显卡状态…",
                    c,
                    "bad" if p.phase in ("failed", "error") else "warn" if p.phase == "unknown" else "dim",
                )
            )
        return frame

    def inspect_plan(self, token, readonly):
        p = self.service.find(token)
        if p:
            self.dashboard.open_plan(item=p, readonly=readonly)

    def remove_plan(self, token):
        p = self.service.find(token)
        if not p or p.phase in ("waiting", "sending", "running") or self.dashboard.dialog:
            return
        text = "将从本机移除此条记录，不会停止任何远端进程。"
        if p.phase == "unknown":
            text = "结果尚未确认，命令可能已在运行。移除后将停止核对并解除本地显卡预留。"
        confirm = QMessageBox(self.dashboard)
        confirm.setWindowTitle("移除自动训练")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText("移除「" + p.spec.label + "」？")
        confirm.setInformativeText(text)
        remove = confirm.addButton("移除", QMessageBox.ButtonRole.DestructiveRole)
        cancel = confirm.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)

        def finish(_):
            if confirm.clickedButton() is remove:
                self.service.remove(token)

        self.dashboard.present(confirm, finish)
