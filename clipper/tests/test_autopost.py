"""Auto-posting through Upload-Post: the client, the safety gates and the posting loop."""
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import autopost
from clipper.dashboard import Store

NOW = datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- fake Upload-Post server
class Fake(BaseHTTPRequestHandler):
    calls: list = []
    reply_status = {"status": "completed", "results": {"tiktok": {"success": True, "url": "https://www.tiktok.com/@x/video/1"}}}

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        Fake.calls.append(("GET", self.path, self.headers.get("Authorization"), b""))
        if self.headers.get("Authorization") != "Apikey good":
            return self._send(401, {"message": "Invalid API key"})
        if self.path.startswith("/api/uploadposts/me"):
            return self._send(200, {"success": True, "email": "me@x.com", "plan": "basic"})
        if self.path.startswith("/api/uploadposts/users"):
            return self._send(200, {"success": True, "profiles": [
                {"username": "colmadoclips", "social_accounts": {"tiktok": {"handle": "colmadoclips"}, "instagram": {"handle": "colmadoclips"}, "x": ""}},
                {"username": "english", "social_accounts": {"tiktok": {"handle": "en"}}}]})
        if self.path.startswith("/api/uploadposts/status"):
            return self._send(200, Fake.reply_status)
        self._send(404, {"message": "nope"})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Fake.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        self._send(200, {"success": True, "request_id": "req-1"})


