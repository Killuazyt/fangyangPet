"""Multiple SSH endpoints, per-server polling and changes between good samples."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import NamedTemporaryFile
from threading import Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from .config import (
    AppConfig,
    DEFAULT_CONFIG_PATH,
    _reject_secret_fields,
    config_from_dict,
    config_to_dict,
    default_config,
)
from .gpu import GpuStatus
from .effects import DEFAULT_VOLUME, check_volume
from .idle import DEFAULT_MINUTES, IDLE_TITLE, IdleWatch, check_minutes, gpu_filter
from .jobs import Run
from .mock_client import MockGpuClient
from .ssh_client import SshGpuClient

DEFAULT_PET_SCALE = 0.66


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    config: AppConfig
    enabled: bool = True
    owner: str = ""
    idle_minutes: int | None = None
    idle_gpus: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.name.strip():
            raise ValueError("服务器 ID 和名称不能为空。")
        object.__setattr__(self, "owner", self.owner.strip() or self.config.username)
        if self.idle_minutes is not None:
            check_minutes(self.idle_minutes)
        object.__setattr__(self, "idle_gpus", gpu_filter(self.idle_gpus))


@dataclass(frozen=True)
class Fleet:
    servers: list[Server]
    theme: str = "light"
    idle_alerts: bool = True
    finish_alerts: bool = True
    scale: float = DEFAULT_PET_SCALE
    auto_quiet: bool = True
    idle_minutes: int = DEFAULT_MINUTES
    initial_idle: bool = False
    failure_alerts: bool = True
    connection_alerts: bool = True
    idle_windows: bool = True
    fullscreen_idle: bool = True
    center_idle: bool = True
    pet_sound: bool = True
    pet_volume: int = DEFAULT_VOLUME

    def allows_idle_notification(self, reason: str) -> bool:
        return (
            self.idle_alerts
            and self.idle_windows
            and (not reason or (reason == "全屏应用" and self.fullscreen_idle))
        )

    def __post_init__(self) -> None:
        check_minutes(self.idle_minutes)
        check_volume(self.pet_volume)
        if len({s.id for s in self.servers}) != len(self.servers):
            raise ValueError("服务器 ID 重复。")
        if self.theme not in ("light", "dark", "system"):
            raise ValueError("主题应为 light、dark 或 system。")
        if not 0.25 <= self.scale <= 5:
            raise ValueError("桌宠缩放超出范围。")


def _flag(raw: dict, key: str, default: bool = True) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} 需要填写 true 或 false。")
    return value


def load_fleet(path: Path = DEFAULT_CONFIG_PATH) -> Fleet:
    """Import a legacy single-server file in memory. Only explicit saves write it."""
    path = Path(path).resolve()
    if not path.exists():
        return Fleet([])
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("配置必须是 JSON 对象。")
    _reject_secret_fields(raw)
    if "servers" not in raw:
        config = config_from_dict(raw, path.parent)
        if not config.host and not config.username:
            return Fleet([])
        return Fleet([Server("legacy", config.host or "服务器 1", config)])

    if not isinstance(raw["servers"], list):
        raise ValueError("servers 必须是服务器列表。")
    servers = []
    for i, entry in enumerate(raw["servers"], 1):
        config = config_from_dict(entry, path.parent)
        servers.append(
            Server(
                id=str(entry.get("id", f"server-{i}")),
                name=str(entry.get("name") or config.host or f"服务器 {i}"),
                config=config,
                enabled=_flag(entry, "enabled"),
                owner=str(entry.get("owner") or ""),
                idle_minutes=entry.get("idle_minutes"),
                idle_gpus=gpu_filter(entry.get("idle_gpus", [])),
            )
        )
    return Fleet(
        servers=servers,
        theme=raw.get("theme", "light"),
        idle_alerts=_flag(raw, "idle_alerts"),
        finish_alerts=_flag(raw, "finish_alerts"),
        scale=float(raw.get("scale", DEFAULT_PET_SCALE)),
        auto_quiet=_flag(raw, "auto_quiet"),
        idle_minutes=check_minutes(raw.get("idle_minutes", DEFAULT_MINUTES)),
        initial_idle=_flag(raw, "initial_idle", False),
        failure_alerts=_flag(raw, "failure_alerts"),
        connection_alerts=_flag(raw, "connection_alerts"),
        idle_windows=_flag(raw, "idle_windows"),
        fullscreen_idle=_flag(raw, "fullscreen_idle"),
        center_idle=_flag(raw, "center_idle"),
        pet_sound=_flag(raw, "pet_sound"),
        pet_volume=check_volume(raw.get("pet_volume", DEFAULT_VOLUME)),
    )


def save_fleet(fleet: Fleet, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Write only the public config fields and atomically replace the previous file."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 2,
        "theme": fleet.theme,
        "scale": fleet.scale,
        "idle_alerts": fleet.idle_alerts,
        "finish_alerts": fleet.finish_alerts,
        "auto_quiet": fleet.auto_quiet,
        "idle_minutes": fleet.idle_minutes,
        "initial_idle": fleet.initial_idle,
        "idle_windows": fleet.idle_windows,
        "fullscreen_idle": fleet.fullscreen_idle,
        "center_idle": fleet.center_idle,
        "pet_sound": fleet.pet_sound,
        "pet_volume": fleet.pet_volume,
        "failure_alerts": fleet.failure_alerts,
        "connection_alerts": fleet.connection_alerts,
        "servers": [
            {
                "id": s.id,
                "name": s.name,
                "enabled": s.enabled,
                "owner": s.owner,
                "idle_minutes": s.idle_minutes,
                "idle_gpus": list(s.idle_gpus),
                **config_to_dict(s.config, path.parent),
            }
            for s in fleet.servers
        ],
    }
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    out = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    temporary = Path(out.name)
    try:
        with out:
            out.write(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def mock_fleet() -> Fleet:
    common = replace(default_config(), username="zyt", auth_method="password", poll_interval_seconds=5)
    return Fleet(
        [
            Server(f"demo-{i}", name, replace(common, host=f"node-{i:02}.invalid"))
            for i, name in enumerate(("训练主机", "视觉实验室", "推理节点"), 1)
        ]
    )


def _process_changes(fleet: Fleet, server: Server, before: GpuStatus, now: GpuStatus) -> list[tuple[str, str]]:
    """Track unwrapped processes only. A GPU worker isn't the training command."""
    messages = []
    if (fleet.finish_alerts or fleet.failure_alerts) and server.owner:
        # A missing card can hide live processes. Wait for a comparable snapshot.
        previous_cards = {g.uuid for g in before.gpus}
        if None in previous_cards or not previous_cards.issubset({g.uuid for g in now.gpus}):
            return messages
        # The SSH collector also checks /proc for previously seen processes.
        # A running CPU-only phase must not trigger a job-finished alert.
        # A temporarily unreadable PID can also have a retained identity in
        # running_off_gpu. The wall clock may shift while the PID stays alive.
        active = {p.pid: p.identity for p in (*now.processes, *now.running_off_gpu) if p.pid is not None}
        ended = set()
        for p in (*before.processes, *before.running_off_gpu):
            if p.pid is None or p.user != server.owner or p.task_key:
                continue
            identity = active.get(p.pid)
            if p.pid not in active or (identity and p.identity and identity != p.identity):
                ended.add(p.pid)
        if fleet.failure_alerts:
            for pid in sorted(ended.intersection(now.exit_info)):
                messages.append(
                    ("训练进程异常退出", f"{server.name} · PID {pid} 异常退出 · {now.exit_info[pid]}")
                )
        unknown = ended.difference(now.exit_info)
        if unknown and fleet.finish_alerts:
            pids = "、".join(str(pid) for pid in sorted(unknown))
            messages.append(("我的进程已结束", f"{server.name} · PID {pids} 已退出 · 结果未知（未取得退出码）"))
    return messages


