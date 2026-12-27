"""Local activity rules. No window caption, meeting ID or audio data leaves a scan."""

from __future__ import annotations

import re

CLIENTS = {
    **dict.fromkeys(
        ("wemeetapp.exe", "wemeet.exe", "tencentmeeting.exe", "voovmeeting.exe", "voovmeetingapp.exe"),
        "腾讯会议",
    ),
    **dict.fromkeys(("zoom.exe", "zoomhost.exe", "cpthost.exe"), "Zoom"),
    **dict.fromkeys(("ms-teams.exe", "teams.exe"), "Teams"),
    **dict.fromkeys(("feishu.exe", "lark.exe"), "飞书"),
    "dingtalk.exe": "钉钉",
}
MEETING_ONLY = {"腾讯会议", "Zoom"}
SHELL_CLASSES = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "multitaskingviewframe",
    "windows.ui.core.corewindow.desktop",
}


def fills_monitor(client, monitor, *, maximized=False) -> bool:
    """Use screen-space client pixels, excluding title bars and invisible resize margins."""
    x, y, right, bottom = monitor
    if maximized or x >= right or y >= bottom:
        return False
    a, b, c, d = client
    return a <= x + 1 and b <= y + 1 and c >= right - 1 and d >= bottom - 1


def screen_reason(shell: int, covers: bool) -> str:
    # QUERY_USER_NOTIFICATION_STATE. 6 (new Windows profile) and 7 (Store app)
    # are not evidence of a call or full-screen activity.
    if shell == 1:
        return "屏幕已锁定"
    if shell == 4:
        return "演示模式"
    if shell in (2, 3) or covers:
        return "全屏应用"
    return ""


def call_window(app: str, kind: str, title: str, width: int, height: int) -> bool:
    """A tray agent or small launcher alone is not evidence of a meeting."""
    if app not in CLIENTS.values():
        return False
    kind = kind.casefold().replace("_", "")
    title = title.strip().casefold()
    if any(
        s in kind
        for s in (
            "meetingframe",
            "inmeeting",
            "meetingwindow",
            "meetingwnd",
            "meetingfloat",
            "meetingtoolbar",
            "sharetoolbar",
            "meetingroom",
            "sharingbar",
            "meetingminiwnd",
        )
    ):
        return True
    if any(
        s in title
        for s in (
            "会议中",
            "正在开会",
            "通话中",
            "正在共享",
            "屏幕共享中",
            "正在分享屏幕",
            "共享工具栏",
            "停止共享",
            "会议浮窗",
            "正在演示",
            "in a meeting",
            "meeting controls",
            "sharing your screen",
            "stop sharing",
            "meeting id:",
            "会议号：",
        )
    ):
        return True
    if any(
        s in title
        for s in (
            "加入会议",
            "预定会议",
            "预订会议",
            "设置",
            "历史会议",
            "会议列表",
            "会议详情",
            "join meeting",
            "settings",
            "schedule a meeting",
        )
    ):
        return False
    if app == "腾讯会议":
        if title in ("共享屏幕", "屏幕共享", "屏幕分享", "会议控制", "分享屏幕"):
            return True
        if re.search(r"(?<!\d)\d{3}[- ]?\d{3}[- ]?\d{3,5}(?!\d)", title):
            return True
        if any(word in title for word in ("快速会议", "的会议", "腾讯会议室", "meeting room")):
            return True
        # The call canvas is landscape even when muted. Some WeMeet versions
        # use the same title and Qt class for the smaller portrait launcher.
        return (
            width >= 610
            and height >= 330
            and width >= height * 1.18
            and ("腾讯会议" in title or "voov meeting" in title or not title)
        )
    if app == "Zoom":
        return kind.startswith(("zpcontentview", "zplumainfrmbkg", "zpsharetoolbar")) or title in (
            "zoom meeting",
            "zoom 会议",
            "zoom webinar",
            "zoom 网络研讨会",
        )
    if app == "Teams":
        return title.startswith(("meeting with ", "call with ", "与 ")) and (
            "teams" in title or "通话" in title or "会议" in title
        )
    return False


class QuietPeriod:
    """Enter on the first positive sample. Debounce only release, including app switches."""

    def __init__(self, settle=2.4):
        self.settle = settle
        self._auto = ""
        self._clear_since = None
        self.manual = False

    def update(self, now: float, detected: str, enabled: bool) -> str:
        if not enabled or detected:
            self._auto = detected if enabled else ""
            self._clear_since = None
        elif self._auto:
            if self._clear_since is None:
                self._clear_since = now
            if now - self._clear_since >= self.settle:
                self._auto = ""
                self._clear_since = None
        return "临时免打扰" if self.manual else self._auto
