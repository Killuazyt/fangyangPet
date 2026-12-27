"""Optional Windows-to-Linux queue integration test.

Use only a local Paramiko socket pair and a WSL fixture with a temporary HOME.
No host configuration, credentials, SSH daemon or GPU are needed. The fixture
accepts exactly the two harmless commands declared in this file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gpu_rowlet.dispatch import dispatch, launcher_command
from gpu_rowlet.ssh_client import REMOTE_GPU_SCRIPT, build_remote_shell_command

POLL = "rowlet_jobs=1\n" + REMOTE_GPU_SCRIPT
LABEL = "本地联测-训练"
DIRECTORY = "~/run space & 中文"
PROBE = (
    'printf "%s\\n" "输出 · $FANGYANG_GPU_INDICES · $FANGYANG_GPU_COUNT" '
    '"$CUDA_VISIBLE_DEVICES" "$PWD"\n'
    'printf "one\\n" >> "$HOME/executions"\n'
    "sleep 0.75\n"
)
PAYLOADS = (PROBE + "exit 0", PROBE + "exit 17")


def linux_fixture():
    # The bridge has no command line or pathname field. Always reconstruct
    # the sampler/launcher from this checkout and reject other payloads.
    sys.path.insert(0, str(ROOT / "tools"))
    from verify_queue import LocalTrainingQueue, IDS

    case = LocalTrainingQueue()
    case.setUp()
    case.env = {"PATH": str(case.root) + ":/usr/bin:/bin", "HOME": str(case.root), "LANG": "C.UTF-8"}
    try:
        print(json.dumps({"ids": IDS}), flush=True)
        for line in sys.stdin:
            packet = json.loads(line)
            if packet == "finish":
                print(json.dumps({"runs": (case.root / "executions").read_text().splitlines()}), flush=True)
                break
            if packet == "sample":
                result = case.execute(case.server.config, POLL)
            else:
                req = json.loads(packet)
                if req.get("action") == "start":
                    if (
                        req.get("command") not in PAYLOADS
                        or req.get("directory") != DIRECTORY
                        or req.get("label") != LABEL
                    ):
                        raise ValueError("Only the local CPU probes are allowed")
                elif req.get("action") not in ("check", "tail"):
                    raise ValueError("Unknown test operation")
                result = case.execute(case.server.config, launcher_command(), input_data=packet.encode("utf-8"))
            if result.returncode:
                raise RuntimeError("Local test launcher failed")
            print(json.dumps({"stdout": result.stdout}), flush=True)
    finally:
        case.doCleanups()


def windows_test():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, str(ROOT / "tests"))
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from test_local_ssh import LocalSSH
    from gpu_rowlet.fleet import Fleet, Server
    from gpu_rowlet.plans import TrainingSpec
    from gpu_rowlet.queue_log import tail
    from gpu_rowlet.training_queue import TrainingQueue

    app = QApplication.instance() or QApplication([])
    LocalSSH.setUpClass()
    fixture = LocalSSH()
    fixture.setUp()
    client = fixture.client
    s = Server("test", "仅限本地", client.config)
    fleet = Fleet([s], idle_minutes=5)
    counts = {"sample": 0, "start": 0, "check": 0, "tail": 0}
    now = 0
    failures = []
    cmd = [
        "wsl.exe",
        "-d",
        "Ubuntu",
        "--exec",
        "/usr/bin/python3",
        "-I",
        "-B",
        "-X",
        "utf8",
        "tools/verify_pipeline.py",
        "--fixture",
    ]
    with TemporaryDirectory(prefix="放羊 联测 ") as tmp, subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=ROOT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        ids = json.loads(process.stdout.readline())["ids"]

        def exchange(packet):
            process.stdin.write(json.dumps(packet) + "\n")
            process.stdin.flush()
            return json.loads(process.stdout.readline())

        def answer(command, data):
            if data:
                action = json.loads(data)["action"]
                expected = launcher_command()
                request = data.decode("utf-8")
            else:
                action = "sample"
                expected = POLL
                request = "sample"
            if command != build_remote_shell_command(expected).encode("utf-8"):
                raise ValueError("Unexpected SSH command or payload exposed in argv")
            counts[action] += 1
            return exchange(request)["stdout"]

        def connect(operation):
            result, _ = fixture.query(client, answer, operation=operation)
            return result

        def transport(*args, **kwargs):
            try:
                return connect(lambda: dispatch(*args, **kwargs))
            except Exception as exc:
                failures.append(exc)
                raise

        path = Path(tmp) / "配置.json"
        queue = TrainingQueue(fleet, path, False, clock=lambda: now, transport=transport)
        queue.start()

        def settle():
            start = monotonic()
            while queue.timer.isActive() and monotonic() - start < 25:
                app.processEvents()
                QTest.qWait(10)
            if failures:
                raise failures[0]
            assert not queue.timer.isActive() and not queue.error

        try:
            # Check the full path, including live SSH framing, UTF-8 script
            # data on stdin, persisted claims, receipt and the on-demand log.
            for n, (command, phase) in enumerate(zip(PAYLOADS, ("done", "failed"))):
                spec = TrainingSpec(LABEL, DIRECTORY, command, (0, 2, 3) if n else (0, 2), 2 if n else 0)
                p = queue.save(s, spec, arm=True)
                baseline = now
                for t in range(0, 301, 30):
                    now = baseline + t
                    sample = connect(client.poll)
                    assert sample.processes_complete and sample.boot_id
                    queue.observe(s, sample, now, now)
                    if t < 300:
                        assert queue.find(p.request_id).phase == "waiting" and counts["start"] == n
                settle()
                actual = queue.find(p.request_id)
                assert actual.phase in ("running", phase), actual
                assert actual.selected == (0, 2)
                assert counts["start"] == n + 1
                assert queue.store.load() == queue.plans and not path.exists()
                queue.stop()
                queue.start()
                # An explicit verification only queries the original receipt.
                if queue.find(p.request_id).phase == "running":
                    QTest.qWait(920)
                    assert queue.verify(p.request_id)
                    settle()
                sample = connect(client.poll)
                now += 30
                queue.observe(s, sample, now, now)
                settle()
                actual = queue.find(p.request_id)
                assert actual.phase == phase, actual
                record = next(r for r in sample.runs if r.key == actual.run_key)
                assert record.label == LABEL and record.failed == bool(n)
                log = connect(lambda: tail(s, actual))
                assert not log.error and "输出 · 0,2 · 2" in log.text
                assert ids[0] + "," + ids[2] in log.text and "run space & 中文" in log.text
                print(f"OK {spec.condition}, GPU 0 + 2, {actual.message}, log and ledger matched")
            assert exchange("finish") == {"runs": ["one", "one"]}
            assert counts["start"] == counts["tail"] == 2 and counts["sample"] == 24
            print("Local transport counts:", counts)
            assert process.wait(timeout=10) == 0
        finally:
            queue.stop()
            process.stdin.close()


if __name__ == "__main__":
    if os.name == "nt" and len(sys.argv) == 1:
        windows_test()
    elif sys.platform == "linux" and sys.argv[1:] == ["--fixture"]:
        linux_fixture()
    else:
        raise SystemExit("Run this optional test using the Windows project interpreter and Ubuntu on WSL.")
