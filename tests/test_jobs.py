from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from gpu_rowlet.fleet import _Source, mock_fleet
from gpu_rowlet.gpu import ComputeProcess, GpuSample, evaluate_status, status_from_remote_output
from gpu_rowlet.jobs import Run, read_runs, proc_failure
from gpu_rowlet.ssh_client import SshGpuClient, SshResult

BOOT = "12345678-1234-5678-9abc-def012345678"
OTHER = BOOT[:-1] + "9"
LIVE = Run(999, f"{BOOT}:321", 1700000000, 0, "running", 0, "train.py")
NORMAL = replace(LIVE, ended_at=1700000020, phase="exit")
FAILED = replace(NORMAL, value=1)
WORKER = ComputeProcess("GPU-a", 12, "python", 1000, "zyt", identity=f"{BOOT}:101", task_key=LIVE.key)
RAW = replace(WORKER, task_key=None)
CARDS = [GpuSample(0, "GPU-a", 0, 0, 22000), GpuSample(1, "GPU-b", 0, 0, 22000)]
HEAD = "__GPU__\n0,GPU-a,RTX,0,0,22000\n1,GPU-b,RTX,0,0,22000\n__PROCS__\n"
REGISTRY = f"scope|{BOOT}|ok"
ROW = f"job|999|{BOOT}:321|1700000000|0|running|0|train.py"


def snapshot(runs=(), procs=(), **kwargs):
    return replace(evaluate_status(CARDS, procs, 5, 512), boot_id=BOOT, runs=runs, **kwargs)


