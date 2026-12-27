"""Linux one-shot launcher sent on demand by the desktop app.

This is a trusted, fixed Python program. It reads one JSON request on stdin.
Only 'start' can execute the submitted foreground Bash command. There is no
daemon, package installation, cron entry, or persistent command file.
"""

import base64
import csv
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile

MARKER = "__FANGYANG_QUEUE_V1__"
GPU_ID = r"GPU-[A-Fa-f0-9]{8}-(?:[A-Fa-f0-9]{4}-){3}[A-Fa-f0-9]{12}"


class Rejected(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Rejected(code)


def private_folder(path, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink() and path.is_dir(), "storage")
    details = path.stat()
    require(details.st_uid == os.geteuid() and not details.st_mode & 0o022, "storage")


def existing(folder):
    if not folder.exists() and not folder.is_symlink():
        return None
    private_folder(folder)
    path = folder / "status.json"
    if not path.exists():
        return {"state": "unknown"}
    require(not path.is_symlink() and path.is_file() and path.stat().st_size < 4096, "storage")
    with path.open(encoding="utf-8") as stream:
        row = json.load(stream)
    require(isinstance(row, dict), "storage")
    if row.get("state") == "started":
        # The machine may have rebooted or the recording process may have
        # died before publishing its final receipt. Never report a recycled
        # PID as still running, nor guess its exit status.
        pid, _, key = row.get("key", "").partition("@")
        require(re.fullmatch(r"[1-9][0-9]{0,8}", pid), "storage")
        try:
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            fields = Path("/proc", pid, "stat").read_bytes().rsplit(b") ", 1)[1].split()
            alive = key == boot + ":" + str(int(fields[19])) and fields[0] not in (b"Z", b"X")
        except FileNotFoundError:
            alive = False
        if not alive:
            # An atomic final write can race with the process status check.
            with path.open(encoding="utf-8") as stream:
                row = json.load(stream)
            if row.get("state") == "started":
                row = dict(row, state="lost")
    return row


def publish(folder, row):
    tmp = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(folder), delete=False)
    try:
        with tmp:
            json.dump(row, tmp, separators=(",", ":"))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, str(folder / "status.json"))
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def read_tail(folder, receipt, request):
    """Read a small tail of this exact run's output. No client-supplied path."""
    key = request.get("key")
    require(
        receipt and key and key == receipt.get("key") and request.get("indices") == receipt.get("indices"),
        "absent",
    )
    try:
        fd = os.open(str(folder / "output.log"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Rejected("absent")
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077,
            "storage",
        )
        size = 24576
        offset = max(0, info.st_size - size)
        data = os.pread(fd, size, offset)
        return {
            "state": "tail",
            "key": key,
            "earlier": bool(offset),
            "data": base64.b64encode(data).decode("ascii"),
        }
    finally:
        os.close(fd)


def smi(option):
    try:
        result = subprocess.run(
            ["nvidia-smi", option, "--format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"),
            timeout=7,
            check=True,
        )
        return [
            [field.strip() for field in row]
            for row in csv.reader(result.stdout.decode("ascii").splitlines(), strict=True)
            if row
        ]
    except (OSError, subprocess.SubprocessError, ValueError, csv.Error):
        raise Rejected("probe")


def check_devices(pairs, util_limit, memory_limit):
    """Fail closed on incomplete readings, reassigned indices or other jobs."""
    wanted = {uid for _, uid in pairs}
    index_to_id = {}
    for fields in smi("--query-gpu=index,uuid,utilization.gpu,memory.used,memory.total"):
        require(len(fields) == 5, "probe")
        n, uid, util, used, total = fields
        require(n.isdigit() and re.fullmatch(GPU_ID, uid), "probe")
        require(int(n) not in index_to_id and uid not in index_to_id.values(), "probe")
        index_to_id[int(n)] = uid
        if uid in wanted:
            require(all(v.isdigit() for v in (util, used, total)) and int(total) > 0, "probe")
            require(int(util) <= 100 and int(used) <= int(total), "probe")
            require(int(util) <= util_limit and int(used) <= memory_limit, "busy")
    require(all(index_to_id.get(n) == uid for n, uid in pairs), "changed")
    # Never widen a mask inherited from a cluster allocation or login profile.
    inherited = os.environ.get("CUDA_VISIBLE_DEVICES")
    if inherited is not None:
        permitted = set()
        for entry in inherited.split(","):
            entry = entry.strip()
            if entry.isdigit() and int(entry) in index_to_id:
                permitted.add(index_to_id[int(entry)])
            elif entry in index_to_id.values():
                permitted.add(entry)
            else:
                raise Rejected("allocation")
        require(wanted <= permitted, "allocation")
    for row in smi("--query-compute-apps=gpu_uuid,pid"):
        require(len(row) == 2 and row[0] in index_to_id.values() and row[1].isdigit(), "probe")
        require(row[0] not in wanted, "busy")


def acquire(root, pairs):
    # Locks cover this account's other waiting jobs, including the time before
    # the program creates a CUDA context. Other users remain untouched.
    locks = []
    try:
        for uid in sorted(uid for _, uid in pairs):
            fd = os.open(str(root / (uid + ".lock")), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            locks.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Rejected("busy")
        return locks
    except Exception:
        for fd in locks:
            os.close(fd)
        raise


def worker(request, folder, workdir, pairs, record_class, ack, original_umask):
    """The supervisor owns the lease until the foreground command exits."""
    os.setsid()
    stdin = os.open(os.devnull, os.O_RDONLY)
    logfile = os.open(str(folder / "output.log"), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    for target, source in ((0, stdin), (1, logfile), (2, logfile)):
        os.dup2(source, target)
    for fd in (stdin, logfile):
        if fd > 2:
            os.close(fd)
    record = record_class(request["label"])
    record.write()
    key = "{}@{}".format(record.pid, record.identity)
    indices = [n for n, _ in pairs]
    env = dict(
        os.environ,
        CUDA_VISIBLE_DEVICES=",".join(uid for _, uid in pairs),
        FANGYANG_GPU_INDICES=",".join(map(str, indices)),
        FANGYANG_GPU_COUNT=str(len(pairs)),
    )
    row = {"state": "started", "key": key, "indices": indices}
    try:
        # Unlinked private input. Do not expose the script as an SSH argument,
        # Bash -c value, named file or part of an error returned to the UI.
        with tempfile.TemporaryFile(dir=str(folder)) as script:
            script.write((request["command"] + "\n").encode("utf-8"))
            script.seek(0)
            fd = script.fileno()
            child = subprocess.Popen(
                ["bash", "-e", "-o", "pipefail", "/proc/self/fd/{}".format(fd)],
                cwd=str(workdir),
                env=env,
                stdin=subprocess.DEVNULL,
                pass_fds=(fd,),
                **({"umask": original_umask} if sys.version_info >= (3, 9) else {}),
            )
    except OSError as exc:
        record.write("spawn", exc.errno or 1)
        publish(folder, dict(row, state="spawn", value=exc.errno or 1))
        os.close(ack)
        return

    def forward(number, _frame):
        if child.poll() is None:
            child.send_signal(number)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(sig, forward)
    try:
        publish(folder, row)
    except OSError:
        # An interrupted client must not kill or repeat the running job.
        pass
    finally:
        os.close(ack)
    code = child.wait()
    phase, value = ("signal", -code) if code < 0 else ("exit", code)
    try:
        record.write(phase, value)
    finally:
        publish(folder, dict(row, state=phase, value=value))


def run_request(request, record_class):
    require(isinstance(request, dict), "invalid")
    token = request.get("id", "")
    require(isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token), "invalid")
    action = request.get("action")
    require(action in ("start", "check", "tail"), "invalid")
    starting = action == "start"
    original_umask = os.umask(0o077)
    root = Path.home() / ".cache" / "fangyang-pet"
    queue = root / "queue"
    for part in (root, queue):
        if not starting and not part.exists():
            return {"state": "absent"}
        private_folder(part, starting)
    folder = queue / token
    old = existing(folder)
    if action == "tail":
        return read_tail(folder, old, request)
    if old is not None:
        return old
    if not starting:
        return {"state": "absent"}
    require(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == request.get("boot"), "changed")
    pairs = request.get("gpus")
    require(isinstance(pairs, list) and 1 <= len(pairs) <= 128, "invalid")
    for pair in pairs:
        require(
            isinstance(pair, list)
            and len(pair) == 2
            and type(pair[0]) is int
            and 0 <= pair[0] <= 9999
            and isinstance(pair[1], str)
            and re.fullmatch(GPU_ID, pair[1]),
            "invalid",
        )
    require(len(set(n for n, _ in pairs)) == len(pairs) == len(set(u for _, u in pairs)), "invalid")
    for field in ("util", "memory"):
        require(type(request.get(field)) is int and request[field] >= 0, "invalid")
    require(
        isinstance(request.get("command"), str)
        and 0 < len(request["command"].encode("utf-8")) <= 16384
        and "\0" not in request["command"]
        and isinstance(request.get("label"), str),
        "invalid",
    )
    path = request.get("directory")
    require(isinstance(path, str) and (path == "~" or path.startswith(("/", "~/"))), "directory")
    workdir = Path(path).expanduser()
    require(workdir.is_dir() and os.access(str(workdir), os.X_OK), "directory")
    descriptors = acquire(queue, pairs)
    try:
        check_devices(pairs, request["util"], request["memory"])
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            return existing(folder) or {"state": "unknown"}
        # Never start a second worker for a token whose outcome is unclear.
        readfd, writefd = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(readfd)
                worker(request, folder, workdir, pairs, record_class, writefd, original_umask)
            finally:
                os._exit(0)
        os.close(writefd)
        try:
            select.select([readfd], [], [], 12)
        finally:
            os.close(readfd)
        return existing(folder) or {"state": "unknown"}
    finally:
        # The worker inherited the open file descriptions. Closing the copies
        # in the SSH request process does not release the worker's locks.
        for fd in descriptors:
            os.close(fd)


def serve(record_class):
    ident = ""
    try:
        raw = sys.stdin.buffer.read(131073)
        require(len(raw) <= 131072, "invalid")
        request = json.loads(raw.decode("utf-8"))
        if isinstance(request, dict) and re.fullmatch("[a-f0-9]{32}", str(request.get("id", ""))):
            ident = request["id"]
        response = run_request(request, record_class)
    except Rejected as exc:
        response = {"state": str(exc)}
    except Exception:
        response = {"state": "unknown"}
    print(MARKER + json.dumps(dict(response, id=ident), separators=(",", ":")), flush=True)


if __name__ == "__main__":
    from rowlet_run import Record

    serve(Record)
