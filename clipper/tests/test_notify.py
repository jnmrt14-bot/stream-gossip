import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import notify
from clipper.dashboard import Jobs, Store, job_error, make_handler


class FakePost:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def __call__(self, server, topic, title, message, priority, tags, click):
        if self.fail:
            raise OSError("network down")
        self.sent.append({"topic": topic, "title": title, "message": message, "priority": priority})


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.post = FakePost()
        self.n = notify.Notifier(Path(self.tmp.name), log=lambda m: None, post=self.post)
        self.n.configure(enabled=True, topic="clipper-test123")

    def tearDown(self):
        self.tmp.cleanup()

    def age(self, key, seconds):
        d = self.n.load()
        since = notify._parse(d["open"][key]["since"]) - timedelta(seconds=seconds)
        d["open"][key]["since"] = notify._iso(since)
        self.n._save(d)

    def test_problem_alerts_once_after_delay_then_all_clear(self):
        self.assertFalse(self.n.problem("live:a", "Alofoke isn't recording", "no formats", after_s=600))
        self.assertEqual(self.post.sent, [])  # a short blip doesn't buzz your phone
        self.age("live:a", 601)
        self.assertTrue(self.n.problem("live:a", "Alofoke isn't recording", "no formats", after_s=600))
        self.assertFalse(self.n.problem("live:a", "Alofoke isn't recording", "no formats", after_s=600))
        self.assertEqual(len(self.post.sent), 1)  # not again every 5 minutes
        self.assertTrue(self.n.resolved("live:a", "Alofoke is recording again"))
        self.assertEqual(self.post.sent[-1]["title"], "Alofoke is recording again")
        self.assertFalse(self.n.is_open("live:a"))

    def test_feed_for_the_dashboard_even_with_phone_alerts_off(self):
        self.n.configure(enabled=False)
        self.n.problem("live:c", "Kai isn't recording", "no formats", after_s=0)
        self.n.event("job:k", "Clip job failed", "403")
        self.n.event("inbox:9", "TikTok draft ready", gap_s=0, kind="info")
        self.n.resolved("live:c", "Kai is recording again")
        feed = self.n.public()["feed"]
        self.assertEqual([f["kind"] for f in feed], ["fixed", "info", "event", "problem"])  # newest first
        self.assertEqual(self.post.sent, [])  # phone stays quiet when it's off

    def test_quiet_fix_sends_nothing(self):
        self.n.problem("live:b", "x", after_s=600)
        self.assertFalse(self.n.resolved("live:b", "fixed"))  # never alerted, so no all-clear either
        self.assertEqual(self.post.sent, [])

    def test_events_are_rate_limited_per_key(self):
        self.assertTrue(self.n.event("job:alofoke-3", "Clip job failed", "403"))
        self.assertFalse(self.n.event("job:alofoke-3", "Clip job failed", "403"))
        self.assertTrue(self.n.event("job:fanum", "Clip job failed", "403"))
        self.assertTrue(self.n.event("inbox:1", "Draft ready", gap_s=0))

    def test_off_sends_nothing_but_test_works(self):
        self.n.configure(enabled=False)
        self.assertFalse(self.n.event("job:x", "Clip job failed"))
        self.assertTrue(self.n.test())
        self.assertEqual(self.post.sent[-1]["title"], "Clip Agent alerts work")

    def test_bad_topic_and_failed_delivery(self):
        with self.assertRaises(ValueError):
            self.n.configure(topic="has spaces!")
        self.post.fail = True
        self.assertFalse(self.n.event("job:y", "Clip job failed"))
        self.assertFalse(self.n.public()["sent"][0]["ok"])
        with self.assertRaises(ValueError):
            self.n.test()

    def test_module_helpers_never_raise(self):
        notify._current = None
        self.assertFalse(notify.problem("k", "t"))  # not set up: no-op
        broken = notify.Notifier(Path(self.tmp.name), log=lambda m: None, post=self.post)
        broken.load = mock.Mock(side_effect=RuntimeError("boom"))
        notify._current = broken
        try:
            self.assertFalse(notify.event("k", "t"))
        finally:
            notify._current = None


class JobErrorTests(unittest.TestCase):
    def test_picks_the_line_that_says_why(self):
        job = {"label": "https://youtu.be/x", "log": ["transcript: 40 segments", "ERROR: [youtube] x: HTTP Error 403: Forbidden",
                                                       "Traceback (most recent call last):", '  File "a.py", line 3']}
        self.assertIn("403", job_error(job))
        self.assertIn("youtu.be", job_error(job))


class AlertsAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": []}))
        self.post = FakePost()
        notify._current = notify.Notifier(d, log=lambda m: None, post=self.post)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        notify._current = None
        self.httpd.shutdown()
        self.tmp.cleanup()

    def req(self, path, body=None):
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", "X-Clipper": "1"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_setup_and_test_alert(self):
        state = self.req("/api/state")[1]
        self.assertFalse(state["alerts"]["ready"])
        self.assertTrue(state["alerts"]["suggested_topic"].startswith("clipper-"))
        self.assertEqual(self.req("/api/alerts", {"enabled": True, "topic": ""})[0], 400)
        code, a = self.req("/api/alerts", {"enabled": True, "topic": "clipper-abc12345"})
        self.assertEqual((code, a["ready"]), (200, True))
        code, a = self.req("/api/alerts/test", {})
        self.assertEqual(code, 200, a)
        self.assertEqual(self.post.sent[-1]["topic"], "clipper-abc12345")
        self.assertEqual(a["sent"][0]["title"], "Clip Agent alerts work")


class YouTubePlayerVariant(unittest.TestCase):
    def test_resolve_forces_tv_player_and_tries_other_apps_on_no_formats(self):
        from clipper import live
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        w = live.LiveWatch(Path(tmp.name), {"id": "w1", "url": "https://www.youtube.com/@alofokeradioshow/live", "campaign": "c"},
                       lambda spec: "j", lambda j: "done")
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            ok = len(calls) == 2
            return mock.Mock(returncode=0 if ok else 1, stdout="https://manifest/x.m3u8\n" if ok else "",
                             stderr="" if ok else "ERROR: [youtube] Dxi1CRQMQZo: No video formats found!")
        with mock.patch.object(live.shutil, "which", return_value="/usr/bin/yt-dlp"), \
                mock.patch.object(live.subprocess, "run", side_effect=run):
            opts, src = w.resolve()
        self.assertEqual(src, "https://manifest/x.m3u8")
        self.assertEqual(len(calls), 2)  # kept trying other player apps (no cookies: 2 ways)
        args = [c[c.index("--extractor-args") + 1] for c in calls]
        self.assertTrue(all(a.startswith("youtube:") and a.endswith("player_js_variant=tv") for a in args), args)
        self.assertTrue(any("player_client=" in a for a in args))


if __name__ == "__main__":
    unittest.main()
