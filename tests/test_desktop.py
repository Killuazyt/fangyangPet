"""Exercise the real widgets, polling scheduler and controller without leaving a window open."""

from __future__ import annotations
import os
import tempfile
import time
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QDialog, QPushButton
from PySide6.QtTest import QTest

from gpu_rowlet.desktop import Desktop
from gpu_rowlet.dashboard import Dashboard
from gpu_rowlet.fleet import Fleet, mock_fleet
from gpu_rowlet.gpu import evaluate_status
from gpu_rowlet.plans import TrainingSpec
from gpu_rowlet.queue_view import QueueView
from gpu_rowlet.processes import ProcessView, duration
from gpu_rowlet.puppet import icon_image, draw_bird
from gpu_rowlet.rowlet_model import DESKTOP_SIZE
from gpu_rowlet.widgets import GpuCard
from gpu_rowlet.launcher import PREFIX, installer


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")

    def settle(self, predicate):
        end = time.monotonic() + 3
        while not predicate() and time.monotonic() < end:
            QTest.qWait(15)
        self.assertTrue(predicate())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "config.json"
        self.config.write_text("sentinel", encoding="utf-8")
        self.patches = []
        for path in (
            "gpu_rowlet.fleet.SshGpuClient",
            "gpu_rowlet.dashboard.save_fleet",
            "gpu_rowlet.server_editor.get_password",
            "gpu_rowlet.server_editor.set_password",
        ):
            p = patch(path, side_effect=AssertionError("real resource in demo"))
            self.patches.append(p.start())
            self.addCleanup(p.stop)
        self.x = Desktop(mock_fleet(), self.config, True)
        self.w = self.x.window
        self.w.resize(1150, 745)
        self.x.start(False)
        self.settle(lambda: self.w.hero.title == "3 张显卡空闲")

    def tearDown(self):
        self.x.stop()
        self.w.deleteLater()
        self.x.pet.deleteLater()
        self.x.bubble.deleteLater()
        self.x.banner.deleteLater()
        self.x.context.deleteLater()
        self.x.deleteLater()
        self.app.processEvents()
        for p in self.patches:
            p.assert_not_called()
        self.assertEqual(self.config.read_text(), "sentinel")

    def test_hidden_cards_refresh_on_return_while_pet_and_events_stay_live(self):
        x, w = self.x, self.w
        original = w.body.widget()
        x.show_pet(silent=True)
        for server in w.fleet.servers:
            w.receive(server.id, None, "mock offline")
        w.update_page()
        self.assertTrue(w._deferred)
        self.assertEqual(x.pet._state, "error")
        self.assertIs(w.body.widget(), original)
        self.assertEqual(len(w.errors), 3)
        self.assertIn("尚未连接", x.tray.toolTip())
        x.open_dashboard()
        self.assertFalse(w._deferred)
        self.assertIsNot(w.body.widget(), original)
        self.assertEqual(w.hero.title, "暂时无法连接")
        self.assertTrue(all(node.count.text() == "离线" for node in w.nodes.values()))
        x.open_events()
        x.show_pet(silent=True)
        w.alert("测试提醒", "仍在后台记录")
        self.assertEqual(w.unread, 1)
        x.open_dashboard()
        self.assertEqual(w.unread, 0)
        self.assertEqual(w.events[0][2], "仍在后台记录")

    def test_minimized_overview_only_updates_widgets_on_restore(self):
        w = self.w
        original = w.body.widget()
        w.showMinimized()
        self.app.processEvents()
        w.receive("demo-2", None, "offline")
        w.update_page()
        self.assertTrue(w._deferred)
        self.assertIs(w.body.widget(), original)
        w.showNormal()
        self.app.processEvents()
        self.assertFalse(w._deferred)
        self.assertEqual(len(w.body.widget().findChildren(GpuCard)), 6)
        self.assertEqual(w.nodes["demo-2"].count.text(), "离线")

    def test_filter_and_server_views(self):
        w = self.w
        for choice, count in (("全部", 8), ("空闲", 3), ("使用中", 5)):
            next(b for b in w.filters.buttons() if b.text() == choice).click()
            self.assertEqual(len(w.body.widget().findChildren(GpuCard)), count)
        w.nodes["demo-2"].click()
        self.assertEqual(len(w.body.widget().findChildren(GpuCard)), 2)
        w.receive("demo-2", None, "SSH error")
        w.update_page()
        self.assertEqual(w.hero.title, "暂时无法连接")
        self.assertNotIn("demo-2", w.data)
        w.go("home")
        self.assertEqual(len(w.body.widget().findChildren(GpuCard)), 6)

    def test_grouped_cards_and_per_host_sidebar_occupancy(self):
        w = self.w
        a, b, d = w.fleet.servers

        def headings():
            return w.body.widget().findChildren(QPushButton, "serverHeading")

        self.assertEqual([h.accessibleName() for h in headings()], [s.name for s in (a, b, d)])
        self.assertEqual([w.nodes[s.id].count.text() for s in (a, b, d)], ["2/4", "1/2", "2/2"])
        self.app.processEvents()
        cards = w.body.widget().findChildren(GpuCard)
        self.assertEqual([g.name for g in cards if g.g.index == 0], [a.name, b.name, d.name])
        for h, s in zip(headings(), (a, b, d)):
            own = [g for g in cards if g.name == s.name]
            self.assertGreater(min(g.y() for g in own), h.y())
            self.assertEqual(own[0].x(), cards[0].x())
        w.set_filter("空闲")
        self.assertEqual([h.accessibleName() for h in headings()], [a.name, b.name])
        # Filtering changes the visible cards, never the usage denominator.
        self.assertEqual(w.nodes[b.id].count.text(), "1/2")
        headings()[1].click()
        self.assertEqual(w.selected, b.id)
        self.assertFalse(headings())
        self.assertEqual(len(w.body.widget().findChildren(GpuCard)), 2)
        w.go("home")
        samples = [replace(g, utilization_gpu=0, memory_used_mb=0) for g in w.data[a.id].gpus]
        for reading, expect in (
            (evaluate_status(samples, [], 5, 512), "0/4"),
            (evaluate_status([replace(g, utilization_gpu=83) for g in samples], [], 5, 512), "4/4"),
            (evaluate_status(samples, [], 5, 512, processes_complete=False), "?/4"),
            (None, "离线"),
        ):
            w.receive(a.id, reading, "" if reading else "no data")
            w.update_page()
            self.assertEqual(w.nodes[a.id].count.text(), expect)
        w.nodes[a.id].set_snapshot(False, None)
        self.assertEqual(w.nodes[a.id].count.text(), "停用")

    def test_my_tasks_search_and_command(self):
        self.w.go("mine")
        t = self.w.procview
        self.assertEqual(t.table.rowCount(), 3)
        self.assertEqual(t.tracking.text(), "已接入退出码")
        t.table.selectRow(1)
        self.assertEqual(t.tracking.text(), "仅跟踪进程")
        t.search.setText("18421")
        self.assertEqual(t.table.rowCount(), 1)
        self.assertIn("train.py", t.detail.toPlainText())
        self.assertRegex(t.table.item(0, 6).text(), r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
        self.assertEqual(t.table.item(0, 2).text(), "zyt")
        self.assertEqual(duration(90001), "25:00:01")
        t.search.setText("chen")
        self.assertEqual(t.table.rowCount(), 0)
        self.assertFalse(t.copy.isEnabled())
        self.w.go("procs")
        self.assertEqual(self.w.procview.table.rowCount(), 5)
        self.w.resize(830, 600)
        self.app.processEvents()
        self.assertFalse(self.w.procview.table.isColumnHidden(6))
        self.assertFalse(self.w.procview.table.isColumnHidden(2))

    def test_alert_delivery_and_close_to_pet(self):
        self.w.change(idle_minutes=0)
        self.w.close()
        self.assertTrue(self.x.pet.isVisible())
        self.assertTrue(self.x.pet.timer.isActive())
        for _ in range(3):
            previous = self.w.sampled["demo-1"]
            self.w.monitor.refresh("demo-1")
            self.settle(lambda: self.w.sampled["demo-1"] > previous)
        self.settle(lambda: "PID 27583" in self.x.bubble.note.text())
        self.assertIn("GPU 2", self.x.bubble.note.text())
        self.assertEqual(len(self.w.events), 2)
        self.x.pet.activated.emit()
        self.assertFalse(self.x.pet.timer.isActive())
        self.x.open_events()
        self.assertEqual(self.w.unread, 0)

    def test_watch_single_card_without_touching_ssh_and_return_to_all(self):
        w = self.w
        s = w.fleet.servers[0]
        source = w.monitor._sources[s.id]
        w.nodes[s.id].click()
        w.body.widget().findChildren(GpuCard)[2].click()
        w.dialog.findChild(QPushButton, "followGpu").click()
        dlg = w.dialog
        dlg.modes.button(1).click()
        dlg.save_btn.click()
        self.assertIs(w.dialog, dlg)
        self.assertIn("至少", dlg.error.text())
        dlg.only_current()
        dlg.cards.chips[0].click()
        self.assertEqual(dlg.cards.value(), (0, 2))
        dlg.duration.setText("7")
        dlg.save_btn.click()
        self.assertIsNone(w.dialog)
        self.assertIs(w.monitor._sources[s.id], source)
        self.assertEqual(w.fleet.servers[0].idle_gpus, (0, 2))
        self.assertEqual(w.fleet.servers[0].idle_minutes, 7)
        self.assertEqual([g.g.index for g in w.body.widget().findChildren(GpuCard) if g.followed], [0, 2])
        w.go("home")
        w.body.widget().findChildren(QPushButton, "followServer")[0].click()
        self.assertEqual(w.dialog.cards.value(), (0, 2))
        w.dialog.modes.button(0).click()
        w.dialog.duration.clear()
        w.dialog.save_btn.click()
        self.assertEqual(w.fleet.servers[0], s)

    def create_plans(self, count, arm=False):
        w = self.w
        server = w.fleet.servers[0]
        return [
            w.queue.save(
                server,
                TrainingSpec(f"实验 {i:03d}", "~", f"python train.py --trial {i}", (0,), 0),
                arm=arm,
            )
            for i in range(count)
        ]

    def test_queue_search_includes_other_pages_and_removal_clamps_page(self):
        w = self.w
        page = QueueView.PAGE_SIZE
        records = self.create_plans(2 * page + 1)
        w.go("mine")
        w.select_jobs(2)
        v = w.queueview
        self.settle(v.pager.isVisible)
        self.assertEqual(v.pages.count(), 3)
        self.assertFalse(v.previous.isEnabled())
        self.assertEqual(list(v.cards), [p.request_id for p in records[:page]])
        v.next_page.click()
        self.assertEqual(v.page_index, 1)
        v.search.setText(records[-1].spec.label)
        self.assertEqual(list(v.cards), [records[-1].request_id])
        self.assertFalse(v.pager.isVisible())
        v.search.clear()
        self.assertEqual(v.page_index, 0)
        v.pages.activated.emit(2)
        self.assertEqual(list(v.cards), [records[-1].request_id])
        self.assertFalse(v.next_page.isEnabled())
        self.assertTrue(w.queue.remove(records[-1].request_id))
        self.settle(lambda: v.page_index == 1)
        self.assertEqual(list(v.cards), [p.request_id for p in records[page:-1]])
        v.previous.click()
        self.assertEqual(v.scroll.verticalScrollBar().value(), 0)
        self.assertEqual(w.queue.count, 0)

    def test_queue_save_reveals_new_draft_beyond_first_page(self):
        w = self.w
        self.create_plans(2 * QueueView.PAGE_SIZE - 1)
        w.resize(810, 550)
        w.go("mine")
        w.select_jobs(2)
        v = w.queueview
        v.filters.button(2).click()
        v.search.setText("无结果")
        self.assertFalse(v.cards)
        w.open_plan(server=w.fleet.servers[0], indices=(0,))
        w.dialog.name.setText("新草稿")
        w.dialog.command.setPlainText("python train.py")
        w.dialog.draft.click()
        p = w.queue.plans[-1]
        self.assertEqual(p.phase, "draft")
        self.assertEqual((v.search.text(), v.filters.checkedId(), v.page_index), ("", 0, 1))
        self.assertIn(p.request_id, v.cards)

        def saved_card_visible():
            card = v.cards[p.request_id]
            return card.visibleRegion().boundingRect().height() == card.height()

        self.settle(saved_card_visible)
        self.assertGreater(v.scroll.verticalScrollBar().value(), 0)
        self.assertEqual(w.queue.count, 0)

    def test_queue_paging_keeps_hidden_waiters_and_actions_bound_to_correct_ids(self):
        w = self.w
        page = QueueView.PAGE_SIZE
        records = self.create_plans(page + 1, arm=True)
        w.go("mine")
        w.select_jobs(2)
        v = w.queueview
        self.assertEqual(len(v.live), page)
        v.next_page.click()
        last = records[-1].request_id
        self.assertEqual([token for token, *_ in v.live], [last])
        self.assertEqual(set(w.queue.clocks), {p.request_id for p in records})
        next(b for b in v.cards[last].findChildren(QPushButton) if b.text().strip() == "暂停").click()
        self.settle(lambda: not v.live)
        self.assertFalse(v.timer.isActive())
        self.assertEqual(w.queue.find(last).phase, "paused")
        self.assertEqual(set(w.queue.clocks), {p.request_id for p in records[:-1]})
        v.previous.click()
        self.assertTrue(v.timer.isActive())
        self.assertEqual(len(v.live), page)
        self.assertEqual(w.queue.count, page)

    def test_queue_from_gpu_detail_preselects_actual_host_and_card(self):
        w = self.w
        w.body.widget().findChildren(GpuCard)[4].click()
        w.dialog.findChild(QPushButton, "queueGpu").click()
        d = w.dialog
        self.assertEqual(d.target.currentData(), "demo-2")
        self.assertEqual(d.cards.value(), (0,))
        self.assertEqual(d.modes.checkedId(), 1)
        d.name.setText("测试")
        d.command.setPlainText("python train.py")
        d.directory.setFocus()
        QTest.keyClick(d.directory, Qt.Key.Key_Return)
        self.assertIs(w.dialog, d)
        self.assertFalse(w.queue.plans)
        d.draft.click()
        self.assertFalse(w.dialog)
        self.assertEqual((w.page, w.job_tabs.checkedId(), w.job_stack.currentIndex()), ("mine", 2, 2))
        (p,) = w.queue.plans
        self.assertEqual((p.phase, p.server_id, p.spec.indices, p.spec.count), ("draft", "demo-2", (0,), 0))
        w.toggle_theme()
        self.assertEqual(w.job_tabs.checkedId(), 2)
        w.queueview.inspect_plan(p.request_id, False)
        d = w.dialog
        d.modes.button(0).click()
        d.step_up.click()
        d.arm.click()
        self.assertIn("候选", d.feedback.text())
        d.cards.chips[1].click()
        d.arm.click()
        (p,) = w.queue.plans
        self.assertEqual((p.phase, p.spec.indices, p.spec.count), ("waiting", (0, 1), 2))
        self.assertTrue(w.queue.pause(p.request_id))
        self.assertEqual(w.queue.plans[0].phase, "paused")
        self.assertTrue(w.queue.remove(p.request_id))
        self.assertFalse(w.queue.plans)

    def test_demo_training_cannot_reach_remote_even_if_due_and_auto_run(self):
        w = self.w
        w.change(idle_minutes=0)
        w.go("mine")
        w.job_tabs.button(2).click()
        w.open_plan()
        d = w.dialog
        d.name.setText("模拟训练")
        d.fill_example()
        self.assertIn("python", d.command.toPlainText())
        with patch.object(w.queue, "transport", side_effect=AssertionError("SSH in mock mode")) as ssh:
            d.arm.click()
            self.settle(lambda: w.queue.plans[0].phase == "demo")
            self.assertEqual(w.queue.plans[0].selected, (1,))
            self.assertIn("未执行命令", w.events[0][2])
            self.assertEqual(w.queue.store.load(), [])
            ssh.assert_not_called()
        w.queueview.inspect_plan(w.queue.plans[0].request_id, True)
        self.assertTrue(w.dialog.command.isReadOnly())
        w.dialog.repeat()
        self.assertEqual(w.dialog.name.text(), "模拟训练")
        w.dialog.reject()
        self.assertEqual(len(w.queue.plans), 1)

    def test_job_results_filter_copy_and_restore_across_theme(self):
        self.w.go("mine")
        self.w.job_tabs.button(1).click()
        jobs = self.w.jobsview
        self.assertEqual(jobs.table.rowCount(), 5)
        jobs.filters.button(1).click()
        self.assertEqual(jobs.table.rowCount(), 2)
        jobs.search.setText("SIGTERM")
        self.assertEqual(jobs.table.rowCount(), 1)
        self.assertIn("信号", jobs.table.item(0, 3).text())
        jobs.search.clear()
        jobs.filters.button(2).click()
        self.assertEqual(jobs.table.rowCount(), 1)
        self.w.toggle_theme()
        self.assertEqual(self.w.job_stack.currentIndex(), 1)
        self.assertEqual(self.w.jobsview.filters.checkedId(), 2)
        self.assertEqual(self.w.jobsview.table.rowCount(), 1)
        self.w.jobsview.filters.button(0).click()
        self.assertEqual(self.w.jobsview.table.rowCount(), 5)
        self.w.open_setup()
        dlg = self.w.dialog
        with patch.object(QApplication, "clipboard") as clipboard:
            dlg.copy_installer()
            clipboard.return_value.setText.assert_called_once_with(installer())
            dlg.copy(PREFIX, "OK")
            clipboard.return_value.setText.assert_called_with(PREFIX)
            with patch("gpu_rowlet.training_view.installer", side_effect=FileNotFoundError):
                dlg.copy_installer()
                self.assertIn("rowlet_run.py", dlg.feedback.text())
            self.assertEqual(clipboard.return_value.setText.call_count, 2)
        dlg.reject()
        self.assertIsNone(self.w.dialog)

    def test_edit_idle_minutes_as_text_and_override_without_losing_jobs(self):
        self.w.go("settings")
        source = self.w.monitor._sources["demo-1"]
        duration = self.w.idle_duration
        duration.setFocus()
        duration.selectAll()
        QTest.keyClicks(duration, "14")
        QTest.keyClick(duration, Qt.Key.Key_Return)
        self.assertEqual(self.w.fleet.idle_minutes, 14)
        self.w.edit(self.w.fleet.servers[0])
        dlg = self.w.dialog
        self.assertIn("14 分钟", dlg.idle_minutes.placeholderText())
        dlg.idle_minutes.setText("3")
        dlg.idle_gpus.setText("0，1-2")
        dlg.accept()
        self.settle(lambda: self.w.dialog is None)
        server = self.w.fleet.servers[0]
        self.assertEqual((server.idle_minutes, server.idle_gpus), (3, (0, 1, 2)))
        self.assertIs(self.w.monitor._sources[server.id], source)
        self.assertTrue(self.w.monitor.job_records(server.id))
        self.w.go("settings")
        self.assertEqual(self.w.idle_duration.value(), 14)

    def test_gallery_does_not_change_the_monitor_or_pet_mode(self):
        self.assertIsNone(self.w.gallery)
        self.w.hero.bird.menuRequested.emit(self.w.pos())
        self.app.processEvents()
        gallery = self.w.gallery
        self.assertTrue(gallery.isVisible())
        self.assertTrue(self.w.isVisible())
        self.assertEqual(self.w.page, "home")
        gallery.close()
        self.assertFalse(gallery.bird.timer.isActive())
        self.x.show_pet()
        self.x.fill_menu()
        next(a for a in self.x.context.actions() if "动作预览" in a.text()).trigger()
        self.app.processEvents()
        self.assertIs(self.w.gallery, gallery)
        self.assertTrue(self.x.pet.isVisible())
        self.assertTrue(gallery.bird.timer.isActive())
        self.assertFalse(self.w.isVisible())
        self.x.stop()
        self.assertFalse(gallery.isVisible())
        self.assertFalse(gallery.bird.timer.isActive())

    def test_gpu_card_opens_live_process_details(self):
        w = self.w
        card = next(c for c in w.body.widget().findChildren(GpuCard) if c.g.index == 0 and c.name == "训练主机")
        result = []

        def inspect():
            dlg = QApplication.activeModalWidget()
            if isinstance(dlg, QDialog):
                view = dlg.findChild(ProcessView)
                if view is not None:
                    result.append(view.detail.toPlainText())
                dlg.reject()

        QTimer.singleShot(100, inspect)
        card.click()
        self.settle(lambda: bool(result))
        self.assertTrue(result and "train.py" in result[0])
        self.assertIsNone(w._detail)

    def test_theme_and_dashboard_isolation(self):
        w = self.w
        w.toggle_theme()
        self.assertEqual(w.fleet.theme, "dark")
        self.assertFalse(w.grab().isNull())
        w.go("settings")
        self.assertTrue(w.change(scale=1.5))
        self.assertEqual(self.x.pet.width(), round(DESKTOP_SIZE[0] * 1.5))
        self.assertEqual(self.x.pet.height(), round(DESKTOP_SIZE[1] * 1.5))
        empty = Dashboard(Fleet([]), self.config, False)
        empty.show()
        self.app.processEvents()
        self.assertIn("欢迎", empty.hero.title)
        empty.hide()
        empty.deleteLater()

    def test_themes_follow_windows_and_do_not_reconfigure_training_on_system_changes(self):
        w = self.w
        with patch("gpu_rowlet.theme.system_theme", return_value="light") as system:
            first = self.create_plans(1, arm=True)[0]
            w.themes.buttons["system"].click()
            self.assertEqual((w.fleet.theme, w.active_theme), ("system", "light"))
            self.assertTrue(w.themes.buttons["system"].isChecked())
            clock = w.queue.clocks[first.request_id]
            sources = list(w.monitor._sources.values())
            system.return_value = "dark"
            with patch.object(w.monitor, "reconfigure") as reconnect:
                w.check_theme()
                self.settle(lambda: w.active_theme == "dark")
                self.assertEqual(w.fleet.theme, "system")
                self.assertTrue(w.themes.buttons["system"].isChecked())
                self.assertEqual(w.c["bg"], "#141c20")
                system.return_value = "light"
                w.schedule_theme()
                self.settle(lambda: w.active_theme == "light")
                reconnect.assert_not_called()
            self.assertIs(w.queue.clocks[first.request_id], clock)
            self.assertTrue(all(w.monitor._sources[s.server.id] is s for s in sources))
            w.themes.buttons["dark"].click()
            w.refresh_theme()
            self.assertEqual((w.fleet.theme, w.active_theme), ("dark", "dark"))
            self.assertFalse(w._theme_poll.isActive())
            w.themes.buttons["light"].click()
            self.assertEqual((w.fleet.theme, w.active_theme), ("light", "light"))

    def test_settings_theme_choice_and_task_search_stay_in_place(self):
        w = self.w
        w.resize(820, 570)
        w.go("settings")
        self.settle(lambda: w.body.verticalScrollBar().maximum() > 120)
        w.body.verticalScrollBar().setValue(120)
        with patch("gpu_rowlet.theme.system_theme", return_value="dark"):
            w.settings_themes.buttons["system"].click()
            self.settle(lambda: w.body.verticalScrollBar().value() == 120)
            self.assertEqual(w.settings_themes.buttons["system"].text(), "跟随系统设置")
            self.assertTrue(w.settings_themes.buttons["system"].isChecked())
            self.assertTrue(w.themes.buttons["system"].isChecked())
            self.assertEqual(w.active_theme, "dark")
            self.create_plans(QueueView.PAGE_SIZE + 2)
            w.go("mine")
            w.select_jobs(2)
            w.queueview.search.setText("实验")
            w.queueview.next_page.click()
            ids = list(w.queueview.cards)
            self.assertEqual(len(ids), 2)
            w.themes.buttons["light"].click()
            self.assertEqual(w.queueview.search.text(), "实验")
            self.assertEqual(w.queueview.page_index, 1)
            self.assertEqual(list(w.queueview.cards), ids)

    def test_system_switch_defers_while_editing_and_keeps_the_draft(self):
        w = self.w
        with patch("gpu_rowlet.theme.system_theme", return_value="light") as scheme:
            w.select_theme("system")
            w.open_plan(server=w.fleet.servers[0], indices=(1,))
            dlg = w.dialog
            dlg.name.setText("手动填写的任务")
            dlg.command.setPlainText("python train.py")
            scheme.return_value = "dark"
            w.refresh_theme()
            self.assertIs(w.dialog, dlg)
            self.assertEqual(w.active_theme, "light")
            self.assertEqual(dlg.command.toPlainText(), "python train.py")
            self.assertFalse(w.queue.plans)
            dlg.draft.click()
            self.settle(lambda: w.active_theme == "dark")
            self.assertEqual(w.fleet.theme, "system")
            self.assertEqual(w.queue.plans[0].spec.label, "手动填写的任务")
            self.assertFalse(w.queue.count)

    def test_theme_change_keeps_gallery_pose_and_notification_timer(self):
        w = self.w
        w.open_gallery()
        gallery = w.gallery
        gallery.background.button(2).click()
        gallery.set_paused(True)
        self.x.banner.display("测试", "示例 GPU 0", "light")
        self.x.bubble.display("测试", "GPU 0", "light", warning=True)
        before = self.x.bubble.timer.remainingTime()
        w.select_theme("dark")
        self.assertIs(w.gallery, gallery)
        self.assertTrue(gallery.isVisible() and gallery.paused)
        self.assertEqual(gallery.background.checkedId(), 2)
        self.assertEqual(gallery.c, w.c)
        self.assertTrue(self.x.bubble.isVisible())
        self.assertEqual(self.x.bubble.c, w.c)
        self.assertIn(w.c["bad"], self.x.bubble.title.styleSheet())
        self.assertGreater(self.x.bubble.timer.remainingTime(), 0)
        self.assertLessEqual(self.x.bubble.timer.remainingTime(), before)
        self.assertIn(w.c["card"], self.x.banner.styleSheet())
        self.assertTrue(self.x.banner.timer.isActive())

    def test_explicit_exit_is_not_redirected_to_pet(self):
        self.x.fill_menu()
        self.assertEqual(self.x.context.actions()[-1].text(), "退出")
        self.assertTrue(self.x.tray.toolTip().startswith("放羊 · "))
        self.assertEqual(self.x.pet.windowTitle(), "放羊 · 木木枭")
        self.app.aboutToQuit.connect(self.x.stop)
        fallback = QTimer()
        fallback.setSingleShot(True)
        fallback.timeout.connect(lambda: self.app.exit(9))
        fallback.start(1400)
        QTimer.singleShot(30, self.x.context.actions()[-1].trigger)
        code = self.app.exec()
        fallback.stop()
        self.app.aboutToQuit.disconnect(self.x.stop)
        self.assertEqual(code, 0)
        self.assertFalse(self.x.pet.isVisible())
        self.assertFalse(self.w.isVisible())

    def test_portrait_and_poses(self):
        pix = icon_image()
        self.assertTrue(pix.hasAlphaChannel())
        self.assertEqual(pix.width(), 256)
        self.assertEqual(pix.pixelColor(0, 0).alpha(), 0)
        frames = []
        for kw in ({}, {"joy": 1}, {"sleep": 1}, {"worry": 1}, {"flying": 1, "direction": 1}):
            im = QImage(340, 315, QImage.Format.Format_ARGB32_Premultiplied)
            im.fill(Qt.GlobalColor.transparent)
            with QPainter(im) as p:
                draw_bird(p, QRectF(im.rect()), 0.6, **kw)
            self.assertGreater(im.pixelColor(170, 159).alpha(), 245)
            self.assertLess(im.pixelColor(0, 0).alpha(), 5)
            frames.append(im)
        self.assertTrue(all(frame != frames[0] for frame in frames[1:]))


if __name__ == "__main__":
    unittest.main()
