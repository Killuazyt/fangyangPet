"""Geometry, animation continuity and real offscreen widget checks. No live servers."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageChops
from PySide6.QtCore import Qt, QRectF, QPoint
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gpu_rowlet.motion import ACTIONS, Pose, Animator, Spring, pose_at, blink_at
from gpu_rowlet.puppet import Bird
from gpu_rowlet.gallery import Gallery, stage_rect, save_pose
from gpu_rowlet.rowlet_model import DESKTOP_SIZE, LAYERS, draw


def raster(pose, layer=None, size=DESKTOP_SIZE):
    im = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(0)
    with QPainter(im) as p:
        draw(p, QRectF(im.rect()), pose, shadow=False, layer=layer)
    return im


def alpha(image):
    return Image.frombytes("L", (image.width(), image.height()), image.constBits().tobytes()[3::4])


class MotionTests(unittest.TestCase):
    def test_critically_damped_motion_is_time_based(self):
        samples = []
        for fps in (20, 30, 60, 120):
            joint = Spring()
            for _ in range(fps // 2):
                joint.move(0.8, 1.0 / fps, 8.0)
            samples.append(joint.value)
        self.assertLess(max(samples) - min(samples), 1e-10)

    def test_blink_and_two_stage_sleep(self):
        self.assertEqual(blink_at(0), 0)
        self.assertGreater(blink_at(2.49), 0.99)
        a = Animator()
        poses = [a.step(i / 20, state="idle", pointer=(0.02, 0.05)) for i in range(20 * 50 + 1)]
        self.assertLess(poses[2 * 20].sleep, 0.01)
        self.assertGreater(poses[19 * 20].bubble, 0.48)
        self.assertLess(poses[19 * 20].recline, 0.01)
        self.assertGreater(poses[30 * 20].recline, 0.98)
        self.assertGreater(poses[30 * 20].left, 0.86)
        self.assertLess(poses[-1].sleep, 0.01)

    def test_near_movement_wakes_and_eyes_lead(self):
        a = Animator()
        for i in range(610):
            a.step(i / 20, state="idle", pointer=(0.0, 0.0))
        self.assertGreater(a.pose.recline, 0.99)
        for i in range(610, 632):
            a.step(i / 20, state="idle", pointer=(0.33, 0.04))
        self.assertLess(a.pose.sleep, 0.01)
        self.assertLess(a.pose.recline, 0.01)
        self.assertGreater(a.pose.yaw, 0.3)
        following = a.step(31.6, state="idle", pointer=(-0.45, -0.1))
        self.assertLess(following.look_x, 0.0)
        self.assertGreater(following.yaw, 0.0)

    def test_waking_stretch_interrupted_by_new_attention(self):
        a = Animator()
        for i in range(2501):
            a.step(i / 50, state="idle", pointer=(3, 3))
        self.assertEqual(a.action, "stretch")
        previous = a.pose
        self.assertGreater(previous.left, 0.75)
        pose = a.step(50.02, state="idle", pointer=(0.2, 0.05))
        self.assertIsNone(a.action)
        self.assertEqual(previous.left, pose.left)
        for i in range(2502, 2540):
            a.step(i / 50, state="idle", pointer=(0.2, 0.05))
        self.assertLess(a.pose.left, 0.02)
        self.assertGreater(a.pose.look_x, 0.20)
        self.assertGreater(a.pose.yaw, 0.20)

    def test_drag_overrides_sleep_and_lands(self):
        a = Animator()
        a.play("dream", 0.0)
        for i in range(331):
            t = i / 50
            p = a.step(t, dragging=3.0 <= t < 5.0, direction=0.85)
            if i == 120:
                self.assertGreater(p.recline, 0.96)
            if i == 222:
                self.assertGreater(p.feet, 0.95)
                self.assertGreater(p.bank, 3.0)
                self.assertGreater(p.hop, 30.0)
                self.assertLess(p.bubble, 0.01)
            if i == 265:
                self.assertGreater(p.settle, 0.02)
        self.assertLess(a.pose.hop, 0.1)
        self.assertLess(a.pose.left, 0.001)

    def test_interrupted_hop_and_wave_do_not_teleport(self):
        a = Animator()
        a.play("wave", 0.0)
        for i in range(26):
            previous = a.step(i / 50.0)
        self.assertGreater(previous.hop, 78)
        a.play("dream", 0.5)
        self.assertEqual(previous, a.step(0.5))
        for i in range(26, 55):
            current = a.step(i / 50.0)
            self.assertLess(abs(current.hop - previous.hop), 12.0)
            self.assertLess(abs(current.left - previous.left), 0.13)
            previous = current

    def test_spontaneous_and_forced_actions_stay_inside_fixed_stage(self):
        actions = {0: "tilt", 55: "wave", 96: "fly", 148: "doze", 183: "dream", 294: "wave"}
        a = Animator()
        for i in range(341):
            if i in actions:
                a.play(actions[i], i / 20.0)
            p = a.step(i / 20.0)
            img = alpha(raster(p))
            x, y, r, b = img.getbbox()
            self.assertGreaterEqual(min(x, y, img.width - r, img.height - b), 3, (i, p))
        # All poses occupy the same reference volume. An open wing cannot
        # change the height of the body or drag the toes across the floor.
        for layer in ("body", "footL", "footR"):
            self.assertEqual(raster(Pose(), layer), raster(Pose(left=1.0, flap_l=63.0), layer))

    def test_delivery_gestures_keep_clearance_and_finish_at_rest(self):
        for action in ("report", "stretch", "hop", "snuggle"):
            a = Animator()
            a.play(action, 0.0)
            length = ACTIONS[action][1]
            previous = None
            for i in range(int(length * 24) + 2):
                age = i / 24
                pose = a.step(age)
                frame = alpha(raster(pose, size=(608, 360)))
                left, top, right, bottom = frame.getbbox()
                self.assertGreaterEqual(min(left, top, 608 - right, 360 - bottom), 5, (action, age, pose))
                self.assertTrue(0 <= pose.left <= 1 and 0 <= pose.right <= 1)
                self.assertTrue(0 <= pose.gape <= 1 and 0 <= pose.closed <= 1)
                if previous is not None:
                    self.assertLess(abs(previous.left - pose.left), 0.34, (action, age))
                    self.assertLess(abs(previous.hop - pose.hop), 34, (action, age))
                previous = pose
            self.assertIsNone(a.action)
            self.assertEqual(a.pose, pose_at(age))

    def test_calls_time_the_beak_and_interruption_keeps_the_pose(self):
        a = Animator()
        a.play("report", 0)
        for t in (0.34, 0.64, 0.98):
            self.assertGreater(a.step(t).gape, 0.67)
            self.assertLess(a.step(t + 0.16).gape, 0.01)
        for name in ("snuggle", "hop", "stretch", "dream", "report"):
            before = a.pose
            now = a.now
            a.play(name, now)
            self.assertEqual(a.step(now), before)
            for i in range(1, 50):
                a.step(now + i / 50)

    def test_all_gaze_directions_keep_the_face_on_the_head(self):
        for dx in (-1.0, -0.6, 0.0, 0.6, 1.0):
            for dy in (-1.0, 0.0, 1.0):
                p = pose_at(1.55, (dx, dy), focus=1.0)
                face = alpha(raster(p, "face", (432, 436)))
                body = alpha(raster(p, "body", (432, 436)))
                self.assertIsNone(ImageChops.subtract(face, body).getbbox(), (dx, dy))

    def test_named_art_layers_match_desktop_composite(self):
        self.assertEqual(len(LAYERS), len(set(LAYERS)))
        seen = set()
        for pose in (
            Pose(),
            pose_at(0.50, joy=1),
            pose_at(1.35, sleep=1, recline=1),
            pose_at(1, worry=1),
            pose_at(0.52, stroking=1),
        ):
            actual = QImage(*DESKTOP_SIZE, QImage.Format.Format_ARGB32_Premultiplied)
            actual.fill(0)
            with QPainter(actual) as p:
                for name in LAYERS:
                    im = raster(pose, name)
                    if alpha(im).getbbox():
                        seen.add(name)
                        p.drawImage(0, 0, im)
            ref = raster(pose)
            diff = max(abs(a - b) for a, b in zip(ref.constBits().tobytes(), actual.constBits().tobytes()))
            self.assertLessEqual(diff, 4)
        self.assertEqual(seen, set(LAYERS) - {"contact"})

    def test_eyes_close_without_exposing_stale_glints(self):
        p = Pose()
        before = alpha(raster(p, "eyeL")).getbbox()
        self.assertTrue(before)
        self.assertIsNone(alpha(raster(p, "lidL")).getbbox())
        closed = replace(p, closed=1.0, joy=1.0)
        self.assertIsNone(alpha(raster(closed, "eyeL")).getbbox())
        self.assertTrue(alpha(raster(closed, "lidL")).getbbox())


class InteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_tap_pat_and_drag_are_separate_gestures(self):
        bird = Bird(desktop=True)
        self.addCleanup(bird.deleteLater)
        self.addCleanup(bird.hide)
        bird.show()
        center = bird.rect().center()
        taps = []
        bird.tapped.connect(lambda: taps.append(True))
        QTest.mouseClick(bird, Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(bird.animator.action, "wave")
        self.assertEqual(len(taps), 1)
        QTest.mousePress(bird, Qt.MouseButton.LeftButton, pos=center)
        QTest.qWait(660)
        self.assertGreater(bird.animator.pose.affection, 0.7)
        QTest.mouseRelease(bird, Qt.MouseButton.LeftButton, pos=center)
        start = bird.pos()
        QTest.mousePress(bird, Qt.MouseButton.LeftButton, pos=center)
        QTest.mouseMove(bird, center + QPoint(36, 24))
        QTest.qWait(320)
        self.assertNotEqual(bird.pos(), start)
        self.assertGreater(bird.animator.pose.feet, 0.7)
        QTest.mouseRelease(bird, Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(len(taps), 1)

    def test_greetings_are_varied_and_reset_after_a_rest(self):
        widget = Bird()
        self.addCleanup(widget.deleteLater)
        gestures = []
        widget.gesture.connect(gestures.append)
        for at in (0, 0.21, 2.15, 4.90, 11):
            with patch.object(widget, "seconds", return_value=at):
                widget.greet()
        self.assertEqual(gestures, ["wave", "hop", "snuggle", "wave"])

    def test_gallery_background_freeze_resume_and_transparent_export(self):
        d = Gallery()
        self.addCleanup(d.deleteLater)
        self.addCleanup(d.close)
        d.show()
        self.app.processEvents()
        for index in (0, 1, 2):
            d.background.button(index).click()
            self.assertEqual(d.stage.art.isNull(), index == 2)
        d.tabs["fly"].click()
        QTest.qWait(430)
        d.pause.click()
        pose = d.bird.animator.pose
        self.assertGreater(pose.left, 0.68)
        self.assertFalse(d.bird.timer.isActive())
        QTest.qWait(55)
        self.assertEqual(d.bird.animator.pose, pose)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "姿势.png"
            with patch("gpu_rowlet.gallery.QFileDialog.getSaveFileName", return_value=(str(out), "")):
                d.capture.click()
            self.assertTrue(d.paused)
            got = QImage(str(out))
            self.assertFalse(got.isNull())
            self.assertEqual(got.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(got.pixelColor(got.width() // 2, got.height() // 2).alpha(), 255)
            self.assertEqual(got, raster(pose, size=(2120, 1250)).convertToFormat(got.format()))
        d.tabs["dream"].click()
        self.assertTrue(d.bird.timer.isActive())
        self.assertFalse(d.paused)
        d.tabs["dream"].setFocus()
        QTest.keyClick(d.tabs["dream"], Qt.Key.Key_Space)
        self.assertTrue(d.paused)
        QTest.keyClick(d.tabs["dream"], Qt.Key.Key_Space)
        self.assertFalse(d.paused)
        d.close()
        self.assertFalse(d.bird.timer.isActive())

    def test_large_preview_is_stable_across_repaints(self):
        bird = Bird()
        self.addCleanup(bird.deleteLater)
        self.addCleanup(bird.hide)
        bird.resize(1070, 633)
        bird.show()
        bird.freeze(True)
        a = bird.grab().toImage()
        b = bird.grab().toImage()
        self.assertEqual(a, b)
        self.assertEqual(bird._buffer.devicePixelRatio(), 1.0)

    def test_cancel_save_restores_playback_and_failed_export_does_not_write(self):
        d = Gallery()
        self.addCleanup(d.deleteLater)
        self.addCleanup(d.close)
        d.show()
        with patch("gpu_rowlet.gallery.QFileDialog.getSaveFileName", return_value=("", "")):
            d.save()
        self.assertTrue(d.bird.timer.isActive())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                save_pose(Path(tmp) / "missing" / "a.png", Pose())

    def test_viewport_leaves_space_for_both_wings(self):
        for w, h in ((800, 440), (554, 240), (520, 700), (1250, 280)):
            rect = stage_rect(QRectF(0, 0, w, h))
            self.assertGreaterEqual(rect.left(), -0.01)
            self.assertLessEqual(rect.right(), w + 0.01)
            self.assertAlmostEqual(rect.top() + 0.933 * rect.height(), 0.85 * h, places=4)


if __name__ == "__main__":
    unittest.main()
