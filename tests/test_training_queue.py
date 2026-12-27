"""Functional queue checks. Never open an SSH connection or execute user commands."""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gpu_rowlet.dispatch import MARKER, Reply, decode, dispatch
from gpu_rowlet.fleet import Fleet, mock_fleet
from gpu_rowlet.gpu import GpuSample, ComputeProcess, evaluate_status
from gpu_rowlet.jobs import Run
from gpu_rowlet.plan_store import PlanStore
from gpu_rowlet.plans import Plan, Slot, TrainingSpec, WaitWindow
from gpu_rowlet.ssh_client import SshResult
from gpu_rowlet.training_queue import TrainingQueue

BOOT = "12345678-4321-1234-4321-123456789001"
KEY = "500@" + BOOT + ":1000"
IDS = [f"GPU-a011aa0b-f0c1-4b79-8ca1-5d2dff6a000{i}" for i in range(4)]


def snapshot(idle=(0, 1, 2, 3), *, boot=BOOT, missing=(), complete=True, runs=(), alt=None, compute=()):
    cards = [
        GpuSample(
            i, alt.get(i, uid) if alt else uid, 3 if i in idle else 90, 50 if i in idle else 14000, 24000, "RTX"
        )
        for i, uid in enumerate(IDS)
        if i not in missing
    ]
    procs = [ComputeProcess(IDS[i], 200 + i, "python", 2, "alice") for i in compute]
    return replace(evaluate_status(cards, procs, 5, 512, processes_complete=complete), boot_id=boot, runs=runs)


def spec(indices=(), count=1, command="python train.py"):
    return TrainingSpec("测试训练", "~/work dir", command, indices, count)


