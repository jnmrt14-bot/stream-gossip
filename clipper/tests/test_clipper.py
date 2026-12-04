"""Run: python -m unittest discover -s tests   (from the clipper folder)"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from clipper import campaigns
from clipper.captions import build_ass, chunk_words, ts
from clipper.moments import build_candidates, pick
from clipper.render import render_clip
from clipper.transcribe import load_transcript


def seg(start, end, text):
    toks = text.split()
    step = (end - start) / len(toks)
    return {"start": start, "end": end, "text": text,
            "words": [{"w": t, "s": start + i * step, "e": start + (i + 1) * step} for i, t in enumerate(toks)]}


TRANSCRIPT = {"segments": [
    seg(0, 4, "Okay we are driving to the shop now."),
    seg(5, 9, "Settings look fine I will change controls later."),
    seg(10, 13, "Wait what is that guy doing?"),
    seg(13.5, 17, "No way! He just stole my car bro!"),
    seg(17.5, 21, "Are you serious? Chase him chase him!"),
    seg(21.5, 26, "Oh my god he crashed into the gas station!"),
    seg(26.5, 30, "That was insane, I can't believe it."),
    seg(31, 36, "Alright back to the mission I guess."),
    seg(37, 42, "Let me check the map and the settings."),
]}


class Selection(unittest.TestCase):
    def test_prefers_the_action_over_dull_talk(self):
        env = np.zeros(90, dtype=np.float32)
        env[44:56] = 4.0  # loud reaction around 22-28 s
        pool = build_candidates(TRANSCRIPT, env, 0.5, 42, min_len=12, max_len=30)
        best = pick(pool, 1)[0]
        self.assertLessEqual(best.start, 13.6)
        self.assertGreaterEqual(best.end, 26)
        self.assertNotIn("settings", best.text.lower())
        self.assertTrue(best.hook)

    def test_picks_do_not_overlap(self):
        env = np.zeros(90, dtype=np.float32)
        picks = pick(build_candidates(TRANSCRIPT, env, 0.5, 42, min_len=10, max_len=20), 3)
        for a in picks:
            for b in picks:
                if a is not b:
                    inter = max(0, min(a.end, b.end) - max(a.start, b.start))
                    self.assertLessEqual(inter / min(a.duration, b.duration), 0.25)

    def test_old_segment_only_transcripts_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "old.json"
            p.write_text(json.dumps({"transcript_segments": [{"start": 1, "end": 3, "text": "hello there friend"}]}))
            t = load_transcript(p)
            self.assertEqual(len(t["segments"][0]["words"]), 3)


class Captions(unittest.TestCase):
    def test_chunks_are_short(self):
        words = TRANSCRIPT["segments"][3]["words"]
        for c in chunk_words(words):
            self.assertLessEqual(len(c), 3)

    def test_ass_times_are_clip_relative(self):
        ass = build_ass(TRANSCRIPT["segments"][2]["words"], 10.0, 13.0, "hook",
                        caption_top=1300, hook_bottom=600, hook_seconds=None)
        self.assertIn("Dialogue: 0,0:00:00.00", ass)
        self.assertNotIn("0:00:10.", ass)
        self.assertEqual(ts(65.5), "0:01:05.50")

    def test_braces_cannot_inject_tags(self):
        ass = build_ass([{"w": "{\\b1}hi", "s": 0, "e": 1}], 0, 1, "", caption_top=1, hook_bottom=1, hook_seconds=None)
        self.assertNotIn("{\\b1}", ass)


class Campaign(unittest.TestCase):
    def test_caption_has_required_tags_once(self):
        camp = {"required_mentions": ["@x"], "required_hashtags": ["#gta6"], "extra_hashtags": ["#gta6", "#fyp"]}
        cap = campaigns.post_caption(camp, "NO WAY")
        self.assertEqual(cap.count("#gta6"), 1)
        self.assertIn("@x", cap)


class Render(unittest.TestCase):
    def test_renders_vertical_with_audio(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=60",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "6", "-c:v", "libx264",
                            "-c:a", "aac", str(src)], check=True)
            out = Path(d) / "out.mp4"
            words = [{"w": "hello", "s": 1.0, "e": 1.5}, {"w": "world!", "s": 1.6, "e": 2.2}]
            r = render_clip(src, out, start=0.5, end=4.5, words=words, hook="test hook", layout="fit")
            self.assertEqual((r["width"], r["height"], r["fps"]), (1080, 1920, 60))
            self.assertTrue(r["has_audio"])
            self.assertAlmostEqual(r["duration"], 4.0, delta=0.15)



class DirectorOverlap(unittest.TestCase):
    def test_overlapping_ai_picks_are_replaced(self):
        import subprocess, tempfile
        from unittest import mock
        from clipper import director
        from clipper.__main__ import main
        from clipper.moments import Candidate
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "campaign_sources").mkdir()
            src = d / "campaign_sources" / "v.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "42", "-c:v", "libx264", "-preset",
                            "ultrafast", "-c:a", "aac", str(src)], check=True)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "c", "min_seconds": 10, "max_seconds": 30}]}))
            tr = d / "t.json"
            tr.write_text(json.dumps(TRANSCRIPT))
            w = TRANSCRIPT["segments"][3]["words"]
            fake = [Candidate(13.5, 30.0, "a", w, score=90, hook="ONE"), Candidate(20.0, 36.0, "b", w, score=80, hook="TWO")]
            with mock.patch.object(director, "available", return_value=True), \
                 mock.patch.object(director, "provider", return_value=("anthropic", "m")), \
                 mock.patch.object(director, "direct", return_value=fake):
                main(["--data", str(d), "make", "--campaign", "c", "--input", str(src), "--transcript", str(tr),
                      "--clips", "2", "--director", "on"])
            m = json.loads(next((d / "campaign_clips" / "c").glob("*/clips.json")).read_text())
            hooks = [c["hook"] for c in m["clips"]]
            self.assertIn("ONE", hooks)
            self.assertNotIn("TWO", hooks)        # overlapped ONE by 10 s of 16 s
            self.assertEqual(len(m["clips"]), 2)  # topped up with a non-overlapping moment


class Director(unittest.TestCase):
    def test_parses_reply_and_clamps_bad_times(self):
        from clipper import director
        env = np.zeros(90, dtype=np.float32)
        pool = pick(build_candidates(TRANSCRIPT, env, 0.5, 42, min_len=12, max_len=30), 5, max_overlap=0.5)
        reply = json.dumps({"picks": [
            {"id": 0, "start": pool[0].start, "end": pool[0].end, "score": 91, "hook": "he stole my car",
             "caption": "Nobody expected this", "why": "clear setup and payoff"},
            {"id": 1, "start": -50, "end": 999, "score": 70, "hook": "x", "caption": "", "why": "bad times"},
            {"id": 99, "start": 0, "end": 1}]})
        original = director._ask
        director._ask = lambda prompt, max_tokens=8000: "Sure! " + reply
        try:
            out = director.direct(TRANSCRIPT, pool, 3, "", 12, 30)
        finally:
            director._ask = original
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].hook, "HE STOLE MY CAR")
        self.assertEqual(out[0].caption, "Nobody expected this")
        self.assertEqual((out[1].start, out[1].end), (pool[1].start, pool[1].end))


if __name__ == "__main__":
    unittest.main()
