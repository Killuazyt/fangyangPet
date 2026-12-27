from __future__ import annotations

from dataclasses import dataclass, field, replace
import csv
import io
import re
from typing import Iterable

from .jobs import IDENTITY, Run, proc_failure, read_runs


@dataclass(frozen=True)
class GpuSample:
    index: int
    uuid: str | None
    utilization_gpu: int | None
    memory_used_mb: int | None
    memory_total_mb: int | None
    name: str | None = None


@dataclass(frozen=True)
class ComputeProcess:
    gpu_uuid: str
    pid: int | None
    process_name: str
    used_memory_mb: int | None
    user: str | None = None
    command: str | None = None
    started_at: int | None = None  # Unix seconds on the remote host
    elapsed_seconds: int | None = None
    identity: str | None = None  # boot_id and raw start tick, independent of wall clock
    task_key: str | None = None


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    user: str | None
    command_name: str | None
    command: str | None
    started_at: int | None = None
    elapsed_seconds: int | None = None
    identity: str | None = None
    task_key: str | None = None


@dataclass(frozen=True)
class GpuStatus:
    gpus: list[GpuSample]
    processes: list[ComputeProcess]
    idle_indices: list[int]
    busy_indices: list[int]
    process_counts_by_index: dict[int, int]
    processes_complete: bool = True
    # Prior tasks waiting for exit confirmation, including CPU-only phases
    # and temporarily hidden metadata. Never count these as GPU allocations.
    running_off_gpu: tuple[ComputeProcess, ...] = ()
    boot_id: str = ""
    runs: tuple[Run, ...] | None = None
    exit_info: dict[int, str] = field(default_factory=dict)

    @property
    def unknown_indices(self) -> list[int]:
        known = set(self.idle_indices) | set(self.busy_indices)
        return [gpu.index for gpu in self.gpus if gpu.index not in known]

    @property
    def any_idle(self) -> bool:
        return bool(self.idle_indices)

    def bubble_message(self) -> str:
        if self.unknown_indices:
            idle = f"{_format_gpu_list(self.idle_indices)} 空闲；" if self.idle_indices else ""
            return f"{idle}{_format_gpu_list(self.unknown_indices)} 状态未知。"
        if not self.processes_complete:
            return "进程信息不完整，暂不判断空闲。"
        if self.idle_indices:
            idle = _format_gpu_list(self.idle_indices)
            busy = _format_gpu_list(self.busy_indices)
            if self.busy_indices:
                return f"{idle} \u76ee\u524d\u7a7a\u95f2\uff1b{busy} \u6b63\u5fd9\u3002"
            return f"{idle} \u76ee\u524d\u7a7a\u95f2\u3002"
        if self.busy_indices:
            return f"{_format_gpu_list(self.busy_indices)} \u6b63\u5fd9\u3002"
        return "\u672a\u68c0\u6d4b\u5230 NVIDIA GPU\u3002"

    def processes_for_gpu(self, gpu: GpuSample) -> list[ComputeProcess]:
        return [proc for proc in self.processes if proc.gpu_uuid == gpu.uuid]


def parse_gpu_csv(text: str) -> list[GpuSample]:
    samples: list[GpuSample] = []
    seen: set[int] = set()
    for row in _csv_rows(text):
        if not row:
            continue
        name = None
        if len(row) >= 6:
            index, uuid, *names, util, used, total = row
            name = ", ".join(names)
        elif len(row) >= 5:
            index, uuid, util, used, total = row[:5]
        elif len(row) >= 4:
            index, util, used, total = row[:4]
            uuid = ""
        else:
            raise ValueError("无法识别 nvidia-smi 显卡数据。")
        gpu_index = _int_or_none(index)
        if gpu_index is None or gpu_index in seen:
            raise ValueError("显卡编号缺失或重复。")
        seen.add(gpu_index)
        utilization = _int_or_none(util)
        total_mb = _int_or_none(total)
        samples.append(
            GpuSample(
                index=gpu_index,
                uuid=uuid if uuid and uuid.upper() not in {"N/A", "[N/A]"} else None,
                utilization_gpu=utilization if utilization is not None and utilization <= 100 else None,
                memory_used_mb=_int_or_none(used),
                memory_total_mb=total_mb or None,
                name=name.strip() if name else None,
            )
        )
    return samples


