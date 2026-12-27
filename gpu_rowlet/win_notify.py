"""Windows desktop notifications with an application-specific history.

No imports, registration or changes to notification preferences at startup.
The only registration is a display name and icon for this application.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
import xml.etree.ElementTree as ET

from .config import BUNDLED_ROOT

APP_ID = "FangyangPet.Rowlet"
KEY = "Software\\Classes\\AppUserModelId\\" + APP_ID
GROUP = "gpu-idle"


def _register(icon: Path) -> None:
    import winreg

    # Do not touch Windows notification policies, Focus, Run or other apps.
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    ) as key:
        properties = {"DisplayName": "放羊"}
        if icon.is_file():
            properties["IconUri"] = str(icon.resolve())
        for prop, value in properties.items():
            try:
                if winreg.QueryValueEx(key, prop) == (value, winreg.REG_SZ):
                    continue
            except FileNotFoundError:
                pass
            winreg.SetValueEx(key, prop, 0, winreg.REG_SZ, value)


def content(title: str, note: str) -> str:
    # Treat server names as plain text, including any XML metacharacters.
    root = ET.Element("toast", {"duration": "short"})
    # The companion provides its own optional call on arrival. Do not
    # double-play the system chime or make fullscreen banners audible.
    ET.SubElement(root, "audio", {"silent": "true"})
    visual = ET.SubElement(root, "visual")
    binding = ET.SubElement(visual, "binding", {"template": "ToastGeneric"})
    for s in (title[:90], note[:460]):
        ET.SubElement(binding, "text").text = "".join(
            ch
            for ch in s
            if ch in "\n\t"
            or 32 <= ord(ch) <= 0xD7FF
            or 0xE000 <= ord(ch) <= 0xFFFD
            or 0x10000 <= ord(ch) <= 0x10FFFF
        )
    return ET.tostring(root, encoding="unicode")


@dataclass(frozen=True)
class Receipt:
    tag: str
    mode: str
    corner: bool
    setting: str = "ENABLED"


def mode() -> str:
    from winrt.windows.ui.notifications import ToastNotificationManager as Manager

    try:
        return Manager.get_default().notification_mode.name
    except (AttributeError, RuntimeError, OSError):
        return "UNKNOWN"


def in_history(tag: str) -> bool:
    """Read only our application's own Windows notification group."""
    from importlib import import_module

    # Loading this module registers the WinRT vector projection for history.
    import_module("winrt.windows.foundation.collections")
    from winrt.windows.ui.notifications import ToastNotificationManager as Manager

    return any(item.tag == tag and item.group == GROUP for item in Manager.history.get_history_with_id(APP_ID))


class IdleNotifications:
    def __init__(self, activated, failed):
        # Keep event delegates alive while Windows may still call them.
        self._items = {}
        self._activated = activated
        self._failed = failed
        self._notifier = None

    def show(self, title: str, note: str, fullscreen: bool) -> Receipt:
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import (
            ToastNotificationManager as Manager,
            ToastNotification,
            NotificationSetting,
            NotificationMirroring,
        )

        if self._notifier is None:
            _register(BUNDLED_ROOT / "assets" / "notification.png")
            self._notifier = Manager.create_toast_notifier_with_id(APP_ID)
        try:
            setting = self._notifier.setting
        except OSError as exc:
            # Some Windows 11 builds create an unpackaged application's
            # preference record only after its first notification is posted.
            # Only tolerate ERROR_NOT_FOUND. Windows still enforces policy
            # when Show is called. Never write any preference ourselves.
            if getattr(exc, "winerror", None) not in (-2147023728, 0x80070490, 1168):
                raise
            setting = None
        state = mode()
        if setting is not None and setting != NotificationSetting.ENABLED:
            return Receipt("", state, False, setting.name)

        # A full-screen game may suppress normal Windows banners. Keep a
        # silent native entry plus ONE app banner only in that situation.
        corner = fullscreen and state != "UNRESTRICTED"
        tag = uuid4().hex[:16]
        xml = XmlDocument()
        xml.load_xml(content(title, note))
        toast = ToastNotification(xml)
        toast.group = GROUP
        toast.tag = tag
        toast.suppress_popup = corner
        toast.notification_mirroring = NotificationMirroring.DISABLED
        callbacks = (
            toast.add_activated(lambda *_: self._activated()),
            toast.add_failed(lambda *_: self._failed(tag)),
        )
        self._items[tag] = (toast, callbacks)
        try:
            self._notifier.show(toast)
        except Exception:
            self._release(tag)
            raise
        while len(self._items) > 32:
            self._release(next(iter(self._items)))
        return Receipt(tag, state, corner, setting.name if setting is not None else "NO_ENTRY")

    def _release(self, tag):
        toast, (activated, failed) = self._items.pop(tag)
        try:
            toast.remove_activated(activated)
            toast.remove_failed(failed)
        except (OSError, RuntimeError):
            pass

    def close(self):
        for tag in list(self._items):
            self._release(tag)
        self._notifier = None
