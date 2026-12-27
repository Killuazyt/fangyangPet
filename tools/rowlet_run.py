#!/usr/bin/env python3
"""Optional Linux launcher. Wrap the foreground job, not nohup or a pipeline."""
import argparse
import errno
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

LIMIT = 256


def short_name(argv):
    # Never treat a training argument named "-m" or string passed to "-c"
    # as the label. Stop as soon as we know which script will run.
    executable = Path(argv[0]).name
    for i, token in enumerate(argv[:24]):
        if token in ("-c", "--command"):
            break
        if token == "-m" and executable.startswith("python") and i + 1 < len(argv):
            return Path(argv[i + 1]).name
        if token.endswith((".py", ".sh")) and not token.startswith("-"):
            return Path(token).name
    return executable


def safe_label(value):
    return "".join(c if c.isalnum() or c in "._+-" else "_" for c in value)[:48] or "training"


class Record:
    def __init__(self, label):
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        fields = Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split()
        self.pid = os.getpid()
        self.identity = "{}:{}".format(boot, int(fields[19]))
        self.label = safe_label(label)
        self.started = int(time.time())
        root = Path.home() / ".cache" / "fangyang-pet"
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o022:
            raise OSError("unsafe record directory")
        self.path = root / (boot + ".v1")
        self.lock = root / (boot + ".lock")

    def write(self, phase="running", value=0):
        # Keep one row per job. Lock a separate inode, then atomically publish
        # the snapshot so the read-only SSH sampler never sees half a record.
        prefix = "job|{}|{}|".format(self.pid, self.identity)
        end = 0 if phase == "running" else int(time.time())
        line = prefix + "{}|{}|{}|{}|{}\n".format(self.started, end, phase, value, self.label)
        fd = os.open(str(self.lock), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            rows = []
            if self.path.is_file() and not self.path.is_symlink():
                with self.path.open("r", encoding="utf-8") as inp:
                    rows = [
                        s
                        for s in inp.read(131072).splitlines(True)
                        if s.startswith("job|") and s.endswith("\n") and not s.startswith(prefix)
                    ]
            rows.append(line)
            if len(rows) > LIMIT:
                # Prefer live long-running jobs over old terminal records.
                drop = len(rows) - LIMIT
                for i, item in enumerate(rows[:-1]):
                    if drop and "|running|" not in item:
                        rows[i] = ""
                        drop -= 1
                rows = [s for s in rows if s][-LIMIT:]
            out = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(self.path.parent), delete=False)
            try:
                with out:
                    out.writelines(rows)
                os.replace(out.name, str(self.path))
            finally:
                if os.path.exists(out.name):
                    os.unlink(out.name)


def warn():
    print(
        "[Rowlet] Could not store the exit status. The command will keep its own return code.",
        file=sys.stderr,
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Record the exit status of one foreground training command.")
    parser.add_argument("--name", help="Short display label, without private data.")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not cmd:
        parser.error("example: python3 rowlet_run.py -- python train.py")
    record = None
    try:
        record = Record(args.name or short_name(cmd))
        record.write()
    except (OSError, ValueError, IndexError, RuntimeError):
        warn()

    try:
        # No shell, output capture, cwd/env change or GPU dependency.
        child = subprocess.Popen(cmd)
    except OSError as exc:
        print("[Rowlet] Cannot start the command: {}".format(exc.strerror), file=sys.stderr)
        phase, value = "spawn", exc.errno or 1
        code = 127 if value == errno.ENOENT else 126
    else:

        def forward(number, _frame):
            if child.poll() is None:
                child.send_signal(number)

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
            if signal.getsignal(sig) != signal.SIG_IGN:
                signal.signal(sig, forward)
        result = child.wait()
        phase, value = ("signal", -result) if result < 0 else ("exit", result)
        code = 128 - result if result < 0 else result
    if record is not None:
        try:
            record.write(phase, value)
        except (OSError, ValueError, RuntimeError):
            warn()
    return code


if __name__ == "__main__":
    sys.exit(main())
