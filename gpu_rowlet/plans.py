"""One-shot GPU training requests and sample-based eligibility.

No I/O or Qt here. A timer can ask for another sample, never launch a job.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from time import time
from uuid import uuid4

from .gpu import GpuStatus
from .idle import check_minutes, format_filter, gpu_filter
from .jobs import KEY

PHASES = {
    "draft": "草稿",
    "waiting": "等待空闲",
    "paused": "已暂停",
    "sending": "启动中",
    "running": "运行中",
    "unknown": "待核对",
    "error": "未启动",
    "done": "正常退出",
    "failed": "异常退出",
    "demo": "演示完成",
}
EDITABLE = {"draft", "waiting", "paused", "error"}
HISTORY = {"done", "failed", "demo"}
MAX_PLANS = 128
MAX_COMMAND = 16384
MAX_CARDS = 128


def minutes_for(server, fleet):
    return server.idle_minutes if server.idle_minutes is not None else fleet.idle_minutes


def gpu_names(indices):
    return "、".join(f"GPU {i}" for i in indices)


@dataclass(frozen=True)
class TrainingSpec:
    label: str
    directory: str = field(repr=False)
    command: str = field(repr=False)
    # count == 0 means every explicitly specified card. Otherwise pick the
    # first count cards that qualify within the optional candidate pool.
    indices: tuple[int, ...] = ()
    count: int = 1

    def __post_init__(self):
        for key in ("label", "directory", "command"):
            value = getattr(self, key)
            if not isinstance(value, str) or "\0" in value:
                raise ValueError("任务内容含有无效字符。")
            value = value.strip().replace("\r\n", "\n")
            if any(ord(ch) < 32 and not (key == "command" and ch in "\n\t") for ch in value):
                raise ValueError("任务内容含有无效控制字符。")
            object.__setattr__(self, key, value)
        if not self.label or len(self.label) > 48:
            raise ValueError("请填写 1 到 48 个字的任务名称。")
        if not self.command or len(self.command.encode("utf-8")) > MAX_COMMAND:
            raise ValueError("请输入训练命令，最长 16 KiB。")
        if not self.directory:
            object.__setattr__(self, "directory", "~")
        if not self.directory.startswith(("/", "~/")) and self.directory != "~":
            raise ValueError("工作目录需填写服务器上的绝对路径或 ~/ 开头的路径。")
        if len(self.directory.encode("utf-8")) > 4096:
            raise ValueError("工作目录路径太长。")
        # Friendly checks against common pasted launchers. The user owns
        # the shell script; this validation is not presented as a sandbox.
        if re.search(r"\bCUDA_VISIBLE_DEVICES\s*=", self.command):
            raise ValueError("请去掉 CUDA_VISIBLE_DEVICES 赋值，放羊会按选中的显卡自动设置。")
        if re.search(r"(?m)(?:^|[;&|]\s*)\s*(?:nohup|disown|setsid)\b|(?<![&>])&\s*(?:#.*)?$", self.command):
            raise ValueError("请使用前台命令，去掉 nohup 和后台运行符号 &。放羊会自动在后台启动。")
        if not any(line.strip() and not line.lstrip().startswith("#") for line in self.command.splitlines()):
            raise ValueError("请填写可执行的训练命令。")
        selected = gpu_filter(self.indices)
        object.__setattr__(self, "indices", selected)
        if type(self.count) is not int or self.count < 0 or self.count > MAX_CARDS:
            raise ValueError(f"每个任务最多使用 {MAX_CARDS} 张卡。")
        if self.count == 0 and not selected:
            raise ValueError("指定模式至少需要选择一张卡，例如 0 或 0,2。")
        if len(selected) > MAX_CARDS or (selected and len(selected) < self.count):
            raise ValueError("请检查候选显卡范围和所需数量。")

    @property
    def required(self):
        return self.count or len(self.indices)

    @property
    def condition(self):
        if not self.count:
            return f"指定 GPU {format_filter(self.indices)}"
        pool = f"GPU {format_filter(self.indices)} 中" if self.indices else ""
        return f"{pool}任意 {self.count} 张"


@dataclass(frozen=True)
class Plan:
    request_id: str
    server_id: str
    server_name: str
    host: str = field(repr=False)
    port: int
    username: str = field(repr=False)
    spec: TrainingSpec
    created: int
    phase: str = "draft"
    message: str = ""
    selected: tuple[int, ...] = ()
    run_key: str = ""
    confirmed_minutes: int | None = None

    def __post_init__(self):
        if not re.fullmatch(r"[0-9a-f]{32}", self.request_id) or self.phase not in PHASES:
            raise ValueError("任务编号或状态无效。")
        if not all(
            isinstance(x, str)
            for x in (self.server_id, self.server_name, self.host, self.username, self.message, self.run_key)
        ):
            raise ValueError("训练任务存储格式错误。")
        if (
            not self.server_id
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
            or type(self.created) is not int
            or not 0 <= self.created <= 32503680000
        ):
            raise ValueError("训练任务缺少目标服务器。")
        if not isinstance(self.spec, TrainingSpec) or (self.run_key and not re.fullmatch(KEY, self.run_key)):
            raise ValueError("任务记录格式错误。")
        selected = gpu_filter(self.selected)
        if self.phase in ("sending", "running", "unknown", "done", "failed", "demo"):
            if len(selected) != self.spec.required or (
                self.spec.indices and not set(selected) <= set(self.spec.indices)
            ):
                raise ValueError("任务的显卡选择与条件不一致。")
        if self.phase in ("running", "done", "failed") and not self.run_key:
            raise ValueError("任务缺少进程标识。")
        if self.confirmed_minutes is not None:
            check_minutes(self.confirmed_minutes)
        object.__setattr__(self, "selected", selected)

    @classmethod
    def create(cls, server, spec, *, arm=False):
        c = server.config
        if arm and (not server.enabled or not c.is_connection_configured):
            raise ValueError("请先启用服务器并完善 SSH 配置。")
        return cls(
            uuid4().hex,
            server.id,
            server.name,
            c.host,
            c.port,
            c.username,
            spec,
            int(time()),
            "waiting" if arm else "draft",
        )

    def bound_to(self, server):
        if server is None:
            return False
        c = server.config
        return (self.server_id, self.host, self.port, self.username) == (server.id, c.host, c.port, c.username)

    def pause(self, reason=""):
        return replace(self, phase="paused", message=reason, selected=(), run_key="", confirmed_minutes=None)

    def threshold_text(self, server, fleet):
        minutes = self.confirmed_minutes
        if minutes is None and self.phase in EDITABLE and self.bound_to(server):
            minutes = minutes_for(server, fleet)
        if minutes is None:
            return ""
        return f"连续空闲 {minutes} 分钟" if minutes else "空闲即复核"

    @property
    def log_path(self):
        return f"~/.cache/fangyang-pet/queue/{self.request_id}/output.log"


@dataclass(frozen=True, order=True)
class Slot:
    index: int
    uuid: str


@dataclass(frozen=True)
class Progress:
    ready: int = 0
    needed: int = 1
    since: float | None = None
    deadline: float | None = None
    note: str = ""
    candidates: tuple[int, ...] = ()

    def caption(self, now):
        cards = ""
        if self.candidates and len(self.candidates) <= 4:
            cards = "GPU " + "、".join(map(str, sorted(self.candidates))) + " · "
        if self.note:
            return cards + self.note
        number = f"{self.ready}/{self.needed} 张已达标"
        if self.since is None or self.deadline is None:
            return number
        if now >= self.deadline:
            return (cards or number + " · ") + "等待最新采样复核"
        elapsed = max(0, int(now - self.since))
        minutes = round((self.deadline - self.since) / 60)
        return (cards or number + " · ") + f"连续空闲 {elapsed//60}:{elapsed%60:02} / {minutes}:00"


@dataclass
class WaitWindow:
    """A per-request clock for each physical card on this server."""

    start: float
    since: dict[Slot, float] = field(default_factory=dict)
    boot: str = ""
    last: float | None = None
    progress: Progress = field(default_factory=lambda: Progress(note="等待首次采样"))

    def reset(self, reason):
        self.since.clear()
        self.last = None
        self.progress = Progress(note=reason)

    def detail(self, now):
        """Only cards still eligible in the most recent complete sample."""
        if not self.since:
            return self.progress.note or "等待最新采样"
        hints = []
        for slot, since in sorted(self.since.items(), key=lambda item: (item[1], item[0]))[:12]:
            elapsed = max(0, int(now - since))
            mark = "候选" if slot.index in self.progress.candidates else "备选"
            hints.append(f"GPU {slot.index}    {elapsed//60}:{elapsed%60:02}    {mark}")
        if len(self.since) > len(hints):
            hints.append(f"另有 {len(self.since)-len(hints)} 张空闲显卡")
        return "\n".join(hints + ["从各卡首次空闲采样开始计时，启动前会再次复核。"])

    def observe(
        self,
        spec: TrainingSpec,
        status: GpuStatus | None,
        now,
        *,
        minutes,
        interval,
        reserved=(),
        sample_started=None,
    ) -> tuple[Slot, ...]:
        if sample_started is not None and sample_started < self.start:
            self.reset("等待加入队列后的新采样")
            return ()
        gap = interval + max(10, interval * 0.5)
        if sample_started is not None and (sample_started > now or now - sample_started > gap):
            self.reset("采样延迟，等待重新确认")
            return ()
        if status is None:
            self.reset("连接中断，恢复后重新计时")
            return ()
        if not status.processes_complete or not status.boot_id:
            self.reset("进程或主机数据不完整，暂停计时")
            return ()
        if (
            not status.gpus
            or len({g.index for g in status.gpus}) != len(status.gpus)
            or (len({g.uuid for g in status.gpus if g.uuid}) != len(status.gpus))
        ):
            self.reset("显卡标识不完整，暂停计时")
            return ()
        if self.boot != status.boot_id or (self.last is not None and not 0 <= now - self.last <= gap):
            self.since.clear()
        self.boot, self.last = status.boot_id, now
        allowed = set(spec.indices)
        seen = [g for g in status.gpus if not allowed or g.index in allowed]
        free = {
            Slot(g.index, g.uuid)
            for g in seen
            if g.index in status.idle_indices
            and g.uuid
            and g.index not in reserved
            and g.index not in status.unknown_indices
            and g.index not in status.busy_indices
            and not status.process_counts_by_index.get(g.index, 0)
        }
        self.since = {slot: self.since.get(slot, now) for slot in free}
        # Prefer the longest-confirmed idle cards. Tie break by physical index.
        candidates = sorted(free, key=lambda s: (self.since[s], s.index))
        ready = [s for s in candidates if now - self.since[s] >= minutes * 60]
        n = spec.required
        reason = ""
        if len(seen) < n:
            reason = f"仅检测到 {len(seen)} 张符合范围的卡，需要 {n} 张"
        elif len(candidates) < n:
            reason = f"当前 {len(candidates)}/{n} 张空闲，等待其余显卡"
        since = self.since[candidates[n - 1]] if len(candidates) >= n else None
        deadline = None if since is None else since + minutes * 60
        self.progress = Progress(
            len(ready[:n]), n, since, deadline, reason, tuple(s.index for s in candidates[:n])
        )
        return tuple(sorted(ready[:n])) if len(ready) >= n else ()