def parse_compute_process_csv(text: str) -> list[ComputeProcess]:
    return _process_rows(text)[0]


def _process_rows(text: str) -> tuple[list[ComputeProcess], bool]:
    processes: list[ComputeProcess] = []
    complete = True
    for row in _csv_rows(text):
        if len(row) < 4:
            complete = False
            continue
        gpu_uuid, pid, *name_parts, used_memory = row
        if not gpu_uuid:
            complete = False
            continue
        processes.append(
            ComputeProcess(
                gpu_uuid=gpu_uuid,
                pid=_int_or_none(pid) or None,
                process_name=", ".join(name_parts),
                used_memory_mb=_int_or_none(used_memory),
            )
        )
    return processes, complete


def _identity(token: str) -> str | None:
    # Linux /proc/sys/kernel/random/boot_id plus /proc/<pid>/stat field 22.
    # Reject truncated data, timestamps and partial identifiers.
    if re.fullmatch(IDENTITY, token, re.I):
        return token.lower()
    return None


def parse_process_info(text: str) -> dict[int, ProcessInfo]:
    infos: dict[int, ProcessInfo] = {}
    for line in text.split("\n"):
        if not line.strip():
            continue
        # Always leave the last field intact so shell pipelines remain readable.
        started_at = elapsed = identity = task_key = None
        if line.startswith(("v2|", "v3|", "v4|")):
            count = {"v2": 7, "v3": 8, "v4": 9}[line[:2]]
            parts = line.split("|", count - 1)
            if len(parts) != count:
                continue
            _, number, user, start, age, *token, name, command = parts
            if token:
                identity = _identity(token[0])
            if len(token) > 1 and token[1]:
                task_key = token[1]
            started_at = _int_or_none(start) or None
            elapsed = _int_or_none(age)
        else:
            parts = line.split("|", 3)
            if len(parts) != 4:
                continue
            number, user, name, command = parts
        pid = _int_or_none(number)
        if not pid:
            continue
        infos[pid] = ProcessInfo(
            pid,
            user.strip() or None,
            name.strip() or None,
            command.strip() or None,
            started_at,
            elapsed,
            identity,
            task_key,
        )
    return infos


def enrich_processes(
    processes: Iterable[ComputeProcess],
    process_info: dict[int, ProcessInfo],
) -> list[ComputeProcess]:
    enriched: list[ComputeProcess] = []
    for process in processes:
        info = process_info.get(process.pid or -1)
        if info:
            enriched.append(
                replace(
                    process,
                    user=info.user,
                    started_at=info.started_at,
                    elapsed_seconds=info.elapsed_seconds,
                    identity=info.identity,
                    task_key=info.task_key,
                    command=info.command or info.command_name,
                    process_name=process.process_name or info.command_name or "",
                )
            )
        else:
            enriched.append(process)
    return enriched


def evaluate_status(
    gpus: Iterable[GpuSample],
    processes: Iterable[ComputeProcess],
    idle_util_threshold: int,
    idle_memory_threshold_mb: int,
    *,
    processes_complete: bool = True,
) -> GpuStatus:
    gpu_list = sorted(list(gpus), key=lambda gpu: gpu.index)
    process_list = list(processes)
    uuid_to_index = {gpu.uuid: gpu.index for gpu in gpu_list if gpu.uuid}
    if len(uuid_to_index) != len(gpu_list):
        processes_complete = False
    process_counts: dict[int, int] = {gpu.index: 0 for gpu in gpu_list}
    for proc in process_list:
        index = uuid_to_index.get(proc.gpu_uuid)
        if index is None:
            processes_complete = False
        if index is not None:
            process_counts[index] = process_counts.get(index, 0) + 1

    idle_indices: list[int] = []
    busy_indices: list[int] = []
    for gpu in gpu_list:
        has_processes = process_counts.get(gpu.index, 0) > 0
        util = gpu.utilization_gpu
        used = gpu.memory_used_mb
        if (
            has_processes
            or (util is not None and util > idle_util_threshold)
            or (used is not None and used > idle_memory_threshold_mb)
        ):
            busy_indices.append(gpu.index)
        elif processes_complete and util is not None and used is not None and gpu.memory_total_mb:
            idle_indices.append(gpu.index)

    return GpuStatus(
        gpus=gpu_list,
        processes=process_list,
        idle_indices=idle_indices,
        busy_indices=busy_indices,
        process_counts_by_index=process_counts,
        processes_complete=processes_complete,
    )


