"""Profiles, recommendations, cadence and the publishing queue."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from clipper import publishing as pub
from clipper.dashboard import Jobs, Store, make_handler

AT = datetime(2026, 11, 24, 2, 0, tzinfo=timezone.utc)  # 9:00 pm Nov 23 in New York
CAMP = {"id": "alofoke-3", "niche": "reality", "language": "es", "cpm_usd": 0, "fee_pct": 0,
        "platforms": ["tiktok", "instagram_reels", "facebook_reels", "x"], "rules": "NOT YouTube"}
CLIP = {"id": "c1", "run": "r1", "duration": 74, "language": "es", "aired_at": "2026-11-24T01:30:00+00:00"}


def prof(pid, platform, niches=("reality",), lang="es", **kw):
    return {"id": pid, "platform": platform, "handle": "@" + pid, "niches": list(niches), "language": lang,
            "campaigns": [], "status": "active", "started_at": "2026-11-01T00:00:00+00:00",
            "daily_cap": None, "min_gap_minutes": None, **kw}


def opts(rec, platform):
    return next(p for p in rec["platforms"] if p["platform"] == platform)


class Recommend(unittest.TestCase):
    def test_campaign_blocks_youtube_and_explains_why(self):
        rec = pub.recommend(CLIP, CAMP, [prof("yt", "youtube_shorts")], {}, [], [], AT)
        yt = opts(rec, "youtube_shorts")
        self.assertFalse(yt["allowed"])
        self.assertIn("exclusive", yt["reason"])

    def test_niche_and_language_pick_the_right_profile(self):
        profiles = [prof("gaming", "tiktok", niches=["gaming"], lang="en"), prof("reality", "tiktok"),
                    prof("rd2", "tiktok", niches=[], lang="es")]
        tt = opts(pub.recommend(CLIP, CAMP, profiles, {}, [], [], AT), "tiktok")
        self.assertEqual(tt["options"][0]["profile_id"], "reality")
        self.assertTrue(tt["options"][0]["selected"])
        self.assertEqual([o["profile_id"] for o in tt["options"] if o["recommended"]], ["reality"])
        gaming = next(o for o in tt["options"] if o["profile_id"] == "gaming")
        self.assertFalse(gaming["lang_ok"])

    def test_one_profile_per_platform(self):
        queue = [{"id": "q", "campaign": "alofoke-3", "run": "r1", "clip_id": "c1", "profile_id": "a",
                  "platform": "tiktok", "status": "planned", "scheduled_at": "2026-11-24T03:00:00+00:00"}]
        tt = opts(pub.recommend(CLIP, CAMP, [prof("a", "tiktok"), prof("b", "tiktok")], {}, queue, [], AT), "tiktok")
        b = next(o for o in tt["options"] if o["profile_id"] == "b")
        self.assertIn("Already going to @a", b["blocked"])
        self.assertFalse(any(o["selected"] for o in tt["options"]))

    def test_established_profile_beats_warming_one(self):
        tt = opts(pub.recommend(CLIP, CAMP, [prof("new", "tiktok", status="warming", started_at="2026-11-23T00:00:00+00:00"),
                                             prof("old", "tiktok")], {}, [], [], AT), "tiktok")
        self.assertEqual([o["profile_id"] for o in tt["options"] if o["recommended"]], ["old"])

    def test_short_clip_warns_on_tiktok_rewards(self):
        tt = opts(pub.recommend({**CLIP, "duration": 45}, CAMP, [prof("a", "tiktok")], {}, [], [], AT), "tiktok")
        self.assertTrue(any("Creator Rewards" in w for w in tt["options"][0]["warnings"]))

    def test_paused_and_campaign_limited_profiles_blocked(self):
        tt = opts(pub.recommend(CLIP, CAMP, [prof("p", "tiktok", status="paused"),
                                             prof("o", "tiktok", campaigns=["other"])], {}, [], [], AT), "tiktok")
        self.assertTrue(all(o["blocked"] for o in tt["options"]))

    def test_stale_live_clip_flagged(self):
        rec = pub.recommend({**CLIP, "aired_at": "2026-11-23T00:00:00+00:00"}, CAMP, [], {}, [], [], AT)
        self.assertEqual(rec["notes"][0]["tone"], "warn")

    def test_profile_average_used_after_enough_posts(self):
        posts = [{"profile_id": "a", "views": "1000", "posted_at": "2026-11-10T12:00:00+00:00"}] * 5
        camp = {**CAMP, "cpm_usd": 2.0, "fee_pct": 10}
        a = opts(pub.recommend(CLIP, camp, [prof("a", "tiktok")], {}, [], posts, AT), "tiktok")["options"][0]
        self.assertEqual(a["expected_views"], 1000)
        self.assertEqual(a["estimate_usd"], 1.8)


class Cadence(unittest.TestCase):
    def times(self, *iso):
        return [pub.parse_time(t) for t in iso]

    def test_gap_pushes_next_slot(self):
        p = prof("a", "tiktok")
        t = pub.next_slot(p, pub.merged_settings({}), self.times("2026-11-24T02:00:00+00:00"), AT)
        self.assertEqual(t, AT + timedelta(minutes=90))

    def test_daily_cap_moves_to_next_morning(self):
        p = prof("a", "tiktok", daily_cap=2)
        busy = self.times("2026-11-23T15:00:00+00:00", "2026-11-23T18:00:00+00:00")
        t = pub.next_slot(p, pub.merged_settings({}), busy, AT)
        self.assertEqual(t, datetime(2026, 11, 24, 13, 0, tzinfo=timezone.utc))  # 8:00 am New York

    def test_warming_profile_capped_at_one(self):
        p = prof("a", "tiktok", status="warming", started_at="2026-11-20T00:00:00+00:00")
        s = pub.merged_settings({})
        self.assertEqual(pub.cap_and_gap(p, s, AT)[0], 1)
        self.assertEqual(pub.effective_status(p, s, AT), ("warming", 5))
        self.assertEqual(pub.effective_status(p, s, AT + timedelta(days=20))[0], "active")

    def test_settings_validation(self):
        with self.assertRaises(ValueError):
            pub.clean_settings({"posting_start_hour": 20, "posting_end_hour": 10})
        with self.assertRaises(ValueError):
            pub.clean_settings({"daily_cap": {"tiktok": "lots"}})
        self.assertEqual(pub.clean_settings({"daily_cap": {"tiktok": "6"}})["daily_cap"]["tiktok"], 6)


class SlotRecheck(unittest.TestCase):
    def test_same_slot_requested_twice_is_spread_out(self):
        import threading as th
        from clipper.dashboard import atomic_write
        with tempfile.TemporaryDirectory() as tmp:
            st = pub.PublishStore(Path(tmp), th.Lock(), atomic_write)
            p = st.save_profile({"platform": "tiktok", "handle": "@a", "niches": "reality"})
            want = (pub.now_utc() + timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
            a = st.add({"id": "x1", "run": "r"}, CAMP, [{"profile_id": p["id"], "scheduled_at": pub.iso(want)}])[0]
            b = st.add({"id": "x2", "run": "r"}, CAMP, [{"profile_id": p["id"], "scheduled_at": pub.iso(want)}])[0]
            self.assertEqual(a["scheduled_at"], pub.iso(want))
            self.assertGreaterEqual(pub.parse_time(b["scheduled_at"]) - want, timedelta(minutes=90))


class QueueAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": [CAMP]}))
        run = d / "campaign_clips" / "alofoke-3" / "r1"
        run.mkdir(parents=True)
        (run / "clips.json").write_text(json.dumps({"campaign": "alofoke-3", "language": "es", "clips": [
            {"id": "c1", "file": "01.mp4", "status": "needs_review", "duration": 74, "post_caption": "Wow #LaCasaDeAlofoke3"},
            {"id": "c2", "file": "02.mp4", "status": "needs_review", "duration": 70}]}))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.data = d

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.tmp.cleanup()

    def req(self, path, body=None):
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", "X-Clipper": "1"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_full_flow(self):
        code, a = self.req("/api/profiles/save", {"platform": "tiktok", "handle": "alofoke.clips", "niches": "Reality, RD", "language": "es"})
        self.assertEqual(code, 200, a)
        self.assertEqual(a["handle"], "@alofoke.clips")
        self.assertEqual(a["niches"], ["reality", "rd"])
        _, b = self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@second", "niches": "reality", "extra_hashtags": "#rd #fyp"})
        self.assertEqual(self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@ALOFOKE.clips"})[0], 400)
        _, yt = self.req("/api/profiles/save", {"platform": "youtube_shorts", "handle": "My channel"})

        key = {"campaign": "alofoke-3", "run": "r1", "id": "c1"}
        code, recs = self.req("/api/publish/recommend", {"clips": [key]})
        tt = opts(recs["alofoke-3/r1/c1"], "tiktok")
        self.assertEqual(len(tt["options"]), 2)

        self.assertEqual(self.req("/api/queue/add", {**key, "picks": [{"profile_id": yt["id"]}]})[0], 400)  # YouTube blocked
        self.assertEqual(self.req("/api/queue/add", {**key, "picks": [{"profile_id": a["id"]}, {"profile_id": b["id"]}]})[0], 400)
        code, added = self.req("/api/queue/add", {**key, "picks": [{"profile_id": a["id"], "scheduled_at": "2026-11-24T03:00:00Z"}]})
        self.assertEqual(code, 200, added)
        q = added["added"][0]
        self.assertEqual(self.req("/api/queue/add", {**key, "picks": [{"profile_id": b["id"]}]})[0], 400)  # same platform

        state = self.req("/api/state")[1]
        self.assertEqual(state["runs"][0]["clips"][0]["status"], "approved")  # queuing approves
        self.assertEqual(self.req("/api/profiles/delete", {"id": a["id"]})[0], 400)  # planned posts use it

        self.assertEqual(self.req("/api/queue/posted", {"id": q["id"], "url": "nope"})[0], 400)
        code, row = self.req("/api/queue/posted", {"id": q["id"], "url": "https://www.tiktok.com/@alofoke.clips/video/1"})
        self.assertEqual(code, 200, row)
        self.assertEqual(row["profile_id"], a["id"])
        state = self.req("/api/state")[1]
        self.assertEqual(state["queue"][0]["status"], "posted")
        self.assertEqual(state["posts"][0]["profile_id"], a["id"])
        self.assertEqual(state["runs"][0]["clips"][0]["posted_to"][0]["handle"], "@alofoke.clips")

        # second profile's extra hashtags are appended, rejecting the clip skips planned items
        key2 = {**key, "id": "c2"}
        _, added = self.req("/api/queue/add", {**key2, "picks": [{"profile_id": b["id"]}]})
        self.assertTrue(added["added"][0]["caption"].endswith("#rd #fyp"))
        self.req("/api/clip/status", {**key2, "status": "rejected"})
        state = self.req("/api/state")[1]
        self.assertEqual(next(x for x in state["queue"] if x["clip_id"] == "c2")["status"], "skipped")

    def test_settings_and_targeting(self):
        code, s = self.req("/api/settings", {"min_gap_minutes": 120, "daily_cap": {"x": 8}})
        self.assertEqual((code, s["min_gap_minutes"], s["daily_cap"]["x"], s["daily_cap"]["tiktok"]), (200, 120, 8, 4))
        self.assertEqual(self.req("/api/settings", {"posting_end_hour": 99})[0], 400)
        self.assertEqual(self.req("/api/settings", {"reset": True})[1]["min_gap_minutes"], 90)
        code, c = self.req("/api/campaign/targeting", {"id": "alofoke-3", "niche": "Reality TV", "platform_cpm": {"tiktok": "0.5", "x": ""}})
        self.assertEqual((code, c["niche"], c["platform_cpm"]), (200, "reality-tv", {"tiktok": 0.5}))
        self.req("/api/campaign/targeting", {"id": "alofoke-3", "niche": "reality", "platform_cpm": {}})


class ApproveQueues(unittest.TestCase):
    """Approving a clip in Review & post queues it for its recommended profile."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": [CAMP]}))
        run = d / "campaign_clips" / "alofoke-3" / "r1"
        run.mkdir(parents=True)
        fresh = pub.iso(pub.now_utc() - timedelta(hours=1))
        old = pub.iso(pub.now_utc() - timedelta(days=3))
        (run / "clips.json").write_text(json.dumps({"campaign": "alofoke-3", "language": "es", "clips": [
            {"id": "c1", "file": "01.mp4", "status": "needs_review", "duration": 74, "aired_at": fresh, "post_caption": "Wow"},
            {"id": "c2", "file": "02.mp4", "status": "needs_review", "duration": 70, "aired_at": old},
            {"id": "c3", "file": "03.mp4", "status": "needs_review", "duration": 70}]}))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.tmp.cleanup()

    req = QueueAPI.req

    def queue(self, cid):
        return [q for q in self.req("/api/state")[1]["queue"] if q["clip_id"] == cid]

    def test_approve_queues_unapprove_removes(self):
        _, p = self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@colmadoclips", "niches": "reality"})
        key = {"campaign": "alofoke-3", "run": "r1", "id": "c1"}
        code, r = self.req("/api/clip/status", {**key, "status": "approved"})
        self.assertEqual(code, 200, r)
        self.assertEqual([q["handle"] for q in r["auto_queue"]["added"]], ["@colmadoclips"])
        self.assertEqual([q["status"] for q in self.queue("c1")], ["planned"])
        # approving again doesn't queue twice; moving back to review takes it out of the queue
        self.req("/api/clip/status", {**key, "status": "needs_review"})
        self.assertEqual([q["status"] for q in self.queue("c1")], ["skipped"])
        code, r = self.req("/api/clip/status", {**key, "status": "approved"})
        self.assertEqual(len(r["auto_queue"]["added"]), 1)
        self.assertEqual(sorted(q["status"] for q in self.queue("c1")), ["planned", "skipped"])

    def test_stale_live_moment_is_not_queued(self):
        self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@colmadoclips", "niches": "reality"})
        code, r = self.req("/api/clip/status", {"campaign": "alofoke-3", "run": "r1", "id": "c2", "status": "approved"})
        self.assertEqual(code, 200, r)
        self.assertEqual(r["auto_queue"]["added"], [])
        self.assertIn("stale", r["auto_queue"]["why"])
        self.assertEqual(r["status"], "approved")
        self.assertEqual(self.queue("c2"), [])

    def test_setting_off(self):
        self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@colmadoclips", "niches": "reality"})
        code, s = self.req("/api/settings", {"queue_on_approve": False})
        self.assertEqual((code, s["queue_on_approve"]), (200, False))
        _, r = self.req("/api/clip/status", {"campaign": "alofoke-3", "run": "r1", "id": "c3", "status": "approved"})
        self.assertEqual(r["auto_queue"]["added"], [])
        self.assertEqual(self.queue("c3"), [])

    def test_no_profiles_says_why(self):
        _, r = self.req("/api/clip/status", {"campaign": "alofoke-3", "run": "r1", "id": "c3", "status": "approved"})
        self.assertEqual(r["auto_queue"]["added"], [])
        self.assertTrue(r["auto_queue"]["why"])


