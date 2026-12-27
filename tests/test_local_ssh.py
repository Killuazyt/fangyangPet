"""Run the real Paramiko client against an ephemeral, in-process SSH fixture.

The client receives only a socket pair. No SSH port is opened to the network,
and no user's known_hosts, private keys, saved passwords, or config are read.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

import paramiko

from gpu_rowlet.config import default_config
from gpu_rowlet.ssh_client import SshGpuClient
from gpu_rowlet.fleet import Server
from gpu_rowlet.dispatch import dispatch, MARKER
from gpu_rowlet.plans import Plan, Slot, TrainingSpec


class Fixture(paramiko.ServerInterface):
    def __init__(self):
        self.request = Event()
        self.command = b""

    def check_auth_password(self, username, password):
        if (username, password) == ("tester", "demo-only"):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return (
            paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        )

    def check_channel_exec_request(self, channel, command):
        self.command = command
        self.request.set()
        return True


class LocalSSH(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.host_key = paramiko.RSAKey.generate(2048)

    def query(self, client, body, trusted=True, operation=None):
        config = client.config
        with TemporaryDirectory() as folder:
            known = Path(folder) / "known_hosts"
            keys = paramiko.HostKeys()
            if trusted:
                keys.add("[fixture.invalid]:2222", self.host_key.get_name(), self.host_key)
            keys.save(str(known))
            fixture = Fixture()
            local, remote = socket.socketpair()
            server = paramiko.Transport(remote)
            server.add_server_key(self.host_key)
            server.start_server(event=Event(), server=fixture)
            failures = []

            def reply():
                if not trusted:
                    return
                chan = server.accept(3)
                if chan and fixture.request.wait(3):
                    incoming = bytearray()
                    if operation:
                        chan.settimeout(3)
                        while chunk := chan.recv(8192):
                            incoming.extend(chunk)
                        self.input_data = bytes(incoming)
                    try:
                        response = body(fixture.command, bytes(incoming)) if callable(body) else body
                    except Exception as error:
                        failures.append(error)
                        chan.send_exit_status(1)
                        chan.close()
                        return
                    chan.sendall(response.encode("utf-8"))
                    chan.send_exit_status(0)
                    chan.shutdown_write()
                    chan.close()

            worker = Thread(target=reply, daemon=True)
            worker.start()
            real_connect = paramiko.SSHClient.connect
            real_keys = paramiko.SSHClient.load_system_host_keys

            def connect(self, **args):
                return real_connect(self, sock=local, **args)

            def load(self):
                return real_keys(self, str(known))

            try:
                with patch.object(paramiko.SSHClient, "connect", connect), patch.object(
                    paramiko.SSHClient, "load_system_host_keys", load
                ), patch("gpu_rowlet.ssh_client.get_password", return_value="demo-only"):
                    status = client.poll() if operation is None else operation()
            finally:
                worker.join(timeout=12 if callable(body) else 4)
                if not trusted:
                    self.assertFalse(fixture.request.is_set())
                server.close()
                local.close()
                remote.close()
                if failures:
                    raise failures[0]
            self.assertFalse(worker.is_alive())
            self.assertEqual(config.username, "tester")
            return status, fixture.command

    def setUp(self):
        self.client = SshGpuClient(
            replace(
                default_config(), host="fixture.invalid", port=2222, username="tester", auth_method="password"
            )
        )

    def test_poll_and_verify_exit(self):
        loaded = """__GPU__
0, GPU-A, NVIDIA Fake, 90, 12900, 24576
__PROCS__
GPU-A, 5151, python, 12500
__PS__
v3|5151|tester|1700000000|42|12341234-1234-1234-1234-123412341234:131|python|python train.py --title 中文
"""
        empty = """__GPU__
0, GPU-A, NVIDIA Fake, 0, 68, 24576
__PROCS__
__PS__
__CHECK__
"""
        status, script = self.query(self.client, loaded)
        self.assertIn(b"nvidia-smi --query-compute-apps", script)
        self.assertEqual(status.processes[0].user, "tester")
        self.assertEqual(status.processes[0].started_at, 1700000000)
        self.assertIn("中文", status.processes[0].command)
        status, script = self.query(self.client, empty + "5151|12341234-1234-1234-1234-123412341234:131\n")
        self.assertIn(b"check_previous 5151", script)
        self.assertTrue(status.any_idle)
        self.assertEqual(status.running_off_gpu[0].pid, 5151)
        status, script = self.query(self.client, empty + "5151|gone\n")
        self.assertFalse(status.running_off_gpu)
        self.assertIn(b"check_previous 5151", script)

    def test_unknown_host_never_sends_command(self):
        with self.assertRaisesRegex(RuntimeError, "known_hosts"):
            self.query(self.client, "unreachable", trusted=False)

    def test_training_request_over_real_paramiko_stdin(self):
        s = Server("test", "模拟节点", self.client.config)
        spec = TrainingSpec(
            "本地模拟", "~/训练", 'python -u harmless_test.py --note "引号&中文"\n' + "# test " * 1000
        )
        p = replace(Plan.create(s, spec, arm=True), phase="sending", selected=(2,))
        boot = "12341234-1234-1234-1234-123412341234"
        key = f"212@{boot}:171"
        uid = "GPU-" + boot
        body = MARKER + json.dumps(dict(id=p.request_id, state="started", indices=[2], key=key))
        send = lambda: dispatch(s, p, (Slot(2, uid),), boot)
        reply, command = self.query(self.client, body, operation=send)
        self.assertNotIn(b"harmless_test", command)
        self.assertNotIn(p.request_id.encode(), command)
        self.assertEqual(json.loads(self.input_data)["command"], p.spec.command)
        self.assertEqual((reply.state, reply.run_key), ("started", key))
        self.input_data = None
        blocked, command = self.query(self.client, body, trusted=False, operation=send)
        self.assertFalse(command)
        self.assertIsNone(self.input_data)
        self.assertEqual(blocked.state, "unknown")


if __name__ == "__main__":
    unittest.main()
