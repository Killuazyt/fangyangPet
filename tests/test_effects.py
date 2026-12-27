"""Playback routing and silent Qt tests. Never open the system sound device."""

from __future__ import annotations

from array import array
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gpu_rowlet.desktop import Desktop
from gpu_rowlet.effects import CLIPS, CUES, DEFAULT_VOLUME, Effects, pcm
from gpu_rowlet.fleet import load_fleet, mock_fleet, save_fleet
from gpu_rowlet.idle import IDLE_TITLE
from gpu_rowlet.motion import ACTIONS
from gpu_rowlet.widgets import Toggle


def samples(data):
    with wave.open(BytesIO(data), "rb") as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (24000, 1, 2)
        return array("h", f.readframes(f.getnframes()))


class AudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle("Fusion")

    def test_assets_have_fades_and_gain_is_per_clip(self):
        self.assertEqual(set(CLIPS), {key for key, _ in CUES.values()})
        self.assertTrue(ACTIONS.keys() <= CUES.keys())
        for name in CLIPS:
            with self.subTest(clip=name):
                full = samples(pcm(name, 100))
                default = samples(pcm(name, DEFAULT_VOLUME))
                self.assertTrue(3000 < len(full) < 48000)
                self.assertEqual(0, abs(full[0]) + abs(full[-1]))
                self.assertTrue(500 < max(map(abs, full)) < 18000)
                self.assertFalse(any(samples(pcm(name, 0))))
                self.assertEqual(list(default), [round(s * 0.35) for s in full])
        for invalid in ("../notice", "unknown", "", "awake"):
            with self.assertRaises(ValueError):
                pcm(invalid, 30)

    def test_volume_and_visit_preferences_round_trip_with_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.json"
            save_fleet(mock_fleet(), path)
            data = json.loads(path.read_text(encoding="utf-8"))
            for key in ("center_idle", "pet_sound", "pet_volume"):
                del data[key]
            path.write_text(json.dumps(data), encoding="utf-8")
            old = load_fleet(path)
            self.assertEqual((old.center_idle, old.pet_sound, old.pet_volume), (True, True, 35))
            updated = replace(old, center_idle=False, pet_sound=False, pet_volume=0)
            save_fleet(updated, path)
            saved = load_fleet(path)
            self.assertEqual((saved.center_idle, saved.pet_sound, saved.pet_volume), (False, False, 0))
            for level in (True, 0.5, "20", None, 101, -1):
                with self.assertRaises(ValueError):
                    replace(old, pet_volume=level)

    def test_cue_cancel_muting_and_failure_do_not_play_the_system_beep(self):
        player = Mock()
        audio = Effects(player=player)
        self.addCleanup(audio.stop)
        audio.cue("report", channel="visit")
        self.assertTrue(audio.timer.isActive())
        audio.stop(channel="gallery")
        self.assertTrue(audio.timer.isActive())
        audio.configure(True, 25, quiet=True)
        self.assertFalse(audio.timer.isActive())
        audio.cue("pat")
        audio.play()
        audio.configure(True, 0)
        audio.cue("pat")
        audio.configure(False, 40)
        audio.cue("pat")
        player.play.assert_not_called()
        audio.configure(True, 25)
        audio.cue("pat")
        player.play.assert_called_once_with(pcm("coo", 25))
        audio.cue("doze")
        audio.cue("report")
        self.assertEqual(audio.current, "notice")
        with patch("gpu_rowlet.effects.pcm", side_effect=OSError("missing asset")):
            audio.play()
        self.assertEqual(player.play.call_count, 1)
        audio.cue("ambient")
        self.assertIsNone(audio.current)
        self.assertFalse(audio.timer.isActive())

    def controller(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        c = Desktop(replace(mock_fleet(), auto_quiet=False), Path(tmp.name) / "test.json", True)

        def close():
            c.stop()
            for child in (c.window, c.pet, c.bubble, c.banner, c.context, c):
                child.deleteLater()
            self.app.processEvents()

        self.addCleanup(close)
        c.window.effects.player = Mock()
        c.start(False)
        c.open_settings()
        self.app.processEvents()
        return c

    def test_gallery_mute_is_local_and_pause_and_close_cancel_pending_calls(self):
        c = self.controller()
        w = c.window
        w.open_gallery()
        g = w.gallery
        self.assertEqual(set(g.tabs), {None, *ACTIONS})
        g.tabs["report"].click()
        self.assertEqual(w.effects.current, "notice")
        g.pause.click()
        self.assertFalse(w.effects.timer.isActive())
        g.speaker.click()
        g.tabs["snuggle"].click()
        self.assertFalse(w.effects.timer.isActive())
        self.assertTrue(w.effects.audible)
        g.speaker.click()
        g.tabs["stretch"].click()
        self.assertEqual(w.effects.current, "ruffle")
        g.close()
        self.assertFalse(w.effects.timer.isActive())
        w.sound_volume.setValue(22)
        self.assertEqual(w.effects.volume, 22)
        w.sound_test.click()
        self.assertTrue(w.effects.timer.isActive())
        opts = {v.accessibleName(): v for v in w.body.findChildren(Toggle)}
        opts["木木枭音效"].click()
        self.assertFalse(w.sound_test.isEnabled() or w.sound_volume.isEnabled() or w.effects.timer.isActive())
        opts["木木枭音效"].click()
        self.assertTrue(w.sound_test.isEnabled() and w.sound_volume.isEnabled())
        w.set_quiet("腾讯会议")
        self.assertFalse(w.sound_test.isEnabled() or g.speaker.isEnabled())
        w.set_quiet("")
        self.assertTrue(g.speaker.isEnabled())

    def test_one_chirp_per_delivery_no_extra_audio_on_return(self):
        c = self.controller()
        w = c.window
        player = w.effects.player
        w._visit_test.click()
        self.assertTrue(c.visit.active)
        player.play.assert_called_once_with(pcm("flight", 35))
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertEqual(c.pet.animator.action, "report")
        self.assertEqual(w.effects.current, "notice")
        QTest.qWait(320)
        player.play.assert_called_with(pcm("notice", 35))
        c.visit.announce(IDLE_TITLE, "B · GPU 3 已空闲", "light", preview=True)
        self.assertIn("GPU 0", c.bubble.note.text())
        self.assertIn("GPU 3", c.bubble.note.text())
        self.assertFalse(w.effects.timer.isActive())
        c.visit.started -= c.visit.hold_seconds + 0.01
        c.visit.advance()
        self.assertEqual(c.visit.phase, "out")
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertFalse(c.visit.active)
        self.assertEqual(player.play.call_count, 2)
        player.play.reset_mock()
        # Passive mock events should never play a real sound.
        w.alert(IDLE_TITLE, "A · GPU 1 已空闲")
        c.deliver()
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        player.play.assert_not_called()
        self.assertFalse(w.effects.timer.isActive())

    def test_compact_bubble_shrinks_when_a_short_message_replaces_a_long_one(self):
        c = self.controller()
        self.assertEqual(c.pet.size().toTuple(), (193, 114))
        bubble = c.bubble
        for theme in ("light", "dark"):
            bubble.display(IDLE_TITLE, "实验室" * 40 + " · GPU 7 已空闲", theme)
            self.app.processEvents()
            long_width = bubble.width()
            self.assertIn("GPU 7", bubble.note.text())
            bubble.display(IDLE_TITLE, "A · GPU 0 已空闲", theme)
            self.app.processEvents()
            self.assertEqual(bubble.title.text(), IDLE_TITLE)
            self.assertEqual(bubble.note.text(), "A · GPU 0 已空闲")
            self.assertLess(bubble.width(), long_width)
            self.assertLess(bubble.width(), 240)
            self.assertLess(bubble.height(), 86)
            self.assertLess(bubble.symbol.geometry().right(), bubble.title.x())
            self.assertGreaterEqual(bubble.note.height(), bubble.note.sizeHint().height())

    def test_bubble_on_either_edge_uses_correct_tail_and_keeps_card_number(self):
        c = self.controller()
        c.show_pet(silent=True)
        area = c.pet.screen().availableGeometry()
        for scale in (0.5, 0.66, 1.0, 2.2):
            c.window.change(scale=scale)
            for high in (True, False):
                y = area.top() if high else area.bottom() - c.pet.height() + 1
                for x in (area.left(), area.right() - c.pet.width() + 1):
                    c.pet.move(x, y)
                    note = "研究服务器" * 40 + " · GPU 7 已连续空闲 10 分钟"
                    c.bubble.display(IDLE_TITLE, note, "dark" if high else "light")
                    self.app.processEvents()
                    self.assertTrue(area.contains(c.bubble.geometry()))
                    self.assertIn("GPU 7", c.bubble.note.text())
                    self.assertEqual(c.bubble.below, high)
                    self.assertLess(abs(c.pet.geometry().center().x() - c.bubble.x() - c.bubble.tip), 2)
                    self.assertFalse(c.bubble.grab().isNull())
        c.preview_visit()
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        QTest.mouseClick(c.bubble, Qt.MouseButton.RightButton)
        self.assertFalse(c.visit.active or c.bubble.isVisible() or c.bubble.timer.isActive())
        self.assertTrue(c.pet.isVisible())

    def test_receipt_during_flight_preserves_the_gpu_and_never_replays_the_flight(self):
        c = self.controller()
        w = c.window
        w.alert(IDLE_TITLE, "A · GPU 2 已空闲")
        c.deliver()
        arrival = []
        c.visit.arrived.connect(lambda: arrival.append(c.bubble.note.text()))
        w.alert("训练已启动", "A · 实验一 · GPU 2")
        c.deliver()
        self.assertIn(IDLE_TITLE, c.bubble.title.text())
        self.assertIn("训练已启动", c.bubble.note.text())
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertEqual(c.visit.phase, "here")
        self.assertIn("GPU 2 已空闲", arrival[0])
        w.alert(IDLE_TITLE, "B · GPU 0 已空闲")
        c.deliver()
        c.preview_visit()
        self.assertIn("GPU 2 已空闲", c.bubble.note.text())
        self.assertIn("B · GPU 0", c.bubble.note.text())
        self.assertNotIn("示例服务器", c.bubble.note.text())
        self.assertEqual(len(arrival), 1)

    def test_large_mixed_batch_preserves_identity_in_both_channels(self):
        c = self.controller()
        for i in range(6):
            c.window.alert("训练任务异常退出", f"Z · job {i} · 退出码 3")
        c.window.alert(IDLE_TITLE, "B · GPU 7 已空闲")
        c.native_idle = Mock()
        c.deliver()
        args = c.native_idle.show.call_args.args
        self.assertIn(IDLE_TITLE, args[0])
        self.assertTrue(args[1].startswith("B · GPU 7 已空闲"))
        c.visit.started -= c.visit.duration + 0.1
        c.visit.advance()
        self.assertIn("B · GPU 7 已空闲", c.bubble.note.text())
        self.assertIn("退出码 3", c.bubble.note.text())


if __name__ == "__main__":
    unittest.main()