class Stories(unittest.TestCase):
    """Posted as a story instead: off the queue, clip counts as posted, no earnings row; undo restores it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "campaigns.json").write_text(json.dumps({"campaigns": [CAMP]}))
        run = d / "campaign_clips" / "alofoke-3" / "r1"
        run.mkdir(parents=True)
        (run / "clips.json").write_text(json.dumps({"campaign": "alofoke-3", "language": "es", "clips": [
            {"id": "c1", "file": "01.mp4", "status": "needs_review", "duration": 74}]}))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Store(d), Jobs(d)))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.tmp.cleanup()

    req = QueueAPI.req

    def test_story_and_undo(self):
        _, p = self.req("/api/profiles/save", {"platform": "tiktok", "handle": "@colmadoclips", "niches": "reality"})
        key = {"campaign": "alofoke-3", "run": "r1", "id": "c1"}
        _, added = self.req("/api/queue/add", {**key, "picks": [{"profile_id": p["id"]}]})
        qid = added["added"][0]["id"]
        code, q = self.req("/api/queue/story", {"id": qid})
        self.assertEqual((code, q["status"]), (200, "story"), q)
        state = self.req("/api/state")[1]
        clip = state["runs"][0]["clips"][0]
        self.assertEqual(clip["status"], "posted")
        self.assertTrue(clip["posted_to"][0]["story"])
        self.assertEqual(state["posts"], [])  # not tracked for views or earnings
        self.assertEqual(self.req("/api/queue/story", {"id": qid})[0], 400)  # already a story
        code, q = self.req("/api/queue/story", {"id": qid, "undo": True})
        self.assertEqual((code, q["status"]), (200, "planned"))
        clip = self.req("/api/state")[1]["runs"][0]["clips"][0]
        self.assertEqual((clip["status"], clip["posted_to"]), ("approved", []))


if __name__ == "__main__":
    unittest.main()