class Rules(unittest.TestCase):
    def test_selection_and_input_checks(self):
        fixed = spec("0,2-3", 0)
        self.assertEqual(fixed.required, 3)
        self.assertIn("0, 2-3", fixed.condition)
        self.assertEqual(spec((), 3).condition, "任意 3 张")
        self.assertEqual(spec((0, 1, 3), 2).required, 2)
        self.assertNotIn("python", repr(fixed))
        self.assertNotIn("work dir", repr(fixed))
        for choose, n in [((), 0), ((1,), 2), ((1, 1), 2), ((-1,), 1), ((), True), ((), 129)]:
            with self.subTest(choose=choose, n=n), self.assertRaises(ValueError):
                spec(choose, n)
        for value in (
            "",
            " \n# nothing",
            "a\0b",
            "nohup python train.py",
            "python -u train.py &",
            "conda activate test && nohup python train.py",
            "CUDA_VISIBLE_DEVICES=0 python train.py",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                spec(command=value)
        valid = spec(
            command="source ~/miniconda3/etc/profile.d/conda.sh && conda activate cv\n"
            'torchrun --nproc_per_node="$FANGYANG_GPU_COUNT" train.py 2>&1'
        )
        self.assertIn("torchrun", valid.command)
        for path in ("relative", "../wrong", r"C:\models"):
            with self.assertRaises(ValueError):
                replace(valid, directory=path)

    def test_each_physical_card_must_reach_the_threshold(self):
        window = WaitWindow(0)
        condition = spec((0, 1, 2), 2)
        for t in range(0, 301, 30):
            result = window.observe(
                condition, snapshot((0, 3) if t < 150 else (0, 2, 3)), t, minutes=5, interval=30
            )
            self.assertFalse(result)
        self.assertEqual(window.progress.ready, 1)
        self.assertEqual(window.progress.deadline, 450)
        self.assertIn("2:30", window.progress.caption(300))
        self.assertIn("GPU 0、2", window.progress.caption(300))
        self.assertIn("GPU 0    5:00", window.detail(300))
        self.assertIn("GPU 2    2:30", window.detail(300))
        self.assertNotIn("GPU 3", window.detail(300))
        self.assertIn("复核", window.progress.caption(450))
        for t in range(330, 450, 30):
            self.assertFalse(window.observe(condition, snapshot((0, 2, 3)), t, minutes=5, interval=30))
        self.assertEqual(
            window.observe(condition, snapshot((0, 2, 3)), 450, minutes=5, interval=30),
            (Slot(0, IDS[0]), Slot(2, IDS[2])),
        )

    def test_unknown_telemetry_gaps_stale_samples_and_device_changes(self):
        wanted = spec((1,), 0)
        for mid in (
            None,
            snapshot(complete=False),
            snapshot(boot=""),
            snapshot(boot="new"),
            snapshot((0,)),
            snapshot(missing=(1,)),
            snapshot(alt={1: "replacement"}),
            snapshot(compute=(1,)),
            snapshot(alt={1: IDS[0]}),
            snapshot(alt={1: None}),
        ):
            w = WaitWindow(0)
            w.observe(wanted, snapshot(), 0, minutes=1, interval=30)
            w.observe(wanted, mid, 30, minutes=1, interval=30)
            self.assertFalse(w.observe(wanted, snapshot(), 60, minutes=1, interval=30), repr(mid))
        w = WaitWindow(20)
        for t, started in ((22, 17), (100, 30)):
            self.assertFalse(w.observe(wanted, snapshot(), t, minutes=0, interval=30, sample_started=started))
        self.assertFalse(w.observe(wanted, snapshot(), 101, minutes=1, interval=30))
        self.assertFalse(w.observe(wanted, snapshot(), 900, minutes=1, interval=30))
        self.assertFalse(w.observe(wanted, snapshot(), 901, minutes=1, interval=30))
        self.assertTrue(w.observe(wanted, snapshot(), 902, minutes=0, interval=30))

    def test_display_follows_current_candidates_and_never_counts_an_outage(self):
        w = WaitWindow(0)
        rule = spec((), 1)
        w.observe(rule, snapshot((2,)), 0, minutes=1, interval=30)
        w.observe(rule, snapshot((1, 2)), 30, minutes=1, interval=30)
        self.assertIn("GPU 2", w.progress.caption(36))
        self.assertIn("备选", w.detail(36))
        w.observe(rule, snapshot((1,)), 60, minutes=1, interval=30)
        self.assertNotIn("GPU 2", w.detail(60))
        self.assertIn("0:30", w.progress.caption(60))
        w.observe(rule, None, 90, minutes=1, interval=30)
        self.assertIn("中断", w.detail(90))
        self.assertNotIn("GPU 1", w.detail(90))

    def test_fixed_indices_and_other_active_requests(self):
        w = WaitWindow(0)
        self.assertFalse(w.observe(spec((1, 2), 0), snapshot(), 0, minutes=0, interval=5, reserved=(2,)))
        self.assertFalse(w.observe(spec((1, 2), 0), snapshot((1, 3)), 1, minutes=0, interval=5))
        self.assertFalse(w.observe(spec((1, 2), 0), snapshot((2, 3)), 2, minutes=0, interval=5))
        self.assertEqual(
            w.observe(spec((), 2), snapshot(), 3, minutes=0, interval=5, reserved=(0, 1)),
            (Slot(2, IDS[2]), Slot(3, IDS[3])),
        )


class Transport(unittest.TestCase):
    def setUp(self):
        self.s = mock_fleet().servers[0]
        self.p = replace(Plan.create(self.s, spec(), arm=True), phase="sending", selected=(0,))
        self.ack = MARKER + json.dumps(
            {"id": self.p.request_id, "state": "started", "key": KEY, "indices": [0]}
        )

    def test_scoped_requests_and_no_command_in_ssh_argv(self):
        with patch("gpu_rowlet.dispatch.run_paramiko_command", return_value=SshResult(0, self.ack, "")) as run:
            self.assertEqual(dispatch(self.s, self.p, (Slot(0, IDS[0]),), BOOT), Reply("started", KEY))
            args = run.call_args
            self.assertNotIn(self.p.spec.command, args.args[1])
            body = json.loads(args.kwargs["input_data"])
            self.assertEqual(body["command"], self.p.spec.command)
            self.assertEqual(body["gpus"], [[0, IDS[0]]])
            self.assertEqual(body["boot"], BOOT)
            self.assertEqual(dispatch(self.s, self.p, verify=True), Reply("started", KEY))
            self.assertEqual(
                json.loads(run.call_args.kwargs["input_data"]), {"id": self.p.request_id, "action": "check"}
            )
            run.reset_mock()
            self.assertEqual(dispatch(self.s, self.p, (Slot(2, IDS[2]),), BOOT).state, "invalid")
            self.assertEqual(
                dispatch(mock_fleet().servers[1], self.p, (Slot(0, IDS[0]),), BOOT).state, "invalid"
            )
            self.assertEqual(dispatch(self.s, self.p.pause(), (Slot(0, IDS[0]),), BOOT).state, "invalid")
            run.assert_not_called()

    def test_malformed_and_foreign_receipts_do_not_mean_success(self):
        for actual in (
            "",
            MARKER + "no",
            MARKER + "[]",
            self.ack.replace(KEY, "junk"),
            self.ack.replace(self.p.request_id, "foreign"),
            self.ack + "\n" + self.ack,
            self.ack.replace("[0]", "[2]"),
            MARKER + '{"state":"busy"}',
        ):
            self.assertEqual(decode(actual, self.p), Reply("unknown"))
        self.assertEqual(decode("motd\n" + self.ack + "\n", self.p), Reply("started", KEY))
        with patch("gpu_rowlet.dispatch.run_paramiko_command", side_effect=OSError("secret")):
            self.assertEqual(dispatch(self.s, self.p, (Slot(0, IDS[0]),), BOOT), Reply("unknown"))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_local_encryption_atomic_save_path_binding_and_tamper(self):
        with TemporaryDirectory() as folder:
            private = PlanStore(Path(folder) / "config.json")
            other = PlanStore(Path(folder) / "other.json")
            self.assertEqual(private.load(), [])
            private.save([self.p])
            raw = private.path.read_bytes()
            self.assertNotIn(self.p.spec.command.encode(), raw)
            self.assertNotIn(self.p.host.encode(), raw)
            self.assertEqual(private.load(), [self.p])
            self.assertFalse((Path(folder) / "config.json").exists())
            other.path.write_bytes(raw)
            with self.assertRaises((OSError, ValueError)):
                other.load()
            with patch("gpu_rowlet.plan_store.os.fsync", side_effect=OSError("full")):
                with self.assertRaises(OSError):
                    private.save([])
            self.assertEqual(private.load(), [self.p])
            self.assertFalse(list(Path(folder).glob("*.qtmp")))
            private.path.write_bytes(raw[:-5] + b"abcde")
            with self.assertRaises((OSError, ValueError)):
                private.load()


class Store:
    def __init__(self):
        self.rows = []
        self.history = []

    def load(self):
        return list(self.rows)

    def save(self, plans):
        self.rows = list(plans)
        self.history.append(list(plans))


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.now = 0
        self.store = Store()
        original = mock_fleet().servers[0]
        self.s = replace(original, config=replace(original.config, poll_interval_seconds=30))
        self.fleet = Fleet([self.s], idle_minutes=0)
        self.send = Mock(return_value=Reply("started", KEY))
        self.q = TrainingQueue(
            self.fleet, Path("not-used"), False, store=self.store, transport=self.send, clock=lambda: self.now
        )
        self.events = []
        self.q.alert.connect(lambda a, b: self.events.append((a, b)))
        self.q.start()
        self.addCleanup(self.q.stop)

    def add(self, rule=None, arm=True):
        return self.q.save(self.s, rule or spec(), arm=arm)

    def wait(self):
        end = monotonic() + 3
        while self.q.timer.isActive() and monotonic() < end:
            self.q.collect()
            QTest.qWait(5)
        self.assertFalse(self.q.timer.isActive())

    def sample(self, t=0, idle=(0, 1, 2, 3), runs=()):
        self.now = t
        return self.q.observe(self.s, snapshot(idle, runs=runs), t, t)

    def test_only_explicitly_armed_jobs_and_never_mock_transport(self):
        self.q.mock = True
        draft = self.add(arm=False)
        self.sample()
        self.assertEqual(self.q.find(draft.request_id).phase, "draft")
        p = self.add()
        self.sample()
        self.assertEqual(self.q.find(p.request_id).phase, "sending")
        self.wait()
        self.assertEqual(self.q.find(p.request_id).phase, "demo")
        self.send.assert_not_called()
        self.assertEqual(self.events[0][0], "模拟启动")

    def test_dynamic_global_delay_and_per_server_override(self):
        self.q.configure(replace(self.fleet, idle_alerts=False, idle_minutes=5))
        self.add()
        for t in range(0, 121, 30):
            self.assertEqual(self.sample(t), 300)
        self.assertFalse(self.send.called)
        self.q.configure(replace(self.fleet, idle_minutes=2))
        self.sample(150)
        self.wait()
        self.send.assert_called_once()
        self.assertEqual(self.q.plans[0].confirmed_minutes, 2)
        self.send.reset_mock()
        self.s = replace(self.s, idle_minutes=1)
        self.q.configure(replace(self.fleet, servers=[self.s]))
        self.add(spec((2,), 0))
        for t in (160, 190):
            self.assertEqual(self.sample(t, runs=(Run(500, BOOT + ":1000", 101, 0, "running", 0, "job"),)), 220)
            self.send.assert_not_called()
        self.sample(220, runs=(Run(500, BOOT + ":1000", 101, 0, "running", 0, "job"),))
        self.wait()
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[2], (Slot(2, IDS[2]),))
        self.assertEqual(self.q.plans[1].confirmed_minutes, 1)
        self.assertEqual(self.q.plans[0].threshold_text(self.s, self.q.fleet), "连续空闲 2 分钟")

    def test_durable_claim_once_and_exit_status_integration(self):
        p = self.add(spec((1, 3), 0))
        self.sample()
        self.wait()
        self.assertEqual([chunk[0].phase for chunk in self.store.history], ["waiting", "sending", "running"])
        self.assertEqual(self.q.find(p.request_id).selected, (1, 3))
        self.assertFalse(self.q.pause(p.request_id) or self.q.remove(p.request_id))
        self.assertIn("GPU 1、GPU 3", self.events[0][1])
        self.assertNotIn("python", str(self.events))
        for t in (30, 60, 90):
            self.sample(t, runs=(Run(500, BOOT + ":1000", 110, 140, "exit", 5, "train"),))
        self.send.assert_called_once()
        self.assertEqual(self.q.find(p.request_id).phase, "failed")
        self.assertIn("退出码 5", self.q.find(p.request_id).message)
        self.assertTrue(self.q.remove(p.request_id))

    def test_interrupted_reply_is_only_verified_never_replayed(self):
        self.send.side_effect = [Reply("unknown"), Reply("absent"), Reply("started", KEY)]
        p = self.add()
        self.sample()
        self.wait()
        self.assertEqual(self.q.find(p.request_id).phase, "unknown")
        self.sample(30)
        self.wait()
        self.sample(60)
        self.wait()
        self.assertEqual(self.send.call_count, 2)
        self.assertTrue(self.send.call_args.kwargs["verify"])
        self.assertFalse(self.send.call_args.args[2])
        with self.assertRaises(ValueError):
            self.add()
        self.assertTrue(self.q.verify(p.request_id))
        self.wait()
        self.assertTrue(self.send.call_args.kwargs["verify"])
        self.assertEqual(self.q.find(p.request_id).phase, "running")

    def test_restart_claimed_and_waiting(self):
        p = self.add()
        self.add(spec((3,), 0))
        self.store.rows[0] = replace(p, phase="sending", selected=(0,))
        self.q.stop()
        self.now = 180
        self.q.start()
        self.assertEqual(self.q.find(p.request_id).phase, "unknown")
        self.q.configure(replace(self.fleet, idle_minutes=1))
        self.assertEqual(self.sample(181), 241)
        self.wait()
        self.send.assert_called_once()
        self.assertTrue(self.send.call_args.kwargs["verify"])
        self.assertEqual(self.q.plans[1].phase, "waiting")

    def test_other_jobs_do_not_inherit_a_pending_claim(self):
        p = self.add()
        b = self.add(spec((), 2, "python second.py"))
        self.sample()
        self.wait()
        self.send.assert_called_once()
        self.assertEqual(self.q.find(p.request_id).selected, (0,))
        self.assertEqual(self.q.find(b.request_id).phase, "waiting")
        self.send.return_value = Reply("started", "501@" + BOOT + ":1100")
        self.sample(30, runs=(Run(500, BOOT + ":1000", 110, 0, "running", 0, "train"),))
        self.wait()
        self.assertEqual(self.q.find(b.request_id).selected, (1, 2))

    def test_busy_remote_recheck_restarts_timer_but_bad_commands_stop(self):
        self.send.side_effect = [Reply("busy"), Reply("directory")]
        self.q.configure(replace(self.fleet, idle_minutes=1))
        p = self.add()
        for t in (0, 30, 60):
            self.sample(t)
        self.wait()
        self.assertEqual(self.q.find(p.request_id).phase, "waiting")
        for t in (90, 120):
            self.assertEqual(self.sample(t), 150)
            self.send.assert_called_once()
        self.sample(150)
        self.wait()
        self.assertEqual(self.q.find(p.request_id).phase, "error")
        self.assertIn("工作目录", self.q.find(p.request_id).message)
        self.sample(180)
        self.assertEqual(self.send.call_count, 2)

    def test_pause_cancel_duplicate_and_changed_endpoint(self):
        p = self.add()
        with self.assertRaises(ValueError):
            self.add()
        self.assertTrue(self.q.pause(p.request_id))
        self.sample()
        p = self.q.save(self.s, p.spec, arm=True, editing=p.request_id)
        self.assertTrue(self.q.remove(p.request_id))
        self.sample(30)
        p = self.add()
        changed = replace(self.s, config=replace(self.s.config, host="other.invalid"))
        self.q.configure(replace(self.fleet, servers=[changed]))
        self.assertEqual(self.q.find(p.request_id).phase, "paused")
        self.q.observe(changed, snapshot(), 60)
        self.send.assert_not_called()

    def test_changed_host_does_not_adopt_or_strand_an_active_request(self):
        p = self.add()
        self.sample()
        self.wait()
        original = self.q.find(p.request_id)
        self.assertEqual(original.phase, "running")
        changed = replace(self.s, config=replace(self.s.config, host="changed.invalid"))
        self.q.configure(replace(self.fleet, servers=[changed]))
        unbound = self.q.find(p.request_id)
        self.assertEqual(unbound.phase, "unknown")
        self.assertIn("原服务器", unbound.message)
        self.assertEqual(unbound.run_key, KEY)
        self.q.observe(changed, snapshot(), 30)
        self.assertFalse(self.q.verify(p.request_id))
        self.send.assert_called_once()
        self.q.configure(self.fleet)
        self.sample(60)
        self.wait()
        self.assertEqual(self.send.call_count, 2)
        self.assertTrue(self.send.call_args.kwargs["verify"])
        self.assertEqual(self.q.find(p.request_id).phase, "running")
        self.q.configure(replace(self.fleet, servers=[]))
        self.assertTrue(self.q.remove(p.request_id))

    def test_server_removed_before_terminal_launcher_reply(self):
        p = self.add()
        self.sample()
        self.q.configure(replace(self.fleet, servers=[]))
        self.wait()
        self.assertEqual(self.q.find(p.request_id).phase, "unknown")
        self.assertEqual(self.q.find(p.request_id).run_key, KEY)
        self.assertTrue(self.q.remove(p.request_id))
        self.send.assert_called_once()

    def test_failed_claim_write_aborts_before_ssh_and_keeps_original(self):
        p = self.add()
        self.store.save = Mock(side_effect=OSError("disk"))
        self.sample()
        self.assertTrue(self.q.error)
        self.assertEqual(self.store.rows, [p])
        self.assertFalse(self.q.timer.isActive())
        self.send.assert_not_called()
        self.q.stop()
        self.store.load = Mock(side_effect=ValueError("unreadable"))
        self.q.start()
        self.assertFalse(self.q.plans)
        self.assertIn("保留", self.q.error)
        self.sample(30)
        self.send.assert_not_called()
