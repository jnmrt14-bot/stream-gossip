"""Auto-clip: chat spikes, trigger words, loud moments, and the limits on how often it clips."""
import json
import math
import struct
import tempfile
import unittest
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clipper import autoclip as ac
from clipper.live import LiveManager


class Chat(unittest.TestCase):
    def test_spike_needs_history_and_a_real_jump(self):
        c = ac.ChatSpikes()
        t0 = 1_000_000.0
        for i in range(0, 600, 4):  # 10 minutes of a normal chat: 5 messages per 20 s
            c.add(t0 + i, "jaja qué dice" if i % 40 == 0 else "hola")
        now = t0 + 600
        self.assertIsNone(c.spike(now))
        for k in range(30):  # 30 messages in the last 20 s, mostly laughing
            c.add(now - 19 + k * 0.6, "JAJAJAJA 😂" if k % 2 else "noooo")
        s = c.spike(now)
        self.assertIsNotNone(s)
        self.assertGreaterEqual(s["messages"], 30)
        self.assertEqual(s["usual"], 5.0)
        self.assertTrue(c.busy(now))

    def test_no_judging_without_five_minutes_of_chat(self):
        c = ac.ChatSpikes()
        for k in range(50):
            c.add(1000 + k * 0.3, "😂")
        self.assertIsNone(c.spike(1015))

    def test_youtube_line_skips_paid_messages(self):
        line = json.dumps({"replayChatItemAction": {"actions": [
            {"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
                "message": {"runs": [{"text": "jajaja "}, {"emoji": {"emojiId": "😂", "shortcuts": [":joy:"]}}]},
                "timestampUsec": "1764320000123456"}}}},
            {"addChatItemAction": {"item": {"liveChatPaidMessageRenderer": {
                "message": {"runs": [{"text": "VOTO KIKA"}]}, "timestampUsec": "1764320001000000"}}}}]}})
        msgs = ac.youtube_messages(line)
        self.assertEqual(len(msgs), 1)
        self.assertAlmostEqual(msgs[0][0], 1764320000.123456, places=3)
        self.assertIn("jajaja", msgs[0][1])
        self.assertTrue(ac.HYPE.search(msgs[0][1]))
        self.assertEqual(ac.youtube_messages("not json"), [])

    def test_twitch_line(self):
        self.assertEqual(ac.twitch_message(":a!a@a.tmi.twitch.tv PRIVMSG #kaicenat :KEKW no way"), "KEKW no way")
        self.assertEqual(ac.twitch_message("@badge-info=;color= :a!a@a PRIVMSG #fanum :LMAOOO"), "LMAOOO")
        self.assertIsNone(ac.twitch_message(":tmi.twitch.tv 001 justinfan1 :Welcome"))


