"""Auto-clip a live stream when something happens: the chat explodes, a trigger word comes up, the room gets loud.

Runs inside each live watch (live.LiveWatch) when its auto_clip setting is on. Each trigger becomes a Clip now
(LiveWatch.clip_now) with the reason attached, so it shows up in Review & post like any clip. Limits: at most
auto_max_per_hour, a cooldown between auto clips, and never twice over the same moment (yours included).

Signals
  chat   YouTube: yt-dlp follows the live chat (JSON lines as messages arrive). Twitch: read-only anonymous chat.
         Paid messages (Super Chats, used for votes on some shows) don't count. A spike = the last 20 s has at
         least 12 messages and 3x the usual rate (median of the last 10 minutes) with laughter or shock in at least
         a fifth of them, or 5x the usual rate whatever they say.
  words  Every 30 s the newest 30 s of audio is transcribed (cloud engine only: a few cents an hour on Groq) and
         matched against your trigger words (enough on their own) and the trend brief's hot names and topics
         (only when the room is also loud or the chat is busy).
  loud   Same 30 s of audio: 3+ seconds 10 dB louder than usual while people are talking.
"""
from __future__ import annotations

import json
import random
import re
import socket
import subprocess
import threading
import time
import wave
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

HYPE = re.compile(r"(j[aeiou]j[aeiou]|jsjs|\bxd\b|\blol\b|lmao|lmfao|\bomg\b|\bwtf\b|kekw|\blul\b|omegalul|pog|"
                  r"\bclip|clipea|n[o0]{3,}|\bwo+w\b|dios m[ií]o|diablo|\bay+\b|😂|🤣|💀|😭|😱|🔥|😳|👀|🫢|😮|‼|!!!)", re.I)
