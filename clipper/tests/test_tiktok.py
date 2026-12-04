"""Free TikTok drafts with your own TikTok app: sign-in, tokens, inbox upload, status, and the posting loop."""
import hashlib
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import autopost, tiktok
from clipper.dashboard import Jobs, Store, make_handler

NOW = datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)
ENV = {"TIKTOK_CLIENT_KEY": "awclientkey123", "TIKTOK_CLIENT_SECRET": "secret-secret-secret", "UPLOAD_POST_API_KEY": ""}


class FakeTT(BaseHTTPRequestHandler):
    calls: list = []
    status = {"status": "SEND_TO_USER_INBOX"}
    init_error = None
    refresh_n = 0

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
        FakeTT.calls.append(("GET", self.path, self.headers.get("Authorization"), b""))
        self._send(200, {"data": {"user": {"open_id": "o1", "display_name": "Colmado Clips"}}, "error": {"code": "ok"}})

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeTT.calls.append(("PUT", self.path, self.headers.get("Content-Range"), body))
        self.send_response(201)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeTT.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.path == "/v2/oauth/token/":
            f = urllib.parse.parse_qs(body.decode())
            if f["grant_type"][0] == "authorization_code":
                if f.get("code_verifier", [""])[0] == "" or f["code"][0] != "good-code":
                    return self._send(400, {"error": "invalid_grant", "error_description": "bad code"})
                return self._send(200, {"access_token": "at1", "refresh_token": "rt1", "expires_in": 7200,
                                        "refresh_expires_in": 15552000, "open_id": "o1", "scope": "user.info.basic,video.upload"})
            FakeTT.refresh_n += 1
            return self._send(200, {"access_token": f"at-r{FakeTT.refresh_n}", "refresh_token": f"rt-r{FakeTT.refresh_n}",
                                    "expires_in": 7200, "refresh_expires_in": 15552000, "open_id": "o1", "scope": "video.upload"})
        if self.path == "/v2/post/publish/inbox/video/init/":
            if FakeTT.init_error:
                return self._send(403, {"error": {"code": FakeTT.init_error, "message": "x"}})
            port = self.server.server_address[1]
            return self._send(200, {"data": {"publish_id": "v_inbox_1", "upload_url": f"http://127.0.0.1:{port}/upload/abc?sig=1"},
                                    "error": {"code": "ok"}})
        if self.path == "/v2/post/publish/status/fetch/":
            return self._send(200, {"data": FakeTT.status, "error": {"code": "ok"}})
        if self.path == "/v2/oauth/revoke/":
            return self._send(200, {})
        self._send(404, {"error": {"code": "not_found"}})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTT)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.api = f"http://127.0.0.1:{cls.srv.server_address[1]}/v2"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        FakeTT.calls, FakeTT.init_error, FakeTT.status = [], None, {"status": "SEND_TO_USER_INBOX"}
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.env = mock.patch.dict(os.environ, {**ENV, "CLIPPER_TIKTOK_API": self.api})
        self.env.start()
        self.tt = tiktok.TikTok(self.d)

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def connect(self, pid="p1"):
        url = self.tt.start(pid, "127.0.0.1:8770")
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        return self.tt.finish(state, "good-code")


