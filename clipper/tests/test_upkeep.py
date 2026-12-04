"""Housekeeping: clip retention, automatic views, cookie expiry, and jobs that survive a restart."""
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from clipper import campaigns, upkeep
from clipper.dashboard import Jobs, Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def days_ago(n):
    return (NOW - timedelta(days=n)).isoformat(timespec="seconds")


class Retention(unittest.TestCase):
    def test_only_stale_unposted_and_rejected_clips_go(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            run = d / "campaign_clips" / "c" / "r1"
            (run / ".src").mkdir(parents=True)
            clips = [("rej_old", "rejected", 3), ("rej_new", "rejected", 0.5), ("old", "needs_review", 20), ("fresh", "approved", 2),
                     ("posted", "posted", 40), ("queued", "approved", 40)]
            for cid, _, _ in clips:
                (run / f"{cid}.mp4").write_bytes(b"x" * 100)
                (run / f"{cid}.jpg").write_bytes(b"x")
                (run / ".src" / f"{cid}.mp4").write_bytes(b"x")
            (run / "clips.json").write_text(json.dumps({"created_at": days_ago(40), "clips": [
                {"id": cid, "file": f"{cid}.mp4", "thumbnail": f"{cid}.jpg", "status": st, "updated_at": days_ago(age)} for cid, st, age in clips]}))
            st = Store(d)
            (d / "publish_queue.json").write_text(json.dumps({"items": [{"id": "q", "campaign": "c", "run": "r1", "clip_id": "queued", "status": "planned"}]}))
            out = upkeep.prune_clips(st, {"delete_rejected_days": 1, "delete_unposted_days": 14}, log=lambda *_: None, now=NOW)
            self.assertEqual(out["deleted"], 2)
            left = [c["id"] for c in st.runs()[0]["clips"]]
            self.assertEqual(left, ["rej_new", "fresh", "posted", "queued"])
            self.assertFalse((run / "rej_old.mp4").exists() or (run / ".src" / "old.mp4").exists())
            self.assertTrue((run / "posted.mp4").exists() and (run / "queued.mp4").exists())
            self.assertEqual(upkeep.prune_clips(st, {"delete_rejected_days": 0, "delete_unposted_days": 0}, now=NOW), {"deleted": 0})


class Views(unittest.TestCase):
    def test_views_update_and_never_go_down(self):
        with tempfile.TemporaryDirectory() as td:
            st = Store(Path(td))
            a = st.add_post("c", "x", "tiktok", "https://t/1")
            st.add_post("c", "y", "tiktok", "https://t/2")
            st.update_post(1, "y", {"views": "900"})
            st.add_post("c", "z", "instagram_reels", "https://i/3")
            counts = {"https://t/1": 1234, "https://t/2": 500, "https://i/3": None}
            out = upkeep.refresh_views(st, log=lambda *_: None, fetch=counts.get)
            self.assertEqual((out["checked"], out["updated"], out["no_count"]), (3, 1, 1))
            rows = st.posts()
            self.assertEqual([r["views"] for r in rows], ["1234", "900", ""])
            self.assertTrue(rows[0]["views_checked_at"])


class Cookies(unittest.TestCase):
    def test_expiry_and_wrong_name(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            soon = int(time.time()) + 3 * 86400
            (d / "youtube_cookies.txt").write_text(f"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t{soon}\tLOGIN_INFO\tsecret\n"
                                                   f".youtube.com\tTRUE\t/\tTRUE\t{soon + 9999999}\tPREF\tx\n")
            (d / "twitch_cookies.txt.txt").write_text("x")
            s = upkeep.cookie_status(d)
            self.assertTrue(s["youtube"]["signed_in"] and 2.5 < s["youtube"]["days_left"] < 3.1 and not s["youtube"]["expired"])
            self.assertEqual(s["twitch"], {"present": False, "misnamed": "twitch_cookies.txt.txt"})


class JobsSurviveRestart(unittest.TestCase):
    def test_make_jobs_are_restored(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            with mock.patch.object(Jobs, "_worker"):
                j1 = Jobs(d)
                j1.submit({"campaign": "c", "url": "https://example.com/v", "clips": 3, "from_ui": True})
                self.assertEqual(len(json.loads((d / "jobs_pending.json").read_text())["jobs"]), 1)
                j2 = Jobs(d)  # "restart"
                self.assertEqual([(j["campaign"], j["status"]) for j in j2.items.values()], [("c", "queued")])
                next(iter(j2.items.values()))["status"] = "done"
                j2._persist()
                self.assertEqual(Jobs(d).items, {})


class Rights(unittest.TestCase):
    def test_rights_default_unconfirmed(self):
        base = {"name": "X", "platforms": ["tiktok"], "min_seconds": 15, "max_seconds": 60}
        self.assertEqual(campaigns.clean(base, [])["rights"], "unconfirmed")
        self.assertEqual(campaigns.clean({**base, "rights": "confirmed", "rights_note": "joined"}, [])["rights_note"], "joined")
        with self.assertRaises(ValueError):
            campaigns.clean({**base, "rights": "sure"}, [])


if __name__ == "__main__":
    unittest.main()
