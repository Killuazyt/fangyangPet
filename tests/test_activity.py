"""Deterministic activity signals. No connection to real meetings or inspected windows."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from gpu_rowlet.activity import CLIENTS, QuietPeriod, call_window, fills_monitor, screen_reason
from gpu_rowlet.fleet import load_fleet, save_fleet

if sys.platform == "win32":
    from gpu_rowlet import win_activity as native
    from gpu_rowlet import win_audio as audio


class ActivityTests(unittest.TestCase):
    def test_automatic_is_default_for_missing_legacy_and_current_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            self.assertTrue(load_fleet(path).auto_quiet)
            for data in ({}, {"host": "sample.invalid", "username": "dev"}, {"version": 2, "servers": []}):
                raw = json.dumps(data)
                path.write_text(raw, "utf-8")
                original = load_fleet(path)
                self.assertTrue(original.auto_quiet)
                self.assertEqual(path.read_text("utf-8"), raw)
                save_fleet(replace(original, auto_quiet=False), path)
                self.assertFalse(load_fleet(path).auto_quiet)
            path.write_text('{"servers":[],"auto_quiet":"false"}', "utf-8")
            with self.assertRaisesRegex(ValueError, "auto_quiet"):
                load_fleet(path)

    def test_monitor_coordinates_and_normal_maximization(self):
        for area in ((0, 0, 1920, 1080), (-2560, -320, 0, 1120), (120, -1440, 2680, 0)):
            x, y, r, b = area
            self.assertTrue(fills_monitor(area, area))
            self.assertTrue(fills_monitor((x + 1, y + 1, r, b - 1), area))
            self.assertFalse(fills_monitor((x, y, r, b - 48), area))
            self.assertFalse(fills_monitor((x, y + 31, r, b), area))
            self.assertFalse(fills_monitor(area, area, maximized=True))
        self.assertFalse(fills_monitor((0, 0, 0, 0), (0, 0, 0, 0)))

    def test_shell_states_preserve_store_apps_and_normal_desktop(self):
        self.assertEqual(screen_reason(1, False), "屏幕已锁定")
        self.assertEqual(screen_reason(4, False), "演示模式")
        for state in (2, 3):
            self.assertEqual(screen_reason(state, False), "全屏应用")
        for state in (0, 5, 6, 7):
            self.assertFalse(screen_reason(state, False))
            self.assertEqual(screen_reason(state, True), "全屏应用")

    def test_tencent_main_window_shared_screen_silent_meeting_and_mini(self):
        app = CLIENTS["wemeetapp.exe"]
        for kind, title, w, h in (
            ("Qt", "腾讯会议", 1200, 700),
            ("Qt", "腾讯会议 - 321 532 726", 80, 50),
            ("Foo", "正在共享屏幕", 40, 70),
            ("Qt", "会议号：321-182-857", 0, 0),
            ("ShareToolBar", "", 250, 39),
            ("MeetingFloatWindow", "", 152, 88),
            ("Qt", "项目组的快速会议", 0, 0),
        ):
            with self.subTest(title=title, kind=kind):
                self.assertTrue(call_window(app, kind, title, w, h))
        for title in ("腾讯会议", "设置", "加入会议", "历史会议", "会议列表", "登录"):
            self.assertFalse(call_window(app, "Qt", title, 390, 590))
        self.assertFalse(call_window(app, "Qt", "腾讯会议 - 设置", 900, 540))
        self.assertFalse(call_window("Browser", "MeetingWindow", "正在共享", 900, 540))

    def test_other_meeting_apps_do_not_hide_for_a_messenger_home_page(self):
        self.assertTrue(call_window("Zoom", "ZPContentViewWndClass", "", 0, 0))
        self.assertTrue(call_window("Teams", "Window", "Meeting with research | Microsoft Teams", 800, 600))
        for app in ("Teams", "飞书", "钉钉"):
            self.assertFalse(call_window(app, "Window", app, 1100, 720))
            self.assertTrue(call_window(app, "Window", "通话中", 800, 600))

    def test_quiet_releases_only_after_a_stable_gap(self):
        gate = QuietPeriod()
        self.assertEqual(gate.update(1, "腾讯会议", True), "腾讯会议")
        self.assertTrue(gate.update(2, "", True))
        self.assertTrue(gate.update(4.3, "", True))
        self.assertEqual(gate.update(4.35, "全屏应用", True), "全屏应用")
        self.assertTrue(gate.update(8.0, "", True))
        self.assertFalse(gate.update(10.5, "", True))
        self.assertTrue(gate.update(11, "全屏应用", True))
        self.assertFalse(gate.update(11.1, "全屏应用", False))
        gate.manual = True
        self.assertTrue(gate.update(11.2, "", False))
        gate.manual = False
        self.assertFalse(gate.update(11.3, "", False))


@unittest.skipUnless(sys.platform == "win32", "Windows activity interface")
class NativeTests(unittest.TestCase):
    def test_native_hidden_window_sizes(self):
        import ctypes as ct
        from ctypes import wintypes as wt

        create = native._api(
            native._user,
            "CreateWindowExW",
            wt.HWND,
            wt.DWORD,
            wt.LPCWSTR,
            wt.LPCWSTR,
            wt.DWORD,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            wt.HWND,
            wt.HMENU,
            wt.HINSTANCE,
            wt.LPVOID,
        )
        destroy = native._api(native._user, "DestroyWindow", wt.BOOL, wt.HWND)
        width, height = native._metrics(0), native._metrics(1)
        if width <= 320 or height <= 200:
            self.skipTest("No usable monitor")
        for style, h, covers in (
            (0x80000000, height, True),
            (0x80000000, height - 45, False),
            (0x00CF0000, height, False),
        ):
            # No WS_VISIBLE. The native window never appears or receives focus.
            window = create(0, "STATIC", "Rowlet test", style, 0, 0, width, h, None, None, None, None)
            self.assertTrue(window)
            try:
                self.assertFalse(native._visible(window))
                self.assertEqual(native._covers(window, native._monitor(window, 0)), covers)
            finally:
                destroy(window)

    def test_window_titles_not_read_for_other_programs(self):
        with patch.object(native, "_enum", side_effect=lambda callback, _: callback(5, 0)), patch.object(
            native, "_pid", return_value=950001
        ), patch.object(native, "_visible", return_value=True), patch.object(
            native, "_text", side_effect=AssertionError
        ):
            self.assertFalse(native._windows({950002: "腾讯会议"}, False))

    def test_window_hint_wins_without_device_access(self):
        def title(fn, _):
            return "正在共享屏幕" if fn is native._get_title else "Qt"

        with patch.object(native, "_clients", return_value={950001: "腾讯会议"}), patch.object(
            native, "_enum", side_effect=lambda callback, _: callback(5, 0)
        ), patch.object(native, "_pid", return_value=950001), patch.object(
            native, "_visible", return_value=True
        ), patch.object(
            native, "_text", side_effect=title
        ), patch.object(
            native, "_client_bounds", return_value=None
        ), patch.object(
            audio, "active_call", side_effect=AssertionError
        ):
            self.assertEqual(native.background(), "腾讯会议")

    def test_no_meeting_clients_avoids_audio_scan(self):
        with patch.object(native, "_clients", return_value={}), patch.object(
            native, "_metrics", return_value=1
        ), patch.object(audio, "active_call", side_effect=AssertionError), patch.object(
            native, "_enum", side_effect=AssertionError
        ):
            self.assertFalse(native.background())

    def test_background_audio_independent_of_minimized_windows(self):
        with patch.object(native, "_clients", return_value={111: "腾讯会议"}), patch.object(
            native, "_windows", return_value=""
        ), patch.object(audio, "active_call", return_value="腾讯会议") as audio_probe:
            self.assertEqual(native.background(), "腾讯会议")
            audio_probe.assert_called_once_with({111: "腾讯会议"})
            audio_probe.side_effect = PermissionError
            self.assertEqual(native.background(), "")

    def test_active_session_matches_only_allowed_pid(self):
        # An inactive session for the client and an active unrelated process
        # cannot trigger quiet mode, even when both are listed together.
        def fake_interface(obj=None, slot=None, types=(), *args):
            if obj == "sessions":
                return nullcontext(args[0])
            return nullcontext({3: "manager", 5: "sessions"}.get(slot, obj))

        def query(obj, slot):
            if obj == "sessions":
                return 2
            return int(obj == 1) if slot == 3 else 100 + obj

        with patch.object(audio, "_number", side_effect=query), patch.object(
            audio, "_interface", side_effect=fake_interface
        ):
            self.assertFalse(audio._on_device("test", {100: "腾讯会议"}))
            self.assertEqual(audio._on_device("test", {101: "腾讯会议"}), "腾讯会议")

    def test_other_monitor_honors_top_window_and_ignores_cloaked_windows(self):
        def windows(callback, _):
            for hwnd in (101, 102):
                if not callback(hwnd, 0):
                    return False
            return True

        def cloak(hwnd, attr, dst, size):
            dst._obj.value = int(hwnd == 101)
            return 0

        with patch.object(native, "_visible", return_value=True), patch.object(
            native, "_minimized", return_value=False
        ), patch.object(native, "_pid", return_value=911111), patch.object(
            native, "_enum", side_effect=windows
        ), patch.object(
            native, "_style", return_value=0
        ), patch.object(
            native, "_text", return_value="Player"
        ), patch.object(
            native, "_monitor", return_value=1
        ), patch.object(
            native, "_dwm", return_value=0
        ) as dwm, patch.object(
            native, "_client_bounds", return_value=(0, 0, 800, 500)
        ), patch.object(
            native, "_covers", side_effect=lambda hwnd, _: hwnd == 102
        ):
            self.assertFalse(native._windows({}, True))
            dwm.side_effect = cloak
            self.assertEqual(native._windows({}, True), "全屏应用")