class SignIn(Base):
    def test_sign_in_link_uses_pkce_and_local_redirect(self):
        url = self.tt.start("p1", "127.0.0.1:8770")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["redirect_uri"], ["http://127.0.0.1:8770/tiktok/callback/"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["scope"], ["user.info.basic,video.upload"])
        verifier = self.tt.pending[q["state"][0]]["verifier"]
        self.assertEqual(q["code_challenge"][0], hashlib.sha256(verifier.encode()).hexdigest())
        self.assertTrue(43 <= len(verifier) <= 128)
        with self.assertRaises(ValueError):
            self.tt.start("p1", "evil.example.com")

    def test_finish_saves_account_and_hides_tokens(self):
        pid, acc = self.connect()
        self.assertEqual((pid, acc["display_name"]), ("p1", "Colmado Clips"))
        token_call = next(c for c in FakeTT.calls if c[1] == "/v2/oauth/token/")
        self.assertIn(b"code_verifier=", token_call[3])
        self.assertIn(b"redirect_uri=http%3A%2F%2F127.0.0.1%3A8770%2Ftiktok%2Fcallback%2F", token_call[3])
        self.assertTrue(self.tt.connected("p1"))
        pub = json.dumps(self.tt.public())
        self.assertNotIn("at1", pub)
        self.assertNotIn("rt1", pub)
        self.assertIn("Colmado Clips", pub)

    def test_unknown_or_reused_state_refused(self):
        with self.assertRaises(ValueError):
            self.tt.finish("nope", "good-code")
        url = self.tt.start("p1", "localhost:8770")
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        self.tt.finish(state, "good-code")
        with self.assertRaises(ValueError):
            self.tt.finish(state, "good-code")

    def test_expired_token_refreshes_and_rotates(self):
        self.connect()
        acc = json.loads(self.tt.path.read_text())["accounts"]
        acc["p1"]["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        self.tt._save(acc)
        tok = self.tt.token("p1")
        self.assertTrue(tok.startswith("at-r"))
        saved = json.loads(self.tt.path.read_text())["accounts"]["p1"]
        self.assertTrue(saved["refresh_token"].startswith("rt-r"))
        self.assertEqual(self.tt.token("p1"), tok)  # fresh now: no second refresh

    def test_not_connected(self):
        with self.assertRaises(tiktok.TikTokAuth):
            self.tt.token("nobody")


class Drafts(Base):
    def test_upload_goes_to_inbox_in_one_chunk(self):
        self.connect()
        v = self.d / "clip.mp4"
        v.write_bytes(b"x" * 1234)
        self.assertEqual(self.tt.upload_draft("p1", v), "v_inbox_1")
        init = next(c for c in FakeTT.calls if c[1] == "/v2/post/publish/inbox/video/init/")
        self.assertEqual(init[2], "Bearer at1")
        self.assertEqual(json.loads(init[3])["source_info"],
                         {"source": "FILE_UPLOAD", "video_size": 1234, "chunk_size": 1234, "total_chunk_count": 1})
        put = next(c for c in FakeTT.calls if c[0] == "PUT")
        self.assertEqual((put[1], put[2], len(put[3])), ("/upload/abc?sig=1", "bytes 0-1233/1234", 1234))

    def test_full_inbox_is_busy_not_failure(self):
        self.connect()
        v = self.d / "clip.mp4"
        v.write_bytes(b"x")
        FakeTT.init_error = "spam_risk_too_many_pending_share"
        with self.assertRaises(tiktok.TikTokBusy):
            self.tt.upload_draft("p1", v)
        FakeTT.init_error = "access_token_invalid"
        with self.assertRaises(tiktok.TikTokAuth):
            self.tt.upload_draft("p1", v)

    def test_status_values(self):
        self.connect()
        self.assertEqual(self.tt.status("p1", "v")["state"], "inbox")
        FakeTT.status = {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7311]}
        self.assertEqual(self.tt.status("p1", "v", "@colmadoclips")["url"], "https://www.tiktok.com/@colmadoclips/video/7311")
        FakeTT.status = {"status": "FAILED", "fail_reason": "duration_check_failed"}
        self.assertIn("too long", self.tt.status("p1", "v")["error"])
        FakeTT.status = {"status": "PROCESSING_UPLOAD"}
        self.assertEqual(self.tt.status("p1", "v")["state"], "pending")


# ---------------------------------------------------------------- the posting loop with TikTok drafts
class FakeTikTok:
    def __init__(self):
        self.sent, self.states, self.busy, self.links = [], {}, False, {"p"}

    def configured(self):
        return True

    def connected(self, pid):
        return pid in self.links

    def upload_draft(self, pid, video):
        if self.busy:
            raise tiktok.TikTokBusy("this TikTok account already has 5 drafts waiting")
        self.sent.append((pid, video.name))
        return f"v{len(self.sent)}"

    def status(self, pid, publish_id, handle=""):
        return self.states.get(publish_id, {"state": "inbox", "url": None, "error": None})