class Client(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/api"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.calls = []

    def test_bad_key_explained(self):
        with self.assertRaises(autopost.PostError) as e:
            autopost.UploadPost("wrong", self.base).me()
        self.assertIn("401", str(e.exception))
        self.assertIn("key was rejected", str(e.exception))

    def test_profiles_and_connected_platforms(self):
        users = autopost.UploadPost("good", self.base).users()
        self.assertEqual(users, [{"name": "colmadoclips", "platforms": ["instagram", "tiktok"]},
                                 {"name": "english", "platforms": ["tiktok"]}])

    def test_upload_sends_the_right_fields(self):
        with tempfile.TemporaryDirectory() as td:
            v = Path(td) / "clip.mp4"
            v.write_bytes(b"VIDEO")
            r = autopost.UploadPost("good", self.base).upload("colmadoclips", "instagram_reels", v, "Que lo que #alofoke")
        self.assertEqual(r["request_id"], "req-1")
        method, path, auth, body = Fake.calls[-1]
        self.assertEqual((method, path, auth), ("POST", "/api/upload", "Apikey good"))
        for part in (b'name="user"\r\n\r\ncolmadoclips', b'name="platform[]"\r\n\r\ninstagram', b'name="media_type"\r\n\r\nREELS',
                     b'name="async_upload"\r\n\r\ntrue', b"Que lo que #alofoke".decode().encode(), b"VIDEO"):
            self.assertIn(part, body)

    def test_tiktok_drafts_mode(self):
        with tempfile.TemporaryDirectory() as td:
            v = Path(td) / "clip.mp4"
            v.write_bytes(b"V")
            autopost.UploadPost("good", self.base).upload("u", "tiktok", v, "hi", tiktok_mode="drafts")
        self.assertIn(b'name="post_mode"\r\n\r\nMEDIA_UPLOAD', Fake.calls[-1][3])

    def test_status_reads_the_post_link(self):
        st = autopost.UploadPost("good", self.base).status("req-1", "tiktok")
        self.assertEqual(st, {"state": "done", "url": "https://www.tiktok.com/@x/video/1", "error": None})


class ReadStatus(unittest.TestCase):
    def test_shapes(self):
        rs = autopost.read_status
        self.assertEqual(rs({"status": "pending"}, "tiktok")["state"], "pending")
        self.assertEqual(rs({"status": "in_progress", "results": []}, "tiktok")["state"], "pending")
        f = rs({"results": [{"platform": "instagram", "success": False, "error": "Video too long"}]}, "instagram")
        self.assertEqual((f["state"], f["error"]), ("failed", "Video too long"))
        ok = rs({"results": [{"platform": "instagram", "status": "published", "post_url": "https://www.instagram.com/reel/abc/"}]}, "instagram")
        self.assertEqual((ok["state"], ok["url"]), ("done", "https://www.instagram.com/reel/abc/"))
        # a link back to Upload-Post itself isn't the post
        self.assertIsNone(rs({"status": "completed", "url": "https://app.upload-post.com/x"}, "tiktok")["url"])


# ---------------------------------------------------------------- the posting loop
class FakeClient:
    def __init__(self):
        self.uploads, self.states, self.fail_upload = [], {}, None

    def upload(self, user, platform, video, caption, tiktok_mode="direct"):
        if self.fail_upload:
            raise autopost.PostError(self.fail_upload)
        self.uploads.append((user, platform, video.name, caption, tiktok_mode))
        return {"success": True, "request_id": f"r{len(self.uploads)}"}

    def status(self, request_id, platform):
        return self.states.get(request_id, {"state": "pending", "url": None, "error": None})


def setup(d: Path, rights="confirmed", linked=True, n=1):
    run = d / "campaign_clips" / "alofoke" / "r1"
    run.mkdir(parents=True)
    clips = [{"id": f"c{i}", "file": f"c{i}.mp4", "hook": f"hook {i}", "status": "approved"} for i in range(n)]
    for c in clips:
        (run / c["file"]).write_bytes(b"V")
    (run / "clips.json").write_text(json.dumps({"created_at": "2026-11-23T00:00:00+00:00", "clips": clips}))
    (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "alofoke", "language": "es", "rights": rights,
                                                                 "platforms": ["tiktok", "instagram_reels"]}]}))
    st = Store(d)
    st.pub.save_profile({"platform": "tiktok", "handle": "@colmadoclips", "language": "es", "niches": ["reality"],
                         "upload_post_user": "colmadoclips" if linked else ""})
    pid = st.pub.profiles()[0]["id"]
    items = [{"id": f"q{i}", "campaign": "alofoke", "run": "r1", "clip_id": f"c{i}", "profile_id": pid, "platform": "tiktok",
              "handle": "@colmadoclips", "caption": f"caption {i}", "status": "planned",
              "scheduled_at": (NOW - timedelta(minutes=10 - i)).isoformat()} for i in range(n)]
    (d / "publish_queue.json").write_text(json.dumps({"items": items}))
    return st


