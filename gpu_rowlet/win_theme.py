"""Windows application colour preference and non-client title bars."""

from __future__ import annotations

import ctypes
from functools import lru_cache

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36


def apps_theme():
    """Follow app windows, including Windows' custom light/dark combinations."""
    try:
        import winreg

        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_QUERY_VALUE) as key:
            light, kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
        if kind == winreg.REG_DWORD and light in (0, 1):
            return "light" if light else "dark"
    except (ImportError, OSError):
        pass
    return None


def colorref(rgb):
    """Convert a #RRGGBB style colour to a Win32 COLORREF."""
    return int.from_bytes(bytes.fromhex(rgb[1:]), "little")


@lru_cache(maxsize=1)
def _setter():
    fn = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
    fn.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32)
    fn.restype = ctypes.c_long
    return fn


def caption(hwnd, dark, background, foreground):
    """Explicit colours let a dark window keep its caption on a light desktop."""
    # Windows 11 supports caption and text colours. Each request is independent
    # so systems with only the dark-frame attribute still benefit from it.
    if not hwnd:
        return
    try:
        set_value = _setter()
        for key, raw in (
            (DWMWA_USE_IMMERSIVE_DARK_MODE, int(dark)),
            (DWMWA_CAPTION_COLOR, colorref(background)),
            (DWMWA_TEXT_COLOR, colorref(foreground)),
        ):
            value = ctypes.c_uint32(raw)
            set_value(hwnd, key, ctypes.byref(value), ctypes.sizeof(value))
    except (AttributeError, OSError):
        pass
