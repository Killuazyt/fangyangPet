"""Linux integration checks. All records, jobs and simulated GPUs are temporary."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gpu_rowlet.config import default_config
from gpu_rowlet.launcher import installer, PREFIX
from gpu_rowlet.ssh_client import SshGpuClient, SshResult

RUNNER = [sys.executable, "-B", str(ROOT / "tools/rowlet_run.py")]


class LocalLinux(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.env = dict(os.environ, HOME=str(self.root), PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        smi = self.root / "nvidia-smi"
        smi.write_text(
            """#!/bin/bash
if [[ $1 == --query-gpu=* ]]; then
  echo "0, GPU-fake, test0, 0, 0, 20000"
  echo "1, GPU-test, test1, 0, 0, 20000"
else
  if [[ -e "$HOME/incomplete" ]]; then exit 1; fi
  cat "$HOME/rows"
fi
"""
        )
        smi.chmod(0o700)
        self.rows = self.root / "rows"
        self.rows.touch()
        name = subprocess.check_output(["id", "-un"], text=True).strip()
        config = replace(default_config(), host="mock.invalid", username=name, auth_method="password")
        self.client = SshGpuClient(config)
        transport = patch("gpu_rowlet.ssh_client.run_ssh_command", side_effect=self.sample)
        transport.start()
        self.addCleanup(transport.stop)

    def sample(self, config, command):
        p = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-c", command],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=8,
            encoding="utf-8",
        )
        self.assertEqual((p.returncode, p.stderr), (0, ""), p.stdout)
        return SshResult(p.returncode, p.stdout, p.stderr)

    def command(self, *argv, expected=0, label=None):
        cmd = RUNNER + (["--name", label] if label else []) + ["--", *argv]
        p = subprocess.run(cmd, env=self.env, capture_output=True, text=True, timeout=6)
        self.assertEqual(p.returncode, expected, p.stderr)
        return p

    def launch(self, cmd):
        p = subprocess.Popen(cmd, env=self.env)

        def stop():
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=6)

        self.addCleanup(stop)
        return p

    def wait_for(self, path):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if path.exists() and path.stat().st_size:
                return path.read_text().strip()
            time.sleep(0.01)
        self.fail("temporary child did not start")

    def test_exact_desktop_install_command_and_prefix(self):
        setup = installer()
        cmd = ["/bin/bash", "--noprofile", "--norc", "-c"]
        args = dict(env=self.env, capture_output=True, text=True, timeout=6)
        step = subprocess.run(cmd + [setup], **args, check=True)
        self.assertIn("Installed", step.stdout)
        helper = self.root / ".local" / "share" / "fangyang-pet" / "rowlet_run.py"
        self.assertEqual(helper.read_text(), Path(RUNNER[-1]).read_text().rstrip() + "\n")
        self.assertEqual(helper.stat().st_mode & 0o777, 0o600)
        p = subprocess.run(cmd + [PREFIX + "python3 -c 'raise SystemExit(7)'"], **args)
        self.assertEqual(p.returncode, 7, p.stderr)
        (job,) = self.client.poll().runs
        self.assertEqual((job.phase, job.value), ("exit", 7))
        helper.write_text("# local version\n")
        step = subprocess.run(cmd + [setup], **args, check=True)
        self.assertIn("kept existing", step.stdout)
        self.assertEqual(helper.read_text(), "# local version\n")

    def test_short_outcomes_and_privacy(self):
        self.assertEqual(self.client.poll().runs, ())
        p = self.command(sys.executable, "-c", "print('not-in-file')", label="主实验 01")
        self.assertEqual(p.stdout.strip(), "not-in-file")
        self.command(sys.executable, "-c", "raise SystemExit(7)", expected=7)
        self.command(sys.executable, "-c", "raise SystemExit(137)", expected=137)
        self.command(
            sys.executable, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGTERM)", expected=143
        )
        self.command(str(self.root / "missing-program"), expected=127)
        status = self.client.poll()
        self.assertEqual(
            [(j.phase, j.value) for j in status.runs],
            [("exit", 0), ("exit", 7), ("exit", 137), ("signal", 15), ("spawn", 2)],
        )
        self.assertEqual(status.runs[0].label, "主实验_01")
        self.assertTrue(status.runs[-1].failed)
        self.assertEqual(status.runs[2].detail, "退出码 137")
        self.assertIn("SIGTERM", status.runs[3].detail)
        (file,) = (self.root / ".cache" / "fangyang-pet").glob("*.v1")
        self.assertNotIn("not-in-file", file.read_text())
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(file.parent.stat().st_mode & 0o777, 0o700)
        other = SshGpuClient(self.client.config, owner="another-user")
        self.assertIsNone(other.poll().runs)

    def test_short_label_excludes_training_arguments(self):
        script = self.root / "main.py"
        script.write_text("pass\n")
        self.command(sys.executable, str(script), "-m", "do-not-store")
        (job,) = self.client.poll().runs
        self.assertEqual(job.label, "main.py")
        (record,) = (self.root / ".cache" / "fangyang-pet").glob("*.v1")
        self.assertNotIn("do-not-store", record.read_text())

    def test_workers_and_cpu_finalization(self):
        sign = self.root / "ready"
        program = r"""
