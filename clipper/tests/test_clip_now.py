"""Clip now: cut the last N seconds of a live recording into one clip; the live viewer stream."""
import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import __main__ as cli
from clipper import director
from clipper.dashboard import Jobs, Store, make_handler
from clipper.live import LiveWatch


def make_ts(path: Path, seconds: float):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=24:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}", "-c:v", "libx264", "-g", "24",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mpegts", str(path)], check=True)


def duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return float(r.stdout.strip())


class CutLastSeconds(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.specs = []
        self.w = LiveWatch(self.d, {"id": "w", "campaign": "c", "url": "https://example.com/x.m3u8", "name": "Alofoke"},
                           submit=lambda spec: self.specs.append(spec) or "job1", job_status=lambda j: "queued")
        self.w.log = lambda m: None
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.s1, self.s2 = now - timedelta(seconds=100), now - timedelta(seconds=30)
        make_ts(self.w.seg_dir / f"{self.s1:%Y%m%dT%H%M%SZ}.ts", 70)
        make_ts(self.w.seg_dir / f"{self.s2:%Y%m%dT%H%M%SZ}.ts", 30)  # "still being written"
        self.w.durations[f"{self.s1:%Y%m%dT%H%M%SZ}.ts"] = 70.0

    def tearDown(self):
        self.td.cleanup()

    def test_not_recording(self):
        with self.assertRaises(ValueError):
            self.w.clip_now(seconds=60)

    def test_cuts_across_two_segments_and_queues_one_whole_clip(self):
        self.w.status["state"] = "recording"
        o = self.w.clip_now(seconds=60)
        f = self.w.dir / "ondemand" / o["file"]
        self.assertTrue(f.is_file())
        self.assertAlmostEqual(duration(f), 60, delta=3)  # 34 s from the first file + 26 s from the newest one
        spec = self.specs[0]
        self.assertEqual((spec["clips"], spec["whole"], spec["priority"], spec["campaign"]), (1, True, True, "c"))
        self.assertTrue(spec["input_path"].endswith(o["file"]))
        self.assertIn("Clip now · Alofoke", spec["label"])
        self.assertEqual(self.w.info()["ondemand"][0]["job"], "job1")

    def test_clip_up_to_a_moment_you_watched(self):
        self.w.status["state"] = "recording"
        at = self.s1 + timedelta(seconds=50)  # what the viewer was showing
        o = self.w.clip_now(at=at, seconds=30)
        self.assertEqual(datetime.fromisoformat(o["end"]), at + timedelta(seconds=2))
        self.assertAlmostEqual(o["seconds"], 30, delta=0.5)

    def test_later_window_avoids_it(self):
        self.w.status["state"] = "recording"
        self.w.clip_now(seconds=30)
        o = self.w.state["ondemand"][0]
        start = datetime.fromisoformat(o["start"]) - timedelta(minutes=10)
        a = (datetime.fromisoformat(o["start"]) - start).total_seconds()
        self.assertEqual(cli.avoid_ranges(f"{a:.1f}-{a + 30:.1f}"), [(a, a + 30)])

    def test_viewer_stream_is_playable_mp4(self):
        self.w.status["state"] = "recording"
        cmd = self.w.watch_command(self.s1 + timedelta(seconds=60))
        self.assertIn("-follow", cmd)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "60.00")
        cmd[cmd.index("-rw_timeout") + 1] = "500000"  # the test file doesn't grow
        out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
        self.assertEqual(out[4:8], b"ftyp")  # fragmented MP4 a browser can play as it streams
        self.assertIn(b"moof", out)


