"""Wall-clock, local-only soak for multi-server scheduling and quiet mode.

Run with the project interpreter. No real GPUs, actual login, audio or OS notice.
"""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, process_time
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from gpu_rowlet.desktop import Desktop
from gpu_rowlet.fleet import mock_fleet
from gpu_rowlet.gpu import GpuSample, evaluate_status
from gpu_rowlet.idle import IDLE_TITLE
from gpu_rowlet.plans import TrainingSpec
from gpu_rowlet.win_notify import Receipt


def resources():
    """Record this test's live objects, CPU, and (on Windows) private bytes."""
    result = dict(widgets=len(QApplication.allWidgets()), cpu_seconds=round(process_time(), 2))
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("faults", ctypes.c_uint32), ("sizes", ctypes.c_size_t * 9)]

        info = Counters()
        info.size = ctypes.sizeof(info)
        process = ctypes.c_void_p(-1)
        handles = ctypes.c_uint32()
        kernel = ctypes.WinDLL("kernel32")
        if kernel.GetProcessHandleCount(process, ctypes.byref(handles)):
            result["handles"] = handles.value
        if kernel.K32GetProcessMemoryInfo(process, ctypes.byref(info), info.size):
            result["private_mib"] = round(info.sizes[-1] / (1024 * 1024), 2)
    return result


class LocalNotifications:
    """No OS side effects. Exercise Qt's corner banner when Windows is quiet."""

    def __init__(self):
        self.calls = []

    def show(self, title, body, fullscreen):
        self.calls.append((title, body, fullscreen))
        return Receipt("local", "ALARMS_ONLY" if fullscreen else "UNRESTRICTED", fullscreen)

    def close(self):
        pass


class SessionActivity:
    reason = ""

    def screen(self):
        return self.reason

    def background(self):
        return ""


class SampleFeed:
    def __init__(self, index):
        self.index = index
        self.polls = 0
        self.epoch = 0.0
        self.interrupt = False

    def poll(self):
        self.polls += 1
        elapsed = monotonic() - self.epoch
        down = elapsed < 3.0
        # The second card comes free later. A notification may arrive for
        # the first one but a two-card command must wait for both.
        load = [95 if down else 0, 80 if elapsed < 11 else 0, 7, 82]
        readings = [
            GpuSample(i, f"GPU-{self.index}-{i}", v, 8240 if v else 25, 24576, "simulated")
            for i, v in enumerate(load)
        ]
        complete = not (self.index == 1 and self.interrupt and 26 <= elapsed < 40)
        status = evaluate_status(readings, [], 5, 512, processes_complete=complete)
        return replace(status, boot_id=f"12345678-4321-1234-4321-12345678900{self.index}", runs=())


