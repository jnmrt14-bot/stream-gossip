"""Dashboard API tests: run a real server on a temp data folder."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from clipper.dashboard import Jobs, Store, earnings, make_handler


class DashboardAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": [
            {"id": "c1", "cpm_usd": 2.0, "fee_pct": 10, "max_payout_per_clip_usd": 50}]}))
        run = d / "campaign_clips" / "c1" / "src-20261118T000000Z"
        run.mkdir(parents=True)
        (run / "01-abc.mp4").write_bytes(bytes(range(256)) * 40)
        (run / "clips.json").write_text(json.dumps({"campaign": "c1", "created_at": "20261118T000000Z",
            "source": "src.mp4", "clips": [{"id": "abc", "file": "01-abc.mp4", "status": "needs_review", "score": 70}]}))
        cls.data = d
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.run_name = run.name

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.tmp.cleanup()

    def req(self, path, body=None, headers=None):
        h = {"Content-Type": "application/json", "X-Clipper": "1", **(headers or {})}
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def test_range_request_returns_partial_content(self):
        code, body, h = self.req(f"/media/c1/{self.run_name}/01-abc.mp4", headers={"Range": "bytes=10-19"})
        self.assertEqual(code, 206)
        self.assertEqual(body, bytes(range(10, 20)))
        self.assertEqual(h["Content-Range"], "bytes 10-19/10240")

    def test_path_traversal_and_missing_header_refused(self):
        self.assertEqual(self.req("/media/c1/..%2F..%2Fcampaigns.json/x.mp4")[0], 404)
        r = urllib.request.Request(self.base + "/api/clip/status", data=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(r)
        self.assertEqual(ctx.exception.code, 403)

    def test_review_post_and_track_flow(self):
        key = {"campaign": "c1", "run": self.run_name, "id": "abc"}
        self.assertEqual(self.req("/api/clip/status", {**key, "status": "approved"})[0], 200)
        self.assertEqual(self.req("/api/posted", {**key, "platform": "tiktok", "url": "ftp://x"})[0], 400)
        self.assertEqual(self.req("/api/posted", {**key, "platform": "tiktok", "url": "https://t.co/1"})[0], 200)
        self.assertEqual(self.req("/api/posts/update", {"row": 0, "clip_id": "abc", "views": "1x"})[0], 400)
        self.assertEqual(self.req("/api/posts/update", {"row": 0, "clip_id": "zzz", "views": "5"})[0], 400)
        self.assertEqual(self.req("/api/posts/update", {"row": 0, "clip_id": "abc", "views": "100000"})[0], 200)
        state = json.loads(self.req("/api/state")[1])
        self.assertEqual(state["runs"][0]["clips"][0]["status"], "posted")
        # 100k views * $2/1k = $200, capped at $50, minus 10% fee
        self.assertEqual(state["earnings"]["estimate"], 45.0)

    def test_campaign_validation(self):
        self.assertEqual(self.req("/api/campaigns", {"text": '{"campaigns":[{"id":"a"},{"id":"a"}]}'})[0], 400)
        self.assertEqual(self.req("/api/campaigns", {"text": "not json"})[0], 400)

    def test_job_rejects_paths_outside_sources(self):
        self.assertEqual(self.req("/api/jobs", {"campaign": "c1", "source": "../campaigns.json"})[0], 400)
        self.assertEqual(self.req("/api/jobs", {"campaign": "nope", "url": "https://x"})[0], 400)


class Earnings(unittest.TestCase):
    def test_rejected_posts_earn_nothing(self):
        e = earnings([{"id": "c", "cpm_usd": 1}], [{"campaign": "c", "views": "5000", "approved": "no", "payout_usd": ""}])
        self.assertEqual(e["estimate"], 0)


if __name__ == "__main__":
    unittest.main()
