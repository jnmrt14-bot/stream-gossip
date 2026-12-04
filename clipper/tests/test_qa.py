"""Layout check: Auto clips are checked, reframed with the problems spelled out, or shown full-frame."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from clipper import director, qa, reframe

SPLIT = [{"mode": "split", "cam": [0.0, 0.37, 0.23, 0.23], "x": 0.5}]


class Pieces(unittest.TestCase):
    def test_each_layout_gets_a_frame(self):
        plan = [{"mode": "split", "start": 0, "end": 20}, {"mode": "fit", "start": 20, "end": 23},
                {"mode": "split", "start": 23, "end": 40}]
        t = qa.sample_times(plan, 40)
        self.assertEqual([m for _, m in t][:2], ["split", "fit"])
        self.assertTrue(all(0 <= at <= 40 for at, _ in t))

    def test_black_or_flat_panels_found_without_ai(self):
        img = np.full((160, 90), 120.0)
        img += np.random.RandomState(0).normal(0, 30, img.shape)
        self.assertEqual(qa.empty_panels(img, "split"), [])
        dark = img.copy()
        dark[22:53] = 4
        self.assertEqual(qa.empty_panels(dark, "split"), ["the face-cam panel is black"])
        flat = img.copy()
        flat[88:150] = 90
        self.assertIn("flat", qa.empty_panels(flat, "stack")[0])


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.src = Path(cls.td.name) / "stream.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=6",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.src)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def run_with(self, checks, framing=None):
        asked = []

        def frame_shots(imgs, share, ctx, feedback=""):
            asked.append(feedback)
            return framing or SPLIT
        verdicts = iter(checks)
        with mock.patch.object(director, "available", return_value=True), \
                mock.patch.object(director, "frame_shots", side_effect=frame_shots), \
                mock.patch.object(director, "check_frames", side_effect=lambda items, ctx: next(verdicts)):
            out = Path(self.td.name) / "clip.mp4"
            r, check = qa.render_checked(self.src, out, start=0, end=6, words=[], hook="T", log=lambda *_: None)
        return r, check, asked

    def test_passes_first_time(self):
        r, check, asked = self.run_with([{"frames": [{"ok": True}]}])
        self.assertEqual(check["status"], "ok")
        self.assertEqual(asked, [""])

    def test_reframes_with_the_problems_then_passes(self):
        bad = {"frames": [{"ok": False, "problem": "top panel shows the chat"}], "advice": "the webcam is top-right"}
        r, check, asked = self.run_with([bad, {"frames": [{"ok": True}]}])
        self.assertEqual(check["status"], "fixed")
        self.assertIn("top panel shows the chat", asked[1])   # the second try is told what was wrong
        self.assertIn("the webcam is top-right", asked[1])

    def test_falls_back_to_full_frame(self):
        bad = {"frames": [{"ok": False, "problem": "no face anywhere"}]}
        r, check, asked = self.run_with([bad, bad])
        self.assertEqual(check["status"], "fallback")
        self.assertEqual(r["reframe"][0]["mode"], "fit")
        self.assertEqual((r["width"], r["height"]), (1080, 1920))

    def test_no_ai_key_is_unchecked(self):
        with mock.patch.object(director, "available", return_value=False):
            r, check = qa.render_checked(self.src, Path(self.td.name) / "c.mp4", start=0, end=6, words=[], hook="",
                                         log=lambda *_: None)
        self.assertEqual(check["status"], "unchecked")

    def test_grid_keyframe(self):
        jpg = reframe.keyframe(self.src, 2, 384, grid=True)
        self.assertTrue(jpg.startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()


class JobList(unittest.TestCase):
    def test_queued_edits_always_listed(self):
        from clipper.dashboard import Jobs
        with tempfile.TemporaryDirectory() as td:
            j = Jobs.__new__(Jobs)
            from collections import deque
            j.items, j.order = {}, deque()
            for i in range(25):
                j.items[f"m{i}"] = {"id": f"m{i}", "status": "done", "queued_at": f"2026-11-22T00:{i:02d}:00", "log": []}
                j.order.append(f"m{i}")
            j.items["e1"] = {"id": "e1", "status": "queued", "kind": "edit", "queued_at": "2026-11-22T01:00:00", "log": []}
            j.order.appendleft("e1")
            ids = [x["id"] for x in j.list()]
            self.assertEqual(ids[0], "e1")
            self.assertEqual(len(ids), 21)
