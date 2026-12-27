from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gpu_rowlet import __main__ as cli
from gpu_rowlet.fleet import Fleet, mock_fleet
from gpu_rowlet.mock_client import MockGpuClient
from gpu_rowlet.ssh_client import SshResult


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.json"
        ssh = patch.object(cli, "SshGpuClient", autospec=True)
        self.ssh = ssh.start()
        self.addCleanup(ssh.stop)

    def invoke(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--config", str(self.path), *args])
        return code, out.getvalue(), err.getvalue()

    def test_mock_never_loads_real_config_or_ssh(self):
        self.path.write_text("invalid JSON", encoding="utf-8")
        with patch.object(cli, "load_fleet", side_effect=AssertionError):
            code, out, err = self.invoke("--mock", "--once")
            self.assertEqual((code, err), (0, ""))
            records = json.loads(out)["servers"]
            self.assertEqual([len(row["gpus"]) for row in records], [4, 2, 2])
            self.assertEqual([row["idle_indices"] for row in records], [[1, 3], [1], []])
            for sensitive in ("train.py", "zyt", "node-01.invalid", "GPU-mock", "command"):
                self.assertNotIn(sensitive, out)
            self.assertEqual(self.invoke("--mock", "--test-ssh"), (0, "mock mode: SSH test skipped\n", ""))
        self.ssh.assert_not_called()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "invalid JSON")

    def test_by_id_and_name_returns_single_legacy_format(self):
        for selector in ("demo-2", "视觉实验室"):
            code, out, err = self.invoke("--mock", "--once", "--server", selector)
            self.assertEqual((code, err), (0, ""))
            data = json.loads(out)
            self.assertEqual(set(data), {"any_idle", "idle_indices", "busy_indices", "message"})
            self.assertEqual(data["idle_indices"], [1])

    def test_legacy_host_test_ssh_and_ssh_code(self):
        self.path.write_text(
            json.dumps({"host": "sample.invalid", "username": "alice", "auth_method": "password"})
        )
        self.ssh.return_value.test_connection.return_value = SshResult(7, "GPU 0", "mock error")
        self.assertEqual(self.invoke("--test-ssh"), (7, "GPU 0\n", "mock error\n"))
        self.ssh.return_value.poll.return_value = MockGpuClient(2).poll()
        code, out, _ = self.invoke("--once")
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["any_idle"])
        self.assertNotIn("sample.invalid", out)

    def test_partial_failure_respects_disabled_servers_and_redacts_errors(self):
        a, b, c = mock_fleet().servers
        fleet = Fleet([a, replace(b, enabled=False), c])

        def connect(config, owner):
            client = Mock()
            if config == a.config:
                client.poll.side_effect = RuntimeError("private user command")
            else:
                client.poll.return_value = MockGpuClient(2).poll()
            return client

        self.ssh.side_effect = connect
        with patch.object(cli, "load_fleet", return_value=fleet):
            code, out, err = self.invoke("--once")
            self.assertNotIn("private user command", out + err)
            self.assertEqual(code, 1)
            first, last = json.loads(out)["servers"]
            self.assertIn("error", first)
            self.assertEqual(last["id"], c.id)
            self.assertEqual(self.ssh.call_count, 2)
            self.assertEqual(self.invoke("--once", "--server", b.id)[0], 1)
            self.assertEqual(self.ssh.call_count, 2)

    def test_multi_test_ssh_runs_each_enabled_server(self):
        self.ssh.return_value.test_connection.return_value = SshResult(0, "GPU 0", "")
        with patch.object(cli, "load_fleet", return_value=mock_fleet()):
            code, out, err = self.invoke("--test-ssh")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(out.count("GPU 0"), 3)
            self.assertIn("推理节点", out)
            self.assertEqual(self.ssh.return_value.test_connection.call_count, 3)

    def test_no_silent_fallback_on_bad_selector_or_empty_config(self):
        a, b, _ = mock_fleet().servers
        self.assertEqual(self.invoke("--once")[0], 1)
        with patch.object(cli, "load_fleet", return_value=Fleet([a, replace(b, name=a.name)])):
            for selector in ("missing", a.name):
                self.assertEqual(self.invoke("--test-ssh", "--server", selector)[0], 1)
        self.ssh.assert_not_called()

    def test_gallery_is_independent_of_config_and_server_access(self):
        gallery = Mock()
        gallery.run_gallery.return_value = 0
        with patch.dict(sys.modules, {"gpu_rowlet.gallery": gallery}), patch.object(
            cli, "load_fleet", side_effect=AssertionError
        ):
            self.assertEqual(self.invoke("--gallery"), (0, "", ""))
        gallery.run_gallery.assert_called_once_with()
        self.ssh.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_gui_receives_isolated_demo_and_pet_only_flag(self):
        desktop = Mock()
        desktop.run_desktop.return_value = 0
        with patch.dict(sys.modules, {"gpu_rowlet.desktop": desktop}):
            self.assertEqual(self.invoke("--mock", "--pet-only"), (0, "", ""))
            desktop.run_desktop.assert_called_once_with(mock_fleet(), self.path.resolve(), True, True)
            self.assertEqual(self.invoke(), (0, "", ""))
            desktop.run_desktop.assert_called_with(Fleet([]), self.path.resolve(), False, False)
        self.assertFalse(self.path.exists())
        self.ssh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
