"""Transport for one explicit training request. Polling still uses only read-only commands."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import shlex

from .config import BUNDLED_ROOT
from .jobs import KEY
from .plans import Plan, Slot
from .ssh_client import run_paramiko_command

MARKER = "__FANGYANG_QUEUE_V1__"
REJECTED = {
    "directory": "工作目录不存在或无权进入，请检查服务器路径。",
    "probe": "无法完整复核 nvidia-smi 数据，已暂停。",
    "storage": "无法安全访问服务器上的任务目录。",
    "invalid": "请检查显卡编号、任务参数与训练命令。",
    "allocation": "所选显卡超出了服务器已有的 CUDA 分配。",
    "runtime": "远端需要 Linux、Bash、Python 3.8 以上及 nvidia-smi。",
    "client": "启动组件不可用，请检查放羊程序包。",
}
TRANSIENT = {"busy", "changed"}
OUTCOMES = {"started", "exit", "signal", "spawn", "lost"}
UNCERTAIN = {"unknown", "absent"}
OTHER = TRANSIENT | UNCERTAIN | set(REJECTED)


@dataclass(frozen=True)
class Reply:
    state: str
    run_key: str = ""
    value: int = 0


def launcher_command():
    """Compose only bundled, fixed source. All user fields travel separately."""
    scripts = []
    for name, stop in (("rowlet_run.py", "\ndef warn():"), ("queue_launch.py", '\nif __name__ == "__main__":')):
        source = (BUNDLED_ROOT / "tools" / name).read_text(encoding="utf-8")
        head, separator, _ = source.rpartition(stop)
        if not separator or not head:
            raise ValueError("训练组件不完整")
        scripts.append(head)
    script = "\n\n".join(scripts) + "\nserve(Record)\n"
    return "exec python3 -I -B -X utf8 -c " + shlex.quote(script)


def decode(stdout: str, plan: Plan) -> Reply:
    matches = [line[len(MARKER) :] for line in stdout.splitlines() if line.startswith(MARKER)]
    if len(matches) != 1 or len(matches[0]) > 4096:
        return Reply("unknown")
    try:
        data = json.loads(matches[0])
        if not isinstance(data, dict) or data.get("id") != plan.request_id:
            return Reply("unknown")
        state = data.get("state")
        if state in OTHER:
            return Reply(state)
        if state not in OUTCOMES or not re.fullmatch(KEY, data.get("key", "")):
            return Reply("unknown")
        indices = data.get("indices")
        if indices != list(plan.selected) or not all(type(i) is int for i in indices):
            return Reply("unknown")
        value = 0 if state in ("started", "lost") else data.get("value")
        if (
            type(value) is not int
            or not 0 <= value <= 4095
            or (state == "exit" and value > 255)
            or (state == "signal" and not 1 <= value <= 64)
            or (state == "spawn" and not value)
        ):
            return Reply("unknown")
        return Reply(state, data["key"], value)
    except (ValueError, TypeError, RecursionError):
        return Reply("unknown")


def dispatch(server, plan: Plan, slots: tuple[Slot, ...] = (), boot="", *, verify=False) -> Reply:
    """An ambiguous SSH result is never treated as permission to re-submit."""
    config = server.config
    if not plan.bound_to(server) or not server.enabled or not config.is_connection_configured:
        return Reply("unknown" if verify else "invalid")
    payload = {"id": plan.request_id, "action": "check" if verify else "start"}
    if not verify:
        if plan.phase != "sending" or not slots or tuple(s.index for s in slots) != plan.selected:
            return Reply("invalid")
        payload.update(
            label=plan.spec.label,
            command=plan.spec.command,
            directory=plan.spec.directory,
            boot=boot,
            gpus=[[s.index, s.uuid] for s in slots],
            util=config.idle_util_threshold,
            memory=config.idle_memory_threshold_mb,
        )
    try:
        command = launcher_command()
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (OSError, ValueError):
        return Reply("client")
    try:
        result = run_paramiko_command(config, command, input_data=data)
        if result.returncode == 0:
            return decode(result.stdout, plan)
        if result.returncode == 127 and "python3" in result.stderr:
            return Reply("runtime")
    except Exception:
        pass
    # Do not pass through SSH exceptions, remote output or user commands.
    return Reply("unknown")