import os, pathlib, subprocess, sys, time
root = pathlib.Path.home()
kids = [subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)']) for _ in range(2)]
try:
    (root/'ready').write_text(' '.join(str(p.pid) for p in kids))
    for i in range(600):
        if (root/'finish').exists(): break
        time.sleep(.01)
finally:
    for p in kids:
        p.terminate()
        p.wait()
raise SystemExit(9)
"""
        proc = self.launch(RUNNER + ["--name", "ddp", "--", sys.executable, "-c", program])
        a, b = self.wait_for(sign).split()
        self.rows.write_text(f"GPU-fake, {a}, python, 100\nGPU-test, {b}, python, 200\n")
        running = self.client.poll()
        (job,) = running.runs
        self.assertEqual((job.pid, job.phase), (proc.pid, "running"))
        self.assertEqual(len(running.processes), 2)
        self.assertEqual({p.task_key for p in running.processes}, {job.key})
        self.assertEqual({p.user for p in running.processes}, {self.client.owner})
        self.rows.write_text("")
        off = self.client.poll()
        self.assertEqual(len(off.running_off_gpu), 2)
        self.assertEqual(off.runs, (job,))
        (self.root / "finish").touch()
        self.assertEqual(proc.wait(timeout=8), 9)
        ended = self.client.poll()
        self.assertFalse(ended.running_off_gpu)
        (job2,) = ended.runs
        self.assertEqual((job2.key, job2.phase, job2.value), (job.key, "exit", 9))

    def test_signal_forwarding(self):
        p = self.launch(
            RUNNER
            + [
                "--",
                sys.executable,
                "-c",
                "from pathlib import Path; import time; (Path.home()/'ready').write_text('ready');time.sleep(8)",
            ]
        )
        self.wait_for(self.root / "ready")
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=5), 143)
        (job,) = self.client.poll().runs
        self.assertEqual((job.phase, job.value), ("signal", 15))

    def test_concurrent_writes_and_failed_gpu_query(self):
        procs = [self.launch(RUNNER + ["--name", f"job{i}", "--", "/bin/true"]) for i in range(12)]
        for p in procs:
            self.assertEqual(p.wait(timeout=6), 0)
        (self.root / "incomplete").touch()
        result = self.client.poll()
        self.assertFalse(result.processes_complete)
        self.assertEqual(len(result.runs), len(procs))
        self.assertTrue(all(j.phase == "exit" and j.value == 0 for j in result.runs))

    def test_zombie_status_for_unwrapped_child(self):
        p = self.launch(
            [
                sys.executable,
                "-c",
                "import pathlib,time; exec('for i in range(800):\\n if (pathlib.Path.home()/\"finish\").exists():break\\n time.sleep(.01)'); raise SystemExit(3)",
            ]
        )
        self.rows.write_text(f"GPU-fake, {p.pid}, python, 100\n")
        first = self.client.poll()
        self.assertTrue(first.processes[0].identity)
        self.rows.write_text("")
        (self.root / "finish").touch()
        # Keep this direct child unreaped until after our production procfs check.
        os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOWAIT)
        result = self.client.poll()
        self.assertEqual(p.wait(timeout=5), 3)
        self.assertEqual(result.exit_info, {p.pid: "退出码 3"})
        self.assertFalse(result.running_off_gpu)

    def test_recorder_cannot_write_does_not_block_training(self):
        (self.root / ".cache").write_text("blocked")
        p = self.command(sys.executable, "-c", "raise SystemExit(23)", expected=23)
        self.assertIn("Could not store", p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
