"""Native toast payload and COM delegate tests without registry or OS delivery."""

import sys
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from gpu_rowlet.idle import IDLE_TEST, IDLE_TITLE
from gpu_rowlet.win_notify import IdleNotifications, content, GROUP


class WindowsToastTests(unittest.TestCase):
    def test_plain_safe_xml(self):
        title = IDLE_TITLE
        note = "实验室 & <text>2</text> \0\ud800\n 训练主机 · GPU 0 已空闲"
        xml = ET.fromstring(content(title, note))
        self.assertEqual(xml.tag, "toast")
        self.assertNotIn("scenario", xml.attrib)
        self.assertEqual(xml.find("audio").get("silent"), "true")
        self.assertEqual(xml.find(".//binding").get("template"), "ToastGeneric")
        self.assertEqual([el.text for el in xml.findall(".//text")], [title, note.replace("\0\ud800", "")])

    @unittest.skipUnless(sys.platform == "win32", "WinRT bindings on Windows")
    def test_silent_native_history_only_in_restricted_fullscreen(self):
        from winrt.windows.ui.notifications import NotificationSetting

        n = IdleNotifications(Mock(), Mock())
        self.addCleanup(n.close)
        n._notifier = Mock(setting=NotificationSetting.ENABLED)
        for state, fullscreen, expected in (
            ("UNRESTRICTED", False, False),
            ("UNRESTRICTED", True, False),
            ("ALARMS_ONLY", False, False),
            ("ALARMS_ONLY", True, True),
            ("PRIORITY_ONLY", True, True),
        ):
            with patch("gpu_rowlet.win_notify.mode", return_value=state):
                receipt = n.show(IDLE_TEST, "演示机 · GPU 0", fullscreen)
            item = n._notifier.show.call_args.args[0]
            self.assertEqual(receipt.corner, expected)
            self.assertEqual(item.suppress_popup, expected)
            self.assertIn(IDLE_TITLE, item.content.get_xml())
            self.assertEqual((item.tag, item.group), (receipt.tag, GROUP))
        n._notifier.reset_mock()
        n._notifier.setting = NotificationSetting.DISABLED_FOR_APPLICATION
        receipt = n.show(IDLE_TITLE, "禁用", True)
        self.assertFalse(receipt.tag or receipt.corner)
        n._notifier.show.assert_not_called()
        n.close()
        self.assertFalse(n._items)

    @unittest.skipUnless(sys.platform == "win32", "WinRT bindings on Windows")
    def test_first_use_missing_policy_is_distinct_from_block(self):
        import ctypes
        from unittest.mock import PropertyMock

        n = IdleNotifications(Mock(), Mock())
        self.addCleanup(n.close)
        n._notifier = Mock()
        type(n._notifier).setting = PropertyMock(side_effect=ctypes.WinError(1168))
        with patch("gpu_rowlet.win_notify.mode", return_value="UNRESTRICTED"):
            receipt = n.show(IDLE_TEST, "GPU 0", False)
            self.assertTrue(receipt.tag)
            self.assertEqual(receipt.setting, "NO_ENTRY")
            type(n._notifier).setting = PropertyMock(side_effect=ctypes.WinError(5))
            with self.assertRaises(OSError):
                n.show(IDLE_TEST, "GPU 1", False)
            n._notifier.show.assert_called_once()
