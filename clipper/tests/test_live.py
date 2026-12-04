"""Live watcher, Spanish selection and platform rules."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from clipper.live import LiveWatch, probe_duration
from clipper.moments import build_candidates, pick


def make_ts(path: Path, seconds: float):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=330", "-t", str(seconds), "-c:v", "libx264", "-preset",
                    "ultrafast", "-c:a", "aac", "-f", "mpegts", str(path)], check=True)


class FakeQueue:
    def __init__(self):
        self.specs, self.status = [], {}

    def submit(self, spec):
        jid = f"j{len(self.specs)}"
        self.specs.append(spec)
        self.status[jid] = "queued"
        return jid

    def job_status(self, jid):
        return self.status.get(jid)


class SimulatedLive(unittest.TestCase):
    """Replays a looped file in real time as if it were a live stream (about 35 s)."""

    def test_records_segments_and_builds_overlapping_windows(self):
        tmp_src = tempfile.TemporaryDirectory()  # the code folder is read-only inside Docker
        self.addCleanup(tmp_src.cleanup)
        src = Path(tmp_src.name) / "live_src.mp4"
        if not src.exists():
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "12", "-c:v", "libx264", "-preset",
                            "ultrafast", "-g", "30", "-c:a", "aac", str(src)], check=True)
        with tempfile.TemporaryDirectory() as d:
            q = FakeQueue()
            w = LiveWatch(Path(d), {"id": "sim", "campaign": "c", "url": f"test-file:{src}", "segment_seconds": 4,
                                    "window_minutes": 12 / 60, "overlap_minutes": 4 / 60, "keep_hours": 0,
                                    "min_flush_seconds": 1}, q.submit, q.job_status)
            w.start()
            deadline = time.time() + 60
            while len(q.specs) < 2 and time.time() < deadline:
                time.sleep(2)
                w.window_tick()
            info = w.info()
            w.stop()
            self.assertGreaterEqual(len(q.specs), 2, f"windows not built: {info}")
            first, second = q.specs[0], q.specs[1]
            self.assertEqual(first["skip_before"], 0)
            self.assertGreater(second["skip_before"], 2)          # overlap carried into window 2
            self.assertTrue(first["cleanup"])
            for spec in q.specs[:2]:
                dur = probe_duration(Path(spec["input_path"]))
                self.assertGreater(dur, 10)
                self.assertLess(dur, 25)
            t1 = datetime.fromisoformat(first["source_started_at"])
            t2 = datetime.fromisoformat(second["source_started_at"])
            self.assertGreater((t2 - t1).total_seconds(), 5)
            self.assertEqual(info["state"], "recording")
            # retention: processed segments older than keep_hours (0) are removed, except the overlap tail
            q.status = {k: "done" for k in q.status}
            w._pending_jobs()
            w.retention_tick()
            left = {p.name for p in (Path(d) / "live" / "sim" / "segments").iterdir()}
            self.assertTrue(set(w.state["processed"][-3:]) >= (left & set(w.state["processed"])))


class Gaps(unittest.TestCase):
    def test_window_stops_at_a_reconnect_gap(self):
        with tempfile.TemporaryDirectory() as d:
            q = FakeQueue()
            w = LiveWatch(Path(d), {"id": "g", "campaign": "c", "url": "https://example.com/x.m3u8",
                                    "window_minutes": 1, "min_flush_seconds": 1}, q.submit, q.job_status)
            t0 = datetime(2026, 11, 23, 1, 0, 0, tzinfo=timezone.utc)
            for offset in (0, 3, 6, 120, 123):   # 6 s .. 120 s is a gap from a reconnect
                make_ts(w.seg_dir / f"{(t0 + timedelta(seconds=offset)):%Y%m%dT%H%M%SZ}.ts", 3)
            w.status["state"] = "waiting"
            win1 = w.window_tick()
            win2 = w.window_tick()
            span = (datetime.fromisoformat(win1["end"]) - datetime.fromisoformat(win1["start"])).total_seconds()
            self.assertAlmostEqual(span, 9, delta=1.5)                  # stopped at the gap
            self.assertEqual(win2["overlap_minutes"], 0)                 # no overlap across a gap
            self.assertIsNone(w.window_tick())


class Spanish(unittest.TestCase):
    def test_spanish_drama_moment_and_hook(self):
        def seg(a, b, text):
            toks = text.split()
            st = (b - a) / len(toks)
            return {"start": a, "end": b, "text": text,
                    "words": [{"w": t, "s": a + i * st, "e": a + (i + 1) * st} for i, t in enumerate(toks)]}
        tr = {"language": "es", "segments": [
            seg(0, 6, "Bueno vamos a cocinar el arroz ahora mismo."),
            seg(7, 13, "Pásame la sal y el aceite por favor."),
            seg(14, 20, "¿Tú me traicionaste? ¡Mentira, cállate!"),
            seg(20.5, 27, "No puede ser, Dios mío, se armó la pelea en la casa."),
            seg(27.5, 33, "¡Estoy llorando! Me nominaron por tu culpa."),
            seg(34, 40, "Bueno, vamos a dormir que mañana hay dinámica."),
        ]}
        env = np.zeros(90, dtype=np.float32)
        env[30:66] = 3.0
        best = pick(build_candidates(tr, env, 0.5, 40, min_len=12, max_len=25), 1, lang="es")[0]
        self.assertLessEqual(best.start, 14.1)
        self.assertGreaterEqual(best.end, 27)
        self.assertIn(best.category, ("conflict", "drama", "surprise"))
        self.assertTrue(best.hook.isupper())


class PlatformRules(unittest.TestCase):
    def test_youtube_blocked_for_alofoke(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from clipper.campaigns import ALOFOKE_3
        from clipper.dashboard import Jobs, Store, make_handler
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [ALOFOKE_3]}))
            run = d / "campaign_clips" / "alofoke-3" / "w-20261124T000000Z"
            run.mkdir(parents=True)
            (run / "clips.json").write_text(json.dumps({"clips": [{"id": "a1", "status": "approved"}]}))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"

            def post(platform):
                body = json.dumps({"campaign": "alofoke-3", "run": run.name, "id": "a1", "platform": platform,
                                   "url": "https://example.com/p"}).encode()
                r = urllib.request.Request(base + "/api/posted", data=body,
                                           headers={"X-Clipper": "1", "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(r) as resp:
                        return resp.status, resp.read().decode()
                except urllib.error.HTTPError as e:
                    return e.code, e.read().decode()
            code, msg = post("youtube_shorts")
            self.assertEqual(code, 400)
            self.assertIn("doesn't allow YouTube Shorts", msg)
            self.assertEqual(post("facebook_reels")[0], 200)
            httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
