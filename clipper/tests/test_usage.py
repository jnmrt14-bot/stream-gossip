"""Running cost: every AI request and cloud transcription is priced and added up for the Overview."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from clipper import director, usage


class Cost(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"CLIPPER_DATA": self.td.name, "ANTHROPIC_API_KEY": "k",
                                                "CLIPPER_LLM_MODEL": "claude-sonnet-5-5", "CLIPPER_FAST_MODEL": ""})
        self.env.start()
        usage._cache.clear()

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def rows(self):
        return [json.loads(l) for l in (Path(self.td.name) / "ai_usage.jsonl").read_text().splitlines()]

    def test_prices(self):
        self.assertEqual(usage.price("claude-sonnet-5-5", 1_000_000, 100_000), 3.0)
        self.assertEqual(usage.price("claude-opus-5-5", 10_000, 1_000, searches=3), 0.04 + 0.02 + 0.03)
        self.assertIsNone(usage.price("some-other-model", 1000, 1000))

    def test_each_request_is_logged_with_its_job_and_project(self):
        reply = {"content": [{"type": "text", "text": '{"shots": [{"mode": "fit"}]}'}],
                 "usage": {"input_tokens": 4000, "output_tokens": 200}}
        usage.project.set("kai-cenat-live-clips")
        with mock.patch.object(director, "_post_raw", return_value=reply):
            director.frame_shots([b"jpg"], 0.3)
            with director.kind("trends"):
                director._ask_anthropic("hi", 100)
        r = self.rows()
        self.assertEqual([(x["kind"], x["model"], x["project"]) for x in r],
                         [("framing", "claude-haiku-5-5", "kai-cenat-live-clips"), ("trends", "claude-sonnet-5-5", "kai-cenat-live-clips")])
        self.assertAlmostEqual(r[0]["usd"], 4000 / 1e6 * 0.10 + 200 / 1e6 * 0.50)

    def test_summary_today_week_month(self):
        p = Path(self.td.name) / "ai_usage.jsonl"
        now = datetime.now(timezone.utc)
        lines = [{"at": now.isoformat(), "kind": "moments", "model": "claude-sonnet-5-5", "usd": 0.30, "project": "a"},
                 {"at": now.isoformat(), "kind": "transcription", "model": "groq", "usd": 0.04, "project": "a"},
                 {"at": (now - timedelta(days=3)).isoformat(), "kind": "framing", "model": "claude-haiku-5-5", "usd": 0.01, "project": "b"},
                 {"at": (now - timedelta(days=60)).isoformat(), "kind": "moments", "model": "x", "usd": 9.0},
                 {"at": now.isoformat(), "kind": "other", "model": "mystery", "usd": None}]
        p.write_text("\n".join(json.dumps(l) for l in lines) + "\nnot json\n")
        s = usage.summary(Path(self.td.name))
        self.assertAlmostEqual(s["today"], 0.34)
        self.assertAlmostEqual(s["week"], 0.35)
        self.assertEqual(s["unpriced"], 1)
        self.assertEqual(list(s["by_kind"])[0], "moments")
        self.assertEqual(s["requests_today"], 3)
        self.assertAlmostEqual(s["all"], 9.35)          # every line, however old
        self.assertEqual(s["requests"]["all"], 5)
        self.assertLessEqual(s["year"], s["all"])

    def test_no_data_folder_no_log(self):
        with mock.patch.dict(os.environ, {"CLIPPER_DATA": ""}):
            usage.record("moments", "claude-sonnet-5-5", 10, 10)  # must not raise
        self.assertFalse((Path(self.td.name) / "ai_usage.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