class Talk(unittest.TestCase):
    def test_loudness(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "a.wav"
            rate = 16000
            frames = []
            for i in range(rate * 10):
                amp = 20000 if 4 * rate <= i < 8 * rate else 800  # 4 s much louder
                frames.append(struct.pack("<h", int(amp * math.sin(i / 10))))
            with wave.open(str(f), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(b"".join(frames))
            s, r = ac.read_wav(f)
            lv = ac.levels_db(s, r)
            quiet = sorted(lv)[len(lv) // 4]
            secs, at = ac.loud_seconds(lv, quiet)
            self.assertAlmostEqual(secs, 4.0, delta=0.6)
            self.assertAlmostEqual(at, 4.0, delta=0.6)
            self.assertEqual(ac.loud_seconds(lv, None), (0.0, None))

    def test_phrases_and_decision(self):
        words = [{"w": w, "s": i * 0.5, "e": i * 0.5 + 0.4} for i, w in enumerate("y entonces Kika le dio un BESO a Héctor".split())]
        self.assertEqual(ac.find_phrases(words, ["beso", "pelea"]), ("beso", 3.0))
        self.assertEqual(ac.find_phrases(words, ["Héctor"]), ("Héctor", 4.0))  # accents don't matter
        self.assertIsNone(ac.find_phrases(words, ["se fue"]))
        cfg = {"auto_words": True, "auto_loud": True}
        self.assertIn("beso", ac.decide(("beso", 3.0), None, 0, 2, False, cfg))
        self.assertIsNone(ac.decide(None, ("Héctor", 4.0), 0, 2, False, cfg))  # a hot name alone isn't enough
        self.assertIn("loud", ac.decide(None, ("Héctor", 4.0), 2.5, 2, False, cfg))
        self.assertIn("chat", ac.decide(None, ("Héctor", 4.0), 0, 2, True, cfg))
        self.assertIn("loud", ac.decide(None, None, 3.5, 1.5, False, cfg))
        self.assertIsNone(ac.decide(None, None, 3.5, 0.2, False, cfg))  # loud music, nobody talking
        self.assertIsNone(ac.decide(("beso", 3.0), None, 0, 2, False, {"auto_words": False, "auto_loud": True}))
        self.assertEqual(ac.split_words("pelea, beso;\nse fue,,"), ["pelea", "beso", "se fue"])


class FakeWatch:
    def __init__(self, d):
        self.dir, self.data = Path(d), Path(d)
        self.cfg = {"auto_clip": True, "auto_seconds": 60, "auto_max_per_hour": 2, "campaign": "c"}
        self.state = {"ondemand": []}
        self.calls = []
        self.logs = []

    def log(self, m):
        self.logs.append(m)

    def clip_now(self, at, seconds, reason="", auto=False):
        self.calls.append((at, seconds, reason, auto))
        o = {"start": (at - timedelta(seconds=seconds)).isoformat(), "end": (at + timedelta(seconds=2)).isoformat(),
             "job": f"j{len(self.calls)}"}
        self.state["ondemand"].append(o)
        return o


class Limits(unittest.TestCase):
    def test_cooldown_overlap_and_hourly_cap(self):
        with tempfile.TemporaryDirectory() as td:
            w = FakeWatch(td)
            a = ac.AutoClipper(w)
            now = datetime.now(timezone.utc)
            self.assertIsNotNone(a.fire(now - timedelta(seconds=10), "chat spike"))
            self.assertIsNone(a.fire(now - timedelta(seconds=5), "chat spike"))  # cooldown
            a.last_fire = now - timedelta(minutes=10)
            self.assertIsNone(a.fire(now - timedelta(seconds=20), "loud"))  # same moment already clipped
            self.assertIsNotNone(a.fire(now + timedelta(minutes=5), "loud"))
            a.last_fire = now - timedelta(minutes=10)
            self.assertIsNone(a.fire(now + timedelta(minutes=20), "words"))  # 2 per hour max
            self.assertTrue(all(c[3] for c in w.calls))
            self.assertEqual(a.public()["made_last_hour"], 2)


class Settings(unittest.TestCase):
    def test_switch_and_validate(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "live").mkdir()
            (d / "live" / "watches.json").write_text(json.dumps({"watches": [
                {"id": "w1", "campaign": "c", "url": "https://www.youtube.com/@x/live", "active": False}]}))
            m = LiveManager(d, submit=lambda s: "j", job_status=lambda j: "done")
            out = m.update("w1", {"auto_clip": "true", "trigger_words": "pelea, beso", "auto_seconds": "90"})
            self.assertIs(out["config"]["auto_clip"], True)
            self.assertEqual(out["config"]["auto_seconds"], 90)
            self.assertIs(m.update("w1", {"auto_clip": False})["config"]["auto_clip"], False)
            self.assertIs(m.update("w1", {"auto_chat": "false"})["config"]["auto_chat"], False)
            with self.assertRaises(ValueError):
                m.update("w1", {"auto_max_per_hour": 99})


if __name__ == "__main__":
    unittest.main()
