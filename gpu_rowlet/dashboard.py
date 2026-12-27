"""Dashboard widgets. Only complete and current query results count toward availability."""

from __future__ import annotations

from datetime import datetime
from dataclasses import replace
from pathlib import Path
import time

from PySide6.QtCore import Qt, QTimer, QSize, Signal, QEvent
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QMainWindow,
    QScrollArea,
    QGridLayout,
    QFrame,
    QMessageBox,
    QDialog,
    QButtonGroup,
    QSlider,
    QAbstractSpinBox,
    QSpinBox,
    QStackedWidget,
    QFileDialog,
)

from .fleet import Fleet, FleetMonitor, Server, save_fleet, load_fleet
from .idle import MAX_MINUTES, IDLE_TEST, format_filter
from .training_view import TrainingView, SetupDialog
from .training_queue import TrainingQueue
from .plan_editor import PlanEditor
from .follow import FollowDialog
from .effects import Effects
from .queue_view import QueueView
from .credentials import delete_password
from .processes import ProcessView, entries
from .puppet import icon_image
from .gallery import Gallery
from .server_editor import ServerEditor
from .startup import LoginEntry
from .theme import apply_theme, colors, native_windows, resolve_theme, title_bar
from .widgets import Landscape, GpuCard, row, column, panel, label, button, badge, icon, line, Toggle, mem
from .widgets import ServerButton, ThemeSelector


def mascot_icon():
    return QIcon(QPixmap.fromImage(icon_image()))


def area():
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return scroll


PAGES = {
    "home": ("设备总览", "grid"),
    "procs": ("全部进程", "tasks"),
    "mine": ("我的训练", "user"),
    "events": ("提醒记录", "bell"),
    "settings": ("偏好设置", "settings"),
}


