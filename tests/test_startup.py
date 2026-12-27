"""Login opt-in. Writes use a fake store or a private, file-backed Windows test hive."""

from __future__ import annotations

import json
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from gpu_rowlet import __main__ as cli
from gpu_rowlet.dashboard import Dashboard
from gpu_rowlet.fleet import Fleet, load_fleet, save_fleet
from gpu_rowlet.startup import LoginEntry, login_command, RunKey, RUN_KEY, VALUE_NAME
from gpu_rowlet.widgets import Toggle


class MemoryRun:
    def __init__(self):
        self.value = None
        self.writes = []

    def read(self):
        return self.value

    def write(self, value):
        self.writes.append(value)
        self.value = value


class StartupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="放羊 测试 ")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.config = self.folder / "研究组 & 测试.json"
        # Use a short synthetic install path for command construction. The
        # actual test temp directory can itself exceed half Windows' Run limit.
        self.install = Path(Path.cwd().anchor) / "应用 测试"
        self.binary = self.install / "fangyangPet.exe"
        self.custom = self.install / "研究组 & 测试.json"
        self.store = MemoryRun()
        with patch.object(Path, "is_file", return_value=True):
            self.command = login_command(self.custom, self.binary, True)
        self.entry = LoginEntry(self.command, self.store)

    def test_quoting_and_invocation(self):
        self.assertEqual(self.command, f'"{self.binary}" --startup --config "{self.custom}"')
        self.assertNotIn("--mock", self.command)
        self.assertFalse(self.config.exists())
        with patch.object(Path, "is_file", return_value=True):
            dev = login_command(self.custom, self.install / "python.exe", False)
        self.assertIn('pythonw.exe" "', dev)
        self.assertIn('fangyangPet.py" --startup --config "', dev)
        self.assertNotIn("-m gpu_rowlet", dev)
        self.assertNotIn("cmd.exe", dev)

    def test_actual_portable_default_avoids_repeating_long_directory(self):
        binary = self.folder / "fangyangPet.exe"
        binary.touch()
        self.assertEqual(login_command(self.folder / "config.json", binary, True), f'"{binary}" --startup')

    def test_missing_or_too_long_command_does_not_register(self):
        with patch.object(Path, "is_file", return_value=False), self.assertRaisesRegex(ValueError, "无控制台"):
            login_command(self.config, self.binary, False)
        with patch.object(Path, "is_file", return_value=True), self.assertRaisesRegex(ValueError, "过长"):
            login_command(self.folder / ("研" * 210) / "config.json", self.binary, True)
        with patch.object(Path, "is_file", return_value=True), self.assertRaisesRegex(ValueError, "无效"):
            login_command(self.folder / 'a"b', self.binary, True)
        self.assertFalse(self.store.writes)

    def test_opt_in_and_out_recheck_and_idempotence(self):
        self.assertFalse(self.entry.state().enabled)
        self.assertFalse(self.store.writes)
        self.assertTrue(self.entry.change(True).enabled)
        self.assertTrue(self.entry.change(True).enabled)
        self.assertEqual(self.store.writes, [self.command])
        self.assertTrue(LoginEntry(self.command, self.store).state().enabled)
        self.assertFalse(self.entry.change(False).enabled)
        self.assertFalse(self.entry.change(False).enabled)
        self.assertEqual(self.store.writes, [self.command, None])

    def test_different_copy_requires_explicit_enable(self):
        self.store.value = (
            r'"D:\Previous copy\fangyangPet.exe" --startup --config "D:\Previous copy\config.json"'
        )
        before = self.entry.state()
        self.assertFalse(before.enabled)
        self.assertTrue(before.available)
        self.assertIn("另一份", before.detail)
        self.entry.change(False)
        self.assertFalse(self.store.writes)
        self.assertTrue(self.entry.change(True).enabled)
        self.assertEqual(self.store.writes, [self.command])

    def test_unrelated_entry_and_registry_failure(self):
        self.store.value = '"different app" --run'
        self.assertFalse(self.entry.change(True).available)
        self.assertFalse(self.store.writes)
        self.store.value = None
        with patch.object(self.store, "read", side_effect=PermissionError):
            self.assertFalse(self.entry.change(True).available)
        with patch.object(self.store, "write", side_effect=PermissionError):
            self.assertFalse(self.entry.change(True).enabled)
        self.entry.change(True)
        with patch.object(self.store, "write", side_effect=PermissionError):
            self.assertTrue(self.entry.change(False).enabled)

    def test_registry_adapter_only_touches_own_value_in_current_user_run(self):
        fake = MagicMock()
        fake.QueryValueEx.return_value = (self.command, fake.REG_SZ)
        with patch.dict(sys.modules, {"winreg": fake}):
            reg = RunKey()
            self.assertEqual(reg.read(), self.command)
            fake.OpenKey.assert_called_once_with(fake.HKEY_CURRENT_USER, RUN_KEY, 0, fake.KEY_QUERY_VALUE)
            fake.CreateKeyEx.assert_not_called()
            reg.write(self.command)
            key = fake.CreateKeyEx.return_value.__enter__.return_value
            fake.CreateKeyEx.assert_called_once_with(fake.HKEY_CURRENT_USER, RUN_KEY, 0, fake.KEY_SET_VALUE)
            fake.SetValueEx.assert_called_once_with(key, VALUE_NAME, 0, fake.REG_SZ, self.command)
            reg.write(None)
            fake.DeleteValue.assert_called_once_with(
                fake.OpenKey.return_value.__enter__.return_value, VALUE_NAME
            )
            fake.DeleteKey.assert_not_called()
            fake.QueryValueEx.side_effect = FileNotFoundError
            self.assertIsNone(reg.read())
            fake.OpenKey.side_effect = FileNotFoundError
            self.assertIsNone(reg.write(None))

    @unittest.skipUnless(sys.platform == "win32", "Requires the Windows registry API")
    def test_native_roundtrip_in_private_hive(self):
        # RegLoadAppKey creates a handle-only hive at a temporary file, with
        # no mount or link to either the user's or the machine's startup keys.
        import ctypes as ct
        from ctypes import wintypes as w
        from types import SimpleNamespace
        import winreg

        loader = ct.WinDLL("advapi32").RegLoadAppKeyW
        loader.argtypes = w.LPCWSTR, ct.POINTER(w.HKEY), w.DWORD, w.DWORD, w.DWORD
        loader.restype = w.LONG
        root = w.HKEY()
        code = loader(str(self.folder / "test.hive"), ct.byref(root), winreg.KEY_READ | winreg.KEY_WRITE, 1, 0)
        if code:
            self.skipTest(f"Windows denied a private test hive ({code})")
        self.assertTrue(root.value)
        self.assertNotEqual(root.value, int(winreg.HKEY_CURRENT_USER))
        self.addCleanup(winreg.CloseKey, root.value)
        commands = (
            "KEY_QUERY_VALUE",
            "KEY_SET_VALUE",
            "REG_SZ",
            "OpenKey",
            "QueryValueEx",
            "CreateKeyEx",
            "SetValueEx",
            "DeleteValue",
        )
        isolated = SimpleNamespace(HKEY_CURRENT_USER=root.value, **{k: getattr(winreg, k) for k in commands})
        with patch.dict(sys.modules, {"winreg": isolated}):
            entry = LoginEntry(self.command, RunKey())
            self.assertFalse(entry.state().enabled)
            self.assertTrue(entry.change(True).enabled)
            with winreg.OpenKey(root.value, RUN_KEY) as key:
                self.assertEqual(winreg.QueryValueEx(key, VALUE_NAME), (self.command, winreg.REG_SZ))
            other = LoginEntry(r'"D:\新目录\fangyangPet.exe" --startup', RunKey())
            self.assertIn("另一份", other.state().detail)
            self.assertTrue(other.change(True).enabled)
            entry.change(False)
            self.assertTrue(other.state().enabled)
            self.assertFalse(other.change(False).enabled)
            with winreg.OpenKey(root.value, RUN_KEY) as key:
                self.assertEqual(winreg.QueryInfoKey(key)[1], 0)

    def test_login_cli_propagates_current_config_and_silences_failures(self):
        desktop = Mock()
        desktop.run_desktop.return_value = 0
        with patch.dict(sys.modules, {"gpu_rowlet.desktop": desktop}):
            self.assertEqual(cli.main(["--startup", "--config", str(self.config)]), 0)
        desktop.run_desktop.assert_called_once_with(
            Fleet([]), self.config.resolve(), pet_only=True, startup=True
        )
        self.config.write_text("broken JSON", encoding="utf-8")
        with patch("PySide6.QtWidgets.QMessageBox.critical", side_effect=AssertionError), patch.object(
            sys, "stderr", None
        ):
            self.assertEqual(cli.main(["--startup", "--config", str(self.config)]), 1)
        for option in ("--mock", "--gallery", "--once", "--test-ssh", "--pet-only"):
            with self.subTest(option=option), patch.object(sys, "stderr", StringIO()), self.assertRaises(
                SystemExit
            ):
                cli.main(["--startup", option])

    def test_no_login_permission_from_config_or_demo(self):
        self.config.write_text(json.dumps({"servers": [], "startup": True, "auto_quiet": False}), "utf-8")
        with patch.object(RunKey, "read", side_effect=AssertionError), patch.object(
            RunKey, "write", side_effect=AssertionError
        ):
            settings = load_fleet(self.config)
            self.assertFalse(settings.auto_quiet)
            save_fleet(settings, self.config)
            self.assertNotIn("startup", json.loads(self.config.read_text("utf-8")))
            self.assertFalse(LoginEntry.for_app(self.config, True).change(True).available)

    def test_preference_switch_and_rollback_without_editing_config(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        with patch.object(RunKey, "write", side_effect=AssertionError):
            window = Dashboard(Fleet([]), self.config, False)
            window.login = self.entry
            window.go("settings")
            window.show()
            app.processEvents()
            toggle = next(t for t in window.body.findChildren(Toggle) if t.accessibleName() == "开机自启动")
            self.assertFalse(toggle.isChecked())
            self.assertTrue(toggle.isEnabled())
            toggle.click()
            self.assertEqual(self.store.value, self.command)
            with patch.object(self.store, "write", side_effect=PermissionError):
                toggle.click()
                self.assertTrue(toggle.isChecked())
                self.assertIn("无法修改", toggle.accessibleDescription())
            toggle.click()
            self.assertFalse(toggle.isChecked())
            self.assertFalse(self.config.exists())
            window.hide()
            window.deleteLater()
            app.processEvents()