WINDOW_S = 20            # a spike is measured over the last 20 seconds of chat
HISTORY_S = 600          # against the median of the last 10 minutes
MIN_HISTORY_S = 300      # need 5 minutes of chat before judging
MIN_SPIKE_MSGS = 12
COOLDOWN_S = 150         # between two auto clips
TALK_EVERY_S = 30
LOUD_DB = 10.0
CHAT_LEAD_S = 8.0        # chat reacts a few seconds after the moment: clip up to here past the reaction's start


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------- chat
class ChatSpikes:
    """Message counts over time and the spike test. Times are UNIX seconds."""

    def __init__(self):
        self.msgs: deque[tuple[float, bool]] = deque()

    def add(self, ts: float, text: str) -> None:
        self.msgs.append((ts, bool(HYPE.search(text or ""))))
        while self.msgs and self.msgs[0][0] < ts - HISTORY_S - 120:
            self.msgs.popleft()

    def _measure(self, now: float) -> tuple[int, float, float | None]:
        recent = [h for t, h in self.msgs if now - WINDOW_S <= t <= now]
        hist = [t for t, _ in self.msgs if now - HISTORY_S - 2 * WINDOW_S <= t < now - 2 * WINDOW_S]
        share = sum(recent) / len(recent) if recent else 0.0
        if not self.msgs or now - self.msgs[0][0] < MIN_HISTORY_S:
            return len(recent), share, None
        lo = now - HISTORY_S - 2 * WINDOW_S
        buckets = [0] * int(HISTORY_S // WINDOW_S)
        for t in hist:
            i = int((t - lo) // WINDOW_S)
            if 0 <= i < len(buckets):
                buckets[i] += 1
        return len(recent), share, float(median(buckets))

    def spike(self, now: float) -> dict | None:
        n, share, base = self._measure(now)
        if base is None or n < MIN_SPIKE_MSGS:
            return None
        base = max(base, 1.0)
        if (n >= 3 * base and share >= 0.2) or n >= 5 * base:
            return {"start": now - WINDOW_S, "messages": n, "usual": round(base, 1), "hype": round(share, 2)}
        return None

    def busy(self, now: float) -> bool:
        n, _, base = self._measure(now)
        return base is not None and n >= 6 and n >= 1.5 * max(base, 1.0)

    def per_10min(self, now: float) -> int:
        return sum(1 for t, _ in self.msgs if t >= now - 600)


def youtube_messages(line: str) -> list[tuple[float, str]]:
    """Text messages in one line of yt-dlp's live_chat.json (paid messages and joins are left out)."""
    try:
        d = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return []
    out = []

    def walk(o):
        if isinstance(o, dict):
            r = o.get("liveChatTextMessageRenderer")
            if isinstance(r, dict):
                runs = (r.get("message") or {}).get("runs") or []
                text = "".join(x.get("text") or "".join((x.get("emoji") or {}).get("shortcuts") or [])
                               if isinstance(x, dict) else "" for x in runs)
                emojis = "".join((x.get("emoji") or {}).get("emojiId", "") for x in runs if isinstance(x, dict) and x.get("emoji"))
                try:
                    ts = int(r.get("timestampUsec")) / 1e6
                except (TypeError, ValueError):
                    ts = time.time()
                out.append((ts, text + " " + emojis))
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(d)
    return out


def twitch_message(line: str) -> str | None:
    m = re.match(r"^(?:@\S+ )?:\S+ PRIVMSG #\S+ :(.*)$", line)
    return m.group(1) if m else None


# ---------- audio: loudness and words in the newest 30 seconds
def read_wav(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    return a, rate


def levels_db(samples, rate: int, frame_s: float = 0.5) -> list[float]:
    import numpy as np
    n = int(rate * frame_s)
    out = []
    for i in range(0, len(samples) - n + 1, n):
        rms = float(np.sqrt(np.mean(samples[i:i + n] ** 2)))
        out.append(20 * np.log10(rms / 32768.0 + 1e-9))
    return out


def loud_seconds(levels: list[float], usual: float | None, frame_s: float = 0.5) -> tuple[float, float | None]:
    """How long (and from when) the audio is LOUD_DB louder than usual."""
    if usual is None:
        return 0.0, None
    hot = [i for i, db in enumerate(levels) if db >= usual + LOUD_DB and db > -35]
    return len(hot) * frame_s, (hot[0] * frame_s if hot else None)


def find_phrases(words: list[dict], phrases: list[str]) -> tuple[str, float] | None:
    """First of the phrases said in these words: (phrase, seconds into the audio)."""
    from .moments import normalize
    toks = [(normalize(w.get("w", "")).strip(), float(w.get("s", 0))) for w in words]
    toks = [(t, s) for t, s in toks if t]
    best = None
    for p in phrases:
        ptoks = normalize(p).split()
        if not ptoks:
            continue
        for i in range(len(toks) - len(ptoks) + 1):
            if all(toks[i + k][0] == ptoks[k] for k in range(len(ptoks))):
                if best is None or toks[i][1] < best[1]:
                    best = (p, toks[i][1])
                break
    return best


def decide(strong, weak, loud_s: float, speech_rate: float, chat_busy: bool, cfg: dict) -> str | None:
    """Why to clip this 30 s, or None. strong/weak: (phrase, seconds) or None."""
    if cfg.get("auto_words", True) and strong:
        return f'"{strong[0]}" was said'
    if cfg.get("auto_words", True) and weak and (loud_s >= 2 or chat_busy):
        return f'"{weak[0]}" came up' + (" and the room got loud" if loud_s >= 2 else " and the chat got busy")
    if cfg.get("auto_loud", True) and loud_s >= 3 and speech_rate >= 1.0:
        return "the room suddenly got loud"
    return None


def split_words(text: str) -> list[str]:
    return [w.strip() for w in re.split(r"[,;\n]+", text or "") if w.strip()][:60]


# ---------- the runner
class AutoClipper:
    def __init__(self, watch):
        self.w = watch
        self.chat = ChatSpikes()
        self.levels: deque[float] = deque(maxlen=40)
        self.fired: deque[datetime] = deque(maxlen=50)
        self.last_fire: datetime | None = None
        self.last: dict | None = None
        self.chat_state = "off"
        self.words_state = "off"
        self._chat_thread: threading.Thread | None = None
        self._chat_stop = threading.Event()
        self._hot: list[str] = []
        self._hot_at = 0.0
        self.dir = watch.dir / "auto"

    # ---------- reporting
    def public(self) -> dict:
        now = utcnow()
        return {"on": bool(self.w.cfg.get("auto_clip")), "chat": self.chat_state, "words": self.words_state,
                "chat_10min": self.chat.per_10min(time.time()), "last": self.last,
                "made_last_hour": sum(1 for t in self.fired if now - t < timedelta(hours=1))}

    def log(self, msg: str) -> None:
        self.w.log(f"auto-clip: {msg}")

    # ---------- main loop
    def run(self) -> None:
        last_talk = 0.0
        while not self.w.stop_event.is_set():
            cfg = self.w.cfg
            recording = self.w.status.get("state") == "recording"
            if not cfg.get("auto_clip"):
                self._stop_chat()
                self.chat_state, self.words_state = "off", "off"
            else:
                if cfg.get("auto_chat", True):
                    self._ensure_chat()
                else:
                    self._stop_chat()
                    self.chat_state = "off"
                if recording:
                    try:
                        self._check_chat()
                        if (cfg.get("auto_words", True) or cfg.get("auto_loud", True)) and time.time() - last_talk >= TALK_EVERY_S:
                            last_talk = time.time()
                            self._check_talk()
                    except Exception as exc:  # never take the recording down
                        self.log(f"error: {exc}")
            self.w.stop_event.wait(5)
        self._stop_chat()

    # ---------- firing
    def fire(self, at: datetime, reason: str) -> dict | None:
        now = utcnow()
        cfg = self.w.cfg
        seconds = float(cfg.get("auto_seconds") or 60)
        if sum(1 for t in self.fired if now - t < timedelta(hours=1)) >= int(cfg.get("auto_max_per_hour") or 4):
            self.log(f"skipped ({reason}): already made the most auto clips for this hour")
            return None
        if self.last_fire and (now - self.last_fire).total_seconds() < COOLDOWN_S:
            return None
        a, b = at - timedelta(seconds=seconds), at + timedelta(seconds=2)
        for o in self.w.state.get("ondemand", []):
            oa, ob = datetime.fromisoformat(o["start"]), datetime.fromisoformat(o["end"])
            if min(b, ob) - max(a, oa) > timedelta(seconds=seconds * 0.4):
                return None  # that moment is already clipped
        o = self.w.clip_now(at=at, seconds=seconds, reason=reason, auto=True)
        self.fired.append(now)
        self.last_fire = now
        self.last = {"at": o["end"], "reason": reason, "job": o["job"]}
        self.log(f"clipped ({reason})")
        return o

    # ---------- chat
    def _check_chat(self) -> None:
        if not self.w.cfg.get("auto_chat", True):
            return
        s = self.chat.spike(time.time())
        if s:
            at = datetime.fromtimestamp(s["start"], timezone.utc) + timedelta(seconds=CHAT_LEAD_S)
            edge = self.w.recorded_until()
            if edge and at <= edge:
                self.fire(at, f"chat spike: {s['messages']} messages in 20 s (usually {s['usual']:g})"
                          + (", lots of laughing/shock" if s["hype"] >= 0.3 else ""))

    def _ensure_chat(self) -> None:
        if self._chat_thread and self._chat_thread.is_alive():
            return
        self._chat_stop.clear()
        self._chat_thread = threading.Thread(target=self._chat_loop, daemon=True)
        self._chat_thread.start()

    def _stop_chat(self) -> None:
        self._chat_stop.set()

    def _chat_loop(self) -> None:
        url = self.w.cfg.get("url", "")
        backoff = 15
        while not self._chat_stop.is_set() and not self.w.stop_event.is_set():
            try:
                m = re.search(r"twitch\.tv/([A-Za-z0-9_]{2,30})", url)
                if m:
                    self._twitch(m.group(1).lower())
                elif "youtu" in url:
                    self._youtube(url)
                else:
                    self.chat_state = "not available for this kind of link"
                    return
                backoff = 15
            except Exception as exc:
                self.chat_state = f"reconnecting ({str(exc)[:120]})"
            self._chat_stop.wait(backoff)
            backoff = min(300, backoff * 2)

    def _twitch(self, channel: str) -> None:
        s = socket.create_connection(("irc.chat.twitch.tv", 6667), timeout=30)
        try:
            s.sendall(f"NICK justinfan{random.randint(10000, 99999)}\r\nJOIN #{channel}\r\n".encode())
            s.settimeout(360)
            self.chat_state = "listening"
            buf = b""
            while not self._chat_stop.is_set() and not self.w.stop_event.is_set():
                data = s.recv(65536)
                if not data:
                    raise ConnectionError("chat disconnected")
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for raw in lines:
                    line = raw.decode("utf-8", "replace")
                    if line.startswith("PING"):
                        s.sendall(b"PONG :tmi.twitch.tv\r\n")
                        continue
                    text = twitch_message(line)
                    if text is not None:
                        self.chat.add(time.time(), text)
        finally:
            s.close()

    def _youtube(self, url: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        out = self.dir / "chat.live_chat.json"
        out.unlink(missing_ok=True)
        cmd = ["yt-dlp", "--skip-download", "--write-subs", "--sub-langs", "live_chat", "--no-part", "--no-warnings",
               "--extractor-args", "youtube:player_js_variant=tv", "-o", str(self.dir / "chat.%(ext)s"), url]
        cookies = self.w.data / "youtube_cookies.txt"
        if cookies.is_file():
            cmd[1:1] = ["--cookies", str(cookies)]
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            self.chat_state = "connecting"
            pos = 0
            while p.poll() is None and not self._chat_stop.is_set() and not self.w.stop_event.is_set():
                if out.is_file():
                    with out.open("r", encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        keep = chunk.rfind("\n") + 1  # only whole lines
                        pos += len(chunk[:keep].encode("utf-8"))
                    for line in chunk[:keep].splitlines():
                        for ts, text in youtube_messages(line):
                            self.chat.add(ts, text)
                    self.chat_state = "listening"
                self._chat_stop.wait(2)
            if p.poll() is not None:
                err = (p.stderr.read() if p.stderr else "")[-200:].strip()
                raise RuntimeError(err or "chat stopped")
        finally:
            if p.poll() is None:
                p.kill()

    # ---------- talk: loudness and words
    def _hot_terms(self) -> list[str]:
        if time.time() - self._hot_at > 600:
            self._hot_at = time.time()
            try:
                from . import trends
                self._hot = trends.terms(self.w.data, self.w.cfg.get("campaign", ""))
            except Exception:
                self._hot = []
        return self._hot

    def _check_talk(self) -> None:
        edge = self.w.recorded_until()
        if edge is None:
            return
        end = edge - timedelta(seconds=2)
        start = end - timedelta(seconds=TALK_EVERY_S)
        parts = self.w._segments_between(start, end)
        if not parts or sum(b - a for _, a, b in parts) < TALK_EVERY_S * 0.6:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        stem = f"talk_{end.strftime('%Y%m%dT%H%M%S')}"
        wav, lst = self.dir / f"{stem}.wav", self.dir / f"{stem}.txt"
        lst.write_text("".join(f"file '{(self.w.seg_dir / n).as_posix()}'\ninpoint {a:.3f}\noutpoint {b:.3f}\n"
                               for n, a, b in parts), encoding="utf-8")
        try:
            r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                                "-i", str(lst), "-vn", "-ac", "1", "-ar", "16000", str(wav)],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not wav.is_file():
                return
            samples, rate = read_wav(wav)
            lv = levels_db(samples, rate)
            if not lv:
                return
            usual = median(self.levels) if len(self.levels) >= 6 else None
            self.levels.append(float(median(lv)))
            loud_s, loud_at = loud_seconds(lv, usual)
            words: list[dict] = []
            cfg = self.w.cfg
            if cfg.get("auto_words", True):
                words = self._words(wav)
            strong = find_phrases(words, split_words(cfg.get("trigger_words", ""))) if words else None
            weak = find_phrases(words, self._hot_terms()) if words else None
            reason = decide(strong, weak, loud_s, len(words) / TALK_EVERY_S if words else (1.0 if loud_s else 0.0),
                            self.chat.busy(time.time()), cfg)
            if reason:
                off = (strong or weak or (None, loud_at or 0.0))[1] or 0.0
                self.fire(start + timedelta(seconds=off + 6), reason)
        finally:
            for f in (wav, lst):
                f.unlink(missing_ok=True)
            for f in self.dir.glob(f"{stem}.*"):
                f.unlink(missing_ok=True)

    def _words(self, wav: Path) -> list[dict]:
        from .transcribe import CloudError, engine, transcribe_cloud
        eng, _ = engine()
        if eng == "local":
            self.words_state = "needs a cloud transcription key (Groq) to listen for words"
            return []
        try:
            from . import usage
            usage.project.set(self.w.cfg.get("campaign", ""))
        except Exception:
            pass
        lang = self.w.cfg.get("language") or None
        try:  # cloud only: never load the CPU model inside the dashboard
            t = transcribe_cloud(wav, self.dir, eng, lang, ", ".join(split_words(self.w.cfg.get("trigger_words", ""))[:20]) or None)
        except CloudError as exc:
            self.words_state = f"transcription failed ({str(exc)[:100]})"
            return []
        self.words_state = "listening"
        return [w for s in t.get("segments", []) for w in s.get("words", [])]