class Loop(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.env = mock.patch.dict(os.environ, {"UPLOAD_POST_API_KEY": "k"})
        self.env.start()
        self.fc = FakeClient()

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def poster(self, st):
        return autopost.AutoPoster(st, log=lambda *_: None, client_factory=lambda key: self.fc)

    def q(self, st, qid="q0"):
        return st.pub.get(qid)

    def test_off_by_default_and_needs_key(self):
        st = setup(self.d)
        ap = self.poster(st)
        self.assertEqual(ap.tick(NOW), {"skipped": "off"})
        with mock.patch.dict(os.environ, {"UPLOAD_POST_API_KEY": ""}):
            with self.assertRaises(ValueError):
                ap.save({"enabled": True})
        self.assertFalse(ap.settings()["enabled"])

    def test_posts_due_clip_then_records_the_link(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        self.assertEqual(ap.tick(NOW)["uploaded"], 1)
        self.assertEqual(self.fc.uploads, [("colmadoclips", "tiktok", "c0.mp4", "caption 0", "direct")])
        self.assertEqual(self.q(st)["status"], "posting")
        self.fc.states["r1"] = {"state": "done", "url": "https://www.tiktok.com/@colmadoclips/video/9", "error": None}
        self.assertEqual(ap.tick(NOW)["posted"], 1)
        q = self.q(st)
        self.assertEqual((q["status"], q["post_url"]), ("posted", "https://www.tiktok.com/@colmadoclips/video/9"))
        self.assertEqual(st.clip("alofoke", "r1", "c0")["status"], "posted")
        self.assertEqual(st.posts()[0]["post_url"], "https://www.tiktok.com/@colmadoclips/video/9")

    def test_done_without_link_still_counts(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.fc.states["r1"] = {"state": "done", "url": None, "error": None}
        ap.tick(NOW)
        q = self.q(st)
        self.assertEqual(q["status"], "posted")
        self.assertIn("paste the post link", q["note"])

    def test_one_upload_per_tick_and_future_items_wait(self):
        st = setup(self.d, n=3)
        st.pub.update("q2", scheduled_at=(NOW + timedelta(hours=1)).isoformat())
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        ap.tick(NOW)
        ap.tick(NOW)
        self.assertEqual([u[2] for u in self.fc.uploads], ["c0.mp4", "c1.mp4"])
        self.assertEqual(self.q(st, "q2")["status"], "planned")

    def test_rights_gate(self):
        st = setup(self.d, rights="tolerated")
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual(self.fc.uploads, [])
        self.assertIn("rights", self.q(st)["auto_hold"])
        self.assertEqual(ap.summary()["held"], 1)
        ap.save({"rights_check": "tolerated"})
        ap.tick(NOW)
        self.assertEqual(len(self.fc.uploads), 1)

    def test_rights_check_off_posts_unconfirmed(self):
        st = setup(self.d, rights="unconfirmed")
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual(self.fc.uploads, [])
        ap.save({"rights_check": "off"})
        st.pub.save_settings({"timezone": "America/New_York"})  # other forms keep it
        self.assertEqual(ap.settings()["rights_check"], "off")
        ap.tick(NOW)
        self.assertEqual(len(self.fc.uploads), 1)

    def test_unlinked_profile_held(self):
        st = setup(self.d, linked=False)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual(self.fc.uploads, [])
        self.assertIn("Upload-Post", self.q(st)["auto_hold"])

    def test_switches_itself_off_after_three_failures(self):
        st = setup(self.d, n=4)
        ap = self.poster(st)
        ap.save({"enabled": True})
        self.fc.fail_upload = "HTTP 402 - your Upload-Post plan doesn't cover this"
        for _ in range(4):
            ap.tick(NOW)
        s = ap.settings()
        self.assertFalse(s["enabled"])
        self.assertIn("402", s["paused_reason"])
        self.assertEqual([self.q(st, f"q{i}")["status"] for i in range(4)], ["failed", "failed", "failed", "planned"])
        ap.save({"enabled": True})  # switching it back on clears the reason
        self.assertEqual(ap.settings()["paused_reason"], "")

    def test_failed_status_from_service(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.fc.states["r1"] = {"state": "failed", "url": None, "error": "Video too long"}
        ap.tick(NOW)
        q = self.q(st)
        self.assertEqual((q["status"], q["error"]), ("failed", "Video too long"))

    def test_stuck_upload_gives_up_after_six_hours(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        st.pub.update("q0", upload_started_at=(NOW - timedelta(hours=7)).isoformat())
        ap.tick(NOW)
        self.assertEqual(self.q(st)["status"], "failed")

    def test_deleted_video_skipped(self):
        st = setup(self.d)
        (self.d / "campaign_clips" / "alofoke" / "r1" / "c0.mp4").unlink()
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual((self.q(st)["status"], self.q(st)["auto_hold"]), ("skipped", "video file is missing"))

    def test_other_settings_forms_keep_autopost(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True, "tiktok_mode": "drafts"})
        st.pub.save_settings({"timezone": "America/New_York"})
        self.assertTrue(ap.settings()["enabled"])
        self.assertEqual(ap.settings()["tiktok_mode"], "drafts")


if __name__ == "__main__":
    unittest.main()
