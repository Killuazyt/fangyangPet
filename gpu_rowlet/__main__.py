from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

from .config import DEFAULT_CONFIG_PATH
from .fleet import Fleet, Server, load_fleet, mock_fleet
from .gpu import GpuStatus
from .mock_client import MockGpuClient
from .ssh_client import SshGpuClient, SshResult


def _select(fleet: Fleet, selector: str | None) -> list[tuple[int, Server]]:
    targets = [(i, s) for i, s in enumerate(fleet.servers) if s.enabled]
    if selector is not None:
        matches = [(i, s) for i, s in targets if s.id == selector]
        targets = matches or [(i, s) for i, s in targets if s.name == selector]
        if len(targets) > 1:
            raise ValueError("服务器名称重复，请用 --server 指定唯一 ID。")
    if not targets:
        raise ValueError("没有匹配的已启用服务器，请检查配置和 --server 参数。")
    return targets


def _summary(status: GpuStatus, single: bool) -> dict:
    # Explicit allowlist: never serialize process command lines or connection data.
    data = {
        "any_idle": status.any_idle,
        "idle_indices": status.idle_indices,
        "busy_indices": status.busy_indices,
        "message": status.bubble_message(),
    }
    if not single:
        data["processes_complete"] = status.processes_complete
        data["unknown_indices"] = status.unknown_indices
        data["gpus"] = [
            {
                "index": g.index,
                "name": g.name,
                "utilization_gpu": g.utilization_gpu,
                "memory_used_mb": g.memory_used_mb,
                "memory_total_mb": g.memory_total_mb,
                "process_count": (
                    status.process_counts_by_index.get(g.index, 0) if status.processes_complete else None
                ),
            }
            for g in status.gpus
        ]
    return data


def _run_cli(targets: list[tuple[int, Server]], mock: bool, test_ssh: bool) -> int:
    if test_ssh and mock:
        print("mock mode: SSH test skipped")
        return 0

    def query(target: tuple[int, Server]) -> GpuStatus | SshResult:
        i, server = target
        try:
            if mock:
                return MockGpuClient(i).poll()
            client = SshGpuClient(server.config, owner=server.owner)
            return client.test_connection() if test_ssh else client.poll()
        except Exception:
            # Remote errors can contain login details or partial process output.
            return SshResult(1, "", "SSH 或显卡查询失败，请在监控中心检查连接。")

    single = len(targets) == 1
    rows = []
    exit_code = 0
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        for (i, server), result in zip(targets, pool.map(query, targets)):
            label = server.name if server.name != server.config.host else f"服务器 {i + 1}"
            if isinstance(result, SshResult):
                if result.returncode:
                    exit_code = result.returncode if single else 1
                if test_ssh:
                    if not single:
                        print(f"[{label}]")
                    print(result.stdout.strip())
                    if result.stderr.strip():
                        print(result.stderr.strip(), file=sys.stderr)
                    continue
                if single:
                    print(result.stderr, file=sys.stderr)
                    return exit_code
                data = {"error": result.stderr}
            else:
                data = _summary(result, single)
            if not single:
                data = {"id": server.id, "name": label, **data}
            rows.append(data)
    if not test_ssh:
        print(json.dumps(rows[0] if single else {"servers": rows}, ensure_ascii=False, indent=2))
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rowlet desktop monitor for remote NVIDIA GPU idleness.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config.json.")
    parser.add_argument("--mock", action="store_true", help="Run with local mock GPU data.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Poll enabled servers once and print JSON.")
    mode.add_argument("--test-ssh", action="store_true", help="Test SSH and nvidia-smi availability.")
    mode.add_argument(
        "--gallery", action="store_true", help="Show the interactive Rowlet art without monitoring."
    )
    mode.add_argument("--pet-only", action="store_true", help="Start with the dashboard hidden.")
    mode.add_argument(
        "--startup", action="store_true", help="Start the desktop pet quietly at Windows sign-in."
    )
    mode.add_argument(
        "--snapshot", type=Path, metavar="DIR", help="Save demo previews and exit. Requires --mock."
    )
    parser.add_argument("--server", help="Limit --once or --test-ssh to an enabled server by ID or name.")
    args = parser.parse_args(argv)
    if args.server is not None and not (args.once or args.test_ssh):
        parser.error("--server requires --once or --test-ssh")
    if args.snapshot and not args.mock:
        parser.error("--snapshot requires --mock")
    if args.startup and args.mock:
        parser.error("--startup does not use demo data")

    try:
        if args.gallery:
            from .gallery import run_gallery

            return run_gallery()
        config_path = Path(args.config).resolve()
        fleet = mock_fleet() if args.mock else load_fleet(config_path)
        if args.snapshot:
            from .preview import verify_demo

            return verify_demo(fleet, args.snapshot)
        if args.once or args.test_ssh:
            try:
                targets = _select(fleet, args.server)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            return _run_cli(targets, args.mock, args.test_ssh)

        from .desktop import run_desktop

        if args.startup:
            return run_desktop(fleet, config_path, pet_only=True, startup=True)
        return run_desktop(fleet, config_path, args.mock, args.pet_only)
    except Exception as exc:
        message = "请检查配置文件及运行环境。" if args.once else str(exc)
        if sys.stderr is not None:
            print(f"gpu-rowlet-monitor: {message}", file=sys.stderr)
        elif not args.once and not args.test_ssh and not args.startup:
            from PySide6.QtWidgets import QApplication, QMessageBox

            app = QApplication.instance() or QApplication(sys.argv[:1])
            QMessageBox.critical(app.activeWindow(), "木木枭启动失败", message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
