"""Edit with AI: more saved footage per clip, the words around the clip, and frames for on-screen moments."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipper import __main__ as cli
from clipper import director, edit


def video(path: Path, seconds: float):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(path)], check=True)


class Footage(unittest.TestCase):
    def test_slice_keeps_a_minute_before_and_30s_after(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = d / "w.mp4"
            video(src, 200)
            out = cli.save_slice(src, d, "x", 100.0, 130.0, cli.PAD_BEFORE, cli.PAD_AFTER)
            self.assertEqual(out["offset"], 40.0)
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out["path"]],
                               capture_output=True, text=True)
            self.assertAlmostEqual(float(r.stdout), 120.0, delta=1.0)  # 60 + 30 + 30


class Context(unittest.TestCase):
    def test_words_before_and_after(self):
        words = [{"w": w, "s": s, "e": s + 0.4} for w, s in
                 [("se", 90.0), ("va", 90.5), ("a", 91.0), ("tirar.", 91.5), ("hola", 101.0), ("chao.", 131.0)]]
        c = edit.context_lines(words, 100.0, 130.0, 40.0, 160.0)
        self.assertIn("BEFORE", c)
        self.assertIn("[-10.0] se va a tirar.", c)
        self.assertIn("AFTER", c)
        self.assertIn("[31.0] chao.", c)
        self.assertNotIn("hola", c)

    def test_visual_requests(self):
        self.assertTrue(edit.VISUAL.search("can you capture moments before this when monchi throws the bottle"))
        self.assertTrue(edit.VISUAL.search("empieza cuando tira la botella"))
        self.assertFalse(edit.VISUAL.search("make the title yellow"))

    def test_frames_cover_the_lead_up(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "s.mp4"
            video(src, 120)  # a saved slice: absolute 40..160
            pics = edit.edit_frames(src, 40.0, 100.0, 130.0, 40.0, 160.0, "include when he throws the bottle")
            labels = [lab for lab, _ in pics]
            self.assertEqual(labels[0], "-60.0 s:")
            self.assertIn("+0.0 s:", labels)
            self.assertTrue(all(jpg[:2] == b"\xff\xd8" for _, jpg in pics))
            self.assertLessEqual(len(pics), 70)


class Plan(unittest.TestCase):
    def test_frames_go_to_the_ai_with_the_note(self):
        seen = {}

        def fake(items, text, max_tokens, model=None):
            seen["items"], seen["text"] = items, text
            return json.dumps({"summary": "start at the throw", "trim": {"start_offset": -38, "end_offset": 0}})
        info = {"dur": 30.0, "room_before": 60, "room_after": 30, "recut_note": "", "hook": '"X"', "layout": "auto",
                "captions": "on", "overlays": "none", "templates": "none", "template": "default", "transcript": "[0.0] hola",
                "context": "\nSaid BEFORE the clip...\n"}
        with mock.patch.object(director, "_ask_images", side_effect=fake), \
                mock.patch.object(director, "provider", return_value=("anthropic", "m")):
            plan = director.plan_edit("include when he throws the bottle", info, [("-38.0 s:", b"\xff\xd8jpg")])
        self.assertEqual(plan["trim"]["start_offset"], -38)
        self.assertIn("Frames from the footage are attached", seen["text"])
        self.assertIn("Said BEFORE the clip", seen["text"])
        with mock.patch.object(director, "_ask", return_value='{"summary": "ok"}') as ask:
            director.plan_edit("make the title yellow", info)
        self.assertNotIn("Frames from the footage", ask.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
