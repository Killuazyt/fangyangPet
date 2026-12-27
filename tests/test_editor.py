"""Offline editor tests. No SSH transport or Windows credential store is used."""

from __future__ import annotations

import os
from dataclasses import replace
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from gpu_rowlet import server_editor
from gpu_rowlet.fleet import mock_fleet
from gpu_rowlet.ssh_client import SshResult


class EditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        def stub(name):
            replacement = patch.object(server_editor, name)
            self.addCleanup(replacement.stop)
            return replacement.start()

        self.client = stub("SshGpuClient")
        self.read = stub("get_password")
        self.write = stub("set_password")
        self.delete = stub("delete_password")

    def settle(self, editor):
        end = time.monotonic() + 2
        while editor._request is not None and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)
        self.assertIsNone(editor._request)

    def test_mock_save_never_touches_system_credentials_or_server(self):
        editor = server_editor.ServerEditor(None, mock=True)
        editor.host.setText("node.invalid")
        editor.username.setText("trainer")
        editor.auth.button(1).click()
        editor.password.setText("unsaved")
        editor.test.click()
        self.settle(editor)
        self.assertIn("模拟", editor.status.text())
        editor.accept()
        self.settle(editor)
        self.assertEqual(editor.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(editor.result_server.name, "node.invalid")
        self.assertEqual(editor.result_server.owner, "trainer")
        self.assertNotIn("unsaved", repr(editor.result_server))
        self.assertIsNone(editor.created_credential)
        self.read.assert_not_called()
        self.write.assert_not_called()
        self.delete.assert_not_called()
        self.client.assert_not_called()

    def test_idle_override_filter_and_revert_to_global(self):
        s = replace(mock_fleet().servers[0], idle_minutes=0, idle_gpus=(1, 2, 3, 5))
        editor = server_editor.ServerEditor(s, mock=True)
        self.assertEqual(editor.idle_gpus.text(), "1-3, 5")
        self.assertEqual(editor.idle_minutes.text(), "0")
        editor.idle_gpus.setText("5-2")
        editor.accept()
        self.assertIn("编号", editor.status.text())
        self.assertIsNone(editor.result_server)
        editor.idle_gpus.clear()
        editor.idle_minutes.setText("10081")
        editor.accept()
        self.assertIn("10080", editor.status.text())
        editor.idle_minutes.clear()
        editor.accept()
        self.settle(editor)
        self.assertEqual(editor.result_server, replace(s, idle_minutes=None, idle_gpus=()))

    def test_password_test_then_save(self):
        server = mock_fleet().servers[0]
        editor = server_editor.ServerEditor(server)
        editor.password.setText("unsaved")
        editor.name.setText("训练")
        editor.owner.setText("owner")
        editor.poll.setValue(10)
        editor.enabled.setChecked(False)
        test = self.client.return_value.test_connection
        test.return_value = SshResult(0, "GPU 0: test\nGPU 1: test", "")
        editor.test.click()
        self.settle(editor)
        self.assertIn("2 张", editor.status.text())
        test.assert_called_once_with(password="unsaved")
        self.assertIsNone(editor.created_credential)
        self.write.assert_not_called()
        self.read.side_effect = [None, "unsaved"]
        editor.accept()
        self.settle(editor)
        result = editor.result_server
        self.assertEqual((result.name, result.id, result.owner), ("训练", server.id, "owner"))
        self.assertFalse(result.enabled)
        self.assertEqual(result.config.poll_interval_seconds, 10)
        self.assertEqual(editor.password.text(), "")
        self.assertNotEqual(result.config.credential_service, server.config.credential_service)
        self.assertEqual(
            editor.created_credential, (result.config.credential_service, result.config.credential_key)
        )
        self.write.assert_called_once_with(*editor.created_credential, "unsaved")
        self.read.assert_called_with(*editor.created_credential)
        self.delete.assert_not_called()

    def test_changing_password_preserves_other_profiles_and_rollback_target(self):
        server = mock_fleet().servers[0]
        shared = (server.config.credential_service, server.config.credential_key)
        vault = {shared: "initial"}
        self.read.side_effect = lambda service, key: vault.get((service, key))
        self.write.side_effect = lambda service, key, value: vault.__setitem__((service, key), value)
        first = server_editor.ServerEditor(server)
        first.password.setText("first")
        first.accept()
        self.settle(first)
        second = server_editor.ServerEditor(replace(server, id="another"))
        second.password.setText("second")
        second.accept()
        self.settle(second)
        retry = server_editor.ServerEditor(first.result_server)
        retry.password.setText("third")
        retry.accept()
        self.settle(retry)
        self.assertEqual(len(vault), 4)
        self.assertEqual(vault.pop(retry.created_credential), "third")
        self.assertEqual(vault[first.created_credential], "first")
        self.assertEqual(vault[second.created_credential], "second")
        self.assertEqual(vault[shared], "initial")

    def test_failed_readback_only_deletes_new_credential(self):
        server = mock_fleet().servers[0]
        editor = server_editor.ServerEditor(server)
        editor.password.setText("new")
        self.read.side_effect = [None, "corrupt"]
        editor.accept()
        self.settle(editor)
        self.assertIsNone(editor.result_server)
        self.assertIsNone(editor.created_credential)
        self.assertIn("校验失败", editor.status.text())
        service, key, _ = self.write.call_args.args
        self.assertNotEqual(service, server.config.credential_service)
        self.delete.assert_called_once_with(service, key)

    def test_fingerprint_change_is_distinct_from_unknown_host(self):
        editor = server_editor.ServerEditor(mock_fleet().servers[0])
        test = self.client.return_value.test_connection
        test.return_value = SshResult(
            1, "", "服务器主机密钥与 known_hosts 不符。请联系管理员核实指纹后再连接。"
        )
        editor.test.click()
        self.settle(editor)
        self.assertIn("冒充风险", editor.status.text())
        self.assertNotIn("接受", editor.status.text())
        test.return_value = SshResult(1, "", "尚未信任此主机。请先用 SSH 核对主机指纹并加入 known_hosts。")
        editor.test.click()
        self.settle(editor)
        self.assertIn("尚未信任", editor.status.text())

    def test_reuse_credentials_only_for_current_endpoint(self):
        editor = server_editor.ServerEditor(mock_fleet().servers[0])
        editor.password.setText("for previous endpoint")
        editor.host.setText("other.invalid")
        self.assertEqual(editor.password.text(), "")
        editor.username.setText("alice")
        editor.port.setValue(2200)
        self.read.return_value = None
        editor.accept()
        self.settle(editor)
        self.assertIsNone(editor.result_server)
        self.assertIn("凭据", editor.status.text())
        self.read.assert_called_once_with(editor.config.credential_service, "alice@other.invalid:2200")
        self.read.return_value = "saved"
        editor.accept()
        self.settle(editor)
        self.assertEqual(editor.result_server.owner, "alice")
        self.assertIsNone(editor.created_credential)
        self.write.assert_not_called()

    def test_bad_host_or_missing_key_does_not_connect(self):
        editor = server_editor.ServerEditor(None)
        editor.host.setText("node.invalid:22")
        editor.username.setText("trainer")
        editor.test.click()
        self.assertIn("端口", editor.status.text())
        editor.host.setText("node.invalid")
        editor.test.click()
        self.settle(editor)
        self.assertIn("私钥", editor.status.text())
        self.client.assert_not_called()

    def test_cancel_discards_test_result(self):
        editor = server_editor.ServerEditor(mock_fleet().servers[0])
        started = Event()
        release = Event()
        finished = Event()

        def delayed_test(**kwargs):
            started.set()
            release.wait(2)
            return SshResult(0, "GPU 0: test", "")

        self.client.return_value.test_connection.side_effect = delayed_test
        editor.test.click()
        self.assertTrue(started.wait(2))
        request = editor._request
        request.finished.connect(lambda *_: finished.set())
        editor.reject()
        release.set()
        end = time.monotonic() + 2
        while not finished.is_set() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)
        self.assertTrue(finished.is_set())
        self.assertNotIn("连接成功", editor.status.text())
        self.assertIsNone(editor.result_server)
        self.write.assert_not_called()
