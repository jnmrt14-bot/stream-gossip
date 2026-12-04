"""AI replies that aren't clean JSON still get used: fences, chatter, .5 numbers, cut-off lists."""
import unittest
from unittest import mock

from clipper import director
from clipper.director import DirectorError, parse_json


class Replies(unittest.TestCase):
    def test_common_slips_are_repaired(self):
        self.assertEqual(parse_json('```json\n{"shots": [{"mode": "crop", "x": .42}, {"mode": "fit"},]}\n```'),
                         {"shots": [{"mode": "crop", "x": 0.42}, {"mode": "fit"}]})
        self.assertEqual(parse_json('Sure! {"a": 0.0-1.0, "b": .., "c": True} and {"other": 1}'),
                         {"a": 0.0, "b": None, "c": True})

    def test_cut_off_list_keeps_complete_items(self):
        d = parse_json('{"picks": [{"id": 3}, {"id": 5}, {"id": 7, "hook": "unfin', "picks")
        self.assertEqual(d["picks"], [{"id": 3}, {"id": 5}])

    def test_no_json_is_an_error(self):
        with self.assertRaises(DirectorError):
            parse_json("I can't help with that")

    def test_framing_retries_once_after_a_bad_reply(self):
        replies = iter(['{"shots": [{"mode": "crop" "x": 0.4}]}', '{"shots": [{"mode": "crop", "x": 0.4, "y": 0.3}]}'])
        with mock.patch.object(director, "provider", return_value=("anthropic", "m")), \
                mock.patch.object(director, "_ask_anthropic", side_effect=lambda *a, **k: (next(replies), 0)):
            self.assertEqual(director.frame_shots([b"jpg"], 0.316), [{"mode": "crop", "x": 0.4, "y": 0.3}])


if __name__ == "__main__":
    unittest.main()


class Models(unittest.TestCase):
    def test_fast_model_for_image_jobs(self):
        import os
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "CLIPPER_LLM_MODEL": "claude-sonnet-5-5", "CLIPPER_FAST_MODEL": ""}):
            self.assertEqual(director.provider()[1], "claude-sonnet-5-5")
            self.assertEqual(director.fast_model(), "claude-haiku-5-5")
            seen = []
            with mock.patch.object(director, "_post", side_effect=lambda url, h, body, timeout=90: seen.append(body["model"]) or
                                   {"content": [{"type": "text", "text": '{"shots": [{"mode": "fit"}]}'}]}):
                director.frame_shots([b"jpg"], 0.3)
            self.assertEqual(seen, ["claude-haiku-5-5"])
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "CLIPPER_FAST_MODEL": "claude-sonnet-5-5"}):
            self.assertEqual(director.fast_model(), "claude-sonnet-5-5")
