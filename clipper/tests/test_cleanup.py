"""Clean on-screen text, and deleting projects / live streams with a confirmation step."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import campaigns
from clipper.captions import build_ass
from clipper.clean import mask
from clipper.dashboard import Jobs, Store, make_handler
from clipper.live import LiveManager


class CleanText(unittest.TestCase):
    def test_mask(self):
        self.assertEqual(mask("BITCH, I'M A BIG DOG"), "B*TCH, I'M A BIG DOG")
        self.assertEqual(mask("motherfucker said bullshit"), "motherf*cker said bullsh*t")
        self.assertEqual(mask("esa vaina es una mierda, coño"), "esa vaina es una m*erda, c*ño")
        for ok in ("Scunthorpe", "assassin", "classic", "shoes", "Hancock", "Phone on silent, sure buddy"):
            self.assertEqual(mask(ok), ok)

    def test_captions_title_and_post_text(self):
        words = [{"w": "oh", "s": 0.1, "e": 0.3}, {"w": "shit", "s": 0.3, "e": 0.6}]
        ass = build_ass(words, 0, 3, "fuck it", caption_top=1300, hook_bottom=600, hook_seconds=None)
        self.assertIn("SH*T", ass)
        self.assertIn("F*CK IT", ass)
        self.assertNotIn("SHIT", ass)
        raw = build_ass(words, 0, 3, "fuck it", caption_top=1300, hook_bottom=600, hook_seconds=None, clean_text=False)
        self.assertIn("SHIT", raw)
        self.assertTrue(campaigns.post_caption({}, "what the fuck").startswith("What the f*ck"))
        self.assertTrue(campaigns.post_caption({"allow_profanity": True}, "what the fuck").startswith("What the fuck"))


class Deleting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.data = Path(self.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "keep"}, {"id": "gone", "name": "Gone"}]}))
        run = d / "campaign_clips" / "gone" / "r1"
        run.mkdir(parents=True)
        (run / "clips.json").write_text(json.dumps({"campaign": "gone", "clips": [{"id": "a", "file": "a.mp4"}]}))
        (run / "a.mp4").write_bytes(b"x" * 1000)
        self.jobs = Jobs(d)
        self.live = LiveManager(d, self.jobs.submit_live, self.jobs.status_of)
        with mock.patch("clipper.live.LiveWatch.start"):
            self.w = self.live.start({"campaign": "gone", "url": "https://www.twitch.tv/somebody", "name": "Somebody"})
        (d / "live" / self.w["id"] / "segments" / "x.ts").write_bytes(b"y" * 2000)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), self.jobs, self.live))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.tmp.cleanup()

    def req(self, path, body):
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", "X-Clipper": "1"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_live_delete_reports_then_deletes(self):
        wid = self.w["id"]
        code, out = self.req("/api/live/delete", {"id": wid})
        self.assertEqual(code, 200)
        self.assertEqual(out["confirm"]["name"], "Somebody")
        self.assertTrue((self.data / "live" / wid).is_dir())  # nothing removed without force
        code, out = self.req("/api/live/delete", {"id": wid, "force": True})
        self.assertEqual(code, 200, out)
        self.assertFalse((self.data / "live" / wid).exists())
        self.assertEqual(self.live.list(), [])

    def test_campaign_delete_cancels_jobs_and_optionally_files(self):
        # a queued job for the project (the worker is busy with a slow one)
        with mock.patch("subprocess.Popen") as popen:
            popen.return_value.stdout = iter(())
            popen.return_value.wait = lambda: time.sleep(0.5)
            popen.return_value.returncode = 0
            self.jobs.items["busy"] = {"id": "busy", "campaign": "keep", "status": "running", "args": [], "log": []}
            j = {"id": "q1", "campaign": "gone", "status": "queued", "args": [], "log": __import__("collections").deque(), "label": "Live · x"}
            self.jobs.items["q1"] = j
            code, out = self.req("/api/campaign/delete", {"id": "gone"})
            impact = out["confirm"]
            self.assertEqual((len(impact["watches"]), len(impact["jobs"]), impact["clips"]), (1, 1, 1))
            self.assertGreater(impact["clips_gb"] + 1, 0)
            code, out = self.req("/api/campaign/delete", {"id": "gone", "force": True})
            self.assertEqual((code, out["cancelled_jobs"], out["removed_watches"]), (200, 1, 1))
        self.assertEqual(self.jobs.items["q1"]["status"], "cancelled")
        self.assertEqual(self.jobs.items["busy"]["status"], "running")  # other projects untouched
        ids = [c["id"] for c in json.loads((self.data / "campaigns.json").read_text())["campaigns"]]
        self.assertEqual(ids, ["keep"])
        self.assertTrue((self.data / "campaign_clips" / "gone").exists())  # clips kept unless asked
        self.assertEqual(self.req("/api/campaign/delete", {"id": "keep", "force": True, "delete_files": True})[0], 200)


class QueueAndState(unittest.TestCase):
    def test_fair_queue_and_light_state(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            with mock.patch.object(Jobs, "_worker"):
                jobs = Jobs(d)
            def add(i, camp, status, queued, started=None, kind=None):
                jobs.items[i] = {"id": i, "campaign": camp, "status": status, "queued_at": queued, "started_at": started, "kind": kind}
                jobs.order.append(i)
            add("a1", "busy", "done", "01", "05")
            add("a2", "busy", "queued", "02")
            add("a3", "busy", "queued", "03")
            add("b1", "quiet", "queued", "04")
            self.assertEqual(jobs._next_job(), "b1")       # the project that hasn't run goes first
            jobs.items["b1"].update(status="done", started_at="06")
            self.assertEqual(jobs._next_job(), "a2")       # then back to the other, oldest first
            add("e1", "busy", "queued", "09", kind="edit")
            self.assertEqual(jobs._next_job(), "e1")       # edits jump the line
            run = d / "campaign_clips" / "c" / "r"
            run.mkdir(parents=True)
            (run / "clips.json").write_text(json.dumps({"clips": [{"id": "x", "words": [["hi", 0, 1]], "hook": "H"}]}))
            st = Store(d)
            self.assertEqual(st.runs()[0]["clips"], [{"id": "x", "hook": "H"}])   # no per-word data in the page state
            self.assertIs(st.runs()[0], st.runs()[0])                               # unchanged files aren't re-read
            self.assertTrue(st.clip("c", "r", "x")["words"])                        # the file itself keeps them
            st.update_clip("c", "r", "x", status="approved")
            self.assertEqual(st.runs()[0]["clips"][0]["status"], "approved")


if __name__ == "__main__":
    unittest.main()
