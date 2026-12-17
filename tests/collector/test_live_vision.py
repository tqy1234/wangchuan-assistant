"""Public local calibration and frame-observation contract, no game assets."""
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
from wangchuan_collector.live_vision import LiveVision, calibrate


def frame(digit="9"):
    image = Image.new("RGB", (1280, 720), "#555555")
    draw = ImageDraw.Draw(image)
    for i, color in enumerate(["blue", "green", "yellow", "violet", "red"]):
        x = i * 124
        draw.rectangle((x, 100, x + 122, 445), fill=color)
        draw.rectangle((x, 446, x + 122, 473), fill="#555555" if i < 3 else "#ffdd99")
    draw.rectangle((658, 100, 779, 446), fill="cyan")
    draw.rectangle((782, 100, 903, 446), fill="#1b1313")
    draw.text((828, 280), "?", fill="white", font_size=24)
    for i in range(3):
        x = 906 + 124 * i
        draw.rectangle((x, 100, x + 122, 445), fill="#919191")
        draw.rectangle((x, 340, x + 122, 445), fill="#cccccc")
    draw.ellipse((1145, 578, 1243, 676), fill="#ffbc63")
    draw.text((1175, 608), "OK", fill="#772211", font_size=26)
    # Pillow 9 ignores font_size on the default font. Use fixed test glyphs.
    if digit:
        for y in (34, 43, 52):
            draw.rectangle((637, y, 642, y + 1), fill="white")
        draw.rectangle((634, 36, 635, 42), fill="white")
        draw.rectangle((644, 45, 645, 51), fill="white")
        if digit in ("9", "8"):
            draw.rectangle((643, 35, 646, 42), fill="white")
        if digit in ("6", "8"):
            draw.rectangle((633, 44, 636, 51), fill="white")
    for x, color in [(239, "#ff8811"), (1043, "#1122ff")]:
        draw.rectangle((x - 18, 33, x + 18, 70), fill=color)
        draw.line((x - 12, 44, x + 12, 64), fill="white", width=4)
    return image


class LiveVisionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name) / "live-vision.json"

    def teach(self, image, **labels):
        defaults = dict(remaining=9, our=["A"], opponent=["B"], left_ban="C",
                        right_ban="D", left_applies_to="opponent")
        calibrate(self.profile, image, **(defaults | labels))

    def test_two_frames_exclude_preselection_and_apply_explicit_ban_scope(self):
        self.teach(frame())
        reader = LiveVision(self.profile)
        self.assertFalse(reader.observe(frame(), 3.0)["ready"])
        data = io.BytesIO()
        frame().save(data, "PNG")
        result = reader.observe(data.getvalue(), 3.2)
        self.assertTrue(result["ready"], result)
        self.assertEqual((result["hand"], result["remaining"], result["actor"]), (2, 9, "our"))
        self.assertEqual((result["our"], result["opponent"]), (["A"], ["B"]))
        self.assertEqual((result["ban_our"], result["ban_opponent"]), (["D"], ["C"]))

    def test_integer_clock_keeps_the_earliest_safe_expiry(self):
        self.teach(frame())
        self.teach(frame("8"), remaining=8)
        reader = LiveVision(self.profile)
        reader.observe(frame(), 3.0)
        for at in (3.2, 3.5, 3.8):
            obs = reader.observe(frame(), at)
            self.assertEqual(obs["remaining"], 9)
            self.assertAlmostEqual(obs["safe_remaining"] + at, 11.0)
        self.assertAlmostEqual(reader.observe(frame("8"), 3.9)["safe_remaining"], 7.0)

    def test_unknown_clock_cannot_be_taught_as_a_fresh_ten_seconds(self):
        with self.assertRaises(ValueError):
            self.teach(frame(""), remaining=10)
        self.assertFalse(self.profile.exists())

    def test_lock_occlusion_or_unknown_slot_immediately_cancels(self):
        self.teach(frame())
        reader = LiveVision(self.profile)
        for index, box in enumerate([(1150, 570, 1240, 670), (0, 440, 124, 472),
                                     (500, 80, 610, 470), (1000, 25, 1070, 82),
                                     (915, 100, 996, 430), (780, 100, 900, 430),
                                     (619, 28, 662, 63)]):
            t = 2.0 * index
            self.assertFalse(reader.observe(frame(), t)["ready"])
            self.assertTrue(reader.observe(frame(), t + .2)["ready"])
            changed = frame()
            ImageDraw.Draw(changed).rectangle(box, fill="black")
            self.assertFalse(reader.observe(changed, t + .3)["ready"], box)
            self.assertFalse(reader.observe(frame(), t + .4)["ready"])

    def test_cannot_apply_a_wrong_hand_or_unconfirmed_scope(self):
        for labels in [dict(our=[]), dict(opponent=["B", "E"]), dict(left_applies_to=None),
                       dict(remaining=0), dict(remaining=11), dict(left_ban="")]:
            with self.assertRaises(ValueError):
                self.teach(frame(), **labels)

    def test_stability_expires_and_unknown_digit_does_not_refresh(self):
        self.teach(frame())
        self.teach(frame("8"), remaining=8)
        reader = LiveVision(self.profile)
        self.assertFalse(reader.observe(frame(), 10)["ready"])
        self.assertFalse(reader.observe(frame(), 12)["ready"])
        self.assertTrue(reader.observe(frame("8"), 12.2)["ready"])
        self.assertFalse(reader.observe(frame("6"), 12.4)["ready"])
        self.assertFalse(reader.observe(frame(), 12.6)["ready"])
        self.assertFalse(reader.observe(frame(), 12.6)["ready"])

    def test_corrupt_profile_cannot_extend_the_game_clock_or_crash_the_reader(self):
        self.teach(frame())
        original = self.profile.read_text(encoding="utf-8")
        for kind, label in (("clock", "11"), ("ban", []), ("confirm", "opponent")):
            profile = json.loads(original)
            profile["samples"][kind][0][0] = label
            self.profile.write_text(json.dumps(profile), encoding="utf-8")
            reader = LiveVision(self.profile)
            reader.observe(frame(), 1)
            self.assertFalse(reader.observe(frame(), 1.2)["ready"], kind)

    def test_conflicting_card_labels_and_absent_profile_do_not_emit_a_hand(self):
        self.assertFalse(LiveVision(self.profile).observe(frame(), 1)["ready"])
        self.teach(frame())
        self.teach(frame(), our=["Z"])
        reader = LiveVision(self.profile)
        reader.observe(frame(), 1)
        self.assertFalse(reader.observe(frame(), 1.1)["ready"])

    def test_local_calibration_form_saves_only_teaching_data(self):
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest("Tk runtime unavailable")
        from wangchuan_collector.live_vision import open_calibration
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        self.addCleanup(root.destroy)
        source = self.profile.with_suffix(".png")
        frame().save(source)
        panel = open_calibration(root, self.profile, source=source)
        def wait_for(done):
            until = time.monotonic() + 3
            while not done() and time.monotonic() < until:
                root.update()
                time.sleep(.01)
            self.assertTrue(done(), panel.status.get())

        wait_for(lambda: len(panel.names) == 4)
        panel.seconds.set("9")
        panel.scope.set("对方")
        for field, name in zip(panel.names, ["刘邦", "勾践", "李白", "杜甫"]):
            field.set(name)
        panel.save.invoke()
        self.assertFalse(self.profile.exists())
        panel.confirmed.set(True)
        panel.save.invoke()
        wait_for(lambda: "已保存" in panel.status.get())
        self.assertTrue(self.profile.exists(), panel.status.get())
        self.assertNotIn(str(source), self.profile.read_text(encoding="utf-8"))
        reader = LiveVision(self.profile)
        reader.observe(frame(), 1)
        result = reader.observe(frame(), 1.2)
        self.assertEqual((result["our"], result["opponent"]), (["李白"], ["杜甫"]))


if __name__ == "__main__":
    unittest.main()
