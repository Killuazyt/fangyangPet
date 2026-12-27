"""Linux end-to-end tests: private temporary HOME, fake nvidia-smi, CPU-only payloads."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gpu_rowlet.config import default_config
from gpu_rowlet.dispatch import dispatch, launcher_command
from gpu_rowlet.queue_log import tail
from gpu_rowlet.plans import Plan, Slot, TrainingSpec
from gpu_rowlet.ssh_client import SshGpuClient, SshResult

IDS = [f"GPU-0ba6d093-0a4b-4bb2-b1f8-1febb397000{i}" for i in range(4)]
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()


class LocalTrainingQueue(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="local-queue-")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.run_dir = self.root / "run space & 中文"
        self.run_dir.mkdir()
        self.env = dict(os.environ, HOME=str(self.root), PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        self.env.pop("CUDA_VISIBLE_DEVICES", None)
        self.smi = self.root / "nvidia-smi"
        self.smi.write_text(
            """#!/bin/bash
set -eu
case "$1" in
  --query-gpu=index,uuid,utilization.gpu,*) cat "$HOME/gpus" ;;
  --query-gpu=index,uuid,name,*) sed -E 's/^(.*), ([0-9]+), ([0-9]+), ([0-9]+)$/\\1, test, \\2, \\3, \\4/' "$HOME/gpus" ;;
  --query-compute-apps=gpu_uuid,pid*) cat "$HOME/processes" ;;
  *) exit 3 ;;
esac
""",
            encoding="utf-8",
        )
        self.smi.chmod(0o700)
        self.gpus = self.root / "gpus"
        self.processes = self.root / "processes"
        self.idle()
        config = replace(default_config(), host="unused.invalid", username="tester", auth_method="password")
        self.server = SimpleNamespace(id="local", name="模拟机", config=config, enabled=True)
        self.transport = patch("gpu_rowlet.dispatch.run_paramiko_command", side_effect=self.execute)
        self.transport.start()
        self.addCleanup(self.transport.stop)
        self.check_count = 0

    def idle(self):
        self.gpus.write_text("".join(f"{i}, {u}, 2, 50, 24000\n" for i, u in enumerate(IDS)), encoding="utf-8")
        self.processes.write_text("", encoding="utf-8")

    def execute(self, config, command, *, input_data=None):
        self.assertEqual(config, self.server.config)
        if input_data:
            request = json.loads(input_data)
            if request["action"] == "tail":
                self.assertEqual(set(request), {"action", "id", "key", "indices"})
            elif request["action"] == "check":
                self.check_count += 1
                self.assertEqual(set(request), {"action", "id"})
            else:
                self.assertNotIn(request["command"], command)
        result = subprocess.run(
            ["/bin/bash", "--norc", "--noprofile", "-c", command],
            input=input_data,
            env=self.env,
            capture_output=True,
            timeout=18,
        )
        return SshResult(result.returncode, result.stdout.decode(), result.stderr.decode())

    def plan(self, cmd, indices=(0, 2), directory="~/run space & 中文"):
        spec = TrainingSpec("视觉模型-01", directory, cmd, indices, 0)
        return replace(Plan.create(self.server, spec, arm=True), phase="sending", selected=indices)

    def submit(self, p, boot=BOOT):
        return dispatch(self.server, p, tuple(Slot(i, IDS[i]) for i in p.selected), boot)

    def verify(self, p):
        return dispatch(self.server, p, verify=True)

    def wait_for(self, p):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            result = self.verify(p)
            if result.state in ("exit", "signal", "spawn"):
                return result
            time.sleep(0.05)
        self.fail("No terminal status")

    def output(self, p):
        return (self.root / p.log_path[2:]).read_text(encoding="utf-8")

    def test_real_shell_visibility_foreground_and_exit_in_current_ledger(self):
        plan = self.plan(
            """echo "indices=$FANGYANG_GPU_INDICES"