def setup(d: Path, n=1):
    run = d / "campaign_clips" / "alofoke" / "r1"
    run.mkdir(parents=True)
    clips = [{"id": f"c{i}", "file": f"c{i}.mp4", "hook": f"hook {i}", "status": "approved"} for i in range(n)]
    for c in clips:
        (run / c["file"]).write_bytes(b"V")
    (run / "clips.json").write_text(json.dumps({"created_at": "2026-11-23T00:00:00+00:00", "clips": clips}))
    (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "alofoke", "language": "es", "rights": "confirmed",
                                                                 "platforms": ["tiktok", "instagram_reels"]}]}))
    profiles = [{"id": "p", "platform": "tiktok", "handle": "@colmadoclips", "language": "es", "niches": [], "campaigns": [],
                 "status": "active", "started_at": "2026-11-01T00:00:00+00:00"}]
    (d / "profiles.json").write_text(json.dumps({"profiles": profiles}))
    items = [{"id": f"q{i}", "campaign": "alofoke", "run": "r1", "clip_id": f"c{i}", "profile_id": "p", "platform": "tiktok",
              "handle": "@colmadoclips", "caption": f"caption {i}", "status": "planned",
              "scheduled_at": (NOW - timedelta(minutes=10 - i)).isoformat()} for i in range(n)]
    (d / "publish_queue.json").write_text(json.dumps({"items": items}))
    return Store(d)


