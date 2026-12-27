"""Deterministic smoke test for the Windows bundle, restricted to the mock fleet."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time


def verify_demo(fleet, folder: Path) -> int:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton
    from PySide6.QtGui import QFontDatabase, QPainter, QImage, QColor
    from .desktop import Desktop
    from .effects import CLIPS, pcm
    from .dispatch import launcher_command
    from .motion import Animator
    from .widgets import GpuCard, Toggle, wallpaper
    from .server_editor import ServerEditor

    app = QApplication(sys.argv[:1])
    app.setApplicationName("放羊")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    if not fleet.servers or any(not s.config.host.endswith(".invalid") for s in fleet.servers):
        raise ValueError("界面自检仅使用演示数据")
    if "serve(Record)" not in launcher_command() or any(not pcm(n, 35).startswith(b"RIFF") for n in CLIPS):
        raise RuntimeError("自动训练组件或音效未正确打包")
    if sys.platform == "win32":
        fonts = Path(os.environ["WINDIR"]) / "Fonts"
        for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(fonts / filename))
        # Verify the component exists. No credential lookup or SSH connection.
        from keyring.backends.Windows import WinVaultKeyring
        import paramiko
        from . import win_activity, win_audio, win_theme
        from .win_notify import content
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification
        from importlib import import_module

        import_module("winrt.windows.foundation.collections")

        # Check the frozen native bindings without registration or delivery.
        xml = XmlDocument()
        xml.load_xml(content("可以继续放羊了", "测试机 · GPU 0"))
        sample = ToastNotification(xml)
        if "GPU 0" not in sample.content.get_xml():
            return 2

        if not (WinVaultKeyring and paramiko.SSHClient and win_activity.screen and win_audio.active_call):
            return 2
        if win_theme.colorref("#141c20") != 0x201C14:
            return 2

    def wait_for(done):
        end = time.monotonic() + 6
        while not done():
            if time.monotonic() > end:
                raise TimeoutError("演示数据加载超时")
            app.processEvents()
            time.sleep(0.01)

    def snap(widget, name):
        for _ in range(6):
            app.processEvents()
        if not widget.grab().save(str(folder / f"{name}.png")):
            raise OSError("无法保存界面预览")

    folder.mkdir(parents=True, exist_ok=True)
    ctrl = Desktop(fleet, folder / "unused.json", True)
    w = ctrl.window
    try:
        w.resize(1220, 761)
        ctrl.start(False)
        wait_for(lambda: len(w.data) == 3)
        # Keep the scenario deterministic even on a slow display or VM.
        for source in w.monitor._sources.values():
            source.due = time.monotonic() + 1800
        w.update_page()
        if len(w.body.widget().findChildren(GpuCard)) != 8 or any(
            wallpaper(mode).isNull() for mode in (False, True)
        ):
            raise RuntimeError("显卡列表或主题资源加载失败")
        snap(w, "light")
        if len(w.body.widget().findChildren(QPushButton, "serverHeading")) != 3:
            raise RuntimeError("总览未按服务器分组")
        if w.nodes["demo-1"].count.text() != "2/4":
            raise RuntimeError("侧栏显卡使用数有误")
        w.follow(fleet.servers[0], index=0)
        editor = w.dialog
        editor.only_current()
        editor.cards.chips[2].click()
        if editor.cards.value() != (0, 2):
            raise RuntimeError("显卡关注选择异常")
        snap(editor, "follow")
        editor.reject()
        w.themes.buttons["dark"].click()
        if not w.hero.night or w.active_theme != "dark":
            raise RuntimeError("夜间模式未生效")
        snap(w, "dark")
        w.go("mine")
        if w.procview.table.rowCount() != 3:
            raise RuntimeError("我的训练筛选异常")
        snap(w, "mine")
        w.job_tabs.button(1).click()
        if w.jobsview.table.rowCount() < 5:
            raise RuntimeError("任务结果未展示")
        snap(w, "jobs-dark")
        w.toggle_theme()
        snap(w, "jobs")
        w.open_setup()
        from .launcher import installer

        if "class Record" not in installer():
            raise RuntimeError("启动脚本缺失")
        snap(w.dialog, "setup")
        w.dialog.reject()
        w.job_tabs.button(2).click()
        w.open_plan(indices=(0, 2), server=fleet.servers[0])
        plan = w.dialog
        plan.name.setText("多卡训练 · 演示")
        plan.directory.setText("~/project")
        plan.fill_example()
        if "FANGYANG_GPU_COUNT" not in plan.command.toPlainText():
            raise RuntimeError("未使用实际选择的卡数")
        snap(plan, "auto-editor")
        plan.draft.click()
        if w.queue.count or w.queue.plans[0].phase != "draft" or w.queue.store.load():
            raise RuntimeError("演示草稿触发了排队或持久化")
        snap(w, "auto-draft")
        w.go("procs")
        snap(w, "processes")
        w.resize(840, 610)
        snap(w, "compact")
        w.go("settings")
        snap(w, "settings-small")
        w.resize(1220, 761)
        snap(w, "settings")
        if w.idle_duration.value() != 5 or not w._notify_test.isEnabled():
            raise RuntimeError("空闲提醒初始值异常")
        toggles = {t.accessibleName(): t for t in w.body.findChildren(Toggle)}
        if not all(toggles[k].isChecked() for k in ("空闲时飞到屏幕中央", "木木枭音效")):
            raise RuntimeError("默认飞行或音效设置不正确")
        if w.sound_volume.value() != 35:
            raise RuntimeError("默认音量异常")
        if not toggles["自动免打扰"].isChecked() or toggles["开机自启动"].isEnabled():
            raise RuntimeError("自动免打扰或演示隔离状态异常")
        w.settings_themes.buttons["system"].click()
        wait_for(lambda: w.body.verticalScrollBar().maximum() > 0)
        w.body.verticalScrollBar().setValue(w.body.verticalScrollBar().maximum())
        if not w.themes.buttons["system"].isChecked() or w.fleet.theme != "system":
            raise RuntimeError("跟随系统设置未同步")
        snap(w, "theme-system")
        w.themes.buttons["light"].click()
        ctrl.quiet.toggle_manual()
        if w.isVisible() or ctrl.pet.isVisible() or ctrl.bubble.isVisible():
            raise RuntimeError("免打扰时桌面仍有弹窗")
        ctrl.open_settings()
        w.toggle_theme()
        snap(w, "quiet")
        ctrl.quiet.toggle_manual()
        w.toggle_theme()
        w.open_gallery()
        gallery = w.gallery
        gallery.resize(774, 592)
        if gallery.stage.art.isNull():
            raise RuntimeError("找不到动作预览的晨光背景")
        gallery.set_paused(True)
        snap(gallery, "gallery")
        for action, frame in (("report", 32), ("hop", 25), ("snuggle", 40), ("stretch", 71)):
            gallery.tabs[action].click()
            gallery.set_paused(True)
            animator = Animator()
            animator.play(action, 0.0)
            for i in range(frame + 1):
                pose = animator.step(i / 50.0)
            gallery.bird.animator.pose = pose
            gallery.bird.update()
            snap(gallery, "gallery-" + action)
        gallery.background.button(1).click()
        if gallery.stage.art.isNull():
            raise RuntimeError("找不到动作预览的月夜背景")
        gallery.tabs["dream"].click()
        gallery.set_paused(True)
        # Advance the production controller without waiting in real time.
        animator = Animator()
        animator.play("dream", 0.0)
        for i in range(121):
            pose = animator.step(i / 50.0)
        if pose.recline < 0.97 or pose.bubble < 0.4:
            raise RuntimeError("熟睡动作没有播放")
        gallery.bird.animator.pose = pose
        gallery.bird.update()
        snap(gallery, "sleep")
        gallery.close()
        editor = ServerEditor(fleet.servers[0], w, mock=True)
        editor.show()
        snap(editor, "editor")
        editor.reject()
        w.go("home", "demo-1")

        def poll_one():
            last = w.sampled["demo-1"]
            w.monitor.refresh("demo-1")
            wait_for(lambda: w.sampled["demo-1"] > last)

        for _ in range(3):
            poll_one()
        wait_for(lambda: len(w.events) == 1 and not ctrl.pending)
        w.update_page()
        if "5 分" not in w.monitor.idle_note("demo-1", "GPU-mock-0-2"):
            raise RuntimeError("空闲卡未按默认五分钟计时")
        snap(w, "idle-countdown")
        ctrl.show_pet()
        snap(ctrl.pet, "pet")
        w.change(idle_minutes=0)
        wait_for(lambda: len(w.events) == 2 and not ctrl.pending and ctrl.visit.phase == "here")
        snap(ctrl.bubble, "alerts")
        if not ctrl.bubble.isVisible() or "GPU 2" not in ctrl.bubble.note.text():
            raise RuntimeError("气泡没有显示刚空闲的显卡")
        # Render only our own two windows, never any pixels of the desktop.
        ctrl.pet.freeze(True)
        animator = Animator()
        animator.play("report", 0.0)
        for i in range(33):
            pose = animator.step(i / 50.0)
        ctrl.pet.animator.pose = pose
        ctrl.pet.update()
        bounds = ctrl.pet.geometry().united(ctrl.bubble.geometry()).adjusted(-25, -18, 25, 18)
        ratio = ctrl.pet.devicePixelRatioF()
        image = QImage(bounds.size() * ratio, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(QColor("#edf6f3"))
        with QPainter(image) as painter:
            for child in (ctrl.pet, ctrl.bubble):
                painter.drawPixmap(child.pos() - bounds.topLeft(), child.grab())
        if not image.save(str(folder / "center.png")):
            raise OSError("无法保存飞行提醒预览")
        ctrl.pet.freeze(False)
        ctrl.visit.cancel()
        for _ in range(2):
            poll_one()
        wait_for(lambda: len(w.events) == 3 and not ctrl.pending)
        if "退出码 1" not in ctrl.bubble.note.text():
            raise RuntimeError("缺少训练异常提醒")
        snap(ctrl.bubble, "failure")
        ctrl.banner.display("可以继续放羊了 · 测试", "示例服务器 · GPU 0 已连续空闲 5 分钟", w.fleet.theme)
        snap(ctrl.banner, "fullscreen")
        ctrl.banner.dismiss()
        ctrl.open_events()
        snap(w, "events")
        w.go("mine")
        w.select_jobs(2)
        w.queueview.inspect_plan(w.queue.plans[0].request_id, False)
        plan = w.dialog
        plan.modes.button(0).click()
        plan.cards.indices.clear()
        plan.count.setValue(2)
        plan.arm.click()
        wait_for(lambda: w.queue.plans[0].phase == "demo")
        if len(w.queue.plans[0].selected) != 2 or w.queue.store.load():
            raise RuntimeError("演示自动训练选卡错误")
        w.update_page()
        snap(w, "auto-finished")
        ctrl.fill_menu()
        if ctrl.context.actions()[-1].text() != "退出":
            raise RuntimeError("托盘菜单退出项异常")
        ctrl.context.adjustSize()
        snap(ctrl.context, "tray-menu")
        QTimer.singleShot(25, ctrl.context.actions()[-1].trigger)
        QTimer.singleShot(1800, lambda: app.exit(9))
        return app.exec()
    finally:
        ctrl.stop()
