"""Content types, campaign form validation, keyword scoring, and the director's free picks."""
import json
import unittest
from unittest import mock

import numpy as np

from clipper import campaigns, director, genres
from clipper.__main__ import loud_moments
from clipper.moments import build_candidates
from tests.test_clipper import TRANSCRIPT

FORM = {"name": "Pop the Balloon clips", "kind": "content", "content_type": "dating", "niche": "dating",
        "platforms": ["tiktok", "instagram_reels", "nope"], "min_seconds": "20", "max_seconds": "75", "layout": "crop",
        "extra_hashtags": "poptheballoon #dating, fyp", "keywords": "Red flag, pop ,", "cpm_usd": "5",
        "source_links": "https://www.youtube.com/watch?v=a\nhttps://www.youtube.com/watch?v=b"}


class CampaignForm(unittest.TestCase):
    def test_content_project_is_cleaned(self):
        c = campaigns.clean(FORM, [])
        self.assertEqual(c["id"], "pop-the-balloon-clips")
        self.assertEqual(c["platforms"], ["tiktok", "instagram_reels"])
        self.assertEqual(c["extra_hashtags"], ["#poptheballoon", "#dating", "#fyp"])
        self.assertEqual(c["keywords"], ["red flag", "pop"])
        self.assertEqual((c["cpm_usd"], c["fee_pct"], c["marketplace"]), (0, 0, "Own content"))  # no pay on own content
        self.assertEqual(len(c["source_links"]), 2)

    def test_ids_unique_and_unknown_keys_kept_on_edit(self):
        first = campaigns.clean(FORM, [])
        second = campaigns.clean(FORM, [first])
        self.assertEqual(second["id"], "pop-the-balloon-clips-2")
        old = {**first, "platform_cpm": {"tiktok": 1}, "custom": 7}
        edited = campaigns.clean({**FORM, "kind": "campaign", "original_id": first["id"], "name": "Renamed", "cpm_usd": "1.5"}, [old])
        self.assertEqual((edited["id"], edited["name"], edited["cpm_usd"], edited["custom"]), (first["id"], "Renamed", 1.5, 7))

    def test_validation_messages(self):
        for bad, msg in [({"name": ""}, "name"), ({"platforms": []}, "platform"), ({"min_seconds": "60", "max_seconds": "62"}, "8 seconds"),
                         ({"live_url": "youtube.com/x"}, "https"), ({"layout": "zoom"}, "Layout"), ({"content_type": "opera"}, "content type")]:
            with self.assertRaisesRegex(ValueError, msg):
                campaigns.clean({**FORM, **bad}, [])


class ContentTypes(unittest.TestCase):
    def test_resolve_uses_preset_then_own(self):
        label, guidance, kw = genres.resolve({"content_type": "dating", "keywords": ["arlette"]})
        self.assertEqual(label, "Dating show / social experiment")
        self.assertIn("rejection", guidance)
        self.assertEqual(kw[0], "arlette")
        self.assertIn("red flag", kw)
        g = genres.resolve({"content_type": "dating", "clip_guidance": "only matches"})[1]
        self.assertTrue(g.startswith("Brutal") and g.endswith("(these win): only matches"))
        ai = {"content_type": "dating", "ai_profile": {"guidance": "Arlette's pop moments", "keywords": ["arlette"], "names": "Arlette, BM"}}
        self.assertTrue(genres.resolve(ai)[1].startswith("Arlette's pop moments"))
        self.assertEqual(genres.transcribe_prompt({**ai, "transcribe_prompt": "Pop the Balloon"}), "Pop the Balloon, Arlette, BM")
        self.assertEqual(genres.resolve({}), ("", "", []))

    def test_keywords_raise_matching_windows(self):
        env = np.zeros(90, np.float32)
        plain = {round(c.start, 1): c.score for c in build_candidates(TRANSCRIPT, env, 0.5, 42, min_len=12, max_len=30)}
        words = " ".join(w["w"] for s in TRANSCRIPT["segments"] for w in s["words"]).lower().split()
        boosted = build_candidates(TRANSCRIPT, env, 0.5, 42, min_len=12, max_len=30, keywords=[words[3]])
        self.assertTrue(any(c.score > plain[round(c.start, 1)] for c in boosted))

    def test_loud_moments_are_spread_out(self):
        env = np.zeros(400, np.float32)
        env[[20, 22, 100, 300]] = [5, 6, 4, 8]  # hop 0.5 -> 10 s, 11 s, 50 s, 150 s
        self.assertEqual(loud_moments(env, 0.5), [11.0, 50.0, 150.0])
        self.assertEqual(loud_moments(env, 0.5, skip_before=60), [150.0])


class DirectorFreePick(unittest.TestCase):
    def test_free_pick_and_guidance_in_prompt(self):
        seen = {}
        reply = json.dumps({"picks": [{"id": -1, "start": 0.0, "end": 20.0, "score": 90, "hook": "pop", "caption": "c", "why": "w"},
                                      {"id": -1, "start": 0.0, "end": 2.0, "score": 90, "hook": "too short"}]})

        def fake(prompt, max_tokens=8000):
            seen["prompt"] = prompt
            return reply
        with mock.patch.object(director, "_ask", fake):
            out = director.direct(TRANSCRIPT, [], 2, "", 12, 30, guidance="balloon pops", content_type="Dating show", loud=[12.0])
        self.assertIn("balloon pops", seen["prompt"])
        self.assertIn("Dating show", seen["prompt"])
        self.assertIn("12", seen["prompt"].split("Loudest audio moments")[1][:120])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].category, "ai_pick")
        self.assertIn("outside the shortlist", out[0].reason)
        self.assertGreaterEqual(out[0].duration, 11)


if __name__ == "__main__":
    unittest.main()
