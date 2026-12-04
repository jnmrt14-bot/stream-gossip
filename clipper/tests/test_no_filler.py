"""Music and countdowns: no hallucinated text, no filler clips when the AI finds nothing."""
import unittest

from clipper.transcribe import drop_hallucinations


class Hallucinations(unittest.TestCase):
    def test_music_credits_are_dropped(self):
        t = {"segments": [
            {"text": "Sous-titrage Société Radio-Canada", "start": 0, "end": 5},
            {"text": " Sous Soci Radio", "start": 5, "end": 9},
            {"text": "Gracias por ver el video.", "start": 9, "end": 12},
            {"text": "♪ ♪", "start": 12, "end": 15},
            {"text": "Sous-titrage ST' 501", "start": 15, "end": 17},
            {"text": "Mano, tú no sabe lo que me dijo Monchy anoche", "start": 17, "end": 21},
            {"text": "Gracias por ver, Santiago, de verdad te lo digo", "start": 21, "end": 24},
        ]}
        out, n = drop_hallucinations(t)
        self.assertEqual(n, 5)
        self.assertEqual([s["start"] for s in out["segments"]], [17, 21])  # real talk kept, even with "gracias por ver" in it


class NoFiller(unittest.TestCase):
    def test_ai_choosing_nothing_makes_no_clips(self):
        import json, subprocess, tempfile, os
        from pathlib import Path
        from unittest import mock
        from clipper import __main__ as cli, director
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = d / "countdown.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=90",
                            "-f", "lavfi", "-i", "sine=frequency=300:duration=90", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", str(src)], check=True)
            line = "mano tú no sabes lo que me dijo ese tipo anoche, increíble!".split()
            segs = []
            for k in range(16):  # 16 lines of talk, 5 s each
                t0 = k * 5.0
                ws = [{"w": w, "s": t0 + i * 0.4, "e": t0 + i * 0.4 + 0.3} for i, w in enumerate(line)]
                segs.append({"start": t0, "end": t0 + 4.8, "text": " ".join(line), "words": ws})
            (d / "t.json").write_text(json.dumps({"language": "es", "segments": segs}))
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "c", "name": "C", "platforms": ["tiktok"],
                                                                         "min_seconds": 20, "max_seconds": 40, "layout": "fit"}]}))
            with mock.patch.object(director, "available", return_value=True), \
                    mock.patch.object(director, "provider", return_value=("anthropic", "m")), \
                    mock.patch.object(director, "direct", return_value=[]):
                rc = cli.main(["--data", str(d), "make", "--campaign", "c", "--input", str(src), "--transcript", str(d / "t.json"),
                               "--clips", "3", "--director", "auto"])
            self.assertEqual(rc, 0)
            self.assertFalse((d / "campaign_clips").exists() and any((d / "campaign_clips").rglob("*.mp4")))


if __name__ == "__main__":
    unittest.main()
