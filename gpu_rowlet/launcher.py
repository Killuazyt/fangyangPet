"""Prepare an explicit, reviewable setup command. Never executed by desktop SSH."""

from __future__ import annotations

from pathlib import Path
import sys

from .config import PROJECT_ROOT

PREFIX = "python3 ~/.local/share/fangyang-pet/rowlet_run.py -- "
EXAMPLE = PREFIX + "python train.py"


def launcher_path() -> Path:
    return (PROJECT_ROOT if getattr(sys, "frozen", False) else PROJECT_ROOT / "tools") / "rowlet_run.py"


def installer() -> str:
    """Human-readable Linux shell command for the user to review and run."""
    source = launcher_path().read_text(encoding="utf-8").rstrip()
    marker = "ROWLET_RUN_END"
    if marker in source.splitlines() or not source.startswith("#!/usr/bin/env python3"):
        raise ValueError("启动脚本内容不完整")
    return f"""(
  umask 077
  dir="$HOME/.local/share/fangyang-pet"
  mkdir -p "$dir" || exit 1
  file="$dir/rowlet_run.py"
  if [ -e "$file" ] || [ -L "$file" ]; then
    echo "Already exists, kept existing $file"
    exit 0
  fi
  set -C
  cat > "$file" <<'{marker}'
{source}
{marker}
  [ "$?" = 0 ] && echo "Installed $file"
)"""
