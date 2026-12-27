"""User-initiated Windows login setting. Never install an entry on import or startup."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "FangyangPet.Rowlet"
# Entries from another installed copy can be deliberately switched to this copy.
# Never overwrite or delete somebody else's command just because its name matches.
_OURS = re.compile(
    r'"[^"]+\\(?:fangyangPet\.exe"|pythonw\.exe" "[^"]+\\fangyangPet\.py") --startup(?: --config "[^"]+")?',
    re.IGNORECASE,
)


def login_command(config: Path, executable: Path, frozen: bool) -> str:
    """Absolute paths only. There is no shell, cwd dependency or credential on this command line."""
    binary = executable.absolute()
    command = (
        [binary]
        if frozen
        else [binary.with_name("pythonw.exe"), Path(__file__).resolve().parents[1] / "fangyangPet.py"]
    )
    if not all(p.is_file() for p in command):
        raise ValueError("找不到无控制台启动程序，请使用完整的 Windows 便携版。")
    args = [*(f'"{p}"' for p in command), "--startup"]
    if config.absolute() != command[-1].parent / "config.json":
        args.extend(("--config", f'"{config.absolute()}"'))
    text = " ".join(args)
    if any(c in text for c in "\0\r\n") or '"' in str(config):
        raise ValueError("配置路径含有无效字符。")
    if len(text.encode("utf-16-le")) // 2 > 260:
        raise ValueError("启动命令过长，请将程序和配置移至较短的路径。")
    return text


class RunKey:
    """One named HKCU value. Read access does not create the registry key."""

    def read(self) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
                value, kind = winreg.QueryValueEx(key, VALUE_NAME)
        except FileNotFoundError:
            return None
        return value if kind == winreg.REG_SZ and isinstance(value, str) else ""

    def write(self, value: str | None) -> None:
        import winreg

        if value is None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
        else:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, value)


@dataclass(frozen=True)
class LoginState:
    enabled: bool
    available: bool
    detail: str


class LoginEntry:
    """Windows is the source of truth. A copied JSON file cannot opt a user in."""

    def __init__(self, command: str = "", store=None, unavailable=""):
        self.command = command
        self.store = store
        self.unavailable = unavailable

    @classmethod
    def for_app(cls, config: Path, mock: bool):
        if mock:
            return cls(unavailable="演示模式下不可用。请在正式版中设置。")
        if sys.platform != "win32":
            return cls(unavailable="仅适用于 Windows。")
        try:
            command = login_command(config, Path(sys.executable), getattr(sys, "frozen", False))
        except (OSError, ValueError) as exc:
            return cls(unavailable=str(exc))
        return cls(command, RunKey())

    def state(self) -> LoginState:
        if self.unavailable or self.store is None or not self.command:
            return LoginState(False, False, self.unavailable or "启动设置不可用。")
        try:
            current = self.store.read()
        except OSError:
            return LoginState(False, False, "无法读取 Windows 启动项，请检查当前用户权限。")
        if current is None:
            return LoginState(False, True, "登录 Windows 后直接显示桌宠，不打开监控中心。")
        if current.casefold() == self.command.casefold():
            return LoginState(True, True, "已为当前用户设置。登录后静默启动并使用当前配置。")
        if _OURS.fullmatch(current):
            return LoginState(False, True, "另一份放羊已设置自启动。开启后改用此版本和当前配置。")
        return LoginState(False, False, "同名启动项已被占用，未修改现有设置。")

    def change(self, enabled: bool) -> LoginState:
        before = self.state()
        if not before.available or before.enabled == enabled:
            return before
        try:
            self.store.write(self.command if enabled else None)
        except OSError:
            current = self.state()
            return LoginState(
                current.enabled, current.available, "无法修改 Windows 启动项，请检查当前用户权限。"
            )
        current = self.state()
        if current.available and current.enabled != enabled:
            return LoginState(current.enabled, True, "Windows 未保存这项设置，请检查启动项权限。")
        return current
