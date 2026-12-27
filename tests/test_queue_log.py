"""Log display stays local, bounded and explicitly requested."""

from __future__ import annotations

import base64
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from gpu_rowlet.dashboard import Dashboard
from gpu_rowlet.dispatch import MARKER
from gpu_rowlet.fleet import mock_fleet
from gpu_rowlet.plans import Plan, TrainingSpec
from gpu_rowlet.queue_log import LogTail, parse_tail, tail, MAX_BYTES
from gpu_rowlet.ssh_client import SshResult


class RecentOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.server = mock_fleet().servers[0]
        spec = TrainingSpec("标题", "~/run", "python -u experiment.py", (0,), 0)
        self.p = replace(
            Plan.create(self.server, spec),
            phase="done",
            selected=(0,),
            run_key="570@12345678-4321-1234-4321-123456789012:974",
        )

    def line(self, raw, **overrides):
        obj = dict(
            id=self.p.request_id,
            key=self.p.run_key,
            state="tail",
            earlier=False,
            data=base64.b64encode(raw).decode("ascii"),
        )
        return MARKER + json.dumps(dict(obj, **overrides))

    def test_payload_has_no_secret_path_or_training_command(self):
        data = "\x1b[32m进度\x1b[0m 99%\r完成\n<test>&\x00\u202e"
        wire = SshResult(0, "hello\n" + self.line(data.encode()) + "\n", "")
        with patch("gpu_rowlet.queue_log.run_paramiko_command", return_value=wire) as send:
            result = tail(self.server, self.p)
            self.assertEqual(result.text, "进度 99%\n完成\n<test>&")
            self.assertNotIn("进度", repr(result))
            self.assertEqual(
                json.loads(send.call_args.kwargs["input_data"]),
                dict(action="tail", key=self.p.run_key, id=self.p.request_id, indices=[0]),
            )
            self.assertNotIn(self.p.spec.command, send.call_args.args[1])
            self.assertNotIn(self.p.spec.directory, send.call_args.args[1])
            self.assertTrue(tail(None, self.p).error)
            self.assertTrue(tail(replace(self.server, enabled=False), self.p).error)
            self.assertTrue(tail(self.server, self.p.pause()).error)
            send.assert_called_once()

    def test_truncated_or_mismatched_result(self):
        body = b"PRIVATE"
        row = self.line(body)
        for bad in (
            "",
            MARKER + "[",
            row + "\n" + row,
            self.line(body, key="other"),
            self.line(body, id="other"),
            self.line(body, earlier=0),
            self.line(body, data="#"),
            self.line(b"x" * (MAX_BYTES + 1)),
        ):
            result = parse_tail(bad, self.p)
            self.assertTrue(result.error)
            self.assertFalse(result.text)
            self.assertNotIn("PRIVATE", repr(result))
        result = parse_tail(self.line(b"partial\nok", earlier=True), self.p)
        self.assertTrue(result.earlier)
        self.assertEqual(result.text, "ok")

    def open_details(self, mock=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Construct a dashboard only, without starting its monitor.
        w = self.w = Dashboard(mock_fleet(), Path(tmp.name) / "unused.json", mock)

        def close():
            if w.dialog:
                w.dialog.reject()
            w.queue.stop()
            w.hide()
            w.deleteLater()
            self.app.processEvents()

        self.addCleanup(close)
        w.queue.plans = [self.p]
        w.queue.running = True
        w.open_plan(item=self.p, readonly=True)
        self.app.processEvents()
        return w.dialog

    def wait_for(self, condition):
        end = monotonic() + 2
        while not condition() and monotonic() < end:
            QTest.qWait(20)
        self.assertTrue(condition())

    def test_only_user_action_fetches_and_hiding_discards_private_output(self):
        value = LogTail("<script>visible only here</script>")
        with patch("gpu_rowlet.log_view.tail", return_value=value) as fetch:
            d = self.open_details()
            fetch.assert_not_called()
            d.output_button.click()
            self.wait_for(lambda: not d.logs.timer.isActive())
            self.assertEqual(d.logs.output.toPlainText(), value.text)
            self.assertTrue(d.logs.output.isReadOnly())
            fetch.assert_called_once()
            self.assertFalse(self.w.events)
            d.output_button.click()
            self.assertFalse(d.logs.output.toPlainText())
            d.output_button.click()
            self.wait_for(lambda: not d.logs.timer.isActive())
            d.hide()
            d.show()
            self.assertFalse(d.logs.output.toPlainText())
            self.assertEqual(fetch.call_count, 2)
            self.assertFalse(self.w.path.exists())

    def test_delayed_read_cannot_repopulate_hidden_window(self):
        gate = Event()

        def read(*args):
            gate.wait(1)
            return LogTail("late")

        with patch("gpu_rowlet.log_view.tail", side_effect=read):
            d = self.open_details()
            d.output_button.click()
            self.assertTrue(d.logs.timer.isActive())
            d.hide()
            gate.set()
            self.wait_for(lambda: not d.logs._thread.is_alive())
            d.show()
            self.app.processEvents()
            d.logs.collect()
            self.assertFalse(d.logs.timer.isActive())
            self.assertFalse(d.logs.output.toPlainText())

    def test_demo_cannot_request_logs(self):
        with patch("gpu_rowlet.log_view.tail") as request:
            d = self.open_details(mock=True)
            self.assertIsNone(d.logs)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