class Dashboard(QMainWindow):
    notify = Signal(str, str)
    petMode = Signal()
    petState = Signal(str)
    optionsChanged = Signal()
    previewVisit = Signal()
    themeChanged = Signal(str)

    def __init__(self, fleet: Fleet, path: Path, mock: bool):
        super().__init__()
        self.fleet = fleet
        self.path = path
        self.mock = mock
        self.effects = Effects(self)
        self.login = LoginEntry.for_app(path, mock)
        self.quiet_reason = ""
        self.quiet_supported = True
        self.data, self.errors, self.sampled = {}, {}, {}
        self.events, self.unread = [], 0
        self.page, self.selected, self.filter = "home", None, "全部"
        self._job_tab = 0
        self._cols = -1
        self._detail = None
        self._deferred = False
        self.gallery = None
        self.dialog = None
        self.active_theme = resolve_theme(fleet.theme)
        self._theme_update = QTimer(self)
        self._theme_update.setSingleShot(True)
        self._theme_update.timeout.connect(self.refresh_theme)
        self._theme_poll = QTimer(self)
        self._theme_poll.setInterval(3000)
        self._theme_poll.timeout.connect(self.check_theme)
        QApplication.styleHints().colorSchemeChanged.connect(self.schedule_theme)
        if native_windows():
            QApplication.instance().focusWindowChanged.connect(self.frame_focus)
        self.track_theme()
        self.setWindowTitle("放羊   ·   GPU 监控中心" + ("   [演示]" if mock else ""))
        self.setWindowIcon(mascot_icon())
        self.setMinimumSize(810, 550)
        rect = self.screen().availableGeometry()
        self.resize(min(rect.width() - 42, 1220), min(rect.height() - 66, 771))
        self.move(rect.center() - self.rect().center())
        self.queue = TrainingQueue(fleet, path, mock, self)
        self.monitor = FleetMonitor(fleet, mock, training=self.queue)
        self.queue.alert.connect(self.alert)
        self.queue.requestSample.connect(self.monitor.refresh)
        self.monitor.updated.connect(self.receive)
        self.monitor.alert.connect(self.alert)
        self.relayout = QTimer(self)
        self.relayout.setSingleShot(True)
        self.relayout.timeout.connect(self.update_page)
        self.queue.changed.connect(self.queue_changed)
        self.build()

    def queue_changed(self):
        if self.page == "mine" and not self.relayout.isActive():
            self.relayout.start(50)

    @property
    def servers(self):
        return [s for s in self.fleet.servers if self.selected is None or s.id == self.selected]

    def build(self):
        self.relayout.stop()
        self._settings_grid = self._settings_columns = None
        self._auto_status = self._login_toggle = None
        self._notify_test = None
        self._visit_test = None
        self.sound_volume = self.sound_test = None
        self.c = c = colors(self.active_theme)
        night = self.active_theme == "dark"
        apply_theme(QApplication.instance(), self.active_theme)
        self.settings_themes = None
        canvas = QWidget()
        canvas.setObjectName("canvas")
        root = row(canvas, 0)
        sidebar = QFrame()
        sidebar.setObjectName("nav")
        sidebar.setFixedWidth(203)
        nav = column(sidebar, 4)
        nav.setContentsMargins(15, 19, 15, 16)
        brand = row()
        brand.setContentsMargins(2, 0, 0, 16)
        logo = label("")
        logo.setPixmap(self.windowIcon().pixmap(QSize(40, 40)))
        brand.addWidget(logo)
        brand.addWidget(label("放羊", 21, 700))
        brand.addStretch()
        nav.addLayout(brand)
        self.nav = {}
        for page, (title, glyph) in PAGES.items():
            active = self.page == page and not self.selected
            b = button(title, lambda key=page: self.go(key), "nav", glyph, c["strong" if active else "dim"])
            b.setCheckable(True)
            b.setChecked(active)
            self.nav[page] = b
            if page != "settings":
                nav.addWidget(b)
        nav.addSpacing(12)
        nav.addWidget(line())
        section = row()
        section.setContentsMargins(12, 8, 1, 3)
        section.addWidget(label("服务器", 13, 600, c["dim"]))
        section.addStretch()
        if self.fleet.servers:
            section.addWidget(button("", self.edit, "flat", "add", c["dim"], "添加服务器"))
        nav.addLayout(section)
        servers_area = area()
        server_box = QWidget()
        server_items = column(server_box, 3)
        self.nodes = {}
        for srv in self.fleet.servers:
            b = ServerButton(srv.name, c, lambda sid=srv.id: self.go("home", sid))
            b.setChecked(srv.id == self.selected)
            self.nodes[srv.id] = b
            server_items.addWidget(b)
        if not self.nodes:
            server_items.addWidget(label("   尚未连接", 13, 400, c["dim"]))
        server_items.addStretch()
        servers_area.setWidget(server_box)
        nav.addWidget(servers_area, 1)
        nav.addWidget(line())
        nav.addSpacing(6)
        self.quiet_badge = badge("免打扰中", c["pale"], c["strong"])
        self.pet_button = button("返回桌宠", self.petMode.emit, "nav", "pc", c["dim"])
        nav.addWidget(self.quiet_badge)
        nav.addWidget(self.pet_button)
        self.set_quiet(self.quiet_reason)
        nav.addWidget(self.nav["settings"])
        root.addWidget(sidebar)
        content = column(gap=18)
        content.setContentsMargins(26, 20, 26, 23)
        root.addLayout(content, 1)
        top = row(gap=10)
        title = self.servers[0].name if self.selected else PAGES[self.page][0]
        heading = label(title, 23, 700)
        heading.setMaximumWidth(260)
        heading.setMinimumWidth(105)
        heading.setToolTip(title)
        if self.selected:
            heading.setText(heading.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, 185))
        top.addWidget(heading)
        if self.mock:
            top.addWidget(badge("演示", c["soft"], c["warn"]))
        top.addStretch()
        self.stamp = label("", 12, 400, c["dim"])
        top.addWidget(self.stamp)
        self.refresh_btn = button("", self.refresh, "", "refresh", c["dim"], "立即刷新")
        self.refresh_btn.setVisible(self.page in ("home", "mine", "procs") and bool(self.servers))
        top.addWidget(self.refresh_btn)
        self.themes = ThemeSelector(self.fleet.theme, self.active_theme, c, self.select_theme, compact=True)
        top.addWidget(self.themes)
        if self.selected:
            target = self.servers[0]
            top.addWidget(button("", lambda: self.follow(target), "", "bell", c["strong"], "关注显卡"))
            top.addWidget(button("编辑", lambda: self.edit(target), "", "edit", c["dim"]))
            top.addWidget(button("", lambda: self.remove(target), "danger", "trash", c["bad"], "移除服务器"))
        elif self.page == "home" and self.servers:
            top.addWidget(button("添加服务器", self.edit, "primary", "add"))
        elif self.page == "events":
            top.addWidget(button("清空记录", self.clear_events))
        content.addLayout(top)
        self.body = area() if self.page not in ("mine", "procs") else None
        self.hero = None
        self.procview = None
        self.jobsview = None
        self.queueview = None
        if self.page == "mine":
            tabs = row()
            group = self.job_tabs = QButtonGroup(canvas)
            for i, title in enumerate(("GPU 进程", "任务结果", "自动训练")):
                item = button(title, lambda n=i: self.select_jobs(n), "flat")
                item.setCheckable(True)
                item.setFixedWidth(117 if i == 2 else 94)
                item.setChecked(i == self._job_tab)
                group.addButton(item, i)
                tabs.addWidget(item)
            tabs.addStretch()
            self.setup_btn = button("接入退出码", self.open_setup, "", "tasks", c["strong"])
            self.plan_btn = button("新建自动训练", self.open_plan, "primary", "add")
            tabs.addWidget(self.setup_btn)
            tabs.addWidget(self.plan_btn)
            content.addLayout(tabs)
            stack = self.job_stack = QStackedWidget()
            self.procview = ProcessView(c, show_tracking=True)
            self.jobsview = TrainingView(c)
            self.queueview = QueueView(self)
            stack.addWidget(self.procview)
            stack.addWidget(self.jobsview)
            stack.addWidget(self.queueview)
            stack.setCurrentIndex(self._job_tab)
            content.addWidget(stack, 1)
        elif self.page == "procs":
            content.addWidget(label("用户为 Linux 进程属主。启动时间按本地时区显示。", 13, 400, c["dim"]))
            self.procview = ProcessView(c)
            content.addWidget(self.procview, 1)
        elif self.page == "home":
            self.hero = Landscape(night)
            self.hero.bird.gesture.connect(self.effects.cue)
            self.hero.bird.menuRequested.connect(lambda _: self.open_gallery())
            content.addWidget(self.hero)
            controls = row()
            self.card_count = label("显卡", 17, 600)
            controls.addWidget(self.card_count)
            controls.addStretch()
            self.filters = QButtonGroup(canvas)
            for key in ("全部", "空闲", "使用中"):
                btn = button(key, lambda s=key: self.set_filter(s), "flat")
                btn.setCheckable(True)
                btn.setChecked(self.filter == key)
                btn.setFixedWidth(72)
                self.filters.addButton(btn)
                controls.addWidget(btn)
            filters = QWidget()
            filters.setLayout(controls)
            filters.setVisible(bool(self.servers))
            content.addWidget(filters)
            content.addWidget(self.body, 1)
        else:
            content.addWidget(self.body, 1)
        self.setCentralWidget(canvas)
        self.update_page()
        QTimer.singleShot(0, self, self.check_width)

    def go(self, page, server=None):
        self.page, self.selected, self.filter = page, server, "全部"
        self._job_tab = 0
        if page == "events":
            self.unread = 0
        self.build()

    def select_jobs(self, index):
        self._job_tab = index
        self.job_tabs.button(index).setChecked(True)
        self.job_stack.setCurrentIndex(index)
        self.update_page()

    def open_setup(self):
        self.present(SetupDialog(self, self.c), lambda _: None)

    def follow(self, server, index=None):
        dlg = FollowDialog(self, server, index=index)

        def finish(accepted):
            if accepted:
                if self.selected:
                    self.build()
                else:
                    self.update_page()

        self.present(dlg, finish)

    def open_plan(self, *, item=None, server=None, indices=(), readonly=False, duplicate=False):
        if self.dialog:
            return
        if not self.fleet.servers and not item:
            self.edit()
            return
        dlg = PlanEditor(
            self, item=item, server=server, indices=indices, readonly=readonly, duplicate=duplicate
        )

        def finish(accepted):
            if accepted and dlg.duplicate:
                self.open_plan(item=item, duplicate=True)
            elif accepted and dlg.saved:
                if self.page != "mine":
                    self.go("mine")
                self.select_jobs(2)
                self.queueview.reveal(dlg.saved.request_id)

        self.present(dlg, finish)

    def set_filter(self, value):
        self.filter = value
        self.update_cards(False)

    def refresh(self):
        self.monitor.refresh(self.selected)
        self.refresh_btn.setEnabled(False)
        self.stamp.setText("正在刷新…")
        QTimer.singleShot(1200, self, self.end_refresh)

    def end_refresh(self):
        self.refresh_btn.setEnabled(True)
        self.update_stamp()

    def receive(self, sid, status, error):
        if status is None:
            self.data.pop(sid, None)
            self.errors[sid] = error or "没有返回数据"
        else:
            self.errors.pop(sid, None)
            self.data[sid] = status
        self.sampled[sid] = time.monotonic()
        if not self.relayout.isActive():
            self.relayout.start(85)

    def alert(self, title, msg):
        self.events.insert(0, (datetime.now().strftime("%m-%d  %H:%M:%S"), title, msg))
        del self.events[100:]
        if self.page != "events" or not self.isVisible() or self.isMinimized():
            self.unread += 1
        self.notify.emit(title, msg)
        if self.hero and self.hero.isVisible() and not self.isMinimized() and not self.quiet_reason:
            self.hero.bird.react()
        self.relayout.start(80)

    def clear_events(self):
        self.events.clear()
        self.update_events()

    def update_stamp(self):
        last = max((self.sampled.get(s.id, 0.0) for s in self.servers), default=0.0)
        self.stamp.setVisible(self.width() > 1030 and self.page in ("home", "mine", "procs"))
        if last:
            dt = datetime.fromtimestamp(time.time() - (time.monotonic() - last))
            self.stamp.setText("更新于 " + dt.strftime("%H:%M:%S"))
        else:
            self.stamp.setText("")

    def update_page(self):
        enabled_count = sum(s.enabled for s in self.fleet.servers)
        state = (
            "error"
            if enabled_count and len(self.errors) == enabled_count
            else "idle" if any(s.any_idle for s in self.data.values()) else "watch"
        )
        self.petState.emit(state)
        # Keep sampling, notifications and the tray summary live. Rebuild
        # costly widgets only once the user can see the dashboard again.
        self._deferred = not self.isVisible() or self.isMinimized()
        if self._deferred:
            return
        self.update_stamp()
        self.nav["events"].setText("  提醒记录" + (f"    {self.unread}" if self.unread else ""))
        for s in self.fleet.servers:
            self.nodes[s.id].set_snapshot(s.enabled, self.data.get(s.id), s.id in self.errors)
        if self.queueview:
            self.setup_btn.setVisible(self._job_tab != 2)
            self.plan_btn.setVisible(self._job_tab == 2 and bool(self.queue.plans))
            self.plan_btn.setEnabled(not self.queue.error)
            total = self.queue.count
            self.job_tabs.button(2).setText("自动训练" + (f"  ·  {total}" if total else ""))
        if self.hero:
            self.hero.bird.set_state(state)
            self.update_cards()
        elif self.queueview and self._job_tab == 2:
            self.queueview.populate()
        elif self.jobsview and self._job_tab == 1:
            self.jobsview.show_data(self.servers, self.data, self.monitor)
        elif self.procview:
            self.procview.show_data(
                entries(self.servers, self.data, self.page == "mine"), self.sampled, self.warning(self.servers)
            )
        elif self.page == "events":
            self.update_events()
        elif self.page == "settings" and not self.body.widget():
            self.settings_page()
        if self._detail:
            self._detail()

    def warning(self, servers):
        issues = []
        for s in servers:
            if not s.enabled:
                continue
            item = self.data.get(s.id)
            if s.id in self.errors:
                issues.append(f"{s.name} 连接异常")
            elif item and (not item.processes_complete or item.unknown_indices):
                issues.append(f"{s.name} 数据不完整")
        return "  ·  ".join(issues)

    def check_width(self):
        if (
            not self._deferred
            and self.hero
            and self.body.viewport().width() > 1
            and self.columns() != self._cols
        ):
            self.update_cards()
        if self._settings_grid is not None:
            self.layout_settings()
        self.update_stamp()

    def showEvent(self, event):
        super().showEvent(event)
        title_bar(self, self.active_theme)
        self.check_theme()
        self.refresh_on_return()

    def refresh_on_return(self):
        if not self.isVisible() or self.isMinimized():
            return
        read = self.page == "events" and self.unread
        if read:
            self.unread = 0
        if self._deferred or read:
            self.relayout.stop()
            self.update_page()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ThemeChange and hasattr(self, "_theme_update"):
            self.schedule_theme()
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "relayout"):
            self.refresh_on_return()
        if (
            event.type() == QEvent.Type.ActivationChange
            and self.isActiveWindow()
            and getattr(self, "_login_toggle", None) is not None
        ):
            self.sync_login()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "body"):
            QTimer.singleShot(0, self, self.check_width)

    def columns(self):
        return min(5, max(1, (self.body.width() - 3) // 222))

    def replace_body(self, widget, keep=True):
        bar = self.body.verticalScrollBar()
        previous = bar.value() if keep else 0
        old = self.body.takeWidget()
        self.body.setWidget(widget)
        bar.setValue(previous)
        if old:
            old.deleteLater()

    def server_heading(self, server, status):
        c = self.c
        header = row(gap=10)
        jump = button(
            "", lambda sid=server.id: self.go("home", sid), "flat", "server", c["strong"], server.name
        )
        jump.setObjectName("serverHeading")
        jump.setFixedHeight(26)
        jump.setMinimumWidth(48)
        jump.setMaximumWidth(228)
        jump.setStyleSheet("font-size:16px;font-weight:600;padding:0 3px;min-height:20px;")
        jump.ensurePolished()
        title = jump.fontMetrics().elidedText(server.name, Qt.TextElideMode.ElideRight, 184)
        jump.setText("  " + title.replace("&", "&&"))
        jump.setToolTip(f"查看 {server.name} 的全部显卡")
        header.addWidget(jump)
        free, busy, unknown = len(status.idle_indices), len(status.busy_indices), len(status.unknown_indices)
        header.addWidget(label(f"使用中 {busy}", 13, 500, c["dim"]))
        header.addWidget(label(f"空闲 {free}", 13, 600 if free else 500, c["strong" if free else "dim"]))
        if unknown:
            header.addWidget(label(f"未知 {unknown}", 13, 500, c["warn"]))
        header.addWidget(line(), 1)
        header.addWidget(label(f"共 {len(status.gpus)} 张", 12, 500, c["dim"]))
        chosen = server.idle_gpus
        tip = "关注 GPU " + format_filter(chosen) if chosen else "当前关注全部显卡"
        watch = button(
            "",
            lambda: self.follow(server),
            "flat",
            "bell",
            c["strong" if chosen else "dim"],
            tip + " · 点击设置",
        )
        watch.setObjectName("followServer")
        watch.setFixedSize(26, 26)
        watch.setIconSize(QSize(16, 16))
        header.addWidget(watch)
        return header

    def update_cards(self, keep=True):
        c = self.c
        servers = self.servers
        statuses = [self.data[s.id] for s in servers if s.id in self.data]
        idle = sum(len(a.idle_indices) for a in statuses)
        total = sum(len(a.gpus) for a in statuses)
        online = len(statuses)
        mine = len({(s.id, p.pid) for s, _, p in entries(servers, self.data, True)})
        enabled = sum(s.enabled for s in servers)
        self.hero.kicker = "实时监控" if servers else "木木枭  /  GPU 监控助手"
        self.hero.title = (
            f"{idle} 张显卡空闲"
            if online
            else (
                "欢迎来到放羊"
                if not servers
                else (
                    "监控已暂停"
                    if not enabled
                    else (
                        "暂时无法连接"
                        if all(s.id in self.errors or not s.enabled for s in servers)
                        else "正在连接服务器"
                    )
                )
            )
        )
        self.hero.subtitle = (
            f"{online} / {enabled} 台在线      ·      共 {total} 张显卡      ·      我的进程 {mine} 个"
            if servers
            else "通过 SSH 查看多台服务器的显卡和进程"
        )
        self.hero.update()
        container = QWidget()
        outer = column(container, 15)
        count = 0
        self._cols = self.columns()
        grouped = self.selected is None
        for s in servers:
            error = self.errors.get(s.id)
            if not s.enabled and self.selected:
                error = "此服务器已停用，可在编辑窗口中启用。"
            if error:
                frm, box = panel(14, 7)
                strip = row()
                strip.addWidget(
                    label(
                        f"{s.name}  ·  " + ("查询失败" if s.enabled else "已停用"),
                        14,
                        600,
                        c["bad" if s.enabled else "dim"],
                    )
                )
                strip.addStretch()
                strip.addWidget(
                    button("检查设置", lambda target=s: self.edit(target), "flat", "edit", c["dim"])
                )
                box.addLayout(strip)
                reason = label(error[:500], 13, 400, c["dim"])
                reason.setWordWrap(True)
                reason.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                box.addWidget(reason)
                outer.addWidget(frm)
            item = self.data.get(s.id)
            if item and (not item.processes_complete or item.unknown_indices):
                outer.addWidget(
                    label(f"{s.name} 的数据不完整，未确认的显卡不会标记为空闲。", 13, 500, c["warn"])
                )
            status = item
            if status is None:
                continue
            matches = [
                g
                for g in status.gpus
                if self.filter == "全部"
                or (self.filter == "空闲" and g.index in status.idle_indices)
                or (self.filter == "使用中" and g.index in status.busy_indices)
            ]
            if not matches:
                continue
            section = column(gap=8)
            if grouped:
                section.addLayout(self.server_heading(s, status))
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 1, 1)
            grid.setSpacing(13)
            for i in range(self._cols):
                grid.setColumnStretch(i, 1)
            for position, gpu in enumerate(matches):
                card = GpuCard(
                    s,
                    gpu,
                    status,
                    c,
                    lambda checked=False, srv=s, g=gpu: self.detail(srv, g),
                    self.monitor.idle_note(s.id, gpu.uuid),
                    grouped=grouped,
                )
                grid.addWidget(card, position // self._cols, position % self._cols)
                count += 1
            section.addLayout(grid)
            outer.addLayout(section)
        self.card_count.setText(f"显卡列表  ·  {count}")
        if not servers:
            self.welcome(outer)
        elif not count and online:
            self.empty(outer, "暂无匹配的显卡", "切换筛选条件，或稍后刷新查看。")
        elif not enabled and not self.selected:
            self.empty(outer, "所有服务器已停用", "选择左侧服务器，重新启用监控。")
        outer.addStretch()
        self.replace_body(container, keep)

    def welcome(self, layout):
        frame, box = panel(25, 12)
        box.addWidget(label("连接第一台服务器", 19, 700))
        note = label(
            "准备好 Linux 服务器的 SSH 地址和账号。支持私钥或系统凭据，服务器上需要有 nvidia-smi。",
            14,
            400,
            self.c["dim"],
        )
        note.setWordWrap(True)
        box.addWidget(note)
        actions = row(gap=12)
        actions.addWidget(button("添加服务器", self.edit, "primary", "add"))
        if not self.mock:
            actions.addWidget(button("导入已有配置", self.import_config))
        actions.addStretch()
        box.addLayout(actions)
        box.addSpacing(6)
        box.addWidget(line())
        for glyph, title, copy in (
            ("chip", "多机监控", "在一个窗口查看所有显卡，按空闲状态筛选。"),
            ("user", "我的训练", "按用户名查看启动时间、运行时长和命令。"),
            ("bell", "桌面提醒", "显卡空闲或进程退出时，木木枭会提醒你。"),
        ):
            item = row(gap=12)
            mark = label("")
            mark.setPixmap(icon(glyph, self.c["strong"]).pixmap(19, 19))
            item.addWidget(mark)
            item.addWidget(label(title, 14, 600))
            item.addWidget(label(copy, 13, 400, self.c["dim"]))
            item.addStretch()
            box.addLayout(item)
        layout.addWidget(frame)

    def import_config(self):
        if self.mock or self.fleet.servers:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "导入木木枭服务器配置", "", "JSON (*.json)")
        if not filename:
            return
        try:
            incoming = load_fleet(Path(filename)).servers
            if not incoming:
                raise ValueError("没有可导入的服务器。")
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        preview = "\n".join(f"{s.config.username}@{s.config.host}:{s.config.port}" for s in incoming)
        box = QMessageBox(self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle("确认服务器")
        box.setText(f"共 {len(incoming)} 台服务器。导入后会连接已启用的主机，请核对地址。")
        box.setInformativeText(preview)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() == QMessageBox.StandardButton.Yes and self.change(servers=incoming):
            self.go("home")

    def empty(self, layout, title, subtitle):
        frame, box = panel(27, 10)
        for title, size, weight, tint in ((title, 18, 600, "ink"), (subtitle, 14, 400, "dim")):
            box.addWidget(label(title, size, weight, self.c[tint]), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(frame)

    def present(self, dlg, finished):
        # QDialog.exec() treats hiding a window as cancellation. Keep the
        # draft alive while the desktop is temporarily in quiet mode.
        self.dialog = dlg

        def done(result):
            self.dialog = None
            try:
                finished(result)
            finally:
                dlg.deleteLater()

        dlg.finished.connect(done)
        dlg.open()
        title_bar(dlg, self.active_theme)

    def detail(self, server, gpu):
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{server.name}   /   GPU {gpu.index}")
        dlg.resize(min(1028, max(740, self.screen().availableGeometry().width() - 60)), 535)
        box = column(dlg, 12)
        box.setContentsMargins(22, 22, 22, 22)
        heading = row()
        heading.addWidget(label(f"GPU {gpu.index}    {gpu.name or 'NVIDIA'}", 20, 700), 1)
        follow = button("关注设置", lambda: dlg.done(2), "", "bell", self.c["strong"])
        follow.setObjectName("followGpu")
        follow.setAutoDefault(False)
        heading.addWidget(follow)
        plan = button("空闲后训练", dlg.accept, "primary", "play")
        plan.setObjectName("queueGpu")
        plan.setEnabled(not self.queue.error)
        plan.setAutoDefault(False)
        heading.addWidget(plan)
        box.addLayout(heading)
        summary = label("", 14, 400, self.c["dim"])
        box.addWidget(summary)
        view = ProcessView(self.c)
        view.table.setColumnHidden(0, True)
        view.table.setColumnHidden(1, True)
        box.addWidget(view, 1)

        def update():
            status = self.data.get(server.id)
            current = next((g for g in status.gpus if g.uuid == gpu.uuid), None) if status else None
            util = current.utilization_gpu if current else None
            summary.setText(
                (
                    f"{server.name}     ·     利用率 {str(util)+'%' if util is not None else '—'}"
                    f"     ·     显存 {mem(current.memory_used_mb)} / {mem(current.memory_total_mb)} GiB"
                    "     ·     本地时间"
                )
                if current
                else "无法获取这张显卡的数据"
            )
            view.show_data(
                entries([server], self.data, False, (server.id, gpu.uuid)), self.sampled, self.warning([server])
            )

        def finish(accepted):
            self._detail = None
            if accepted == 2:
                self.follow(server, gpu.index)
            elif accepted:
                self.open_plan(server=server, indices=(gpu.index,))

        self._detail = update
        update()
        self.present(dlg, finish)

    def update_events(self):
        body = QWidget()
        stack = column(body, 10)
        if not self.events:
            self.empty(stack, "暂时没有新提醒", "显卡空闲、训练退出和监控中断时，会在这里留下记录。")
        else:
            stack.addWidget(label("保留本次运行最近的 100 条提醒", 13, 400, self.c["dim"]))
        for stamp, title, msg in self.events:
            pane, box = panel(16, 9)
            top = row()
            failure = "异常退出" in title or "失败" in title
            caution = "中断" in title or "未知" in msg or "重启" in title
            tint = "bad" if failure else "warn" if caution else "strong"
            top.addWidget(label(title, 15, 600, self.c[tint]))
            top.addStretch()
            top.addWidget(label(stamp, 13, 400, self.c["dim"]))
            box.addLayout(top)
            detail = label(msg)
            detail.setWordWrap(True)
            box.addWidget(detail)
            stack.addWidget(pane)
        stack.addStretch()
        self.replace_body(body)

    def open_gallery(self):
        if self.gallery is None:
            self.gallery = Gallery(self, self.active_theme)
        self.gallery.showNormal()
        self.gallery.raise_()
        self.gallery.activateWindow()

    def set_quiet(self, reason):
        self.quiet_reason = reason
        self.effects.configure(self.fleet.pet_sound, self.fleet.pet_volume, bool(reason))
        if self.gallery is not None:
            self.gallery.sync_sound()
        self.sync_test()
        label_text = reason if reason == "临时免打扰" else f"{reason} · 免打扰"
        self.quiet_badge.setText(label_text)
        self.quiet_badge.setVisible(bool(reason))
        self.quiet_badge.setToolTip(
            "桌宠已隐藏，只有显卡空闲横幅会显示。"
            if reason and self.fleet.allows_idle_notification(reason)
            else "桌宠已隐藏，提醒只保留在提醒记录里。"
        )
        self.pet_button.setText("  返回后台" if reason else "  返回桌宠")
        if self._auto_status is not None:
            text = "自动检测中" if self.fleet.auto_quiet else "已关闭"
            if not self.quiet_supported:
                text = "仅支持 Windows"
            self._auto_status.setText("免打扰中" if reason else text)
            self._auto_status.setToolTip(label_text if reason else text)
            active = bool(reason) or self.fleet.auto_quiet and self.quiet_supported
            c = self.c
            self._auto_status.setStyleSheet(
                f"background:{c['pale'] if active else c['hover']};color:{c['strong'] if active else c['dim']};"
                "font-size:12px;font-weight:600;padding:3px 9px;border-radius:7px;"
            )

    def sync_login(self, enabled=None):
        if self._login_toggle is None:
            return
        state = self.login.state() if enabled is None else self.login.change(enabled)
        self._login_toggle.setChecked(state.enabled)
        self._login_toggle.setEnabled(state.available)
        self._login_toggle.setAccessibleDescription(state.detail)
        self._login_toggle.setToolTip(state.detail)
        self._login_hint.setText(state.detail)
        problem = enabled is not None and state.enabled != enabled
        tint = self.c["bad"] if problem else self.c["dim"]
        self._login_hint.setStyleSheet(f"color:{tint};font-size:13px;")

    def sync_test(self):
        if self.sound_volume is not None:
            self.sound_volume.setEnabled(self.fleet.pet_sound)
            self.sound_test.setEnabled(self.effects.audible)
            self.sound_test.setToolTip(
                "免打扰期间暂停试听"
                if self.quiet_reason
                else (
                    "请先开启音效并调高音量"
                    if not self.fleet.pet_sound or not self.fleet.pet_volume
                    else "试听报信声" if self.effects.audible else "当前环境无法播放音效"
                )
            )
        if self._visit_test is not None:
            self._visit_test.setEnabled(not self.quiet_reason and self.fleet.idle_alerts)
            self._visit_test.setText("  试飞" if self.fleet.center_idle else "  预览气泡")
        if self._notify_test is not None:
            can_test = self.fleet.allows_idle_notification(self.quiet_reason)
            self._notify_test.setEnabled(can_test)
            self._notify_test.setToolTip(
                "免打扰期间暂停测试"
                if self.quiet_reason and not can_test
                else (
                    "发送一条模拟空闲通知，实际显示取决于 Windows 通知设置"
                    if can_test
                    else "请先开启空闲提醒和 Windows 通知"
                )
            )

    def test_notification(self):
        if self.fleet.allows_idle_notification(self.quiet_reason):
            minutes = self.fleet.idle_minutes
            duration = f"已连续空闲 {minutes} 分钟" if minutes else "已空闲"
            self.alert(IDLE_TEST, f"示例服务器 · GPU 0 {duration}")

    def layout_settings(self):
        # Two balanced cards on wide monitors, one readable column on a laptop.
        columns = 2 if self.width() >= 1080 else 1
        if columns == self._settings_columns:
            return
        self._settings_columns = columns
        grid = self._settings_grid
        for i, card in enumerate(self._settings_cards):
            grid.removeWidget(card)
            grid.addWidget(card, i // columns, i % columns)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, int(columns == 2))
        grid.setRowStretch(1, 0)

    def settings_page(self):
        c = self.c
        body = QWidget()
        outer = column(body, 16)
        if self.mock:
            outer.addWidget(label("演示模式使用模拟数据，设置只在本次运行有效。", 13, 500, c["warn"]))
        grid = self._settings_grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(16)
        outer.addLayout(grid)

        def section(title, glyph):
            card, layout = panel(20, 16)
            title_line = row(gap=9)
            mark = label("")
            mark.setPixmap(icon(glyph, c["strong"]).pixmap(20, 20))
            title_line.addWidget(mark)
            title_line.addWidget(label(title, 17, 600))
            title_line.addStretch()
            layout.addLayout(title_line)
            return card, layout, title_line

        def option(box, title, desc, on, action):
            layout = row(gap=18)
            copy = column(gap=4)
            copy.addWidget(label(title, 14, 600))
            hint = label(desc, 13, 400, c["dim"])
            hint.setWordWrap(True)
            copy.addWidget(hint)
            layout.addLayout(copy, 1)
            toggle = Toggle(on, c, action, title)
            toggle.setAccessibleDescription(desc)
            layout.addWidget(toggle)
            box.addLayout(layout)
            return toggle, hint

        desktop, box, header = section("桌面与启动", "moon")
        self._auto_status = badge("", c["pale"], c["strong"])
        header.addWidget(self._auto_status)
        self.set_quiet(self.quiet_reason)
        auto, _ = option(
            box,
            "自动免打扰",
            "全屏时隐藏桌宠。开会、演示和锁屏时暂停弹窗。",
            self.fleet.auto_quiet,
            lambda enabled: self.change(auto_quiet=enabled),
        )
        auto.setEnabled(self.quiet_supported)
        auto.setToolTip("识别腾讯会议等桌面客户端。免打扰期间继续监控，结束后不补弹。")
        self._login_toggle, self._login_hint = option(box, "开机自启动", "", False, self.sync_login)
        self.sync_login()
        centered, _ = option(
            box,
            "空闲时飞到屏幕中央",
            "关注的显卡空闲后，木木枭会飞来报信，再回到原位。",
            self.fleet.center_idle,
            lambda enabled: self.change(center_idle=enabled),
        )
        self._visit_test = button("试飞", self.previewVisit.emit, "flat", "play", c["strong"])
        box.addWidget(self._visit_test, 0, Qt.AlignmentFlag.AlignLeft)
        box.addStretch()

        idle, box, header = section("显卡空闲提醒", "chip")
        self._notify_test = button("测试通知", self.test_notification, "flat", "bell", c["strong"])
        header.addWidget(self._notify_test)
        self.sync_test()
        enabled, _ = option(
            box,
            "显卡空闲",
            "每轮只提醒一次。关闭提醒不会暂停自动训练。",
            self.fleet.idle_alerts,
            lambda val: self.change(idle_alerts=val),
        )
        timing = row(gap=6)
        timing.addWidget(label("连续空闲时长", 14, 600))
        timing.addStretch()
        duration = self.idle_duration = QSpinBox()
        duration.setRange(0, MAX_MINUTES)
        duration.setValue(self.fleet.idle_minutes)
        duration.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        duration.setKeyboardTracking(False)
        duration.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        duration.setSuffix(" 分钟")
        duration.setSpecialValueText("立即提醒")
        duration.setFixedWidth(110)
        duration.setAlignment(Qt.AlignmentFlag.AlignCenter)
        duration.setAccessibleName("连续空闲时长")
        duration.setToolTip("提醒与自动训练共用，默认 5 分钟。设为 0 立即复核，最长 7 天。服务器可单独设置。")
        duration.valueChanged.connect(lambda val: self.change(idle_minutes=val))
        minus, plus = button("−", duration.stepDown), button("+", duration.stepUp)
        for b, name in ((minus, "减少一分钟"), (plus, "增加一分钟")):
            b.setFixedSize(35, 35)
            b.setStyleSheet("padding:0;font-size:18px;")
            b.setAccessibleName(name)
            b.setAutoRepeat(True)
        for control in (minus, duration, plus):
            timing.addWidget(control)
        box.addLayout(timing)
        initial, _ = option(
            box,
            "启动时已空闲也计时",
            "关闭时，只提醒从忙碌变为空闲的显卡。",
            self.fleet.initial_idle,
            lambda val: self.change(initial_idle=val),
        )
        windows, _ = option(
            box,
            "Windows 空闲通知",
            "在 Windows 通知中心保留显卡空闲提醒。",
            self.fleet.idle_windows,
            lambda val: self.change(idle_windows=val),
        )
        fullscreen, _ = option(
            box,
            "全屏时也显示空闲横幅",
            "仅在右下角提示。开会和手动免打扰时仍静默。",
            self.fleet.fullscreen_idle,
            lambda val: self.change(fullscreen_idle=val),
        )

        def sync_fullscreen():
            fullscreen.setEnabled(enabled.isChecked() and windows.isChecked())

        enabled.toggled.connect(sync_fullscreen)
        windows.toggled.connect(sync_fullscreen)
        sync_fullscreen()
        # The same threshold applies to explicitly queued commands even
        # when desktop notification delivery is disabled.
        for control in (initial, windows, centered):
            control.setEnabled(enabled.isChecked())
            enabled.toggled.connect(control.setEnabled)
        box.addStretch()

        notifications, box, header = section("训练与连接", "tasks")
        header.addWidget(button("接入退出码", self.open_setup, "flat", "next", c["strong"]))
        for attr, title, desc in (
            ("failure_alerts", "训练任务异常", "命令启动失败、退出码非零或被信号终止时提醒。"),
            ("finish_alerts", "我的进程结束", "正常退出时提醒。未取得退出码时标为结果未知。"),
            ("connection_alerts", "监控中断", "连续两次查询失败或服务器重启时单独提醒。"),
        ):
            option(box, title, desc, getattr(self.fleet, attr), lambda val, key=attr: self.change(**{key: val}))
        note = label("「我的训练」可查看启动脚本记录的退出码。", 13, 500, c["strong"])
        note.setWordWrap(True)
        box.addWidget(note)
        box.addStretch()
        appearance, box, _ = section("外观和声音", "sun")
        self._settings_cards = (idle, notifications, desktop, appearance)
        self.layout_settings()
        theme = row()
        theme.addWidget(label("界面主题", 14, 600))
        theme.addStretch()
        self.settings_themes = ThemeSelector(self.fleet.theme, self.active_theme, c, self.select_theme)
        theme.addWidget(self.settings_themes)
        box.addLayout(theme)
        scale = row()
        scale.addWidget(label("桌宠大小", 14, 600))
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(50, 220)
        slider.setSingleStep(5)
        slider.setValue(round(self.fleet.scale * 100))
        slider.setMaximumWidth(210)
        slider.setMinimumWidth(110)
        slider.setStyleSheet(
            """
            QSlider::groove:horizontal {background:%(line)s; height:5px; border-radius:2px;}
            QSlider::sub-page:horizontal {background:%(green)s; border-radius:2px;}
            QSlider::handle:horizontal {background:%(strong)s; width:15px; margin:-5px 0; border-radius:7px;}
        """
            % c
        )
        pct = label(f"{slider.value()}%", 14, 600, c["strong"])
        pct.setFixedWidth(49)
        slider.valueChanged.connect(lambda v: pct.setText(f"{v}%"))
        save = QTimer(slider)
        save.setSingleShot(True)
        save.timeout.connect(lambda: self.change(scale=slider.value() / 100))
        slider.valueChanged.connect(lambda _: save.start(200))
        scale.addStretch()
        scale.addWidget(slider)
        scale.addWidget(pct)
        box.addLayout(scale)
        sound, _ = option(
            box,
            "木木枭音效",
            "报信和互动时播放。自然待机、全屏和会议中保持安静。",
            self.fleet.pet_sound,
            lambda val: self.change(pet_sound=val),
        )
        volume_row = row()
        self.sound_test = button("试听", lambda: self.effects.cue("report"), "flat", "play", c["strong"])
        volume_row.addWidget(self.sound_test)
        volume_row.addStretch()
        vol = self.sound_volume = QSlider(Qt.Orientation.Horizontal)
        vol.setAccessibleName("木木枭音量")
        vol.setRange(0, 100)
        vol.setValue(self.fleet.pet_volume)
        vol.setMaximumWidth(210)
        vol.setMinimumWidth(110)
        vol.setStyleSheet(slider.styleSheet())
        level = label(f"{vol.value()}%", 14, 600, c["strong"])
        level.setFixedWidth(49)
        vol.setTracking(False)
        vol.sliderMoved.connect(lambda v: level.setText(f"{v}%"))

        def update_volume(value):
            level.setText(f"{value}%")
            self.change(pet_volume=value)

        vol.valueChanged.connect(update_volume)
        volume_row.addWidget(vol)
        volume_row.addWidget(level)
        box.addLayout(volume_row)
        self.sync_test()
        pet_tools = row()
        help_text = label("轻点招手，再点会蹦跳、撒娇。长按摸头，双击打开监控。", 13, 400, c["dim"])
        help_text.setWordWrap(True)
        pet_tools.addWidget(help_text, 1)
        pet_tools.addWidget(button("动作预览", self.open_gallery, "", "play", c["strong"]))
        box.addLayout(pet_tools)
        box.addStretch()
        if self.fleet.servers:
            frm, box = panel()
            outer.addWidget(frm)
            box.addWidget(label("服务器", 17, 600))
            for s in self.fleet.servers:
                item = row()
                name = label(s.name, 14, 600)
                name.setMaximumWidth(160)
                name.setToolTip(s.name)
                item.addWidget(name)
                item.addStretch()
                minutes = s.idle_minutes
                rules = ("GPU " + format_filter(s.idle_gpus)) if s.idle_gpus else "全部显卡"
                rules += " · " + (
                    "跟随全局" if minutes is None else f"{minutes} 分钟" if minutes else "立即提醒"
                )
                sub = label(rules, 12, 400, c["dim"])
                sub.setMaximumWidth(175)
                sub.setToolTip(rules)
                sub.setText(sub.fontMetrics().elidedText(rules, Qt.TextElideMode.ElideMiddle, 170))
                item.addWidget(sub, 0)
                item.addWidget(
                    label(
                        ("每 " + str(s.config.poll_interval_seconds) + " 秒刷新") if s.enabled else "已停用",
                        13,
                        400,
                        c["dim"],
                    )
                )
                item.addWidget(button("编辑", lambda srv=s: self.edit(srv), "flat", "edit", c["dim"]))
                item.addWidget(
                    button("", lambda srv=s: self.remove(srv), "danger", "trash", c["bad"], "移除服务器")
                )
                box.addLayout(item)
        outer.addStretch()
        self.replace_body(body)

    def toggle_theme(self):
        self.select_theme("dark" if self.active_theme == "light" else "light")

    def select_theme(self, preference):
        if preference != self.fleet.theme:
            self.change(theme=preference)

    def track_theme(self):
        # Windows can change app colours independently of its taskbar. Check
        # missed native broadcasts only when this user chose automatic mode.
        self._theme_poll.stop()
        if native_windows() and self.fleet.theme == "system":
            self._theme_poll.start()

    def frame_focus(self, _window):
        active = QApplication.activeWindow()
        if isinstance(active, (QMainWindow, QDialog)):
            title_bar(active, self.active_theme)

    def schedule_theme(self, *_):
        self._theme_update.start(250)

    def check_theme(self):
        if self.active_theme != resolve_theme(self.fleet.theme):
            self.schedule_theme()

    def refresh_theme(self):
        # Resolving "system" must not save a fixed preference or reconfigure
        # the SSH sessions, timers, or queue. Finish any open editor first.
        effective = resolve_theme(self.fleet.theme)
        if effective != self.active_theme:
            if self.dialog or QApplication.activeModalWidget() or QApplication.mouseButtons():
                self._theme_update.start(600)
                return
            self.restyle(effective)
        else:
            for window in (self, self.dialog, self.gallery):
                title_bar(window, effective)

    def restyle(self, effective):
        # Keep the user's search, selected training tab, current page and
        # scroll position when Windows switches colours while work is in view.
        position = self.body.verticalScrollBar().value() if self.body else 0
        views = {}
        for name in ("procview", "jobsview", "queueview"):
            view = getattr(self, name)
            if view is None:
                continue
            scroll = view.scroll if name == "queueview" else view.table
            views[name] = (
                view.search.text(),
                view.search.hasFocus(),
                view.search.cursorPosition(),
                view.filters.checkedId() if hasattr(view, "filters") else None,
                getattr(view, "page_index", 0),
                scroll.verticalScrollBar().value(),
            )
        self.active_theme = effective
        self.build()
        title_bar(self, effective)
        if self.gallery is not None:
            self.gallery.restyle(effective)
        if position and self.body:
            bar = self.body.verticalScrollBar()
            QTimer.singleShot(0, bar, lambda: bar.setValue(position))
        for name, (query, focused, cursor, choice, page, offset) in views.items():
            view = getattr(self, name)
            if choice is not None and choice != view.filters.checkedId():
                view.filters.button(choice).click()
            view.search.setText(query)
            if page:
                view.turn(page)
            if focused:
                view.search.setFocus()
                view.search.setCursorPosition(cursor)
            if offset:
                scroll = view.scroll if name == "queueview" else view.table
                target = scroll.verticalScrollBar()
                QTimer.singleShot(0, target, lambda t=target, y=offset: t.setValue(y))
        self.themeChanged.emit(effective)

    def change(self, force=None, **kwargs):
        new = replace(self.fleet, **kwargs)
        if not self.mock:
            try:
                save_fleet(new, self.path)
            except OSError as exc:
                if self.quiet_reason and not self.isVisible():
                    self.alert("保存失败", "未能写入配置，请核对目录权限后重新保存。")
                else:
                    QMessageBox.warning(self, "保存失败", str(exc))
                self.build()
                return False
        old = {s.id: s for s in self.fleet.servers}
        keep = {
            s.id
            for s in new.servers
            if s.enabled
            and s.id in old
            and old[s.id].config == s.config
            and old[s.id].owner == s.owner
            and s.id != force
        }
        for mapping in (self.data, self.errors, self.sampled):
            for sid in list(mapping):
                if sid not in keep:
                    del mapping[sid]
        theme_changed = self.fleet.theme != new.theme
        self.fleet = new
        self.set_quiet(self.quiet_reason)
        self.monitor.reconfigure(new, force=force)
        self.optionsChanged.emit()
        if theme_changed:
            self.track_theme()
            self.restyle(resolve_theme(new.theme))
        return True

    def edit(self, server: Server | None = None):
        dlg = ServerEditor(server, self, self.mock)

        def finish(accepted):
            result = dlg.result_server
            created = dlg.created_credential
            if not accepted or not result:
                return
            servers = [result if x.id == result.id else x for x in self.fleet.servers]
            if not server:
                servers.append(result)
            if self.change(servers=servers, force=result.id if created else None):
                self.go("home", result.id)
            elif created and not self.mock:
                delete_password(*created)

        self.present(dlg, finish)

    def remove(self, server):
        answer = QMessageBox.question(self, "移除服务器", f"从监控列表移除 {server.name}？系统凭据将保留。")
        if answer == QMessageBox.StandardButton.Yes:
            if self.change(servers=[s for s in self.fleet.servers if s.id != server.id]):
                self.go("home")

    def closeEvent(self, event):
        event.ignore()
        self.petMode.emit()
