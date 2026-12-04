"""Layouts for any kind of video: the two-person Stack layout, IRL content type, and Split without a face cam."""
import unittest

from clipper import campaigns, genres, render


class Layouts(unittest.TestCase):
    def test_stack_puts_left_half_on_top_and_right_below(self):
        g = render.video_graph("stack", render.layout_geometry("stack", 1920, 1080), __import__("pathlib").Path("/x.ass"), 30)
        self.assertIn("[l]crop=iw/2:ih:0:0", g)
        self.assertIn("[r]crop=iw/2:ih:iw/2:0", g)
        self.assertIn("vstack=inputs=2", g)
        self.assertEqual(render.layout_geometry("stack", 1920, 1080)["caption_top"], 880)

    def test_every_layout_has_geometry(self):
        for name in render.LAYOUTS:
            render.layout_geometry(name, 1920, 1080)
        with self.assertRaises(ValueError):
            render.layout_geometry("bogus", 1920, 1080)

    def test_projects_accept_stack_and_irl(self):
        c = campaigns.clean({"name": "Kai IRL", "platforms": ["tiktok"], "min_seconds": 20, "max_seconds": 75,
                             "layout": "stack", "content_type": "irl"}, [])
        self.assertEqual((c["layout"], c["content_type"]), ("stack", "irl"))
        for kind in ("irl", "podcast", "reality"):  # shows filmed with several cameras: the AI frames each shot
            self.assertEqual(genres.PRESETS[kind]["layout"], "auto")
        self.assertEqual(genres.PRESETS["gaming"]["layout"], "auto")  # the AI finds the face cam


if __name__ == "__main__":
    unittest.main()


class Auto(unittest.TestCase):
    """The Auto layout: cuts found by comparing frames, each camera angle framed once by the AI."""

    @classmethod
    def setUpClass(cls):
        import subprocess, tempfile
        from pathlib import Path
        cls.td = tempfile.TemporaryDirectory()
        cls.src = Path(cls.td.name) / "two_angles.mp4"
        # 3 s of one "camera", 3 s of another, then the first again: 3 shots, 2 angles
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=3",
                        "-f", "lavfi", "-i", "smptebars=size=1280x720:rate=24:duration=3",
                        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=3",
                        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1[v]", "-map", "[v]",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(cls.src)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_cuts_and_angles(self):
        from clipper import reframe
        shots = reframe.shots(self.src, 0, 9)
        self.assertEqual([round(s["start"]) for s in shots], [0, 3, 6])
        self.assertEqual(reframe.angles(shots), [0, 1, 0])

    def test_ai_frames_each_angle_once_and_render_switches(self):
        from pathlib import Path
        from unittest import mock
        from clipper import director, reframe
        asked = []

        def fake(imgs, share, ctx, feedback=""):
            asked.append((len(imgs), round(share, 3), ctx))
            return [{"mode": "stack", "x1": 0.8, "y1": 0.4, "x2": 0.2, "y2": 0.5}, {"mode": "crop", "x": 0.3, "y": 0.4}]
        with mock.patch.object(director, "available", return_value=True), \
                mock.patch.object(director, "frame_shots", side_effect=fake):
            out = Path(self.td.name) / "auto.mp4"
            r = render.render_clip(self.src, out, start=0, end=9, words=[], hook="TEST", layout="auto",
                                   context="podcast", log=lambda *_: None)
        self.assertEqual(asked, [(2, 0.316, "podcast")])  # 2 angles, one call
        self.assertEqual([s["mode"] for s in r["reframe"]], ["stack", "crop", "stack"])
        self.assertLess(r["reframe"][0]["x1"], r["reframe"][0]["x2"])  # left person always on top
        self.assertEqual((r["width"], r["height"]), (1080, 1920))

    def test_no_ai_means_fit(self):
        from unittest import mock
        from clipper import director, reframe
        with mock.patch.object(director, "available", return_value=False):
            p = reframe.plan(self.src, 0, 9, 1280, 720, log=lambda *_: None)
        self.assertEqual([(s["mode"], s["start"], s["end"]) for s in p], [("fit", 0.0, 9)])

    def test_split_needs_a_sane_face_cam_box(self):
        from clipper.reframe import clean
        ok = clean({"mode": "split", "cam": [0.0, 0.37, 0.23, 0.23], "x": 0.6})
        self.assertEqual(ok, {"mode": "split", "cam": [0.0, 0.37, 0.23, 0.23], "x": 0.6})
        self.assertEqual(clean({"mode": "split", "cam": [0, 0, 1, 1]}), {"mode": "fit"})        # whole frame isn't a face cam
        self.assertEqual(clean({"mode": "split", "cam": [0.1, 0.2]}), {"mode": "fit"})
        self.assertEqual(clean({"mode": "split", "cam": [0.8, 0.8, 0.21, 0.21]})["cam"], [0.8, 0.8, 0.2, 0.2])  # kept inside

    def test_one_face_cam_box_per_clip_and_split_renders(self):
        from pathlib import Path
        from unittest import mock
        from clipper import director
        answers = [{"mode": "split", "cam": [0.0, 0.36, 0.23, 0.23], "x": 0.5},
                   {"mode": "split", "cam": [0.01, 0.38, 0.22, 0.24], "x": 0.7}]
        with mock.patch.object(director, "available", return_value=True), \
                mock.patch.object(director, "frame_shots", return_value=answers):
            out = Path(self.td.name) / "split.mp4"
            r = render.render_clip(self.src, out, start=0, end=9, words=[], hook="", layout="auto", log=lambda *_: None)
        boxes = {tuple(s["cam"]) for s in r["reframe"] if s["mode"] == "split"}
        self.assertEqual(len(boxes), 1)  # the box doesn't jump between shots
        self.assertEqual((r["width"], r["height"]), (1080, 1920))

    def test_mostly_face_cam_clip_stays_split(self):
        from unittest import mock
        from clipper import director, reframe
        # angle 0 (6 of 9 s) is face cam over game; the AI was unsure about angle 1 (3 s)
        with mock.patch.object(director, "available", return_value=True), \
                mock.patch.object(director, "frame_shots", return_value=[{"mode": "split", "cam": [0, 0.37, 0.23, 0.23]},
                                                                         {"mode": "fit"}]):
            p = reframe.plan(self.src, 0, 9, 1280, 720, log=lambda *_: None)
        self.assertEqual({s["mode"] for s in p}, {"split"})

    def test_bad_ai_answers_become_fit(self):
        from clipper.reframe import clean
        self.assertEqual(clean({"mode": "crop"}), {"mode": "fit"})
        self.assertEqual(clean({"mode": "stack", "x1": 0.5, "x2": 0.52}), {"mode": "fit"})  # same person twice
        self.assertEqual(clean({"mode": "crop", "x": 7})["x"], 1.0)
        self.assertEqual(clean(None), {"mode": "fit"})
