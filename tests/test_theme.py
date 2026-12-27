"""Exercise colour resolution without changing the user's Windows preferences."""

import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt
from gpu_rowlet import theme, win_theme


class ThemeTests(unittest.TestCase):
    def test_explicit_mode_never_needs_a_system_preference(self):
        with patch.object(theme, "system_theme", return_value="dark") as system:
            self.assertEqual(theme.resolve_theme("light"), "light")
            self.assertEqual(theme.colors("dark")["bg"], "#141c20")
            system.assert_not_called()
            self.assertEqual(theme.colors("system"), theme.colors("dark"))
            system.assert_called_once()

    def test_windows_app_preference_is_read_only_and_distinct_from_shell_colour(self):
        reg = MagicMock()
        reg.KEY_QUERY_VALUE, reg.REG_DWORD = 1, 4
        with patch.dict("sys.modules", {"winreg": reg}):
            for raw, value in [(0, "dark"), (1, "light"), (2, None)]:
                reg.QueryValueEx.return_value = (raw, reg.REG_DWORD)
                self.assertEqual(win_theme.apps_theme(), value)
            reg.QueryValueEx.side_effect = PermissionError()
            self.assertIsNone(win_theme.apps_theme())
            reg.SetValueEx.assert_not_called()
            self.assertEqual(reg.OpenKey.call_args.args[-1], reg.KEY_QUERY_VALUE)
            self.assertEqual(reg.QueryValueEx.call_args.args[-1], "AppsUseLightTheme")

    def test_qt_scheme_fallback_if_personalization_is_unavailable(self):
        for scheme, value in [(Qt.ColorScheme.Dark, "dark"), (Qt.ColorScheme.Unknown, "light")]:
            hints = SimpleNamespace(colorScheme=lambda: scheme)
            with patch.object(theme, "QGuiApplication") as app, patch.object(
                theme, "native_windows", return_value=True
            ), patch.object(win_theme, "apps_theme", return_value=None):
                app.styleHints.return_value = hints
                self.assertEqual(theme.system_theme(), value)

    def test_native_caption_sets_background_and_foreground_even_on_light_desktop(self):
        writes = []

        def record(hwnd, key, ref, size):
            value = ctypes.cast(ref, ctypes.POINTER(ctypes.c_uint32)).contents.value
            writes.append((hwnd, key, value, size))
            return 0

        with patch.object(win_theme, "_setter", return_value=record):
            win_theme.caption(41, True, "#141c20", "#edf5f3")
            win_theme.caption(41, False, "#f5f7f9", "#1a2c35")
        self.assertEqual(
            writes,
            [
                (41, 20, 1, 4),
                (41, 35, 0x201C14, 4),
                (41, 36, 0xF3F5ED, 4),
                (41, 20, 0, 4),
                (41, 35, 0xF9F7F5, 4),
                (41, 36, 0x352C1A, 4),
            ],
        )
        with patch.object(win_theme, "_setter", side_effect=OSError()):
            win_theme.caption(41, True, "#141c20", "#edf5f3")
