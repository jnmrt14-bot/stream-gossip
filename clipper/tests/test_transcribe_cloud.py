"""Cloud transcription (Groq/OpenAI-compatible) against a local fake server."""
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import transcribe as T

CALLS = []


class FakeSTT(BaseHTTPRequestHandler):
    fail_first = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        auth = self.headers.get("Authorization", "")
        CALLS.append({"path": self.path, "body": body, "auth": auth})
        if "bad" in auth:
            return self._send(401, {"error": {"message": "Invalid API Key"}})
        if FakeSTT.fail_first > 0:
            FakeSTT.fail_first -= 1
            self.send_response(429)
            self.send_header("retry-after", "0.1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # find the FLAC payload and measure it
        start = body.index(b"Content-Type: audio/flac\r\n\r\n") + len(b"Content-Type: audio/flac\r\n\r\n")
        audio = body[start:body.rindex(b"\r\n--")]
        with tempfile.NamedTemporaryFile(suffix=".flac", delete=False) as f:
            f.write(audio)
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f.name],
                                   capture_output=True, text=True).stdout.strip())
        os.unlink(f.name)
        words = [{"word": f" w{i}", "start": i + 0.1, "end": i + 0.6} for i in range(int(dur))]
        segs = [{"start": i, "end": min(dur, i + 5), "text": " ".join(f"w{j}" for j in range(i, min(int(dur), i + 5))),
                 "avg_logprob": -0.2, "no_speech_prob": 0.01} for i in range(0, int(dur), 5)]
        self._send(200, {"text": "x", "language": "spanish", "duration": dur, "words": words, "segments": segs})

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class CloudTranscription(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeSTT)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/openai/v1/audio/transcriptions"
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = Path(cls.tmp.name) / "src.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15",
                        "-f", "lavfi", "-i", "sine=frequency=300", "-t", "25", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", str(cls.src)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def env(self, **kw):
        return mock.patch.dict(os.environ, {"CLIPPER_GROQ_URL": self.url, "GROQ_API_KEY": "", "CLIPPER_TRANSCRIBE": "auto", **kw})

    def test_engine_choice(self):
        with self.env():
            self.assertEqual(T.engine()[0], "local")
        with self.env(GROQ_API_KEY="gsk_test_123"):
            self.assertEqual(T.engine(), ("groq", "whisper-large-v3-turbo"))
        with self.env(GROQ_API_KEY="gsk_test_123", CLIPPER_TRANSCRIBE="local"):
            self.assertEqual(T.engine()[0], "local")

    def test_chunks_are_stitched_without_duplicates(self):
        CALLS.clear()
        with self.env(GROQ_API_KEY="gsk_test_123"), mock.patch.object(T, "CHUNK_SECONDS", 10):
            work = Path(self.tmp.name) / "w1"
            d = T.transcribe(self.src, work, None, "es", prompt="La Casa de Alofoke")
        self.assertEqual(len(CALLS), 3)                       # 0-10, 8-20, 18-25
        body = CALLS[0]["body"]
        for part in (b'name="model"\r\n\r\nwhisper-large-v3-turbo', b'name="response_format"\r\n\r\nverbose_json',
                     b'name="timestamp_granularities[]"\r\n\r\nword', b'name="language"\r\n\r\nes',
                     b'name="prompt"\r\n\r\nLa Casa de Alofoke'):
            self.assertIn(part, body)
        self.assertEqual(CALLS[0]["auth"], "Bearer gsk_test_123")
        starts = [w["s"] for s in d["segments"] for w in s["words"]]
        self.assertEqual(starts, sorted(starts))
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertTrue(all(g > 0.5 for g in gaps), gaps)      # no doubled words in the overlaps
        self.assertGreater(starts[-1], 22)
        self.assertEqual(d["language"], "es")
        self.assertEqual(d["engine"], "groq")
        # cached: a second call makes no requests
        n = len(CALLS)
        with self.env(GROQ_API_KEY="gsk_test_123"), mock.patch.object(T, "CHUNK_SECONDS", 10):
            T.transcribe(self.src, work, None, "es")
        self.assertEqual(len(CALLS), n)

    def test_retries_when_rate_limited(self):
        FakeSTT.fail_first = 2
        with self.env(GROQ_API_KEY="gsk_test_123"):
            d = T.transcribe_cloud(self.src, Path(self.tmp.name) / "w2", "groq", None, None)
        self.assertGreater(len(d["segments"]), 3)

    def test_bad_key_falls_back_to_local(self):
        with self.env(GROQ_API_KEY="gsk_bad_key"), mock.patch.object(T, "transcribe_local", return_value={"segments": [], "fallback": True}) as loc:
            d = T.transcribe(self.src, Path(self.tmp.name) / "w3", "small", None)
        self.assertTrue(d["fallback"])
        loc.assert_called_once()

    def test_benchmark_reports_cloud_speed(self):
        with self.env(GROQ_API_KEY="gsk_test_123"), mock.patch.object(T, "transcribe_local", side_effect=SystemExit("no whisper")):
            res = T.benchmark(self.src, Path(self.tmp.name) / "w4", 20)
        cloud = [r for r in res if r["engine"] == "groq"][0]
        self.assertGreater(cloud["x_realtime"], 1)
        self.assertTrue(all("error" in r for r in res if r["engine"] == "local"))


if __name__ == "__main__":
    unittest.main()
