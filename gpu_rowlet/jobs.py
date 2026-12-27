"""Job outcomes reported by the optional foreground launcher and Linux procfs."""

from __future__ import annotations

from dataclasses import dataclass
import re

BOOT = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
IDENTITY = BOOT + r":[0-9]{1,20}"
KEY = r"[1-9][0-9]{0,8}@" + IDENTITY
# Linux signal numbers, independent of the desktop's Windows signal module.
_SIGNALS = {
    1: "HUP",
    2: "INT",
    3: "QUIT",
    4: "ILL",
    5: "TRAP",
    6: "ABRT",
    7: "BUS",
    8: "FPE",
    9: "KILL",
    10: "USR1",
    11: "SEGV",
    12: "USR2",
    13: "PIPE",
    14: "ALRM",
    15: "TERM",
    24: "XCPU",
    25: "XFSZ",
    31: "SYS",
}


def describe(phase: str, value: int) -> str:
    if phase == "signal":
        return f"信号 SIG{_SIGNALS[value]} ({value})" if value in _SIGNALS else f"信号 {value}"
    if phase == "exit":
        return f"退出码 {value}"
    if phase == "spawn":
        cause = {2: "未找到命令", 13: "没有执行权限", 8: "无法执行此文件"}.get(value, "启动失败")
        return f"{cause} (errno {value})"
    if phase == "lost":
        return "记录器已中断，未取得退出码"
    if phase == "missing":
        return "正在复核记录器状态"
    return "等待命令结束"


@dataclass(frozen=True)
class Run:
    pid: int
    identity: str
    started_at: int
    ended_at: int
    phase: str
    value: int
    label: str

    @property
    def key(self) -> str:
        return f"{self.pid}@{self.identity}"

    @property
    def failed(self) -> bool:
        return self.phase in ("spawn", "signal") or (self.phase == "exit" and self.value != 0)

    @property
    def finished(self) -> bool:
        return self.phase in ("exit", "signal", "spawn", "lost")

    @property
    def result(self) -> str:
        if self.phase == "spawn":
            return "启动失败"
        if self.failed:
            return "异常退出"
        return {"running": "运行中", "missing": "等待确认", "exit": "正常退出", "lost": "结果未知"}[self.phase]

    @property
    def detail(self) -> str:
        return describe(self.phase, self.value)


def read_runs(data: str) -> tuple[str, tuple[Run, ...] | None]:
    """A valid empty snapshot is different from an inaccessible / partial ledger."""
    header, _, body = data.partition("\n")
    match = re.fullmatch(r"scope\|(" + BOOT + r")\|(ok|off|unavailable)", header)
    if not match:
        return "", None
    boot = match[1]
    if match[2] != "ok":
        return boot, None
    runs = {}
    for line in body.split("\n") if body else ():
        parts = line.split("|")
        if len(parts) != 8 or parts[0] != "job" or len(runs) >= 256:
            return boot, None
        _, pid, identity, start, end, phase, value, label = parts
        if (
            not re.fullmatch(KEY, pid + "@" + identity)
            or not identity.startswith(boot + ":")
            or not re.fullmatch(r"[1-9]\d{0,10}", start, re.ASCII)
            or not re.fullmatch(r"\d{1,11}", end, re.ASCII)
            or not re.fullmatch(r"[0-9]{1,4}", value)
            or not re.fullmatch(r"[\w.+-]{1,48}", label)
        ):
            return boot, None
        run = Run(int(pid), identity, int(start), int(end), phase, int(value), label)
        if run.key in runs or not (
            (phase in ("running", "missing") and not run.ended_at and run.value == 0)
            or (phase == "exit" and run.ended_at and 0 <= run.value <= 255)
            or (phase == "signal" and run.ended_at and 1 <= run.value <= 64)
            or (phase == "spawn" and run.ended_at and 1 <= run.value <= 4095)
        ):
            return boot, None
        runs[run.key] = run
    return boot, tuple(runs.values())


def proc_failure(word: str) -> str | None:
    """Only non-zero *terminal* Linux wait statuses are positive evidence.

    /proc/PID/stat field 52 may be zero when access to a field is denied.
    Never infer success from that zero or treat a stopped/continued job as dead.
    """
    if not re.fullmatch(r"[0-9]{1,5}", word):
        return None
    code, low = divmod(int(word), 256)
    sig = low & 127
    if 1 <= code <= 255 and low == 0:
        return describe("exit", code)
    if code == 0 and 1 <= sig <= 64:
        return describe("signal", sig)
    return None