class Parsing(unittest.TestCase):
    def test_validate_snapshot(self):
        self.assertEqual(read_runs(REGISTRY), (BOOT, ()))
        self.assertEqual(read_runs(REGISTRY + "\n" + ROW), (BOOT, (LIVE,)))
        for bad in (
            "",
            REGISTRY[:-2] + "unavailable",
            REGISTRY[:-2] + "off",
            REGISTRY.replace(BOOT, "invalid"),
            REGISTRY + "\n" + ROW + "\n" + ROW,
        ):
            self.assertIsNone(read_runs(bad)[1])
        for bad in (
            "job|",
            ROW.replace(BOOT, OTHER),
            ROW.replace("999", "23$"),
            ROW.replace("|running|", "|success|"),
            ROW.replace("py", "py|weird"),
            ROW.replace("py", "py --unsafe"),
            ROW + "a" * 49,
            ROW.replace("|0|running|0|", "|0|exit|1|"),
            ROW.replace("|0|running|0|", "|6|exit|999|"),
            ROW.replace("|0|running|0|", "|6|signal|0|"),
            ROW.replace("|0|running|0|", "|9|spawn|0|"),
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(read_runs(REGISTRY + "\n" + bad)[1])

    def test_wait_word_and_masked_zero(self):
        for invalid in ("0", "-1", "128", "127", "65535", "65536", "32639", "NaN", "1x2"):
            self.assertIsNone(proc_failure(invalid))
        self.assertEqual(proc_failure("256"), "退出码 1")
        self.assertEqual(proc_failure(str(137 << 8)), "退出码 137")
        self.assertEqual(proc_failure("9"), "信号 SIGKILL (9)")
        self.assertEqual(proc_failure(str(128 + 11)), "信号 SIGSEGV (11)")

    def test_new_format_keeps_commands_and_matches_registered_ancestors_only(self):
        data = HEAD + "GPU-a,12,python,1000\n__RUNS__\n" + REGISTRY + "\n" + ROW + "\n__PS__\n"
        ps = f"v4|12|zyt|1700000000|45|{WORKER.identity}|{LIVE.key}|python|python train.py | tee x"
        result = status_from_remote_output(data + ps, 5, 512)
        self.assertEqual(result.runs, (LIVE,))
        self.assertEqual(result.processes[0].task_key, LIVE.key)
        self.assertEqual(result.processes[0].command, "python train.py | tee x")
        bad = status_from_remote_output(data + ps.replace("999@", "998@"), 5, 512)
        self.assertIsNone(bad.processes[0].task_key)
        missing = status_from_remote_output(data.replace(ROW, "invalid") + ps, 5, 512, watching=[WORKER])
        self.assertEqual(missing.processes[0].task_key, LIVE.key)
        self.assertIsNone(missing.runs)

    def test_procfs_positive_evidence_requires_matching_start_identity(self):
        for token, code, expected in (
            (RAW.identity, "768", "退出码 3"),
            (RAW.identity, "0", None),
            (RAW.identity + "0", "768", None),
            (RAW.identity, "15", "信号 SIGTERM (15)"),
        ):
            data = HEAD + f"__PS__\n__CHECK__\n12|gone|{token}|{code}"
            current = status_from_remote_output(data, 5, 512, watching=[RAW])
            self.assertEqual(current.exit_info.get(12), expected)
            self.assertFalse(current.running_off_gpu)

    @patch("gpu_rowlet.ssh_client.run_ssh_command")
    def test_only_login_user_ledger_is_read(self, ssh):
        config = mock_fleet().servers[0].config
        ssh.return_value = SshResult(0, HEAD + "__PS__\n", "")
        for owner, flag in (("zyt", 1), ("other", 0), ("user@Test", 0)):
            SshGpuClient(config, owner=owner).poll()
            cmd = ssh.call_args.args[1]
            self.assertTrue(cmd.startswith(f"rowlet_jobs={flag}\n"))
            self.assertNotIn(owner, cmd)


class JobAlerts(unittest.TestCase):
    def setUp(self):
        self.options = replace(mock_fleet(), idle_alerts=False)
        self.server = self.options.servers[0]
        self.source = _Source(self.server, Mock())

    def observe(self, result):
        return self.source.observe(self.options, result, 1)

    def test_does_not_repeat_historical_failures_or_ignore_short_jobs(self):
        self.assertFalse(self.observe(snapshot((FAILED,))))
        self.assertFalse(self.observe(snapshot((FAILED,))))
        short = replace(FAILED, pid=321, phase="spawn", value=2)
        ((title, info),) = self.observe(snapshot((FAILED, short)))
        self.assertIn("启动失败", title)
        self.assertIn("未找到命令", info)
        self.assertFalse(self.observe(snapshot((FAILED, short))))

    def test_transiently_empty_history_is_not_replayed(self):
        self.observe(snapshot((FAILED,)))
        self.observe(snapshot())
        self.assertFalse(self.observe(snapshot((FAILED,))))

    def test_multi_gpu_workers_wait_for_one_launcher_exit(self):
        worker2 = replace(WORKER, pid=23, gpu_uuid="GPU-b")
        self.assertFalse(self.observe(snapshot((LIVE,), (WORKER, worker2))))
        self.assertFalse(self.observe(snapshot((LIVE,), (WORKER,))))
        self.assertFalse(self.observe(snapshot((LIVE,))))
        self.assertFalse(self.observe(snapshot(None)))
        ((title, info),) = self.observe(snapshot((NORMAL,)))
        self.assertIn("正常退出", title)
        self.assertIn("退出码 0", info)
        self.assertNotIn("成功", info)
        self.assertFalse(self.observe(snapshot((NORMAL,))))

    def test_crash_after_disconnect_not_classified_until_recovery(self):
        self.observe(snapshot((LIVE,), (WORKER,)))
        self.assertFalse(self.observe(None))
        ((title, info),) = self.observe(None)
        self.assertIn("监控中断", title)
        self.assertNotIn("异常退出", info)
        self.assertFalse(self.observe(None))
        ((title, info),) = self.observe(snapshot((replace(FAILED, phase="signal", value=9),)))
        self.assertIn("异常退出", title)
        self.assertIn("SIGKILL", info)
        self.assertNotIn("OOM", info)
        self.assertFalse(self.observe(None))
        self.assertEqual(len(self.observe(None)), 1)

    def test_no_evidence_is_never_a_success_or_failure(self):
        self.observe(snapshot(procs=(RAW,)))
        self.assertFalse(self.observe(snapshot(running_off_gpu=(RAW,))))
        ((title, info),) = self.observe(snapshot())
        self.assertIn("结果未知", info)
        self.assertNotIn("异常", title)
        self.assertNotIn("正常", info)

    def test_independent_failure_switches_and_incomplete_gpu_list(self):
        self.options = replace(self.options, finish_alerts=False)
        self.observe(snapshot((LIVE,), (RAW,)))
        ((title, info),) = self.observe(snapshot((FAILED,), processes_complete=False))
        self.assertIn("异常退出", title)
        self.assertIn("退出码 1", info)
        self.assertFalse(self.observe(snapshot((FAILED,))))
        self.options = replace(self.options, finish_alerts=True, failure_alerts=False)
        self.assertFalse(self.observe(snapshot((FAILED, replace(FAILED, pid=112)))))
        self.assertEqual(len(self.observe(snapshot((replace(NORMAL, pid=321),)))), 1)

    def test_passive_failure_has_own_channel(self):
        self.options = replace(self.options, finish_alerts=False)
        self.observe(snapshot(procs=(RAW,)))
        ((title, info),) = self.observe(snapshot(exit_info={12: "退出码 9"}))
        self.assertIn("进程异常退出", title)
        self.assertIn("退出码 9", info)

    def test_missing_wrapper_is_rechecked_before_falling_back_to_unknown(self):
        self.observe(snapshot((LIVE,), (WORKER,)))
        missing = snapshot((replace(LIVE, phase="missing"),))
        self.assertFalse(self.observe(missing))
        ((title, info),) = self.observe(missing)
        self.assertIn("未知", title)
        self.assertIn("记录器已中断", info)
        self.assertFalse(self.observe(missing))

    def test_final_atomic_publish_wins_over_disappearing_wrapper(self):
        self.observe(snapshot((LIVE,)))
        self.assertFalse(self.observe(snapshot((replace(LIVE, phase="missing"),))))
        ((title, _),) = self.observe(snapshot((FAILED,)))
        self.assertIn("异常退出", title)

    def test_reboot_is_separate_and_does_not_infer_exit(self):
        self.observe(snapshot((LIVE,), (WORKER, RAW)))
        ((title, info),) = self.observe(replace(snapshot(), boot_id=OTHER))
        self.assertIn("重启", title)
        self.assertIn("未知", info)
        self.assertEqual(self.source.runs, ())


if __name__ == "__main__":
    unittest.main()