class WholeClip(unittest.TestCase):
    def test_make_whole_uses_the_full_cut_and_ai_title(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = d / "clipnow.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=30",
                            "-f", "lavfi", "-i", "sine=frequency=300:duration=30", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", str(src)], check=True)
            ws = [{"w": w, "s": 2 + i * 0.5, "e": 2.4 + i * 0.5} for i, w in enumerate("mira lo que le dijo a Yailin en vivo".split())]
            (d / "t.json").write_text(json.dumps({"language": "es", "segments": [
                {"start": 2, "end": 6, "text": " ".join(w["w"] for w in ws), "words": ws}]}))
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "c", "name": "C", "platforms": ["tiktok"],
                                                                         "layout": "fit", "ai_profile": {"summary": "x"}}]}))
            with mock.patch.object(director, "available", return_value=True), \
                    mock.patch.object(director, "provider", return_value=("anthropic", "m")), \
                    mock.patch.object(director, "title_clip", return_value=("YAILIN SE ENTERA", "Lo que pasó")) as t, \
                    mock.patch.object(director, "direct", side_effect=AssertionError("no moment picking for Clip now")):
                rc = cli.main(["--data", str(d), "make", "--campaign", "c", "--input", str(src), "--transcript", str(d / "t.json"),
                               "--clips", "1", "--whole", "--source-started-at", "2026-11-28T09:00:00+00:00"])
            self.assertEqual(rc, 0)
            t.assert_called_once()
            m = json.loads(next((d / "campaign_clips" / "c").rglob("clips.json")).read_text())
            self.assertEqual(len(m["clips"]), 1)
            c = m["clips"][0]
            self.assertEqual((c["hook"], c["caption"], c["category"]), ("YAILIN SE ENTERA", "Lo que pasó", "clip_now"))
            self.assertAlmostEqual(c["duration"], 30, delta=0.5)
            self.assertEqual(c["aired_at"], "2026-11-28T09:00:00+00:00")
            self.assertEqual(m["selector"], "clip now")

    def test_avoid_helpers(self):
        from clipper.moments import Candidate
        self.assertEqual(cli.avoid_ranges("10-40;bad;50-45;60-90"), [(10.0, 40.0), (60.0, 90.0)])
        self.assertTrue(cli.clipped_already(Candidate(20, 50, "", []), [(10.0, 40.0)]))
        self.assertFalse(cli.clipped_already(Candidate(35, 65, "", []), [(10.0, 40.0)]))


class Endpoints(unittest.TestCase):
    def test_clip_now_jobs_go_first_and_say_when_ready(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            jobs = Jobs.__new__(Jobs)  # just the ordering logic
            jobs.items = {"a": {"status": "queued", "queued_at": "1", "campaign": "x"},
                          "b": {"status": "queued", "queued_at": "2", "campaign": "y", "kind": "clip_now"}}
            jobs.order = ["a", "b"]
            self.assertEqual(jobs._next_job(), "b")
            self.assertTrue(d.exists())

    def test_watch_and_clip_now_api(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "c", "name": "C"}]}))
            ts = d / "seg.ts"
            make_ts(ts, 6)

            class FakeWatch:
                id = "w"

                def watch_from(self, back):
                    return datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc)

                def watch_command(self, start):
                    return ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(ts), "-c", "copy", "-bsf:a", "aac_adtstoasc",
                            "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]

            class FakeLive:
                calls = []

                def get(self, wid):
                    if wid != "w":
                        raise KeyError("No such live watch")
                    return FakeWatch()

                def clip_now(self, wid, at, seconds):
                    self.calls.append((wid, at, seconds))
                    return {"seconds": seconds, "job": "j"}

                def list(self):
                    return []

            fl = FakeLive()
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d), live=fl))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                def post(path, body):
                    r = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                               headers={"Content-Type": "application/json", "X-Clipper": "1"})
                    with urllib.request.urlopen(r) as resp:
                        return json.loads(resp.read())
                w = post("/api/live/watch", {"id": "w", "back": 8})
                self.assertTrue(w["url"].startswith("/live-watch/w.mp4?from=2026-11-28T09%3A00"))
                with urllib.request.urlopen(base + w["url"], timeout=30) as resp:
                    self.assertEqual(resp.headers["Content-Type"], "video/mp4")
                    self.assertEqual(resp.read()[4:8], b"ftyp")
                r = post("/api/live/clip-now", {"id": "w", "seconds": 45, "at": "2026-11-28T09:00:30.500Z"})
                self.assertEqual(r["seconds"], 45)
                self.assertEqual(fl.calls[0][1], datetime(2026, 11, 28, 9, 0, 30, 500000, tzinfo=timezone.utc))
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
