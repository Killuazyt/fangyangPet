"""On-demand log tails. The request body only carries operation and run identity."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import re
from unicodedata import category

from .dispatch import MARKER, launcher_command
from .ssh_client import run_paramiko_command

MAX_BYTES = 24576
MAX_LINES = 80
FAILED = "未能读取最近输出，请检查连接或稍后重试。"
UNAVAILABLE = "这次运行暂无可核对的日志，请确认任务编号和远端记录。"
# Strip terminal formatting and hyperlink escape sequences. The widget
# displays plain text only and never interprets the result as a URL or HTML.
ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-_])")


@dataclass(frozen=True)
class LogTail:
    text: str = field(default="", repr=False)
    earlier: bool = False
    error: str = ""


def clean(data, earlier):
    decoded = ESCAPE.sub("", data.decode("utf-8", "replace"))
    lines = decoded.splitlines()
    if earlier and len(lines) > 1:
        lines = lines[1:]  # The byte window may begin mid-character.
    brief = "\n".join(lines[-MAX_LINES:])
    safe = "".join(ch for ch in brief if ch in "\n\t" or category(ch) not in ("Cc", "Cf"))
    return LogTail(safe, earlier or len(lines) > MAX_LINES)


def parse_tail(stdout, plan):
    matches = [line[len(MARKER) :] for line in stdout.splitlines() if line.startswith(MARKER)]
    if len(matches) != 1 or len(matches[0]) > 36864:
        return LogTail(error=FAILED)
    try:
        data = json.loads(matches[0])
        if not isinstance(data, dict) or data.get("id") != plan.request_id:
            return LogTail(error=FAILED)
        if data.get("state") in ("absent", "storage"):
            return LogTail(error=UNAVAILABLE)
        if (
            data.get("state") != "tail"
            or not plan.run_key
            or data.get("key") != plan.run_key
            or type(data.get("earlier")) is not bool
            or not isinstance(data.get("data"), str)
        ):
            return LogTail(error=FAILED)
        raw = base64.b64decode(data["data"], validate=True)
        if len(raw) > MAX_BYTES:
            return LogTail(error=FAILED)
        return clean(raw, data["earlier"])
    except (ValueError, TypeError, RecursionError):
        return LogTail(error=FAILED)


def tail(server, plan):
    if not (
        plan.bound_to(server)
        and server.enabled
        and plan.run_key
        and plan.phase in ("running", "done", "failed", "unknown")
    ):
        return LogTail(error=UNAVAILABLE)
    body = {"action": "tail", "id": plan.request_id, "key": plan.run_key, "indices": list(plan.selected)}
    try:
        response = run_paramiko_command(
            server.config, launcher_command(), input_data=json.dumps(body).encode("ascii")
        )
        if response.returncode == 0:
            return parse_tail(response.stdout, plan)
    except Exception:
        pass
    return LogTail(error=FAILED)