@dataclass
class _Source:
    server: Server
    client: MockGpuClient | SshGpuClient
    previous: GpuStatus | None = None
    due: float = 0.0
    pending: bool = False
    sample_started: float | None = None
    refresh_queued: bool = False
    idle: IdleWatch = field(default_factory=IdleWatch)
    failures: int = 0
    boot_id: str = ""
    runs: tuple[Run, ...] | None = None
    completed: dict[str, str] = field(default_factory=dict)

    def _jobs(self, fleet: Fleet, current: tuple[Run, ...]) -> list[tuple[str, str]]:
        before = {run.key: run for run in self.runs or ()}
        messages, latest = [], []
        for run in current:
            prior = before.get(run.key)
            if run.phase == "missing":
                # A launcher can finish between the file read and PID check.
                # Give its atomic write another poll to arrive.
                if self.runs is None or (prior and prior.phase in ("missing", "lost")):
                    run = replace(run, phase="lost")
            latest.append(run)
            if not run.finished:
                continue
            old = self.completed.get(run.key)
            # A disappearing and reappearing mount must not re-send its
            # entire history. Stronger evidence may still replace "unknown".
            if old and (old != "lost" or run.phase == "lost"):
                continue
            self.completed[run.key] = run.phase
            if len(self.completed) > 512:
                del self.completed[next(iter(self.completed))]
            if self.runs is None:
                continue
            # A job may start AND exit between two polls. New terminal rows
            # count even if no CUDA process was ever visible.
            should_alert = fleet.failure_alerts if run.failed else fleet.finish_alerts
            if should_alert:
                messages.append(
                    (
                        f"训练任务{run.result}",
                        f"{self.server.name} · {run.label} {run.result} · {run.detail}",
                    )
                )
        self.runs = tuple(latest)
        return messages

    def observe(self, fleet: Fleet, status: GpuStatus | None, at: float) -> list[tuple[str, str]]:
        server = self.server
        messages = []
        if status is None:
            self.idle.interrupt()
            self.failures += 1
            if self.failures == 2 and self.previous is not None and fleet.connection_alerts:
                messages.append(("监控中断", f"{server.name} · 连续两次查询失败，暂时无法判断训练状态"))
            return messages
        self.failures = 0
        if self.boot_id and status.boot_id and self.boot_id != status.boot_id:
            self.previous = self.runs = None
            self.completed.clear()
            self.idle.clear()
            if fleet.connection_alerts:
                messages.append(("服务器已重启", f"{server.name} · 已重新开始监控，上次启动的任务结果未知"))
        self.boot_id = status.boot_id or self.boot_id

        minutes = server.idle_minutes if server.idle_minutes is not None else fleet.idle_minutes
        freed = self.idle.sample(
            status,
            at,
            minutes=minutes,
            indices=server.idle_gpus,
            initial=fleet.initial_idle,
            interval=server.config.poll_interval_seconds,
            enabled=fleet.idle_alerts,
        )
        if freed:
            cards = "、".join(f"GPU {i}" for i in freed)
            duration = f"已连续空闲 {minutes} 分钟" if minutes else "已空闲"
            messages.append((IDLE_TITLE, f"{server.name} · {cards} {duration}"))

        if status.runs is not None and server.owner == server.config.username:
            messages.extend(self._jobs(fleet, status.runs))
        if status.processes_complete:
            if self.previous:
                messages.extend(_process_changes(fleet, server, self.previous, status))
            self.previous = status
        return messages


