"""Trend briefs: view scan, the AI's brief, and how moment picking uses it."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from clipper import director, trends

PROJECT = {"id": "alofoke-3", "name": "La Casa de Alofoke 3", "creator": "@alofokeradioshow",
           "content_type": "reality", "language": "es"}
REPLY = {"summary": "La pelea de Vitaly y La Insuperable domina.",
         "topics": [{"name": "Vitaly vs La Insuperable", "why": "pelea en vivo", "heat": 5},
                    {"name": "nominaciones", "why": "domingo", "heat": "9"}, {"why": "no name"}],
         "people": [{"name": "Vitaly", "aka": ["Vitalý", "el ruso"], "why": "la pelea"}, {"name": "La Insuperable", "aka": []}],
         "phrases": ["que lo que", "eso e mentira"], "upcoming": [{"what": "gala de eliminación", "when": "domingo"}],
         "working": ["Peleas de 60-75 s con el nombre en el título"], "rivals": ["@rivalclips", "@otherclips"],
         "sources": [{"title": "Listín", "url": "https://listindiario.com/x"}, {"title": "bad", "url": "javascript:x"}]}


def fake_fetch(target, limit):
    if target.startswith("ytsearchdate40:La Casa"):
        return [{"title": "Vitaly explota", "views": 900000, "channel": "A", "url": "u1", "seconds": 61},
                {"title": "Gala", "views": 1000, "channel": "B", "url": "u2", "seconds": 300}]
    if target.startswith("ytsearchdate40:@"):
        return [{"title": "Vitaly explota", "views": 900000, "channel": "A", "url": "u1", "seconds": 61}]  # duplicate
    if "rivalclips" in target:
        return [{"title": "La Insuperable llora", "views": 50000, "channel": "R", "url": "r1", "seconds": 70}]
    return []


class Brief(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def test_scan_ranks_by_views_and_reads_rivals(self):
        sc = trends.scan(PROJECT, ["@rivalclips"], fetch=fake_fetch)
        self.assertEqual([v["title"] for v in sc["top"]], ["Vitaly explota", "Gala"])  # duplicate dropped
        self.assertEqual(sc["rivals"]["@rivalclips"][0]["views"], 50000)

    def test_refresh_writes_a_clean_brief_with_web_search(self):
        trends.set_user(self.d, "alofoke-3", notes="La gala del domingo es lo grande", rivals=["@rivalclips", "bad handle!!"])
        sent = {}

        def ask(prompt, max_tokens, tools=None, timeout=90):
            sent.update(prompt=prompt, tools=tools)
            return "Here: " + json.dumps(REPLY), 3
        with mock.patch.object(director, "_ask_anthropic", side_effect=ask):
            d = trends.refresh(self.d, PROJECT, log=lambda *_: None, fetch=fake_fetch)
        self.assertEqual(sent["tools"][0]["type"], "web_search_20250305")
        self.assertIn("Vitaly explota · 900000", sent["prompt"])
        self.assertIn("La Insuperable llora", sent["prompt"])           # rival uploads
        self.assertIn("La gala del domingo", sent["prompt"])             # your notes
        b = d["brief"]
        self.assertEqual([t["heat"] for t in b["topics"]], [5, 5])       # "9" clamped, nameless dropped
        self.assertEqual(b["rivals_suggested"], ["@rivalclips", "@otherclips"])
        self.assertEqual([s["url"] for s in b["sources"]], ["https://listindiario.com/x"])
        self.assertEqual(d["rivals"], ["@rivalclips"])                 # invalid handle refused

    def test_broken_reply_is_fixed_by_the_fast_model_and_kept(self):
        broken = '{"summary": "x", "phrases": ["dijo "me gustan los hombres sin un peso" anoche"]}'
        calls = []

        def ask(prompt, max_tokens, tools=None, timeout=90, model=None):
            calls.append({"tools": tools, "model": model, "prompt": prompt})
            return (broken, 2) if tools else (json.dumps(REPLY), 0)
        with mock.patch.object(director, "_ask_anthropic", side_effect=ask):
            d = trends.refresh(self.d, PROJECT, log=lambda *_: None, fetch=fake_fetch)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[1]["tools"])                              # the fix doesn't search again
        self.assertEqual(calls[1]["model"], director.fast_model())
        self.assertIn(broken, calls[1]["prompt"])
        self.assertEqual(d["brief"]["summary"], REPLY["summary"])
        self.assertEqual((self.d / "trends" / "alofoke-3.bad-reply.txt").read_text(encoding="utf-8"), broken)

    def test_terms_context_and_matches(self):
        trends.save(self.d, "alofoke-3", {"brief": {**{k: v for k, v in REPLY.items() if k != "topics"},
                                                    "topics": [{"name": "Vitaly vs La Insuperable", "why": "x", "heat": 5}],
                                                    "updated_at": datetime.now(timezone.utc).isoformat()},
                                          "notes": "skip the old season"})
        t = trends.terms(self.d, "alofoke-3")
        for w in ("vitaly", "el ruso", "la insuperable", "que lo que"):
            self.assertIn(w, t)
        ctx = trends.context(self.d, "alofoke-3")
        self.assertTrue(ctx.startswith("The owner's notes (these win): skip the old season"))
        self.assertIn("heat 5/5", ctx)
        self.assertEqual(trends.matches("Y VITALÝ le dijo a La Insuperable", t), ["vitaly", "la insuperable"])

    def test_old_brief_is_ignored(self):
        trends.save(self.d, "p", {"brief": {"summary": "old", "updated_at": (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()}})
        self.assertEqual(trends.context(self.d, "p"), "")

    def test_moment_prompt_carries_the_brief(self):
        from clipper.moments import Candidate
        seen = {}

        def ask(prompt, max_tokens=8000):
            seen["p"] = prompt
            return '{"picks": []}'
        with mock.patch.object(director, "_ask", side_effect=ask):
            director.direct({"segments": []}, [Candidate(0, 20, "hola", [])], 1, "", 10, 60, trends="Hot topics: Vitaly")
        self.assertIn("What people are talking about right now", seen["p"])
        self.assertIn("Hot topics: Vitaly", seen["p"])


class Refresher(unittest.TestCase):
    def test_active_projects_are_due_until_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            from clipper.dashboard import Store
            d = Path(td)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "alofoke-3"}, {"id": "idle"}, {"id": "example-gta6"}]}))
            run = d / "campaign_clips" / "alofoke-3" / "r1"
            run.mkdir(parents=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            (run / "clips.json").write_text(json.dumps({"created_at": stamp, "clips": []}))
            old = d / "campaign_clips" / "idle" / "r1"
            old.mkdir(parents=True)
            (old / "clips.json").write_text(json.dumps({"created_at": "20250101T000000Z", "clips": []}))
            tr = trends.Trends(Store(d), log=lambda *_: None)
            self.assertEqual(tr.due(), ["alofoke-3"])
            trends.save(d, "alofoke-3", {"brief": {"updated_at": datetime.now(timezone.utc).isoformat()}})
            self.assertEqual(tr.due(), [])

    def test_failed_brief_waits_before_retrying(self):
        with tempfile.TemporaryDirectory() as td:
            from clipper.dashboard import Store
            d = Path(td)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "alofoke-3"}]}))
            run = d / "campaign_clips" / "alofoke-3" / "r1"
            run.mkdir(parents=True)
            (run / "clips.json").write_text(json.dumps({"created_at": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "clips": []}))
            tr = trends.Trends(Store(d), log=lambda *_: None)
            now = datetime.now(timezone.utc)
            trends.save(d, "alofoke-3", {"error": "bad JSON", "failed_at": (now - timedelta(minutes=30)).isoformat()})
            self.assertEqual(tr.due(), [])
            trends.save(d, "alofoke-3", {"error": "bad JSON", "failed_at": (now - timedelta(hours=3)).isoformat()})
            self.assertEqual(tr.due(), ["alofoke-3"])

    def test_stopped_watch_clips_dont_keep_a_project_active(self):
        with tempfile.TemporaryDirectory() as td:
            from clipper.dashboard import Store
            d = Path(td)
            (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "kai"}, {"id": "alofoke-3"}, {"id": "manual"}]}))
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            for cid, src in (("kai", "/data/live/c86d/windows/w.mp4"), ("alofoke-3", "/data/live/8af9/windows/w.mp4"),
                             ("manual", "/data/downloads/x.mp4")):
                run = d / "campaign_clips" / cid / "r1"
                run.mkdir(parents=True)
                (run / "clips.json").write_text(json.dumps({"created_at": stamp, "source_path": src, "clips": []}))
            live = mock.Mock()
            live.list.return_value = [{"id": "c86d", "state": "stopped", "config": {"campaign": "kai"}},
                                      {"id": "8af9", "state": "waiting", "config": {"campaign": "alofoke-3"}}]
            tr = trends.Trends(Store(d), live=live, log=lambda *_: None)
            self.assertEqual(sorted(tr.due()), ["alofoke-3", "manual"])


if __name__ == "__main__":
    unittest.main()