class Loop(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.env = mock.patch.dict(os.environ, {"UPLOAD_POST_API_KEY": ""})
        self.env.start()
        self.ft = FakeTikTok()

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def poster(self, st):
        def no_upload_post(key):
            raise AssertionError("Upload-Post shouldn't be used for a connected TikTok profile")
        return autopost.AutoPoster(st, log=lambda *_: None, client_factory=no_upload_post, tiktok=self.ft)

    def test_free_tiktok_only_can_switch_on(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        self.assertTrue(ap.settings()["enabled"])
        self.assertEqual(ap.summary()["linked_profiles"], 1)

    def test_draft_flow_inbox_then_posted(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual(self.ft.sent, [("p", "c0.mp4")])
        self.assertEqual((st.pub.get("q0")["status"], st.pub.get("q0")["via"]), ("posting", "tiktok"))
        ap.tick(NOW)
        q = st.pub.get("q0")
        self.assertEqual(q["status"], "inbox")
        self.assertIn("paste the caption", q["note"])
        self.assertEqual(ap.summary()["inbox"], 1)
        # checked again only after 10 minutes
        self.ft.states["v1"] = {"state": "done", "url": "https://www.tiktok.com/@colmadoclips/video/5", "error": None}
        ap.tick(NOW + timedelta(minutes=2))
        self.assertEqual(st.pub.get("q0")["status"], "inbox")
        ap.tick(NOW + timedelta(minutes=12))
        q = st.pub.get("q0")
        self.assertEqual((q["status"], q["post_url"]), ("posted", "https://www.tiktok.com/@colmadoclips/video/5"))
        self.assertEqual(st.posts()[0]["post_url"], "https://www.tiktok.com/@colmadoclips/video/5")

    def test_link_arrives_after_posting(self):
        """TikTok reports the draft posted before it gives the post's id: keep asking, then fill the link in."""
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        ap.tick(NOW)  # inbox
        self.ft.states["v1"] = {"state": "done", "url": None, "error": None}
        ap.tick(NOW + timedelta(minutes=12))
        self.assertEqual((st.pub.get("q0")["status"], st.pub.get("q0")["post_url"]), ("posted", ""))
        self.assertEqual(st.posts()[0]["post_url"], "")
        url = "https://www.tiktok.com/@colmadoclips/video/77"
        self.ft.states["v1"] = {"state": "done", "url": url, "error": None}
        with mock.patch.object(autopost.AutoPoster, "_read_views"):
            ap.tick(NOW + timedelta(minutes=20))  # asked again: within 30 minutes of the last check, so not yet
            self.assertEqual(st.pub.get("q0")["post_url"], "")
            ap.tick(NOW + timedelta(minutes=50))
        self.assertEqual(st.pub.get("q0")["post_url"], url)
        self.assertEqual(st.posts()[0]["post_url"], url)
        self.assertEqual(st.clip("alofoke", "r1", "c0")["posted_to"][0]["url"], url)

    def test_pasting_a_missing_link(self):
        st = setup(self.d)
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        ap.tick(NOW)
        self.ft.states["v1"] = {"state": "done", "url": None, "error": None}
        ap.tick(NOW + timedelta(minutes=12))
        with self.assertRaises(ValueError):
            st.update_post(0, "c0", {"post_url": "not a link"})
        st.update_post(0, "c0", {"post_url": "https://www.tiktok.com/@colmadoclips/video/88"})
        self.assertEqual(st.posts()[0]["post_url"], "https://www.tiktok.com/@colmadoclips/video/88")
        self.assertEqual(st.pub.get("q0")["post_url"], "https://www.tiktok.com/@colmadoclips/video/88")
        with self.assertRaises(ValueError):
            st.update_post(0, "c0", {"post_url": "https://www.tiktok.com/@colmadoclips/video/99"})  # already has one

    def test_send_now_jumps_the_queue(self):
        st = setup(self.d, n=3)
        items = st.pub.queue()
        for q in items:  # all in the future
            st.pub.update(q["id"], scheduled_at=(NOW + timedelta(hours=5)).isoformat())
        ap = self.poster(st)
        with self.assertRaises(ValueError):
            ap.send_now("q2", NOW)  # auto-posting is off
        ap.save({"enabled": True})
        with mock.patch.object(autopost.threading, "Thread"):
            ap.send_now("q2", NOW)
        st.pub.update("q0", scheduled_at=(NOW - timedelta(minutes=30)).isoformat())  # an older due one too
        ap.tick(NOW + timedelta(seconds=5))
        self.assertEqual(self.ft.sent, [("p", "c2.mp4")])  # Send now went first
        with self.assertRaises(ValueError):
            ap.send_now("q2", NOW)  # not planned any more

    def test_send_now_explains_a_block(self):
        st = setup(self.d)
        self.ft.links = set()
        ap = self.poster(st)
        self.ft.links = {"p"}
        ap.save({"enabled": True})
        self.ft.links = set()
        with self.assertRaises(ValueError) as e:
            ap.send_now("q0", NOW)
        self.assertIn("TikTok isn't connected", str(e.exception))

    def test_full_inbox_waits_without_counting_as_failure(self):
        st = setup(self.d, n=4)
        ap = self.poster(st)
        ap.save({"enabled": True})
        self.ft.busy = True
        for _ in range(4):
            ap.tick(NOW)
        self.assertTrue(ap.settings()["enabled"])
        self.assertEqual(st.pub.get("q0")["status"], "planned")
        self.assertIn("5 drafts", st.pub.get("q0")["auto_hold"])
        self.ft.busy = False
        ap.tick(NOW)
        self.assertEqual(self.ft.sent, [("p", "c0.mp4")])

    def test_unconnected_profile_held(self):
        st = setup(self.d)
        self.ft.links = set()
        ap = self.poster(st)
        ap.save({"enabled": True})
        ap.tick(NOW)
        self.assertEqual(self.ft.sent, [])
        self.assertIn("TikTok isn't connected", st.pub.get("q0")["auto_hold"])


class Dashboard(Base):
    def test_callback_and_mark_draft_posted(self):
        st = setup(self.d)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st, Jobs(self.d), tiktok=self.tt))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + "/tiktok/callback/?state=nope&code=x")
            self.assertIn(b"expired", e.exception.read())

            def post(path, body):
                r = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                           headers={"Content-Type": "application/json", "X-Clipper": "1"})
                return json.load(urllib.request.urlopen(r))
            url = post("/api/tiktok/connect", {"profile_id": "p"})["url"]
            self.assertIn(f"redirect_uri=http%3A%2F%2F127.0.0.1%3A{srv.server_address[1]}%2Ftiktok%2Fcallback%2F", url)
            state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
            page = urllib.request.urlopen(base + f"/tiktok/callback/?state={state}&code=good-code").read()
            self.assertIn(b"TikTok connected", page)
            s = json.load(urllib.request.urlopen(base + "/api/state"))
            self.assertEqual(s["tiktok"]["accounts"]["p"]["name"], "Colmado Clips")
            self.assertNotIn("at1", json.dumps(s))
            # a draft you finished in the app: link optional
            st.pub.update("q0", status="inbox")
            post("/api/queue/posted", {"id": "q0", "url": ""})
            self.assertEqual(st.pub.get("q0")["status"], "posted")
            self.assertEqual(st.clip("alofoke", "r1", "c0")["status"], "posted")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
