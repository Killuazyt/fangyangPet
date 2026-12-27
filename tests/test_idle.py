from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from gpu_rowlet.fleet import _Source, Fleet, load_fleet, mock_fleet, save_fleet
from gpu_rowlet.gpu import ComputeProcess, GpuSample, evaluate_status
from gpu_rowlet.idle import IDLE_TITLE, MAX_MINUTES, IdleWatch, format_filter, gpu_filter


def sample(*busy, missing=(), unknown=(), bad=False, uuids=("A", "B", "C")):
    cards = [
        GpuSample(i, key, None if i in unknown else 88 if i in busy else 5, 512, 24576)
        for i, key in enumerate(uuids)
        if i not in missing
    ]
    return evaluate_status(cards, [], 5, 512, processes_complete=not bad)


class ConfigTests(unittest.TestCase):
    def test_old_config_defaults_new_settings_and_save(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "fleet.json"
            data = {"version": 2, "servers": [{"host": "fake.invalid", "username": "alice"}]}
            path.write_text(json.dumps(data), encoding="utf-8")
            options = load_fleet(path)
            (server,) = options.servers
            self.assertEqual(options.idle_minutes, 5)
            self.assertTrue(options.idle_windows and options.failure_alerts and options.connection_alerts)
            self.assertTrue(options.fullscreen_idle)
            self.assertTrue(options.center_idle)
            self.assertFalse(options.initial_idle)
            self.assertIsNone(server.idle_minutes)
            self.assertEqual(server.idle_gpus, ())
            options = replace(
                options,
                servers=[replace(server, idle_minutes=0, idle_gpus=(3, 1, 2, 1))],
                initial_idle=True,
                idle_windows=False,
                fullscreen_idle=False,
                center_idle=False,
                idle_minutes=13,
                failure_alerts=False,
                connection_alerts=False,
            )
            save_fleet(options, path)
            self.assertEqual(load_fleet(path), options)
            self.assertEqual(load_fleet(path).servers[0].idle_gpus, (1, 2, 3))

    def test_invalid_durations_and_filters(self):
        server = mock_fleet().servers[0]
        for bad in (True, -1, "5", MAX_MINUTES + 1, 1.5, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Fleet([], idle_minutes=bad)
            with self.assertRaises(ValueError):
                replace(server, idle_minutes=bad)
        for bad in ("-1", "2,foo", "2-1", "2-9999", "1:4", ["0"], [-1], [False], None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gpu_filter(bad)
        self.assertEqual(gpu_filter(" 4，0, 6-7、2-4 10 "), (0, 2, 3, 4, 6, 7, 10))
        self.assertEqual(format_filter(gpu_filter(" 4，0, 6-7、2-4 10 ")), "0, 2-4, 6-7, 10")
        self.assertEqual(gpu_filter(" "), ())


class IdleTests(unittest.TestCase):
    def setUp(self):
        self.watch = IdleWatch()
        self.check = self.watch.sample

    def test_five_minute_default_no_early_alarm_rearms_on_use(self):
        self.assertEqual(self.check(sample(0, 2), 0), [])
        for at in range(10, 310, 30):
            self.assertEqual(self.check(sample(), at), [])
            self.assertEqual(self.watch.deadline, 310)
        self.assertEqual(self.check(sample(), 309.999), [])
        self.assertIn("4:59", self.watch.notes["A"])
        self.assertEqual(self.check(sample(), 310), [0, 2])
        self.assertIsNone(self.watch.deadline)
        for at in (315, 320, 330, 370, 400):
            self.assertFalse(self.check(sample(), at))
        self.check(sample(2), 401)
        self.assertEqual(self.check(sample(), 405, minutes=0), [2])

    def test_no_timer_only_notification_and_busy_resets(self):
        self.check(sample(0), 0)
        self.check(sample(), 10, minutes=1)
        self.check(sample(), 40, minutes=1)
        self.assertEqual(self.check(sample(0), 70, minutes=1), [])
        self.check(sample(), 80, minutes=1)
        self.check(sample(), 110, minutes=1)
        self.assertEqual(self.check(sample(), 139.999, minutes=1), [])
        self.assertEqual(self.check(sample(), 140, minutes=1), [0])

    def test_unknown_missing_and_dropped_samples(self):
        for gap in (None, sample(bad=True), sample(unknown=(0,)), sample(missing=(0,))):
            self.watch.clear()
            self.check(sample(0, 1), 0)
            self.check(sample(), 5, minutes=1)
            self.assertFalse(self.check(gap, 35, minutes=1))
            self.assertEqual(
                self.check(sample(), 65, minutes=1), [] if gap is None or not gap.processes_complete else [1]
            )
            self.check(sample(), 95, minutes=1)
            self.assertIn(0, self.check(sample(), 125, minutes=1))

    def test_gap_after_sleep_does_not_count_and_notified_survives_gap(self):
        self.check(sample(1), 10)
        self.check(sample(), 20)
        self.assertFalse(self.check(sample(), 420))
        self.assertEqual(self.watch.deadline, 720)
        self.assertEqual(self.check(sample(), 425, minutes=0), [1])
        self.check(None, 430)
        self.assertFalse(self.check(sample(), 440, minutes=0))

    def test_initial_and_filtered_per_card(self):
        self.assertFalse(self.check(sample(), 10, minutes=0))
        self.assertEqual(self.check(sample(), 15, minutes=0, indices=(1,), initial=True), [1])
        self.assertFalse(self.check(sample(), 20, minutes=0, indices=(1,), initial=True))
        self.assertEqual(self.check(sample(), 25, minutes=0, indices=(0, 1), initial=True), [0])
        self.assertFalse(self.check(sample(), 30, minutes=0, enabled=False))
        self.assertFalse(self.watch.notes)
        self.assertFalse(self.check(sample(), 40, minutes=0, initial=False))

    def test_turning_off_initial_stops_only_timers_without_prior_use(self):
        self.check(sample(1), 0, minutes=1, initial=True)
        self.check(sample(), 5, minutes=1, initial=True)
        self.check(sample(), 35, minutes=1, initial=False)
        self.assertEqual(self.check(sample(), 65, minutes=1, initial=False), [1])

    def test_replaced_gpu_cannot_inherit_old_card_timer(self):
        self.check(sample(0), 10)
        self.check(sample(), 20)
        self.assertFalse(self.check(sample(uuids=("X", "B", "C")), 40, minutes=0))
        self.assertFalse(self.check(sample(uuids=("C", "B", "A")), 50, minutes=0))

    def test_low_load_is_not_idle_with_gpu_process_or_excess_memory(self):
        a = GpuSample(0, "A", 0, 0, 24000)
        p = ComputeProcess("A", 23, "python", 0, "alice")
        for s in (
            evaluate_status([a], [p], 5, 512),
            evaluate_status([replace(a, memory_used_mb=513)], [], 5, 512),
            evaluate_status([replace(a, utilization_gpu=6)], [], 5, 512),
        ):
            self.assertFalse(self.check(s, 5, initial=True, minutes=0))
        self.assertEqual(self.check(evaluate_status([a], [], 5, 512), 10, minutes=0), [0])

    def test_servers_do_not_share_state_and_override_beats_global(self):
        fleet = replace(mock_fleet(), idle_minutes=1)
        s1, s2, _ = fleet.servers
        a = _Source(replace(s1, idle_minutes=0, idle_gpus=(0,)), Mock())
        b = _Source(s2, Mock())
        a.observe(fleet, sample(0, 2), 0)
        b.observe(fleet, sample(1), 0)
        ((title, detail),) = a.observe(fleet, sample(), 5)
        self.assertEqual(title, IDLE_TITLE)
        self.assertIn("GPU 0", detail)
        self.assertNotIn("GPU 2", detail)
        for i in range(5, 65, 5):
            self.assertFalse(b.observe(fleet, sample(), i))
        ((title, detail),) = b.observe(fleet, sample(), 65)
        self.assertIn("GPU 1 已连续空闲 1 分钟", detail)
        self.assertIn(s2.name, detail)
        self.assertNotIn(s1.name, detail)


if __name__ == "__main__":
    unittest.main()
