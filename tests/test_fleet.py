from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

from gpu_rowlet.config import load_config, save_config
from gpu_rowlet.fleet import Fleet, FleetMonitor, _Source, load_fleet, mock_fleet, save_fleet
from gpu_rowlet.gpu import ComputeProcess, GpuSample, evaluate_status, status_from_remote_output
from gpu_rowlet.mock_client import MockGpuClient


class FleetFiles(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "config.json"

    def test_no_file_or_blank_file(self):
        self.assertEqual(load_fleet(self.path), Fleet([]))
        self.assertFalse(self.path.exists())
        self.path.write_text("{}", encoding="utf-8")
        self.assertEqual(load_fleet(self.path), Fleet([]))

    def test_new_and_missing_scale_default_to_66_percent_without_overwriting_saved_sizes(self):
        example = Path(__file__).resolve().parents[1] / "config.example.json"
        for fleet in (load_fleet(self.path), mock_fleet(), load_fleet(example)):
            self.assertEqual(fleet.scale, 0.66)
        self.path.write_text('{"servers": []}', encoding="utf-8")
        self.assertEqual(load_fleet(self.path).scale, 0.66)
        for scale in (0.5, 0.66, 1.0, 1.25, 2.2):
            save_fleet(Fleet([], scale=scale), self.path)
            self.assertEqual(load_fleet(self.path).scale, scale)

    def test_theme_preference_roundtrips_without_selecting_a_resolved_colour(self):
        for preference in ("dark", "light", "system"):
            save_fleet(Fleet([], theme=preference), self.path)
            self.assertEqual(load_fleet(self.path).theme, preference)
            self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["theme"], preference)
        with self.assertRaises(ValueError):
            Fleet([], theme="invalid")

    def test_legacy_import_is_read_only(self):
        contents = json.dumps({"host": "sample.invalid", "username": "alice", "identity_file": "test-key"})
        self.path.write_text(contents, encoding="utf-8")
        (server,) = load_fleet(self.path).servers
        self.assertEqual(server.owner, "alice")
        self.assertEqual(server.config.identity_file, self.path.parent / "test-key")
        self.assertEqual(self.path.read_text(encoding="utf-8"), contents)

    def test_round_trip_and_first_enabled_for_cli(self):
        one, two, _ = mock_fleet().servers
        fleet = Fleet(
            [replace(one, enabled=False), replace(two, owner="other")],
            theme="dark",
            idle_alerts=False,
            scale=1.35,
        )
        save_fleet(fleet, self.path)
        self.assertEqual(load_fleet(self.path), fleet)
        self.assertEqual(load_config(self.path), two.config)
        self.assertNotIn('"password":', self.path.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            save_config(two.config, self.path)
        self.assertEqual(load_fleet(self.path), fleet)

    def test_reject_nested_secret_and_duplicate_id(self):
        for servers in ([{"extra": {"passphrase": "unsafe"}}], [{"id": "same"}, {"id": "same"}]):
            self.path.write_text(json.dumps({"servers": servers}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_fleet(self.path)

    def test_failed_save_leaves_old_config_intact(self):
        self.path.write_text("{}", encoding="utf-8")
        with patch.object(Path, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                save_fleet(mock_fleet(), self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{}")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


CARDS = [GpuSample(i, f"GPU-{i}", 0, 0, 24000) for i in range(2)]
BOOT = "12345678-1234-5678-9abc-def012345678"
MINE = ComputeProcess("GPU-0", 12, "python", 1000, user="zyt", started_at=500, identity=f"{BOOT}:1250")
OTHER = replace(MINE, user="bob", pid=34)


def sample(*processes, cards=CARDS):
    return evaluate_status(cards, processes, 5, 512)


def _changes(fleet, server, before, after):
    source = _Source(server, Mock())
    source.observe(fleet, before, 0)
    return source.observe(fleet, after, 5)


class AlertChanges(unittest.TestCase):
    def setUp(self):
        self.fleet = replace(mock_fleet(), idle_minutes=0)
        self.server = self.fleet.servers[0]

    def test_multicard_pid_reported_once_and_other_user_ignored(self):
        before = sample(MINE, replace(MINE, gpu_uuid="GPU-1"), OTHER)
        idle, ended = _changes(self.fleet, self.server, before, sample())
        self.assertIn("GPU 0、GPU 1", idle[1])
        self.assertEqual(ended[1].count("12"), 1)
        self.assertNotIn("34", ended[1])
        self.assertIn("已结束", ended[0])

    def test_releasing_gpu_only_frees_card_until_process_really_exits(self):
        cpu_phase = replace(sample(), running_off_gpu=(MINE,))
        (freed,) = _changes(self.fleet, self.server, sample(MINE), cpu_phase)
        self.assertEqual(freed[0], "可以继续放羊了")
        self.assertFalse(_changes(self.fleet, self.server, cpu_phase, sample(MINE)))
        self.assertFalse(_changes(self.fleet, self.server, cpu_phase, cpu_phase))
        (ended,) = _changes(self.fleet, self.server, cpu_phase, sample())
        self.assertIn("已退出", ended[1])
        self.assertNotIn("成功", ended[1])

    def test_same_pid_moved_gpu_or_reused(self):
        only_process = replace(self.fleet, idle_alerts=False)
        moved = sample(replace(MINE, gpu_uuid="GPU-1"))
        self.assertFalse(_changes(only_process, self.server, sample(MINE), moved))
        for identity in (f"{BOOT}:1251", f"{BOOT[:-1]}9:1250"):
            reused = sample(replace(MINE, identity=identity))
            self.assertEqual(len(_changes(only_process, self.server, sample(MINE), reused)), 1)

    def test_clock_changes_and_missing_identity_do_not_imply_exit(self):
        for identity in (MINE.identity, None):
            shifted = sample(replace(MINE, started_at=501, identity=identity))
            self.assertFalse(_changes(self.fleet, self.server, sample(MINE), shifted))
            self.assertFalse(_changes(self.fleet, self.server, shifted, sample(MINE)))
        partial = replace(sample(replace(MINE, user=None, identity=None)), running_off_gpu=(MINE,))
        self.assertFalse(_changes(self.fleet, self.server, sample(MINE), partial))
        self.assertFalse(_changes(self.fleet, self.server, partial, sample(MINE)))
        self.assertEqual(len(_changes(self.fleet, self.server, partial, sample())), 2)

    def test_unreadable_foreign_pid_does_not_block_own_job_exit(self):
        head = (
            "__GPU__\n0, GPU-0, RTX, 1, 100, 24000\n1, GPU-1, RTX, 1, 100, 24000\n"
            "__PROCS__\nGPU-1, 24, other, 50\n"
        )
        before = status_from_remote_output(
            head + f"GPU-0, 12, python, 50\n__PS__\nv3|12|zyt|500|45|{BOOT}:1250|python|python\n",
            5,
            512,
        )
        after = status_from_remote_output(
            head + "__PS__\n__CHECK__\n12|gone\n",
            5,
            512,
            watching=[before.processes[-1]],
        )
        freed, ended = _changes(self.fleet, self.server, before, after)
        self.assertIn("GPU 0", freed[1])
        self.assertIn("PID 12", ended[1])

    def test_demo_fourth_poll_releases_card_and_exits_once(self):
        client = MockGpuClient(0)
        samples = [client.poll() for _ in range(5)]
        events = [_changes(self.fleet, self.server, a, b) for a, b in zip(samples, samples[1:])]
        self.assertEqual([len(e) for e in events], [0, 0, 2, 0])
        self.assertIn("GPU 2", events[2][0][1])
        self.assertIn("PID 27583 已退出", events[2][1][1])

    def test_incomplete_missing_or_replaced_devices_do_not_raise(self):
        for after in (
            replace(sample(), processes_complete=False),
            sample(cards=CARDS[1:]),
            sample(cards=[replace(CARDS[0], uuid="NEW"), CARDS[1]]),
        ):
            self.assertFalse(_changes(self.fleet, self.server, sample(MINE), after))

    def test_no_repeated_idle_alert_and_owner_change(self):
        self.assertFalse(_changes(self.fleet, self.server, sample(), sample()))
        foreign = replace(self.server, owner="viewer")
        self.assertFalse(_changes(replace(self.fleet, idle_alerts=False), foreign, sample(MINE), sample()))
        quiet = replace(self.fleet, idle_alerts=False, finish_alerts=False)
        self.assertFalse(_changes(quiet, self.server, sample(MINE), sample()))


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.servers = mock_fleet().servers
        self.monitor = FleetMonitor(Fleet(self.servers[:1], idle_minutes=0), mock=True)
        self.addCleanup(self.monitor.stop)
        self.alerts, self.results = [], []
        self.monitor.alert.connect(lambda *a: self.alerts.append(a))
        self.monitor.updated.connect(lambda *a: self.results.append(a))

    def wait_for(self, condition):
        until = monotonic() + 2
        while not condition() and monotonic() < until:
            self.app.processEvents()
            sleep(0.005)
        self.assertTrue(condition())

    def test_recovery_uses_last_complete_snapshot_and_settings_preserve_state(self):
        client = Mock()
        client.poll.side_effect = [
            sample(MINE),
            OSError("offline"),
            replace(sample(), processes_complete=False),
            sample(),
            sample(),
        ]
        with patch("gpu_rowlet.fleet.MockGpuClient", return_value=client) as make:
            self.monitor.start()
            self.wait_for(lambda: len(self.results) == 1)
            self.monitor.reconfigure(replace(self.monitor.fleet, theme="dark"))
            for n in range(2, 6):
                self.monitor.refresh()
                self.wait_for(lambda: len(self.results) == n)
                self.assertEqual(len(self.alerts), 0 if n <= 3 else 2)
            self.assertEqual(self.results[1][1:], (None, "offline"))
            make.assert_called_once_with(0)

    def test_password_only_change_rebuilds_and_polls_one_server(self):
        a, b = self.servers[:2]
        fleet = Fleet([a, b])
        self.monitor.reconfigure(fleet)
        old, other, fresh = Mock(), Mock(), Mock()
        old.poll.side_effect = OSError("authentication failed")
        other.poll.return_value = sample()
        fresh.poll.return_value = sample(MINE)
        with patch("gpu_rowlet.fleet.MockGpuClient", side_effect=[old, other, fresh]):
            self.monitor.start()
            self.wait_for(lambda: len(self.results) == 2)
            self.monitor.reconfigure(fleet, force=a.id)
            self.wait_for(lambda: len(self.results) == 3)
            self.assertEqual(self.results[-1], (a.id, sample(MINE), ""))
            old.poll.assert_called_once()
            other.poll.assert_called_once()
            fresh.poll.assert_called_once()

    def test_manual_refresh_while_busy_queues_one_non_overlapping_query(self):
        client = Mock()
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def delayed():
            started.set()
            release.wait(3)
            return sample()

        client.poll.side_effect = delayed
        with patch("gpu_rowlet.fleet.MockGpuClient", return_value=client):
            self.monitor.start()
            self.wait_for(started.is_set)
            for _ in range(5):
                self.monitor.refresh(self.servers[0].id)
                self.app.processEvents()
            client.poll.assert_called_once()
            release.set()
            self.wait_for(lambda: len(self.results) == 2)
            self.assertEqual(client.poll.call_count, 2)

    def test_slow_server_does_not_stall_others_or_update_after_removal(self):
        slow, fast = Mock(), Mock()
        release, done = Event(), Event()
        self.addCleanup(release.set)

        def delayed():
            release.wait(3)
            done.set()
            return sample()

        slow.poll.side_effect = delayed
        fast.poll.return_value = sample()
        a, b, c = self.servers
        self.monitor.reconfigure(Fleet([a, b, replace(c, enabled=False)]))
        with patch("gpu_rowlet.fleet.MockGpuClient", side_effect=[slow, fast]) as make:
            self.monitor.start()
            self.wait_for(lambda: len(self.results) == 1)
            self.assertEqual(self.results[0][0], b.id)
            self.monitor.refresh(a.id)
            self.app.processEvents()
            self.monitor.reconfigure(Fleet([b]))
            release.set()
            self.wait_for(done.is_set)
            self.monitor.refresh(b.id)
            self.wait_for(lambda: len(self.results) == 2)
            self.assertEqual(self.results[1][0], b.id)
            self.assertEqual(make.call_count, 2)
            slow.poll.assert_called_once()
            self.monitor.stop()
            self.monitor.refresh()
            self.app.processEvents()
            self.assertEqual(fast.poll.call_count, 2)


if __name__ == "__main__":
    unittest.main()