def status_from_remote_output(
    text: str,
    idle_util_threshold: int,
    idle_memory_threshold_mb: int,
    *,
    watching: Iterable[ComputeProcess] = (),
) -> GpuStatus:
    sections = split_remote_output(text)
    samples = parse_gpu_csv(sections.get("GPU", ""))
    if not samples:
        raise ValueError("未收到 NVIDIA 显卡数据，请检查远端 nvidia-smi。")
    rows, complete = _process_rows(sections.get("PROCS", ""))
    metadata = sections.get("PS", "")
    processes = enrich_processes(rows, parse_process_info(metadata))
    boot_id, runs = read_runs(sections.get("RUNS", ""))
    registered = {job.key for job in runs or ()}
    watching = tuple(watching)
    linked = {(p.pid, p.identity): p.task_key for p in watching if p.identity and p.task_key}
    # A momentarily unreadable record must not turn an already associated
    # distributed worker into an independent job. PID alone is not stable.
    processes = [
        replace(p, task_key=linked.get((p.pid, p.identity))) if p.task_key not in registered else p
        for p in processes
    ]
    # __PS__ marks success of the NVIDIA query. Metadata is optional, e.g.
    # /proc may hide other users even while nvidia-smi lists their allocations.
    complete = complete and "PROCS" in sections and "PS" in sections
    status = evaluate_status(
        samples,
        processes,
        idle_util_threshold,
        idle_memory_threshold_mb,
        processes_complete=complete,
    )
    status = replace(status, boot_id=boot_id, runs=runs)
    if not status.processes_complete:
        return status

    # GPU memory can be freed while a training script is still writing files.
    # Carry a PID forward unless there is explicit evidence of exit or reuse.
    observations = {}
    for line in sections.get("CHECK", "").splitlines():
        pid, sep, result = line.partition("|")
        if sep and re.fullmatch(r"[0-9]{1,9}", pid):
            observations[int(pid)] = result
    active = {p.pid: p for p in processes if p.pid is not None}
    pending = []
    failures = {}
    for proc in watching:
        if proc.pid is None:
            continue
        current = active.get(proc.pid)
        if current is not None:
            if current.identity and proc.identity and current.identity != proc.identity:
                continue  # PID reused. Fleet compares both identities.
            if current.user != proc.user or (proc.identity and not current.identity):
                pending.append(proc)  # keep the known owner and identity for the next comparison
            continue
        result = observations.get(proc.pid, "")
        if result.startswith("gone|"):
            _, _, rest = result.partition("|")
            token, _, word = rest.partition("|")
            if proc.identity and _identity(token) == proc.identity:
                detail = proc_failure(word)
                if detail:
                    failures[proc.pid] = detail
                continue
            if _identity(token):
                continue  # Gone, but exit evidence cannot be assigned to the original task.
        identity = _identity(result)
        if result == "gone" or (identity and proc.identity and identity != proc.identity):
            continue
        pending.append(proc)
    return replace(status, running_off_gpu=tuple(pending), exit_info=failures)


def split_remote_output(text: str) -> dict[str, str]:
    markers = {
        "__GPU__": "GPU",
        "__PROCS__": "PROCS",
        "__PS__": "PS",
        "__CHECK__": "CHECK",
        "__RUNS__": "RUNS",
    }
    sections: dict[str, list[str]] = {}
    current: str | None = None
    # Unicode line separators can occur inside command arguments. The transport
    # uses only ASCII line feeds for sections, including the PID check section.
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped in markers:
            current = markers[stripped]
            if current in sections:
                raise ValueError("监控数据段重复，已忽略本次快照。")
            sections[current] = []
            continue
        if current:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def _csv_rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        cleaned = [cell.strip() for cell in row]
        if any(cleaned) and cleaned[0].lower() != "no running processes found":
            rows.append(cleaned)
    return rows


def _int_or_none(value: str) -> int | None:
    match = re.fullmatch(r"([0-9]+)(?:\s*(?:MiB|%))?", value.strip())
    return int(match[1]) if match else None


def _format_gpu_list(indices: list[int]) -> str:
    if not indices:
        return "GPU"
    return "\u3001".join(f"GPU {index}" for index in indices)
