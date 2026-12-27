"""Window lifecycle, tray integration and short-lived on-desktop notifications."""

from __future__ import annotations

import signal
import sys
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Qt, QEvent, QLockFile, Signal
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QSystemTrayIcon,
    QMessageBox,
    QStatusBar,
    QToolTip,
)
from .dashboard import Dashboard
from .puppet import Bird
from .quiet import QuietMonitor
from .idle import IDLE_TITLE, IDLE_TEST, IDLE_TITLES
from .idle_banner import IdleBanner
from .visit import IdleVisit
from .win_notify import IdleNotifications, in_history
from .rowlet_model import DESKTOP_SIZE
from .bubble import Bubble


def platform_probe():
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        try:
            from . import win_activity

            return win_activity
        except (AttributeError, OSError, ImportError):
            pass
    return None


class Desktop(QObject):
    toastActivated = Signal()
    toastFailed = Signal(str)

    def __init__(self, fleet, config_path, mock, *, probe=None):
        super().__init__()
        self.window = w = Dashboard(fleet, config_path, mock)
        self.quiet = QuietMonitor(self, probe if probe is not None else platform_probe())
        w.quiet_supported = self.quiet.probe is not None or QApplication.platformName() == "offscreen"
        self.quiet.changed.connect(self.quiet_changed)
        self.quiet.ready.connect(self.initial_view)
        self._running = self._booting = self._silent_start = False
        self._pet_mode = False
        self._restore_gallery = False
        self.pet = Bird(desktop=True)
        self.bubble = Bubble(self.pet)
        self.visit = IdleVisit(self, self.pet, self.bubble)
        self.bubble.dismissed.connect(self.visit.cancel)
        self.visit.finished.connect(lambda: w.effects.stop(channel="visit"))
        self.visit.arrived.connect(lambda: self.visit_sound("report"))
        self.visit.lifted.connect(lambda: self.visit_sound("lift"))
        self.pet.gesture.connect(w.effects.cue)
        self.pet.dropped.connect(self.dropped)
        w.previewVisit.connect(self.preview_visit)
        self.banner = IdleBanner(w.windowIcon())
        self.banner.opened.connect(self.open_events)
        w.themeChanged.connect(self.restyle)
        # WinRT delegates run on Windows worker threads. Cross back to Qt first.
        self.toastActivated.connect(self.open_events, Qt.ConnectionType.QueuedConnection)
        self.toastFailed.connect(self.toast_failed, Qt.ConnectionType.QueuedConnection)
        self.native_idle = None
        if not mock and sys.platform == "win32" and QApplication.platformName() == "windows":
            self.native_idle = IdleNotifications(self.toastActivated.emit, self.toastFailed.emit)
        self.last_receipt = None
        self._test_tag = None
        self.pending = []
        self._verify_since = None
        self._waiting = False
        self.delivery = QTimer(self)
        self.delivery.setSingleShot(True)
        self.delivery.timeout.connect(self.deliver)
        self.pet.installEventFilter(self)
        self.pet.menuRequested.connect(self.menu)
        self.pet.activated.connect(lambda: w.effects.stop(channel="pet"))
        self.pet.activated.connect(self.open_dashboard)
        self.pet.tapped.connect(self.summary)
        w.notify.connect(self.message)
        w.petState.connect(self.set_state)
        w.petMode.connect(self.show_pet)
        w.optionsChanged.connect(self.options)
        self.tray = QSystemTrayIcon(w.windowIcon(), self)
        self.tray.setToolTip("放羊")
        self.tray.activated.connect(self.tray_click)
        self.tray.messageClicked.connect(self.open_events)
        self.context = QMenu()
        self.context.aboutToShow.connect(self.fill_menu)
        self.tray.setContextMenu(self.context)
        if QApplication.platformName() != "offscreen":
            # Qt can add the icon once Explorer becomes available at sign-in.
            self.tray.show()
        self.options()
        desktop = self.pet.screen().availableGeometry()
        self.pet.move(desktop.right() - self.pet.width() - 30, desktop.bottom() - self.pet.height() - 16)
        self.pet.keep_visible()

    def restyle(self, theme):
        self.visit.restyle(theme)
        if self.bubble.isVisible():
            self.bubble.restyle(theme)
        if self.banner.isVisible():
            self.banner.restyle(theme)

    def start(self, pet_only, startup=False):
        self._running = self._booting = True
        self._pet_mode = pet_only or startup
        self._silent_start = startup
        self.quiet.enable(self.window.fleet.auto_quiet)
        self.window.monitor.start()
        if not self.quiet.checking:
            self.initial_view()

    def initial_view(self):
        if not self._booting or not self._running:
            return
        self._booting = False
        if not self.quiet.reason:
            if self._pet_mode:
                self.show_pet(silent=self._silent_start)
            else:
                self.window.show()

    def stop(self):
        self._running = self._booting = False
        self.quiet.stop()
        self.silence()
        if self.native_idle is not None:
            self.native_idle.close()
        self.tray.hide()
        self.window.monitor.stop()
        self.pause_dialogs()
        if self.window.gallery is not None:
            self.window.gallery.hide()
        self.window.hide()
        self.bubble.hide()
        self.pet.hide()

    def options(self):
        if self._running:
            self.quiet.enable(self.window.fleet.auto_quiet)
            if self._booting and not self.quiet.checking:
                self.initial_view()
            if not self.window.fleet.allows_idle_notification("全屏应用"):
                self.banner.dismiss()
            self.update_tray()
        w = max(0.5, min(2.2, self.window.fleet.scale))
        size = tuple(round(d * w) for d in DESKTOP_SIZE)
        if self.visit.active and (
            not self.window.fleet.idle_alerts
            or self.visit.centered != self.window.fleet.center_idle
            or self.pet.size().toTuple() != size
        ):
            self.visit.cancel()
        center = self.pet.geometry().center()
        self.pet.setFixedSize(*size)
        self.pet.move(center - self.pet.rect().center())
        self.pet.keep_visible()

    def update_tray(self):
        if self.quiet.reason:
            hint = (
                "仅显示显卡空闲横幅"
                if self.window.fleet.allows_idle_notification(self.quiet.reason)
                else "提醒仅保留记录"
            )
            self.tray.setToolTip(f"放羊 · 免打扰中 · {self.quiet.reason}\n后台监控中，{hint}")
            return
        name, info = self.brief()
        self.tray.setToolTip(("放羊 · " + name + "\n" + info)[:120])

    def set_state(self, state):
        self.pet.set_state(state)
        self.update_tray()
        if self._waiting and len(self.window.errors) + len(self.window.data) >= sum(
            s.enabled for s in self.window.fleet.servers
        ):
            self._waiting = False
            self.summary()

    def eventFilter(self, watched, event):
        if watched is self.pet and event.type() == QEvent.Type.Move and self.bubble.isVisible():
            self.bubble.anchor()
        return False

    def fill_menu(self):
        self.context.clear()
        if self.quiet.reason:
            self.context.addAction("免打扰中 · " + self.quiet.reason).setEnabled(False)
            self.context.addSeparator()
        for title, action in (
            ("监控中心", self.open_dashboard),
            ("我的训练", self.open_mine),
            ("提醒记录", self.open_events),
            ("刷新全部", lambda: self.window.monitor.refresh()),
            ("木木枭动作预览", self.window.open_gallery),
            ("返回后台" if self.quiet.reason else "返回桌宠", self.show_pet),
            ("偏好设置", self.open_settings),
        ):
            self.context.addAction(title, action)
        self.context.addSeparator()
        manual = self.context.addAction("临时免打扰", self.quiet.toggle_manual)
        manual.setCheckable(True)
        manual.setChecked(self.quiet.manual)
        self.context.addSeparator()
        # quit() first asks each window to close. The dashboard deliberately
        # redirects a window close to pet mode. Explicit Exit must bypass that.
        self.context.addAction("退出", lambda: QApplication.exit(0))

    def menu(self, pos):
        self.context.popup(pos)

    def tray_click(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_dashboard()

    def silence(self):
        self._waiting = False
        self._verify_since = None
        self.pending.clear()
        self.delivery.stop()
        self.visit.cancel()
        self.window.effects.stop()
        self.banner.dismiss()
        self.bubble.timer.stop()
        self.bubble.hide()
        QToolTip.hideText()
        bar = self.window.findChild(QStatusBar)
        if bar is not None:
            bar.clearMessage()

    @staticmethod
    def show_passively(widget):
        attr = Qt.WidgetAttribute.WA_ShowWithoutActivating
        previous = widget.testAttribute(attr)
        widget.setAttribute(attr, True)
        widget.show()
        widget.setAttribute(attr, previous)

    def pause_dialogs(self):
        dialog = self.window.dialog
        modal = QApplication.activeModalWidget()
        if modal is not None and modal is not dialog:
            # A file picker or a destructive confirmation must never be
            # accepted just because a screen share has started.
            modal.hide()
        if dialog is not None:
            if hasattr(dialog, "reveal"):
                dialog.reveal.setChecked(False)
            dialog.hide()

    def resume_dialogs(self):
        dialog = self.window.dialog
        if self.window.isVisible() and dialog is not None and not dialog.isVisible():
            self.show_passively(dialog)

    def quiet_changed(self, reason):
        self.window.set_quiet(reason)
        self.update_tray()
        if reason:
            # A transition into fullscreen can happen while unrelated events
            # are being batched. Never carry training details into this banner.
            keep = [item for item in self.pending if self.can_show(item[0])]
            self.silence()
            if keep:
                self.pending.extend(keep)
                self.delivery.start(240)
            self.context.hide()
            self.pause_dialogs()
            gallery = self.window.gallery
            if gallery is not None and gallery.isVisible():
                self._restore_gallery = True
                gallery.hide()
            self.window.hide()
            self.pet.hide()
        elif self._running and not self._booting:
            if self._pet_mode:
                self.pet.keep_visible()
                self.pet.show()
            elif not self.window.isVisible():
                self.show_passively(self.window)
            gallery = self.window.gallery
            if self._restore_gallery and gallery is not None and not gallery.isVisible():
                self.show_passively(gallery)
            self._restore_gallery = False
            self.resume_dialogs()

    def show_pet(self, *, silent=False):
        self.visit.cancel()
        self._booting = False
        self._pet_mode = True
        self.pause_dialogs()
        self.window.hide()
        if self.quiet.refresh():
            self.pet.hide()
            if self.quiet.checking:
                self._booting = self._silent_start = True
            return
        self._waiting = not silent and not self.window.data and not self.window.errors
        self.pet.keep_visible()
        self.pet.show()
        self.pet.raise_()
        if not silent:
            self.summary()

    def open_dashboard(self):
        # A deliberate tray click may inspect the dashboard even in a meeting.
        # The desktop pet, bubbles and notifications remain suppressed.
        self._booting = self._pet_mode = False
        self.visit.cancel()
        self._waiting = False
        self.banner.dismiss()
        self.bubble.hide()
        self.pet.hide()
        w = self.window
        if w.isMinimized():
            w.showNormal()
        w.show()
        w.raise_()
        w.activateWindow()
        self.resume_dialogs()

    def open_mine(self):
        self.window.go("mine")
        self.open_dashboard()

    def open_settings(self):
        self.window.go("settings")
        self.open_dashboard()

    def open_events(self):
        bar = self.window.findChild(QStatusBar)
        if bar:
            bar.clearMessage()
        self.window.go("events")
        self.open_dashboard()

    def brief(self):
        w = self.window
        if not w.fleet.servers:
            return "还没添加服务器", "双击木木枭，打开监控中心。"
        if not any(s.enabled for s in w.fleet.servers):
            return "监控已暂停", "双击木木枭可以重新启用服务器。"
        if not w.data:
            return (
                ("尚未连接", "请在监控中心检查服务器连接。")
                if w.errors
                else ("正在连接", "等待第一份显卡数据…")
            )
        count = sum(len(st.idle_indices) for st in w.data.values())
        notes = []
        for s in w.fleet.servers:
            st = w.data.get(s.id)
            if st and st.any_idle:
                notes.append(s.name + "  GPU " + "、".join(map(str, st.idle_indices)))
            if st and (st.unknown_indices or not st.processes_complete):
                notes.append(s.name + "  数据不完整")
            if s.id in w.errors:
                notes.append(s.name + "  连接异常")
        return f"{len(w.data)} 台在线  ·  {count} 张显卡空闲", "\n".join(notes[:5]) or "目前没有空闲显卡。"

    def summary(self):
        if self.visit.active:
            self.visit.cancel()
            return
        if self.pet.isVisible() and not self.quiet.refresh():
            title, info = self.brief()
            if self.window.mock:
                title = "演示   " + title
            self.bubble.display(title, info, self.window.active_theme, 4800)

    def dropped(self):
        if not self._pet_mode:
            self.pet.hide()

    def preview_visit(self):
        f = self.window.fleet
        if not self._running or self.quiet.refresh() or not f.idle_alerts:
            return
        duration = f"已连续空闲 {f.idle_minutes} 分钟" if f.idle_minutes else "已空闲"
        self.visit.announce(
            IDLE_TITLE,
            f"示例服务器 · GPU 0 {duration}",
            self.window.active_theme,
            centered=f.center_idle,
            preview=True,
        )

    def visit_sound(self, action):
        if not self.window.mock or self.visit.preview:
            self.window.effects.cue(action, channel="visit")

    def can_show(self, title):
        return not self.quiet.checking and (
            not self.quiet.reason
            or (title in IDLE_TITLES and self.window.fleet.allows_idle_notification(self.quiet.reason))
        )

    def message(self, title, note):
        if not self._running:
            return
        self.quiet.refresh()
        if not self.can_show(title):
            return  # Dashboard.alert has already logged it.
        self.pending.append((title, note))
        # A stream of messages from different hosts must not keep deferring
        # the first delivery or restarting the check for an active meeting.
        if not self.delivery.isActive():
            self._verify_since = None
            self.delivery.start(240)

    def deliver(self):
        if self._running:
            self.quiet.refresh()
        if not self._running or not self.pending or not any(self.can_show(k) for k, _ in self.pending):
            self.pending.clear()
            self._verify_since = None
            return
        # A meeting may have started inside the coalescing interval. Wait for
        # a fresh, nonblocking activity check. If the device service is stuck,
        # keep just the event log instead of exposing a stale popup.
        if self._verify_since is None:
            self._verify_since = self.quiet.request_sample()
        if (
            self._verify_since is not None
            and self.quiet.enabled
            and self.quiet.last_sample < self._verify_since
        ):
            if monotonic() - self._verify_since >= 1.5:
                self.pending.clear()
                self._verify_since = None
            else:
                self.delivery.start(40)
            return
        self._verify_since = None

        def summary(items):
            titles = list(dict.fromkeys(title for title, _ in items))
            title = titles[0] if len(titles) == 1 else f"收到 {len(items)} 条新提醒"
            if len(titles) > 1 and any(t in IDLE_TITLES for t in titles):
                title = f"{IDLE_TITLE} · 共 {len(items)} 条提醒"
            shown = items[:4]
            if any(t == IDLE_TITLE for t, _ in items) and not any(t == IDLE_TITLE for t, _ in shown):
                shown[-1] = next(i for i in items if i[0] == IDLE_TITLE)
            info = "\n".join(
                (f"{kind} · " if len(titles) > 1 and kind not in IDLE_TITLES and kind not in note else "")
                + note
                for kind, note in shown
            )
            if len(items) > 4:
                info += "\n更多内容见提醒记录"
            return ("演示   " if self.window.mock else "") + title, info

        fleet = self.window.fleet
        # Filter before building the Windows payload. An idle message may
        # share a batch with a training failure whose notification must stay.
        items = [
            item
            for item in self.pending
            if self.can_show(item[0]) and (item[0] not in IDLE_TITLES or fleet.idle_alerts)
        ]
        self.pending.clear()
        if not items:
            return

        def failed(item):
            return "异常退出" in item[0] or "启动失败" in item[0]

        # A simultaneous exit and allocation must not crowd the GPU number
        # out of the short Windows banner.
        items.sort(key=lambda i: (i[0] in IDLE_TITLES, failed(i)), reverse=True)
        warning = any(failed(item) for item in items)
        title, info = summary(items)
        has_idle = any(t == IDLE_TITLE for t, _ in items)
        if not self.quiet.reason and has_idle and not self.pet.interacting:
            self.visit.announce(
                title, info, self.window.active_theme, centered=fleet.center_idle, warning=warning
            )
        elif not self.quiet.reason and self.pet.isVisible():
            if self.visit.active and self.visit.preview:
                # Dismissing a settings preview also hides its temporary pet.
                # Deliver real events through the normal dashboard path then.
                self.visit.cancel()
            if self.visit.active:
                self.visit.append_status(title, info, self.window.active_theme, warning=warning)
            elif self.pet.isVisible():
                self.pet.react()
                self.bubble.display(title, info, self.window.active_theme, 9600, warning=warning)
        native = [item for item in items if fleet.idle_windows or item[0] not in IDLE_TITLES]
        if any(t in IDLE_TITLES for t, _ in native) and self.native_idle is not None:
            if self.send_idle(*summary(native), test=any(t == IDLE_TEST for t, _ in native)):
                return
        if native and self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            title, info = summary(native)
            icon = QSystemTrayIcon.MessageIcon.Warning if warning else QSystemTrayIcon.MessageIcon.Information
            self.tray.showMessage(title, info, icon, 8000)
        elif not self.pet.isVisible() and not self.quiet.reason:
            self.window.statusBar().showMessage(f"{title}    {info.replace(chr(10),'    ')}", 8500)

    def test_status(self, text):
        if self._running and self.window.isVisible() and self.can_show(IDLE_TEST):
            self.window.statusBar().showMessage(text, 9000)

    def toast_failed(self, tag):
        if tag == self._test_tag:
            self._test_tag = None
            self.test_status("Windows 未能投递这条通知，请检查系统的通知设置。")

    def check_test(self, tag):
        if tag != self._test_tag or not self._running:
            return
        try:
            confirmed = in_history(tag)
        except (OSError, RuntimeError, ImportError, AttributeError, TypeError):
            confirmed = False
        self.test_status(
            "已在 Windows 通知中心确认测试通知。"
            if confirmed
            else "已发送，暂未在 Windows 通知中心查到。请检查通知设置或是否已清除。"
        )

    def send_idle(self, title, note, *, test):
        fullscreen = self.quiet.reason == "全屏应用"
        self.last_receipt = None
        if test:
            self._test_tag = None
        try:
            receipt = self.native_idle.show(title, note, fullscreen)
        except (OSError, RuntimeError, ImportError, AttributeError, TypeError, ValueError):
            if test:
                self.test_status("Windows 通知接口不可用，已尝试备用提醒。")
            if fullscreen:
                self.banner.display(title, note, self.window.active_theme)
            return fullscreen
        self.last_receipt = receipt
        if not receipt.tag:
            if test:
                self.test_status("Windows 已禁用通知，请在系统设置中检查「放羊」的通知权限。")
            return True
        if receipt.corner:
            self.banner.display(title, note, self.window.active_theme)
        if test:
            self._test_tag = receipt.tag
            self.test_status("已发送测试通知，正在核对 Windows 通知中心…")
            QTimer.singleShot(1100, self, lambda: self.check_test(receipt.tag))
        return True


def run_desktop(fleet, config_path, mock=False, pet_only=False, *, startup=False):
    app = QApplication(sys.argv[:1])
    app.setApplicationName("放羊")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    if not mock:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(config_path) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(100):
            if startup:
                return 0 if lock.error() == QLockFile.LockError.LockFailedError else 1
            reason = (
                "这份配置已在运行，请从系统托盘打开监控中心。"
                if lock.error() == QLockFile.LockError.LockFailedError
                else "配置目录不可写，请将软件放在可写的目录。"
            )
            QMessageBox.information(None, "放羊", reason)
            return 1
        app.aboutToQuit.connect(lock.unlock)
    controller = Desktop(fleet, config_path, mock)
    app.setWindowIcon(controller.window.windowIcon())
    app.aboutToQuit.connect(controller.stop)
    signal.signal(signal.SIGINT, lambda *_: app.exit(0))
    controller.start(pet_only, startup=startup)
    return app.exec()