_Results = SimpleQueue[tuple[_Source, GpuStatus | None, str]]


def _poll(source: _Source, results: _Results) -> None:
    # No Qt references in worker threads. A late SSH reply is safe even after exit.
    try:
        results.put((source, source.client.poll(), ""))
    except Exception as exc:
        results.put((source, None, str(exc) or type(exc).__name__))


class FleetMonitor(QObject):
    updated = Signal(str, object, str)
    alert = Signal(str, str)

    def __init__(self, fleet: Fleet, mock: bool = False, *, training=None) -> None:
        super().__init__()
        self.fleet = fleet
        self.mock = mock
        self.training = training
        self._running = False
        self._sources: dict[str, _Source] = {}
        self._results = _Results()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        if not self._running:
            self._running = True
            if self.training is not None:
                self.training.start()
            self.reconfigure(self.fleet)

    def stop(self) -> None:
        self._running = False
        if self.training is not None:
            self.training.stop()
        self._timer.stop()
        self._sources.clear()
        self._results = _Results()

    def reconfigure(self, fleet: Fleet, force: str | None = None) -> None:
        """Force a fresh client after an out-of-band credential change."""
        previous = self.fleet
        self.fleet = fleet
        if self.training is not None:
            self.training.configure(fleet, force)
        if not self._running:
            return
        sources = {}
        for i, server in enumerate(fleet.servers):
            if not server.enabled:
                continue
            old = self._sources.get(server.id)
            if (
                old
                and old.server.config == server.config
                and old.server.owner == server.owner
                and server.id != force
            ):
                if (
                    old.server != server
                    or previous.idle_alerts != fleet.idle_alerts
                    or previous.initial_idle != fleet.initial_idle
                    or previous.idle_minutes != fleet.idle_minutes
                ):
                    if not fleet.idle_alerts:
                        old.idle.clear()
                    old.due = 0
                old.server = server
                sources[server.id] = old
            else:
                client = MockGpuClient(i) if self.mock else SshGpuClient(server.config, owner=server.owner)
                sources[server.id] = _Source(server, client)
        self._sources = sources
        self._timer.start(0)

    def idle_note(self, server_id: str, uuid: str | None) -> str:
        source = self._sources.get(server_id)
        return source.idle.notes.get(uuid, "") if source and uuid else ""

    def job_records(self, server_id: str) -> tuple[Run, ...]:
        source = self._sources.get(server_id)
        return (source.runs or ()) if source else ()

    def refresh(self, server_id: str | None = None) -> None:
        if not self._running:
            return
        for key, source in self._sources.items():
            if server_id is None or key == server_id:
                if source.pending:
                    source.refresh_queued = True
                else:
                    source.due = 0
        self._timer.start(0)

    def _tick(self) -> None:
        while self._running:
            try:
                source, status, error = self._results.get_nowait()
            except Empty:
                break
            server = source.server
            if self._sources.get(server.id) is not source:
                continue  # Removed, disabled or edited during a query.
            source.pending = False
            at = monotonic()
            messages = source.observe(self.fleet, status, at)
            source.due = 0 if source.refresh_queued else at + server.config.poll_interval_seconds
            if source.idle.deadline is not None:
                # Confirm at the threshold even when polling less frequently.
                source.due = min(source.due, max(at + 5, source.idle.deadline))
            if self.training is not None:
                deadline = self.training.observe(server, status, at, source.sample_started)
                if deadline is not None:
                    source.due = min(source.due, max(at + 5, deadline))
            source.refresh_queued = False
            self.updated.emit(server.id, status, error)
            if self._sources.get(server.id) is source:
                for title, detail in messages:
                    self.alert.emit(title, detail)

        if not self._running or not self._sources:
            return
        now = monotonic()
        wait = 3600.0
        for source in self._sources.values():
            if not source.pending and source.due <= now:
                source.pending = True
                source.sample_started = now
                Thread(target=_poll, args=(source, self._results), daemon=True).start()
            wait = min(wait, 0.1 if source.pending else source.due - now)
        self._timer.start(max(1, round(wait * 1000)))