printf '%s\\n' "$CUDA_VISIBLE_DEVICES" "$FANGYANG_GPU_COUNT"
pwd
echo "仅临时测试" >&2
sleep 0.4
exit 7"""
        )
        reply = self.submit(plan)
        self.assertEqual(reply.state, "started")
        self.assertTrue(reply.run_key)
        terminal = self.wait_for(plan)
        self.assertEqual((terminal.state, terminal.value, terminal.run_key), ("exit", 7, reply.run_key))
        lines = self.output(plan).splitlines()
        self.assertEqual(lines, ["indices=0,2", f"{IDS[0]},{IDS[2]}", "2", str(self.run_dir), "仅临时测试"])
        with patch("gpu_rowlet.ssh_client.run_ssh_command", side_effect=self.execute):
            status = SshGpuClient(self.server.config).poll()
        self.assertEqual(status.idle_indices, [0, 1, 2, 3])
        self.assertEqual(len(status.runs), 1)
        self.assertEqual(status.runs[0].key, terminal.run_key)
        self.assertEqual(status.runs[0].value, 7)
        self.assertTrue(status.runs[0].failed)
        self.assertNotIn(
            "CUDA_VISIBLE_DEVICES", next((self.root / ".cache/fangyang-pet").glob("*.v1")).read_text()
        )
        self.assertGreater(self.check_count, 0)
        job = (self.root / plan.log_path[2:]).parent
        self.assertEqual({p.name for p in job.iterdir()}, {"status.json", "output.log"})
        for path in [job, *job.iterdir()]:
            self.assertFalse(path.stat().st_mode & 0o077)

    def test_replay_and_two_requests_on_same_cards_cannot_launch_twice(self):
        command = "echo injected-once >> starts; sleep 1.2"
        plan = self.plan(command)
        competing = self.plan(command)
        start = time.monotonic()
        first = self.submit(plan)
        self.assertEqual(first.state, "started")
        self.assertLess(time.monotonic() - start, 1.1)
        self.assertEqual(self.submit(plan), first)
        self.assertEqual(self.submit(competing).state, "busy")
        self.assertEqual(self.verify(competing).state, "absent")
        self.assertEqual(self.wait_for(plan).value, 0)
        self.assertEqual(self.submit(plan).state, "exit")
        self.assertEqual((self.run_dir / "starts").read_text().splitlines(), ["injected-once"])

    def test_parallel_claims(self):
        plans = [self.plan("echo one >> winners; sleep 0.6") for _ in range(3)]
        with ThreadPoolExecutor(max_workers=3) as group:
            starts = list(group.map(self.submit, plans))
        self.assertEqual([r.state for r in starts].count("started"), 1)
        self.assertEqual([r.state for r in starts].count("busy"), 2)
        winner = plans[next(i for i, r in enumerate(starts) if r.state == "started")]
        self.assertEqual(self.wait_for(winner).value, 0)
        self.assertEqual((self.run_dir / "winners").read_text(), "one\n")

    def test_busy_races_unknown_metrics_and_reboot_never_run(self):
        for measurement, expected in [
            ("2, 513, 24000", "busy"),
            ("6, 50, 24000", "busy"),
            ("N/A, 50, 24000", "probe"),
            ("0, 0, 0", "probe"),
        ]:
            self.idle()
            self.gpus.write_text(self.gpus.read_text().replace("2, 50, 24000", measurement))
            self.assertEqual(self.submit(self.plan("touch unexpected")).state, expected)
        self.idle()
        self.processes.write_text(IDS[2] + ", 10001\n")
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "busy")
        self.processes.write_text("GPU-unmapped, 99\n")
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "probe")
        self.processes.unlink()
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "probe")
        self.idle()
        self.gpus.write_text(self.gpus.read_text().replace(IDS[0], IDS[0][:-1] + "a"))
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "changed")
        self.assertEqual(self.submit(self.plan("touch unexpected"), "another-boot").state, "changed")
        self.assertFalse((self.run_dir / "unexpected").exists())

    def test_restricted_card_directory_and_harmless_quote_characters(self):
        self.env["CUDA_VISIBLE_DEVICES"] = "1,2"
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "allocation")
        self.assertEqual(self.submit(self.plan("touch unexpected", (2,), "~/missing")).state, "directory")
        self.assertFalse((self.root / "missing").exists())
        quoted = self.run_dir / "exp '$(touch wrong)'"
        quoted.mkdir()
        p = self.plan(
            """printf '%s\\n' 'a "quote" and a $var'
