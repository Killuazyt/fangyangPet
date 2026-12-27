"""Offline coverage of SSH samples, incomplete snapshots, and demo transitions."""

from dataclasses import replace
import threading
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from gpu_rowlet.config import default_config
from gpu_rowlet.gpu import parse_process_info, status_from_remote_output
from gpu_rowlet.mock_client import MockGpuClient
from gpu_rowlet.ssh_client import SshGpuClient, SshResult, _exec_result, _read_result


GPU = "__GPU__\n0, GPU-a, RTX 4090, 1, 88, 24576\n"
BOOT = "d722ea9a-5585-4992-bbc0-52245618d576"


class ProcessTests(TestCase):
    def test_user_unix_timestamp_and_elapsed_for_shared_pid(self):
        text = (
            GPU + "1, GPU-b, RTX 4090, 40, 712, 24576\n"
            "__PROCS__\nGPU-a, 47, python, 50\nGPU-b, 47, python, [N/A]\n"
            f"__PS__\nv3|47|long-user-name   |1700000012|88|{BOOT}:1250|python|python train.py --tag a|b\n"
        )
        status = status_from_remote_output(text, 5, 512)
        self.assertTrue(status.processes_complete)
        self.assertEqual(status.busy_indices, [0, 1])
        self.assertEqual(status.process_counts_by_index, {0: 1, 1: 1})
        self.assertIsNone(status.processes[1].used_memory_mb)
        for proc in status.processes:
            self.assertEqual(proc.user, "long-user-name")
            self.assertEqual(proc.command, "python train.py --tag a|b")
            self.assertEqual(proc.started_at, 1700000012)
            self.assertEqual(proc.elapsed_seconds, 88)
            self.assertEqual(proc.identity, BOOT + ":1250")

    def test_zero_elapsed_and_legacy_pipe(self):
        metadata = parse_process_info("v2|47|zyt|1700000012|0|python|\n3|tester|bash|a | b\n")
        self.assertEqual(metadata[47].elapsed_seconds, 0)
        self.assertEqual(metadata[3].command, "a | b")
        self.assertIsNone(metadata[3].started_at)

    def test_missing_or_malformed_process_list_never_claims_a_free_card(self):
        for tail in (
            "",
            "__PROCS__\n",
            "__PROCS__\npermission denied\n__PS__\n",
            "__PROCS__\nGPU-b, 2, python, 15\n__PS__\n2|zyt|python|python\n",
        ):
            with self.subTest(tail=tail):
                status = status_from_remote_output(GPU + tail, 5, 512)
                self.assertFalse(status.processes_complete)
                self.assertFalse(status.any_idle)
        self.assertEqual(status_from_remote_output(GPU, 5, 512).unknown_indices, [0])

    def test_one_hidden_process_does_not_block_other_cards(self):
        for row in (
            "GPU-a, N/A, python, 15\n__PS__\n",
            "GPU-a, 7, python, 15\n__PS__\n",
            "GPU-a, 7, python, 15\n__PS__\nv2|7|zyt|||python|python\n",
            "GPU-a, 7, python, 15\n__PS__\nv3|7||1700000000|30||python|\n",
        ):
            with self.subTest(row=row):
                text = GPU + "1, GPU-b, RTX 4090, 0, 0, 24576\n__PROCS__\n" + row
                status = status_from_remote_output(text, 5, 512)
                self.assertTrue(status.processes_complete)
                self.assertEqual(status.busy_indices, [0])
                self.assertEqual(status.idle_indices, [1])
                self.assertIsNone(status.processes[0].identity)

    def test_successful_empty_process_list_does_allow_idle(self):
        status = status_from_remote_output(GPU + "__PROCS__\n\n__PS__\n", 5, 512)
        self.assertTrue(status.processes_complete)
        self.assertEqual(status.idle_indices, [0])

    @patch("gpu_rowlet.ssh_client.run_ssh_command")
    def test_released_gpu_is_not_an_exit_while_pid_is_alive_or_hidden(self, run):
        owned = (
            GPU + "__PROCS__\nGPU-a, 47, python, 50\nGPU-a, 82, python, 25\n__PS__\n"
            "v2|47|zyt|1700000012|88|python|python train.py\n"
            "v2|82|guest|1700000000|100|python|python infer.py\n"
        )
        idle = GPU + "__PROCS__\n__PS__\n__CHECK__\n"
        run.side_effect = [
            SshResult(0, sample, "") for sample in
            (owned, idle + "47|1700000012", GPU, idle, idle + "47|gone", idle)
        ]
        config = replace(default_config(), host="example.invalid", username="login", auth_method="password")
        client = SshGpuClient(config, owner="zyt")
        training = client.poll().processes[0]
        released = client.poll()
        self.assertTrue(released.any_idle)
        self.assertFalse(released.processes)
        self.assertEqual(released.running_off_gpu, (training,))
        self.assertTrue(run.call_args.args[1].endswith("check_previous 47"))
        self.assertFalse(client.poll().processes_complete)
        self.assertEqual(client.poll().running_off_gpu, (training,))
        self.assertFalse(client.poll().running_off_gpu)
        client.poll()
        self.assertFalse(run.call_args.args[1].endswith("check_previous 47"))

    def test_reused_off_gpu_pid_is_an_exit(self):
        current = GPU + f"__PROCS__\nGPU-a, 47, python, 50\n__PS__\nv3|47|zyt|1700000012|88|{BOOT}:1250|python|\n"
        training = status_from_remote_output(current, 5, 512).processes
        after = GPU + "__PROCS__\n__PS__\n__CHECK__\n47|"
        for identity in (BOOT + ":1251", BOOT.replace("d722", "ab11") + ":1250"):
            self.assertFalse(status_from_remote_output(after + identity, 5, 512, watching=training).running_off_gpu)
        for identity in (BOOT + ":1250", "1700002000", "", ":1251"):
            self.assertTrue(status_from_remote_output(after + identity, 5, 512, watching=training).running_off_gpu)

    @patch("gpu_rowlet.ssh_client.run_ssh_command")
    def test_hidden_metadata_keeps_prior_identity_while_tracking(self, run):
        base = GPU + "__PROCS__\nGPU-a, 47, python, 50\n__PS__\n"
        command = f"v3|47|zyt|1700000012|88|{BOOT}:1250|python|python train.py"
        run.side_effect = [
            SshResult(0, base + line, "")
            for line in (command, "", command.replace(BOOT + ":1250", ""), command.replace(":1250", ":1251"))
        ]
        config = replace(default_config(), host="example.invalid", username="zyt", auth_method="password")
        client = SshGpuClient(config)
        original = client.poll().processes[0]
        for _ in range(2):
            hidden = client.poll()
            self.assertTrue(hidden.processes_complete)
            self.assertIsNone(hidden.processes[0].identity)
            self.assertEqual(hidden.running_off_gpu, (original,))
        reused = client.poll()
        self.assertEqual(reused.running_off_gpu, ())
        self.assertNotEqual(original.identity, reused.processes[0].identity)
        self.assertEqual(original.started_at, reused.processes[0].started_at)

    def test_unknown_measurements_are_not_zero(self):
        for values in ("[N/A], 88, 24576", "1, [N/A], 24576", "1, 0, 0", "-1, 15, 24576"):
            with self.subTest(values=values):
                text = GPU.replace("1, 88, 24576", values) + "__PROCS__\n__PS__\n"
                status = status_from_remote_output(text, 5, 512)
                self.assertEqual(status.unknown_indices, [0])
                self.assertFalse(status.any_idle)
        self.assertIsNone(status.gpus[0].utilization_gpu)

    def test_no_gpu_rows_is_a_failure(self):
        with self.assertRaises(ValueError):
            status_from_remote_output("__GPU__\n__PROCS__\n__PS__\n", 5, 512)

    @patch("gpu_rowlet.ssh_client.run_paramiko_command", return_value=SshResult(0, "GPU 0", ""))
    def test_connection_with_unsaved_password(self, run):
        config = replace(default_config(), host="example.invalid", username="zyt", auth_method="password")
        client = SshGpuClient(config)
        client.test_connection(password="temporary-test-value")
        self.assertEqual(run.call_args.kwargs["password"], "temporary-test-value")
        client.test_connection()
        self.assertIsNone(run.call_args.kwargs["password"])

    def test_demo_hosts_and_job_completion(self):
        clients = [MockGpuClient(i) for i in range(3)]
        first = [client.poll() for client in clients]
        self.assertEqual([len(s.gpus) for s in first], [4, 2, 2])
        self.assertEqual([s.idle_indices for s in first], [[1, 3], [1], []])
        self.assertTrue(all(s.processes_complete for s in first))
        for _ in range(3):
            update = clients[0].poll()
        self.assertEqual(update.idle_indices, [1, 2, 3])
        self.assertEqual(update.processes[0].started_at, first[0].processes[0].started_at)
        self.assertEqual(update.processes[0].user, "zyt")

    def test_ssh_drains_both_streams_before_exit(self):
        class BufferedChannel:
            eof_received = True
            stdout = [b"a", b"b"]
            stderr = [b"warning"]

            def recv_ready(self):
                return bool(self.stdout)

            def recv_stderr_ready(self):
                return bool(self.stderr)

            def recv(self, size):
                return self.stdout.pop(0)

            def recv_stderr(self, size):
                return self.stderr.pop(0)

            def exit_status_ready(self):
                return True

            def recv_exit_status(self):
                if self.stdout or self.stderr:
                    raise AssertionError("read exit before draining output")
                return 0

        self.assertEqual(_read_result(BufferedChannel(), 1), SshResult(0, "ab", "warning"))

    def test_stalled_exec_ack_is_closed_and_timer_joined(self):
        closed = threading.Event()

        def stall(*args, **kwargs):
            if not closed.wait(2):
                raise AssertionError("command wait was not interrupted")
            raise OSError("channel closed")

        client = Mock()
        client.exec_command.side_effect = stall
        client.close.side_effect = closed.set
        before = set(threading.enumerate())
        started = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "查询超时"):
            _exec_result(client, "mock", 0.05)
        self.assertLess(time.monotonic() - started, 1)
        self.assertTrue(closed.is_set())
        self.assertFalse([t for t in set(threading.enumerate()) - before if t.name == "rowlet-ssh-deadline"])

    @patch("gpu_rowlet.ssh_client._read_result", return_value=SshResult(0, "ok", ""))
    def test_exec_and_read_share_a_deadline_without_leftover_threads(self, read):
        client = Mock()
        client.exec_command.return_value = (Mock(), Mock(), Mock())
        before = set(threading.enumerate())
        with patch("gpu_rowlet.ssh_client.time.monotonic", side_effect=[100.0, 100.6]):
            self.assertEqual(_exec_result(client, "mock", 1).stdout, "ok")
        self.assertAlmostEqual(read.call_args.args[1], 0.4)
        client.close.assert_not_called()
        self.assertFalse([t for t in set(threading.enumerate()) - before if t.name == "rowlet-ssh-deadline"])
