"""Offline end-to-end lifecycle tests for the desktop controller with injected activity."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch, Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QSystemTrayIcon

from gpu_rowlet.desktop import Desktop
from gpu_rowlet.fleet import mock_fleet
from gpu_rowlet.widgets import Toggle
from gpu_rowlet.idle import IDLE_TITLE, IDLE_TEST
from gpu_rowlet.win_notify import Receipt


class Probe:
    def __init__(self):
        self.foreground = ""
        self.meeting = ""
        self.gate = Event()
        self.gate.set()
        self.calls = 0

    def screen(self):
        self.calls += 1
        return self.foreground

    def background(self):
        self.gate.wait(3)
        return self.meeting


class DesktopQuietTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "missing.json"
        self.probe = Probe()
        self.now = 0.0
        self.ctrl = None
        for fn in (
            "gpu_rowlet.fleet.SshGpuClient",
            "gpu_rowlet.startup.RunKey.write",
            "gpu_rowlet.startup.RunKey.read",
        ):
            p = patch(fn, side_effect=AssertionError("unexpected system access"))
            p.start()
            self.addCleanup(p.stop)

    def wait(self, check):
        end = monotonic() + 3
        while not check() and monotonic() < end:
            QTest.qWait(15)
        self.assertTrue(check())

    def launch(self, pet=True, login=False, auto=True, wait=True):
        self.ctrl = c = Desktop(replace(mock_fleet(), auto_quiet=auto), self.path, True, probe=self.probe)
        self.w = c.window
        self.w.resize(1190, 750)
        c.quiet._clock = lambda: self.now
        c.start(pet, startup=login)
        if wait:
            self.wait(lambda: not c.quiet.checking and len(self.w.data) == 3)
            self.w.update_page()
        return c

    def enter(self, reason="全屏应用"):
        self.probe.foreground = reason
        self.assertTrue(self.ctrl.quiet.refresh())

    def leave(self):
        self.probe.foreground = ""
        self.assertTrue(self.ctrl.quiet.refresh())
        self.now += 2.5
        self.assertFalse(self.ctrl.quiet.refresh())
        self.app.processEvents()

    def tearDown(self):
        self.probe.gate.set()
        if self.ctrl:
            c = self.ctrl
            c.stop()
            for obj in (self.w, c.pet, c.bubble, c.banner, c.context, c):
                obj.deleteLater()
            self.app.processEvents()
        self.assertFalse(self.path.exists())

    def test_quiet_stops_visible_pet_pending_popup_and_summary(self):
        c = self.launch()
        self.assertTrue(c.pet.isVisible())
        self.assertTrue(c.bubble.isVisible())
        self.w.alert("测试提醒", "第一条")
        self.assertTrue(c.delivery.isActive())
        self.enter()
        self.assertFalse(c.pending)
        for obj in (c.pet, c.bubble, self.w):
            self.assertFalse(obj.isVisible())
        self.assertFalse(c.pet.timer.isActive())
        self.assertFalse(c.bubble.timer.isActive())
        self.assertFalse(c.delivery.isActive())
        self.assertTrue(self.w.monitor._running)
        self.assertNotIn("训练主机", c.tray.toolTip())
        self.w.alert("新提醒", "第二条")
        self.assertEqual(len(self.w.events), 2)
        self.assertEqual(self.w.unread, 2)
        c.show_pet()
        self.assertFalse(c.pet.isVisible())
        self.leave()
        self.assertTrue(c.pet.isVisible())
        self.assertTrue(c.pet.timer.isActive())
        self.assertFalse(c.bubble.isVisible())
        self.assertFalse(c.pending)
        c.summary()
        self.assertTrue(c.bubble.isVisible())

    def test_last_moment_screen_change_cannot_leak_a_notification(self):
        c = self.launch()
        with patch.object(QSystemTrayIcon, "supportsMessages", return_value=True), patch.object(
            c.tray, "isVisible", return_value=True
        ), patch.object(c.tray, "showMessage") as notify:
            self.w.alert("A", "transition")
            self.probe.foreground = "全屏应用"
            c.deliver()
            notify.assert_not_called()
            self.w.alert("B", "private")
            c.deliver()
            self.leave()
            c.deliver()
            notify.assert_not_called()
            self.w.alert("C", "after")
            c.deliver()
            self.wait(lambda: not c.pending)
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[1], "after")

    def test_fullscreen_allows_only_gpu_notice_and_never_reveals_training(self):
        c = self.launch()
        c.native_idle = Mock()
        c.native_idle.show.return_value = Receipt("abc", "ALARMS_ONLY", True)
        self.w.alert("训练任务异常退出", "sensitive")
        self.w.alert(IDLE_TITLE, "测试机 · GPU 2 已连续空闲 5 分钟")
        self.enter()
        self.wait(lambda: not c.pending)
        c.native_idle.show.assert_called_once()
        title, body, full = c.native_idle.show.call_args.args
        self.assertIn("可以继续放羊了", title)
        self.assertNotIn("sensitive", body)
        self.assertTrue(full and c.banner.isVisible() and c.banner.timer.isActive())
        self.assertFalse(c.pet.isVisible() or c.bubble.isVisible())
        self.assertTrue(c.banner.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(c.banner.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(self.app.primaryScreen().availableGeometry().contains(c.banner.frameGeometry()))
        self.w.change(fullscreen_idle=False)
        self.assertFalse(c.banner.isVisible() or c.banner.timer.isActive())
        self.w.alert(IDLE_TITLE, "第二条")
        self.assertFalse(c.pending)
        self.assertEqual(len(self.w.events), 3)
        c.native_idle.show.assert_called_once()

    def test_meeting_under_fullscreen_precedes_any_idle_banner(self):
        c = self.launch()
        c.native_idle = Mock()
        self.enter()
        self.w.alert(IDLE_TITLE, "private body")
        self.probe.meeting = "腾讯会议"
        self.wait(lambda: not c.pending)
        self.assertEqual(c.quiet.reason, "腾讯会议")
        c.native_idle.show.assert_not_called()
        self.assertFalse(c.banner.isVisible())
        self.w.test_notification()
        self.assertEqual(len(self.w.events), 1)
        c.quiet.toggle_manual()
        self.w.alert(IDLE_TITLE, "manual quiet")
        self.assertFalse(c.pending)

    def test_meeting_during_flight_returns_home_without_resuming_alert(self):
        c = self.launch()
        home = c.pet.pos()
        self.w.alert(IDLE_TITLE, "A · GPU 0 已空闲")
        self.wait(lambda: c.visit.active)
        c.visit.started -= 0.52
        c.visit.advance()
        self.assertNotEqual(c.pet.pos(), home)
        self.enter("腾讯会议")
        self.assertEqual(c.pet.pos(), home)
        self.assertFalse(
            c.visit.active or c.visit.timer.isActive() or c.bubble.isVisible() or c.pet.isVisible()
        )
        self.leave()
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.visit.active or c.bubble.isVisible())

    def test_settings_visit_preview_and_original_dashboard_restored(self):
        c = self.launch(pet=False, auto=False)
        home = c.pet.pos()
        c.open_settings()
        self.assertTrue(self.w.fleet.center_idle)
        self.w._visit_test.click()
        self.assertTrue(c.visit.active and c.pet.isVisible())
        self.assertFalse(self.w.events)
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertTrue(c.bubble.isVisible())
        self.assertIn("示例服务器", c.bubble.note.text())
        self.assertIn("GPU 0", c.bubble.note.text())
        self.assertLess(
            (c.pet.geometry().center() - c.pet.screen().availableGeometry().center()).manhattanLength(), 25
        )
        c.visit.started -= c.visit.hold_seconds + 0.01
        c.visit.advance()
        self.assertEqual(c.visit.phase, "out")
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertEqual(c.pet.pos(), home)
        self.assertTrue(self.w.isVisible())
        self.assertFalse(c.visit.active or c.pet.isVisible() or c.bubble.isVisible())
        self.assertFalse(c.pet.timer.isActive())
        controls = {w.accessibleName(): w for w in self.w.body.findChildren(Toggle)}
        controls["空闲时飞到屏幕中央"].click()
        self.w._visit_test.click()
        self.assertFalse(self.w.fleet.center_idle)
        self.assertEqual(c.pet.pos(), home)
        self.assertEqual(c.visit.phase, "here")
        self.assertTrue(c.bubble.isVisible())
        controls["显卡空闲"].click()
        self.assertFalse(self.w._visit_test.isEnabled() or c.visit.active or c.pet.isVisible())

    def test_activity_interrupting_preview_does_not_leave_a_floating_bubble(self):
        c = self.launch(pet=False, auto=False)
        c.open_settings()
        self.w._visit_test.click()
        self.assertTrue(c.visit.active and c.pet.isVisible())
        self.w.alert("训练已启动", "测试机 · 示例")
        c.deliver()
        self.assertFalse(c.visit.active or c.pet.isVisible() or c.bubble.isVisible())
        self.assertTrue(self.w.isVisible())
        self.assertEqual(len(self.w.events), 1)

    def test_late_receipt_waits_for_the_return_flight_and_is_dropped_on_cancel(self):
        c = self.launch(auto=False)
        home = c.pet.pos()
        for cancel in (True, False):
            self.w.alert(IDLE_TITLE, "A · GPU 0 已空闲")
            c.deliver()
            c.visit.started -= c.visit.duration + 0.01
            c.visit.advance()
            c.visit.started -= c.visit.hold_seconds + 0.01
            c.visit.advance()
            self.assertEqual(c.visit.phase, "out")
            middle = c.pet.pos()
            self.assertNotEqual(middle, home)
            self.w.alert("训练已启动", "A · 示例")
            c.deliver()
            self.assertEqual(c.pet.pos(), middle)
            self.assertFalse(c.bubble.isVisible())
            if cancel:
                c.visit.cancel()
            else:
                c.visit.started -= c.visit.duration + 0.01
                c.visit.advance()
                self.assertIn("A · 示例", c.bubble.note.text())
            self.assertEqual(c.pet.pos(), home)
            self.assertEqual(c.bubble.isVisible(), not cancel)

    def test_multiple_hosts_merge_and_drag_takes_over_visit(self):
        c = self.launch(auto=False)
        self.w.alert(IDLE_TITLE, "A · GPU 0 已空闲")
        c.deliver()
        c.visit.started -= 0.4
        c.visit.advance()
        self.w.alert(IDLE_TITLE, "B · GPU 0 已空闲")
        c.deliver()
        c.visit.started -= c.visit.duration
        c.visit.advance()
        self.assertEqual(c.visit.phase, "here")
        self.assertEqual(c.bubble.note.text().count("GPU 0"), 2)
        current = c.pet.pos()
        c.pet.dragStarted.emit()
        self.assertEqual(c.pet.pos(), current)
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.visit.active or c.bubble.isVisible())

    def test_native_test_feedback_disabled_and_fallback(self):
        c = self.launch(pet=False, auto=False)
        c.native_idle = Mock()
        c.native_idle.show.return_value = Receipt("one", "UNRESTRICTED", False)
        with patch("gpu_rowlet.desktop.in_history", return_value=True) as history:
            self.w.test_notification()
            c.deliver()
            c.check_test("one")
            history.assert_called_once_with("one")
            self.assertIn("已在 Windows", self.w.statusBar().currentMessage())
            self.assertFalse(c.banner.isVisible())
        c.native_idle.show.return_value = Receipt("", "UNRESTRICTED", False, "DISABLED_FOR_APPLICATION")
        with patch.object(c.tray, "showMessage") as tray:
            self.w.test_notification()
            c.deliver()
            self.assertIn("已禁用", self.w.statusBar().currentMessage())
            tray.assert_not_called()
        c.toastActivated.emit()
        self.app.processEvents()
        self.assertEqual(self.w.page, "events")

    def test_idle_windows_toggle_respects_mixed_batches_and_bubble(self):
        c = self.launch(auto=False)
        with patch.object(QSystemTrayIcon, "supportsMessages", return_value=True), patch.object(
            c.tray, "isVisible", return_value=True
        ), patch.object(c.tray, "showMessage") as send:
            self.w.alert(IDLE_TITLE, "GPU 2 已连续空闲 5 分钟")
            c.deliver()
            send.assert_called_once()
            self.assertIn("GPU 2", send.call_args.args[1])
            send.reset_mock()
            self.w.alert(IDLE_TITLE, "GPU 0 已空闲")
            self.w.change(idle_windows=False)
            c.deliver()
            send.assert_not_called()
            self.assertIn("GPU 0", c.bubble.note.text())
            self.w.alert(IDLE_TITLE, "GPU 3 已空闲")
            self.w.alert("训练任务异常退出", "训练主机 · main.py 异常退出 · 退出码 5")
            c.deliver()
            send.assert_called_once()
            title, info = send.call_args.args[:2]
            self.assertEqual(send.call_args.args[2], QSystemTrayIcon.MessageIcon.Warning)
            self.assertIn("异常退出", title)
            self.assertIn("main.py", info)
            self.assertNotIn("GPU 3", info)
            self.assertIn("GPU 3", c.bubble.note.text())
            self.assertIn("main.py", c.bubble.note.text())
            self.assertEqual(len(self.w.events), 4)
            c.tray.messageClicked.emit()
            self.assertEqual(self.w.page, "events")
            self.assertEqual(self.w.unread, 0)

    def test_notify_test_button_switches_and_quiet(self):
        c = self.launch(pet=False)
        c.open_settings()
        toggles = {w.accessibleName(): w for w in self.w.body.findChildren(Toggle)}
        test = self.w._notify_test
        windows = toggles["Windows 空闲通知"]
        master = toggles["显卡空闲"]
        self.assertTrue(windows.isChecked() and test.isEnabled())
        self.assertEqual(self.w.idle_duration.value(), 5)
        with patch.object(QSystemTrayIcon, "supportsMessages", return_value=True), patch.object(
            c.tray, "isVisible", return_value=True
        ), patch.object(c.tray, "showMessage") as send:
            windows.click()
            self.assertFalse(self.w.fleet.idle_windows or test.isEnabled())
            master.click()
            self.assertFalse(windows.isEnabled())
            self.assertTrue(self.w.idle_duration.isEnabled())
            self.w.idle_duration.setValue(8)
            self.assertEqual(self.w.fleet.idle_minutes, 8)
            self.w.idle_duration.setValue(5)
            master.click()
            self.assertTrue(windows.isEnabled())
            self.assertFalse(windows.isChecked())
            windows.click()
            test.click()
            self.wait(lambda: not c.pending)
            send.assert_called_once()
            self.assertIn(IDLE_TEST, send.call_args.args[0])
            self.assertEqual(send.call_args.args[1], "示例服务器 · GPU 0 已连续空闲 5 分钟")
            send.reset_mock()
            self.enter("腾讯会议")
            self.assertFalse(test.isEnabled())
            self.w.test_notification()
            self.w.alert(IDLE_TITLE, "GPU 4 已空闲")
            self.leave()
            c.deliver()
            send.assert_not_called()
            self.assertTrue(test.isEnabled())
            self.assertEqual(len(self.w.events), 2)

    def test_meeting_starts_during_the_notification_coalescing_interval(self):
        c = self.launch()
        with patch.object(QSystemTrayIcon, "supportsMessages", return_value=True), patch.object(
            c.tray, "isVisible", return_value=True
        ), patch.object(c.tray, "showMessage") as notify:
            self.w.alert("进程结束", "不会发到桌面")
            self.probe.meeting = "腾讯会议"
            self.wait(lambda: not c.pending)
            self.assertEqual(c.quiet.reason, "腾讯会议")
            self.assertEqual(len(self.w.events), 1)
            self.assertFalse(c.pet.isVisible() or c.bubble.isVisible())
            notify.assert_not_called()

    def test_automatic_pet_mode_starts_without_dialog_bubble(self):
        c = self.launch(pet=False, login=True)
        self.assertFalse(self.w.isVisible())
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.bubble.isVisible())
        self.assertFalse(c._waiting)
        self.w.update_page()
        self.assertFalse(c.bubble.isVisible())
        c.pet.tapped.emit()
        self.assertTrue(c.bubble.isVisible())

    def test_startup_before_initial_meeting_sample_does_not_flash(self):
        self.probe.gate.clear()
        self.probe.meeting = "腾讯会议"
        c = self.launch(pet=False, login=True, wait=False)
        QTest.qWait(80)
        self.assertFalse(c.pet.isVisible() or self.w.isVisible())
        self.assertTrue(c.quiet.checking)
        self.probe.gate.set()
        self.wait(lambda: not c.quiet.checking)
        self.assertEqual(c.quiet.reason, "腾讯会议")
        self.assertFalse(c.pet.isVisible() or c.bubble.isVisible() or self.w.isVisible())
        self.probe.meeting = ""
        self.wait(lambda: not c.quiet._background)
        self.leave()
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.bubble.isVisible())

    def test_delayed_initial_device_scan_does_not_lock_out_user(self):
        self.probe.gate.clear()
        c = self.launch(pet=False, wait=False)
        self.now = 2.0
        c.quiet.refresh()
        self.assertTrue(self.w.isVisible())
        self.assertFalse(c.quiet.checking)

    def test_both_sources_hold_until_last_one_clears(self):
        self.probe.meeting = "腾讯会议"
        c = self.launch()
        self.enter()
        self.probe.foreground = ""
        self.now += 12
        self.assertTrue(c.quiet.refresh())
        self.assertEqual(c.quiet.reason, "腾讯会议")
        self.assertFalse(c.pet.isVisible())
        self.assertTrue(self.w.change(auto_quiet=False))
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.quiet.timer.isActive())
        self.assertFalse(c.bubble.isVisible())

    def test_polling_and_history_continue_no_old_alerts_on_resume(self):
        c = self.launch()
        self.w.change(idle_minutes=0)
        self.enter("腾讯会议")
        with patch.object(self.w, "update_cards") as cards:
            for _ in range(3):
                last = self.w.sampled["demo-1"]
                self.w.monitor.refresh("demo-1")
                self.wait(lambda: self.w.sampled["demo-1"] > last)
            self.w.update_page()
            cards.assert_not_called()
        self.assertEqual(len(self.w.events), 2)
        self.assertFalse(c.pending)
        self.assertFalse(c.delivery.isActive())
        self.assertFalse(c.pet.isVisible())
        c.open_events()
        self.assertTrue(self.w.isVisible())
        self.assertEqual(self.w.unread, 0)
        self.assertEqual(self.w.page, "events")
        self.assertTrue(self.w.quiet_badge.isVisible())
        self.assertIn("返回后台", self.w.pet_button.text())
        self.w.close()
        self.assertFalse(c.pet.isVisible())
        self.leave()
        self.assertTrue(c.pet.isVisible())
        self.assertFalse(c.bubble.isVisible())

    def test_dashboard_gallery_restored_without_activating_an_unrequested_pet(self):
        c = self.launch(pet=False)
        self.w.go("mine")
        self.w.procview.search.setText("18421")
        self.w.open_gallery()
        gallery = self.w.gallery
        self.enter()
        self.assertFalse(self.w.isVisible())
        self.assertFalse(gallery.isVisible())
        self.assertFalse(gallery.bird.timer.isActive())
        self.leave()
        self.assertTrue(self.w.isVisible())
        self.assertTrue(gallery.isVisible())
        self.assertFalse(c.pet.isVisible())
        self.assertEqual(self.w.page, "mine")
        self.assertEqual(self.w.procview.search.text(), "18421")

    def test_edit_draft_survives_and_revealed_password_is_masked(self):
        c = self.launch(pet=False)
        self.w.edit(self.w.fleet.servers[0])
        dialog = self.w.dialog
        dialog.name.setText("未保存")
        dialog.password.setText("test-only")
        dialog.reveal.setChecked(True)
        self.assertEqual(dialog.password.echoMode(), QLineEdit.EchoMode.Normal)
        self.enter("腾讯会议")
        self.assertFalse(dialog.isVisible())
        self.assertFalse(self.w.isVisible())
        self.assertEqual(dialog.password.echoMode(), QLineEdit.EchoMode.Password)
        self.leave()
        self.assertIs(self.w.dialog, dialog)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.name.text(), "未保存")
        self.assertEqual(dialog.password.text(), "test-only")
        dialog.reject()
        self.assertIsNone(self.w.dialog)
        self.assertFalse(c.pet.isVisible())

    def test_controls_disable_restart_and_do_not_expose_mock_registration(self):
        c = self.launch(pet=False)
        self.w.go("settings")
        toggles = {w.accessibleName(): w for w in self.w.body.findChildren(Toggle)}
        auto, login = toggles["自动免打扰"], toggles["开机自启动"]
        self.assertTrue(auto.isChecked())
        self.assertFalse(login.isEnabled())
        auto.click()
        self.assertFalse(self.w.fleet.auto_quiet)
        self.assertFalse(c.quiet.timer.isActive())
        self.probe.foreground = "全屏应用"
        old = self.probe.calls
        self.assertFalse(c.quiet.refresh())
        self.assertEqual(self.probe.calls, old)
        auto.click()
        self.assertTrue(self.w.fleet.auto_quiet)
        self.assertFalse(self.w.isVisible())
        c.open_settings()
        self.assertTrue(self.w.isVisible())
        self.assertIn("免打扰", self.w._auto_status.text())

    def test_closing_settings_while_scan_pending_does_not_orphan_pet(self):
        c = self.launch(pet=False, auto=False)
        self.probe.gate.clear()
        self.w.change(auto_quiet=True)
        self.w.close()
        self.assertFalse(c.pet.isVisible())
        self.probe.gate.set()
        self.wait(lambda: c.pet.isVisible())
        self.assertFalse(c.bubble.isVisible())

    def test_manual_quiet_works_even_when_auto_off_and_exits_from_tray(self):
        c = self.launch(auto=False)
        for expected in (True, False):
            c.fill_menu()
            action = next(a for a in c.context.actions() if a.text() == "临时免打扰")
            self.assertNotEqual(action.isChecked(), expected)
            action.trigger()
            self.assertEqual(c.quiet.manual, expected)
            self.assertEqual(c.pet.isVisible(), not expected)
            self.assertFalse(self.w.fleet.auto_quiet)
            self.assertFalse(c.bubble.isVisible())
        self.assertFalse(c.quiet.timer.isActive())

    def test_saving_editor_can_finish_while_hidden_without_reopening(self):
        self.launch(pet=False)
        self.w.edit(self.w.fleet.servers[0])
        dialog = self.w.dialog
        dialog.name.setText("已更新")
        dialog.accept()
        self.enter()
        self.wait(lambda: self.w.dialog is None)
        self.assertFalse(self.w.isVisible())
        self.assertEqual(self.w.fleet.servers[0].name, "已更新")
        self.leave()
        self.assertIsNone(self.w.dialog)
        self.assertTrue(self.w.isVisible())

    def test_stop_shuts_down_timers_and_does_not_restore(self):
        c = self.launch()
        self.enter()
        c.stop()
        self.assertFalse(c.quiet.timer.isActive())
        self.assertFalse(self.w.monitor._running)
        self.assertFalse(c.pet.isVisible() or self.w.isVisible())
        self.assertFalse(c.delivery.isActive())