false | cat
echo unreachable""",
            (1,),
            str(quoted),
        )
        self.submit(p)
        self.assertEqual(self.wait_for(p).value, 1)
        self.assertEqual(self.output(p), 'a "quote" and a $var\n')
        self.assertFalse((self.run_dir / "unexpected").exists())
        self.assertFalse((self.root / "wrong").exists())

    def test_verify_does_not_create_files_and_old_id_does_not_execute(self):
        plan = self.plan("touch unexpected")
        self.assertEqual(self.verify(plan).state, "absent")
        root = self.root / ".cache" / "fangyang-pet"
        self.assertFalse(root.exists())
        (root / "queue" / plan.request_id).mkdir(parents=True)
        self.assertEqual(self.submit(plan).state, "unknown")
        self.assertFalse((self.run_dir / "unexpected").exists())

    def test_signal_failure_and_bad_directory_permissions(self):
        plan = self.plan("kill -TERM $$")
        self.assertIn(self.submit(plan).state, ("started", "signal"))
        end = self.wait_for(plan)
        self.assertEqual((end.state, end.value), ("signal", 15))
        (self.root / ".cache" / "fangyang-pet").chmod(0o777)
        self.assertEqual(self.submit(self.plan("touch unexpected")).state, "storage")
        self.assertFalse((self.run_dir / "unexpected").exists())

    def test_stale_receipt_cannot_adopt_a_reused_pid_or_replay_a_command(self):
        p = self.plan("touch unexpected")
        folder = (self.root / p.log_path[2:]).parent
        folder.mkdir(parents=True)
        receipt = {"key": str(os.getpid()) + "@" + BOOT + ":1", "indices": [0, 2], "state": "started"}
        (folder / "status.json").write_text(json.dumps(receipt))
        self.assertEqual(self.verify(p).state, "lost")
        self.assertEqual(self.submit(p).state, "lost")
        self.assertFalse((self.run_dir / "unexpected").exists())

    def test_separate_cards_may_start_together_and_reuse_after_completion(self):
        one = self.plan("echo 0 >> started; sleep 1", (0,))
        two = self.plan("echo 2 >> started; sleep 1", (2,))
        both = self.plan("echo both >> started")
        with ThreadPoolExecutor(max_workers=2) as group:
            starts = list(group.map(self.submit, [one, two]))
        self.assertTrue(all(r.state == "started" for r in starts))
        self.assertEqual(self.submit(both).state, "busy")
        for item in (one, two):
            self.assertEqual(self.wait_for(item).value, 0)
        self.assertIn(self.submit(both).state, ("started", "exit"))
        self.assertEqual(self.wait_for(both).value, 0)
        records = (self.run_dir / "started").read_text().splitlines()
        self.assertCountEqual(records, ["0", "2", "both"])
        self.assertEqual(records[-1], "both")

    def test_missing_reply_does_not_require_another_start(self):
        p = self.plan("printf 'kept running\\n' >> launched; sleep .42; exit 9")

        # Simulate loss of transport after receiving the entire payload.
        def offline(*args, **kwargs):
            response = self.execute(*args, **kwargs)
            self.assertEqual(response.returncode, 0)
            raise TimeoutError("discarded acknowledgement")

        with patch("gpu_rowlet.dispatch.run_paramiko_command", side_effect=offline):
            self.assertEqual(self.submit(p).state, "unknown")
        end = self.wait_for(p)
        self.assertEqual((end.state, end.value), ("exit", 9))
        self.assertEqual((self.run_dir / "launched").read_text().splitlines(), ["kept running"])
        self.assertGreater(self.check_count, 0)

    def test_log_tail_stays_bound_to_the_run_and_rejects_other_files(self):
        p = self.plan("printf 'hello\\n'; printf '\\033[1;32m完成\\033[0m\\n' >&2")
        self.submit(p)
        reply = self.wait_for(p)
        p = replace(p, phase="done", run_key=reply.run_key)
        log = self.root / p.log_path[2:]
        with patch("gpu_rowlet.queue_log.run_paramiko_command", side_effect=self.execute):
            got = tail(self.server, p)
            self.assertEqual(got.text, "hello\n完成")
            self.assertFalse(got.error or got.earlier)
            other = replace(p, run_key="1@" + BOOT + ":1")
            self.assertTrue(tail(self.server, other).error)
            log.write_text("earlier\n" + "数据" * 9000 + "\n" + "\n".join(str(n) for n in range(300)))
            got = tail(self.server, p)
            self.assertTrue(got.earlier)
            self.assertEqual(got.text.splitlines(), [str(n) for n in range(220, 300)])
            self.assertNotIn("earlier\n", repr(got))
            log.unlink()
            log.symlink_to(self.gpus)
            self.assertTrue(tail(self.server, p).error)
            log.unlink()
            os.mkfifo(log, 0o600)
            self.assertTrue(tail(self.server, p).error)
            log.unlink()
            os.link(self.gpus, log)
            self.assertTrue(tail(self.server, p).error)

    def test_fixed_command_does_not_include_config(self):
        self.assertNotIn(str(self.run_dir), launcher_command())
        self.assertNotIn(self.server.config.host, launcher_command())


if __name__ == "__main__":
    unittest.main(verbosity=2)