def run(cycles, report, varied=False, pet=False):
    app = QApplication([])
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    f = mock_fleet()
    f = replace(
        f,
        servers=[replace(f.servers[0], idle_gpus=(1,)), replace(f.servers[1], idle_gpus=(0,), idle_minutes=1)],
    )
    spy = SessionActivity()
    started = monotonic()
    logs = []

    def save():
        if report:
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")

    def log(event, **values):
        line = dict(at=round(monotonic() - started, 3), event=event, **values)
        print(json.dumps(line, ensure_ascii=False), flush=True)
        logs.append(line)
        save()

    with TemporaryDirectory() as folder, patch("gpu_rowlet.fleet.MockGpuClient", SampleFeed), patch(
        "gpu_rowlet.fleet.SshGpuClient", side_effect=AssertionError("unexpected SSH")
    ) as ssh:
        controller = Desktop(f, Path(folder) / "config.json", True, probe=spy)
        notifications = LocalNotifications()
        controller.native_idle = notifications
        w = controller.window
        controller.start(pet, startup=pet)
        w.hide()
        controller.tray.hide()
        q = w.queue
        home = controller.pet.pos()
        q.transport = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("unexpected launch"))
        feeds = {key: source.client for key, source in w.monitor._sources.items()}
        active = []
        done = []
        samples = {}
        idle_events = []
        flights = []
        locations = []
        panel_checked = False
        banner_seen = False
        silence = "腾讯会议"
        epoch = started
        cycle = 0

        def elapsed():
            return round(monotonic() - epoch, 3)

        def reading(sid, status, error):
            if status and status.processes_complete:
                for index in status.idle_indices:
                    samples.setdefault((sid, index), monotonic())
            else:
                for key in list(samples):
                    if key[0] == sid:
                        samples.pop(key)

        def announce(title, message):
            if title == IDLE_TITLE:
                idle_events.append(message)
                log("alert", message=message, quiet=controller.quiet.reason, elapsed=elapsed())

        def visit():
            flights.append(controller.bubble.note.text())
            locations.append(controller.pet.pos())
            log("center" if w.fleet.center_idle else "home", message=flights[-1], elapsed=elapsed())

        def begin():
            nonlocal epoch, cycle, silence, banner_seen, panel_checked
            cycle += 1
            epoch = monotonic()
            samples.clear()
            idle_events.clear()
            flights.clear()
            locations.clear()
            notifications.calls.clear()
            banner_seen = False
            panel_checked = False
            active.clear()
            done.clear()
            silence = ("全屏应用", "腾讯会议", "锁屏", "演示模式")[(cycle - 1) % 4] if varied else "腾讯会议"
            centered = not varied or cycle % 3 != 1
            native = not varied or cycle % 5 != 2
            fullscreen = not varied or cycle % 6 != 3
            interrupt = varied and cycle % 3 == 1
            fixed = varied and cycle % 2 == 1
            w.change(center_idle=centered, idle_windows=native, fullscreen_idle=fullscreen)
            for feed in feeds.values():
                feed.epoch = epoch
                feed.interrupt = interrupt
            for i, s in enumerate(f.servers):
                indices, count = ((0,), 0) if i else ((0, 1), 0) if fixed else ((), 2)
                rule = TrainingSpec(f"simulation-{cycle}-{i}", "~", "python never_execute.py", indices, count)
                active.append(q.save(s, rule, arm=True))
            w.monitor.refresh()
            log(
                "start",
                cycle=cycle,
                minutes=[5, 1],
                centered=centered,
                native=native,
                fullscreen=fullscreen,
                silence=silence,
                interrupt=interrupt,
                fixed=fixed,
            )

        def tick():
            nonlocal banner_seen, panel_checked
            try:
                t = elapsed()
                # The short queue must complete even though a meeting masks
                # visible alerts. The longer one must animate afterwards.
                spy.reason = silence if 44.0 <= t < 135 else ""
                if controller.banner.isVisible():
                    assert silence == "全屏应用" and w.fleet.fullscreen_idle and w.fleet.idle_windows
                    assert 50 < t < 135
                    banner_seen = True
                if 50 <= t < 135:
                    assert controller.quiet.reason == silence
                    assert not (
                        controller.pet.isVisible() or controller.bubble.isVisible() or controller.visit.active
                    )
                for request in active:
                    p = q.find(request.request_id)
                    if p.phase == "demo" and request.request_id not in done:
                        slow = p.server_id == f.servers[0].id
                        duration = 300 if slow else 60
                        confirmed = monotonic() - max(samples[p.server_id, i] for i in p.selected)
                        assert duration - 0.05 <= confirmed < duration + 10, confirmed
                        assert p.selected == ((0, 1) if slow else (0,))
                        assert bool(controller.quiet.reason) == (not slow)
                        done.append(request.request_id)
                        log(
                            "would_start",
                            elapsed=t,
                            seconds=round(confirmed, 3),
                            selected=p.selected,
                            quiet=controller.quiet.reason,
                        )
                if pet and t > 155 and not panel_checked:
                    # Simulate a real user checking card availability while a
                    # job waits, then returning to the transparent desktop pet.
                    assert controller.pet.isVisible() and not w.isVisible() and w._deferred
                    controller.open_dashboard()
                    assert w.isVisible() and not controller.pet.isVisible()
                    assert not w._deferred
                    assert all(node.count.text() == "2/4" for node in w.nodes.values())
                    assert w.hero.title == "4 张显卡空闲"
                    w.go("mine")
                    w.select_jobs(2)
                    view = w.queueview
                    assert len(view.live) == 1 and q.count == 1
                    assert view.live[0][0] == active[0].request_id
                    if len(q.plans) > view.PAGE_SIZE:
                        last = view.pages.count() - 1
                        view.turn(last)
                        assert not view.live and not view.timer.isActive()
                        assert q.count == 1 and active[0].request_id in q.clocks
                        view.search.setText(active[0].spec.label)
                        assert list(view.cards) == [active[0].request_id]
                        assert view.page_index == 0 and len(view.live) == 1
                        view.search.clear()
                        view.turn(last)
                        log("page_checked", cycle=cycle, pages=last + 1, waiting=q.count)
                    controller.open_events()
                    assert not w.unread
                    w.go("home")
                    controller.show_pet(silent=True)
                    assert controller.pet.isVisible() and not w.isVisible()
                    panel_checked = True
                    log("dashboard_checked", cycle=cycle)
                if t > 326 and len(done) == 2 and not controller.visit.active:
                    assert len(idle_events) == 2 and len(flights) == 1, (idle_events, flights)
                    assert "GPU 1" in flights[0] and f.servers[0].name in flights[0]
                    assert (locations[0] != home) == w.fleet.center_idle
                    if w.fleet.center_idle:
                        center = controller.pet.screen().availableGeometry().center()
                        point = locations[0] + controller.pet.rect().center()
                        assert (point - center).manhattanLength() < 25
                    expected_banner = silence == "全屏应用" and w.fleet.fullscreen_idle and w.fleet.idle_windows
                    assert banner_seen == expected_banner
                    assert sum(entry[2] for entry in notifications.calls) == int(expected_banner)
                    assert len(notifications.calls) == int(expected_banner) + int(w.fleet.idle_windows)
                    assert not controller.banner.isVisible()
                    assert controller.pet.isVisible() == pet and controller.pet.pos() == home
                    if pet:
                        assert panel_checked and not w.isVisible() and w._deferred
                    assert not controller.bubble.isVisible() and not controller.bubble.timer.isActive()
                    assert not q.timer.isActive() and not q.clocks and not controller.pending
                    assert not ssh.called
                    log(
                        "verified",
                        cycle=cycle,
                        polls=[s.polls for s in feeds.values()],
                        alert_count=len(idle_events),
                        visible_count=len(flights),
                        desktop_pet=pet,
                        fullscreen_banner=banner_seen,
                        local_toasts=len(notifications.calls),
                        resources=resources(),
                        queued=len(q.plans),
                        active_threads=__import__("threading").active_count(),
                    )
                    if cycle == cycles:
                        app.exit(0)
                        return
                    begin()
                elif t > 357:
                    raise TimeoutError("missing events")
            except Exception as exc:
                log("failed", error=repr(exc), elapsed=elapsed())
                app.exit(1)

        w.monitor.updated.connect(reading)
        w.monitor.alert.connect(announce)
        controller.visit.arrived.connect(visit)
        begin()
        timer = QTimer()
        timer.timeout.connect(tick)
        timer.start(180)
        app.aboutToQuit.connect(controller.stop)
        result = app.exec()
        timer.stop()
        if not result:
            log("complete", cycles=cycle)
        return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--cycles", type=int, choices=range(1, 61), default=1)
    p.add_argument("--report", type=Path)
    p.add_argument(
        "--pet", action="store_true", help="Start silently in pet mode and open the dashboard once per cycle"
    )
    p.add_argument(
        "--varied", action="store_true", help="Alternate delivery modes, data gaps and quiet reasons"
    )
    args = p.parse_args()
    raise SystemExit(run(args.cycles, args.report, args.varied, args.pet))
