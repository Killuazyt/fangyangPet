from __future__ import annotations

import time
from dataclasses import replace

from .gpu import ComputeProcess, GpuSample, GpuStatus, evaluate_status
from .jobs import Run


# One entry per GPU. Jobs use (owner, PID, command, age in seconds, MiB, load).
_HOSTS = (
    (
        "NVIDIA GeForce RTX 4090",
        24576,
        (
            ("zyt", 18421, "python train.py --model dinov3 --epochs 120", 12934, 18712, 92),
            None,
            ("zyt", 27583, "python validate.py --split test", 1272, 9856, 65),
            None,
        ),
    ),
    (
        "NVIDIA A100 80GB PCIe",
        81920,
        (
            ("chen", 13509, "python pretrain.py --batch-size 64", 93787, 68240, 95),
            None,
        ),
    ),
    (
        "NVIDIA GeForce RTX 3090",
        24576,
        (
            ("zyt", 4621, "python predict.py --batch-size 8", 3854, 12348, 73),
            ("lin", 9842, "python serve.py --workers 2", 16701, 17284, 38),
        ),
    ),
)


class MockGpuClient:
    """Reproducible offline sample, including release of GPU 2 on the fourth refresh."""

    def __init__(self, index: int = 0) -> None:
        self._host = index % len(_HOSTS)
        self._tick = 0
        self._epoch = int(time.time())
        self._next_job_start = self._epoch

    def poll(self) -> GpuStatus:
        now = int(time.time())
        tick = self._tick
        self._tick += 1
        model, total, jobs = _HOSTS[self._host]
        samples, processes = [], []
        boot = f"12345678-1234-1234-bbb1-123456789ab{self._host}"

        def example(pid, start, end, phase, value, label):
            return Run(
                pid,
                f"{boot}:{pid*2}",
                self._epoch - start,
                self._epoch - end if end is not None else 0,
                phase,
                value,
                label,
            )

        history = []
        if self._host == 0:
            history = [
                example(18412, 12934, None, "running", 0, "train.py"),
                example(14101, 15520, 14120, "exit", 0, "eval.py"),
            ]
            if tick >= 6:
                history.append(example(31200, 0, 0, "exit", 1, "resume.py"))
        if self._host == 1:
            history = [
                example(12703, 7500, 7200, "signal", 15, "pretrain.py"),
                example(16219, 5300, 3550, "exit", 0, "export.py"),
            ]
        if self._host == 2:
            history = [example(2750, 3280, 3100, "exit", 2, "finetune.py")]
        for card, job in enumerate(jobs):
            uuid = f"GPU-mock-{self._host}-{card}"
            if self._host == 0 and card == 2 and tick >= 3:
                job = None
            if self._host == 1 and card == 1 and tick >= 6:
                if tick == 6:
                    self._next_job_start = now
                job = ("zyt", 38761, "python finetune.py --lr 0.0001", 0, 47332, 86)
            if job:
                owner, pid, command, age, memory, base_load = job
                start = self._epoch - age if age else self._next_job_start
                load = base_load + (0, -4, 3, 1, -6, 2)[(tick + card) % 6]
                used = memory + 164
                processes.append(
                    ComputeProcess(
                        uuid,
                        pid,
                        "python",
                        memory,
                        owner,
                        command,
                        start,
                        max(0, now - start),
                        f"{boot}:{pid}",
                        history[0].key if pid == 18421 else None,
                    )
                )
            else:
                load = (tick + card) % 2
                used = 32 + card * 8
            samples.append(GpuSample(card, uuid, load, used, total, model))
        status = evaluate_status(samples, processes, idle_util_threshold=5, idle_memory_threshold_mb=512)
        return replace(status, boot_id=boot, runs=tuple(history))
