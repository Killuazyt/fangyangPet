"""Small, read-only Win32 probes for the desktop pet's automatic quiet mode."""

from __future__ import annotations

import ctypes as ct
from ctypes import byref, wintypes as w
import os

from .activity import CLIENTS, SHELL_CLASSES, call_window, fills_monitor, screen_reason


class _MonitorInfo(ct.Structure):
    _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


class _Process(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("usage", w.DWORD),
        ("pid", w.DWORD),
        ("heap", ct.c_size_t),
        ("module", w.DWORD),
        ("threads", w.DWORD),
        ("parent", w.DWORD),
        ("priority", w.LONG),
        ("flags", w.DWORD),
        ("name", w.WCHAR * w.MAX_PATH),
    ]


def _api(dll, name, restype, *args):
    fn = getattr(dll, name)
    fn.argtypes = args
    fn.restype = restype
    return fn


_user = ct.WinDLL("user32")
_kernel = ct.WinDLL("kernel32")
_CALLBACK = ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
_notification_state = _api(
    ct.WinDLL("shell32"), "SHQueryUserNotificationState", ct.c_long, ct.POINTER(ct.c_int)
)
_foreground = _api(_user, "GetForegroundWindow", w.HWND)
_visible = _api(_user, "IsWindowVisible", w.BOOL, w.HWND)
_minimized = _api(_user, "IsIconic", w.BOOL, w.HWND)
_maximized = _api(_user, "IsZoomed", w.BOOL, w.HWND)
_style = _api(_user, "GetWindowLongW", w.LONG, w.HWND, ct.c_int)
_get_class = _api(_user, "GetClassNameW", ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
_get_title = _api(_user, "GetWindowTextW", ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
_window_pid = _api(_user, "GetWindowThreadProcessId", w.DWORD, w.HWND, w.LPDWORD)
_client = _api(_user, "GetClientRect", w.BOOL, w.HWND, w.LPRECT)
_origin = _api(_user, "ClientToScreen", w.BOOL, w.HWND, w.LPPOINT)
_monitor = _api(_user, "MonitorFromWindow", w.HMONITOR, w.HWND, w.DWORD)
_monitor_info = _api(_user, "GetMonitorInfoW", w.BOOL, w.HMONITOR, ct.POINTER(_MonitorInfo))
_enum = _api(_user, "EnumWindows", w.BOOL, _CALLBACK, w.LPARAM)
_snapshot = _api(_kernel, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
_first = _api(_kernel, "Process32FirstW", w.BOOL, w.HANDLE, ct.POINTER(_Process))
_next = _api(_kernel, "Process32NextW", w.BOOL, w.HANDLE, ct.POINTER(_Process))
_close = _api(_kernel, "CloseHandle", w.BOOL, w.HANDLE)
_dwm = _api(ct.WinDLL("dwmapi"), "DwmGetWindowAttribute", ct.c_long, w.HWND, w.DWORD, w.LPVOID, w.DWORD)
_metrics = _api(_user, "GetSystemMetrics", ct.c_int, ct.c_int)


def _text(fn, hwnd):
    value = ct.create_unicode_buffer(192)
    fn(hwnd, value, len(value))
    return value.value


def _pid(hwnd):
    value = w.DWORD()
    _window_pid(hwnd, byref(value))
    return value.value


def _client_bounds(hwnd):
    rect, origin = w.RECT(), w.POINT()
    if _client(hwnd, byref(rect)) and _origin(hwnd, byref(origin)):
        return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom
    return None


def _covers(hwnd, display):
    info = _MonitorInfo()
    info.size = ct.sizeof(info)
    if not display or not _monitor_info(display, byref(info)):
        return False
    client = _client_bounds(hwnd)
    r = info.monitor
    # A borderless F11 window can retain WS_MAXIMIZE. Ignore only normally
    # framed maximized windows, even with an auto-hiding taskbar.
    caption = 0x00C00000  # WS_CAPTION
    framed = (_style(hwnd, -16) & caption) == caption
    return bool(client) and fills_monitor(
        client, (r.left, r.top, r.right, r.bottom), maximized=framed and _maximized(hwnd)
    )


def screen():
    """Fast foreground check, also used immediately before a toast is sent."""
    state = ct.c_int()
    shell = state.value if _notification_state(byref(state)) >= 0 else 0
    if shell in (1, 2, 3, 4):
        return screen_reason(shell, False)
    hwnd = _foreground()
    if not hwnd or not _visible(hwnd) or _minimized(hwnd) or _pid(hwnd) == os.getpid():
        return ""
    if _text(_get_class, hwnd).casefold() in SHELL_CLASSES:
        return ""
    return screen_reason(shell, _covers(hwnd, _monitor(hwnd, 0)))


def _clients():
    # PROCESSENTRY32 gives the image basename. No command lines, executable
    # paths, process handles or window text from unrelated programs are needed.
    handle = _snapshot(0x02, 0)  # TH32CS_SNAPPROCESS
    if handle in (None, ct.c_void_p(-1).value):
        return {}
    applications = {}
    try:
        entry = _Process()
        entry.size = ct.sizeof(entry)
        more = _first(handle, byref(entry))
        while more:
            name = CLIENTS.get(entry.name.casefold())
            if name:
                applications[entry.pid] = name
            more = _next(handle, byref(entry))
    finally:
        _close(handle)
    return applications


def _windows(clients, multiple):
    """Detect calls even when minimized, plus full-screen content on a second monitor."""
    result = ""
    visited = set()

    @_CALLBACK
    def inspect(hwnd, _):
        nonlocal result
        if not _visible(hwnd):
            return True
        pid = _pid(hwnd)
        if not pid or pid == os.getpid():
            return True
        if pid in clients:
            bounds = _client_bounds(hwnd)
            width, height = (bounds[2] - bounds[0], bounds[3] - bounds[1]) if bounds else (0, 0)
            if call_window(clients[pid], _text(_get_class, hwnd), _text(_get_title, hwnd), width, height):
                result = clients[pid]
                return False
        if not multiple or _minimized(hwnd):
            return True
        display = _monitor(hwnd, 0)
        if not display or display in visited:
            return True
        # EnumWindows walks top-down. Skip taskbars, virtual-desktop windows,
        # tools and small floating controls before deciding which app is on top.
        if _style(hwnd, -20) & 0x80 or _text(_get_class, hwnd).casefold() in SHELL_CLASSES:
            return True
        cloaked = w.DWORD()
        if _dwm(hwnd, 14, byref(cloaked), ct.sizeof(cloaked)) >= 0 and cloaked.value:
            return True
        bounds = _client_bounds(hwnd)
        if not bounds or bounds[2] - bounds[0] < 320 or bounds[3] - bounds[1] < 160:
            return True
        visited.add(display)
        if _covers(hwnd, display):
            result = "全屏应用"
            return bool(clients)  # a meeting window may be underneath
        return True

    _enum(inspect, 0)
    return result


def background():
    """Low-frequency checks run outside the Qt GUI thread."""
    apps = _clients()
    multiple = _metrics(80) > 1  # SM_CMONITORS
    if not apps and not multiple:
        return ""
    reason = _windows(apps, multiple)
    if reason not in ("","全屏应用") or not apps:
        return reason
    try:
        from .win_audio import active_call

        return active_call(apps) or reason
    except (OSError, ImportError, AttributeError):
        return reason
