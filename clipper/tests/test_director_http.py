"""AI director over real HTTP against a local fake of the Anthropic / OpenAI APIs."""
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import numpy as np

from clipper import director
from clipper.moments import build_candidates, pick
from tests.test_clipper import TRANSCRIPT

SEEN = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        auth = self.headers.get("x-api-key") or self.headers.get("Authorization", "")
        if "bad" in auth:
            out, code = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}, 401
        elif self.path == "/v1/messages":
            prompt = body["messages"][0]["content"]
            text = '{"ok": true}' if "exactly this JSON" in prompt else json.dumps({"picks": [
                {"id": 0, "start": 13.5, "end": 26.0, "score": 88, "hook": "He stole my car", "caption": "Bro did not hesitate", "why": "clean payoff"}]})
            out, code = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}, 200
        else:
            out, code = {"choices": [{"message": {"content": '{"ok": true}'}}]}, 200
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class DirectorHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def env(self, **kw):
        base = {"CLIPPER_ANTHROPIC_URL": self.url, "CLIPPER_OPENAI_URL": self.url,
                "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "CLIPPER_LLM_MODEL": ""}
        base.update(kw)
        return mock.patch.dict(os.environ, base)

    def test_anthropic_request_shape_and_pick(self):
        SEEN.clear()
        with self.env(ANTHROPIC_API_KEY="sk-ant-test-key-1234567890"):
            self.assertEqual(director.provider(), ("anthropic", "claude-haiku-5-5"))
            pool = pick(build_candidates(TRANSCRIPT, np.zeros(90, np.float32), 0.5, 42, min_len=12, max_len=30), 5, 0.5)
            out = director.direct(TRANSCRIPT, pool, 3, "no swearing", 12, 30)
        req = SEEN[-1]
        self.assertEqual(req["path"], "/v1/messages")
        self.assertEqual(req["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(req["body"]["model"], "claude-haiku-5-5")
        self.assertIn("no swearing", req["body"]["messages"][0]["content"])
        self.assertEqual(out[0].hook, "HE STOLE MY CAR")
        self.assertEqual(out[0].caption, "Bro did not hesitate")

    def test_ping_ok_and_model_override(self):
        with self.env(ANTHROPIC_API_KEY="sk-ant-test-key-1234567890", CLIPPER_LLM_MODEL="claude-sonnet-5-5"):
            r = director.ping()
        self.assertTrue(r["ok"])
        self.assertEqual(r["model"], "claude-sonnet-5-5")
        self.assertEqual(SEEN[-1]["body"]["max_tokens"], 1024)

    def test_bad_key_gives_readable_error_without_the_key(self):
        with self.env(ANTHROPIC_API_KEY="sk-ant-bad-key-000000000000"):
            r = director.ping()
        self.assertFalse(r["ok"])
        self.assertIn("401", r["error"])
        self.assertIn("rejected", r["error"])
        self.assertNotIn("sk-ant", r["error"])

    def test_openai_fallback_and_no_key(self):
        with self.env(OPENAI_API_KEY="sk-openai-test-123456789"):
            self.assertTrue(director.ping()["ok"])
            self.assertEqual(SEEN[-1]["path"], "/v1/chat/completions")
            self.assertIn("max_completion_tokens", SEEN[-1]["body"])
        with self.env():
            self.assertIsNone(director.provider())
            self.assertFalse(director.ping()["ok"])

    def test_unreachable_api(self):
        with self.env(ANTHROPIC_API_KEY="sk-ant-test-key-1234567890", CLIPPER_ANTHROPIC_URL="http://127.0.0.1:9"):
            r = director.ping()
        self.assertFalse(r["ok"])
        self.assertIn("can't reach", r["error"])


if __name__ == "__main__":
    unittest.main()
