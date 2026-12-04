"""Watch a YouTube live (or any HLS/RTMP/file source) and turn it into clips, around the clock.

    recorder  : yt-dlp finds the live HLS stream, FFmpeg copies it (no re-encode) into
                10-minute .ts segments named by their UTC start time. Reconnects on its own
                when the stream drops, the URL expires, or the show goes offline.
    windower  : every 60 minutes of new footage (plus a few minutes of overlap so moments
                that cross the boundary aren't cut off) it joins the segments into one
                window file and queues a normal `clipper make` job on it. Gaps from
                reconnects end a window early instead of gluing unrelated footage together.
    retention : processed segments older than `keep_hours`, and finished windows, are deleted
                so a 40-day 24/7 show doesn't fill the disk. Clips you made are never touched.

Everything for one watch lives in DATA/live/<watch id>/. The dashboard keeps the list of
watches in DATA/live/watches.json and restarts active ones when it starts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import notify

SEG_RE = re.compile(r"^(\d{8}T\d{6}Z)\.ts$")
GAP_TOLERANCE = 30.0           # seconds between segments that still count as continuous
STALL_SECONDS = 150            # no new bytes for this long -> restart the recorder
# (send cookies?, yt-dlp player apps) tried in order when YouTube offers no recordable format
YT_FALLBACKS = [(True, "web_safari"), (True, "tv,mweb"), (False, ""), (False, "android_vr,ios,web_safari")]
# YouTube's "main" player script breaks yt-dlp's challenge solver from time to time (yt-dlp#18123, Nov 2026:
# "No video formats found"); the "tv" variant keeps working. Harmless on yt-dlp versions that already default to it.
YT_JS_VARIANT = "player_js_variant=tv"
YT_RETRY_ON = ("Requested format is not available", "No video formats found")


def as_bool(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "on", "yes")


def normalize_url(url: str) -> str:
    """Twitch pop-out / embedded player / mobile links -> the channel page yt-dlp understands."""
    url = url.strip()
    m = re.match(r"^https?://(?:www\.|m\.)?twitch\.tv/popout/([A-Za-z0-9_]{2,25})(?:/|\?|$)", url)
    if m:
        return f"https://www.twitch.tv/{m.group(1).lower()}"
    m = re.match(r"^https?://player\.twitch\.tv/\?(?:.*&)?channel=([A-Za-z0-9_]{2,25})", url)
    if m:
        return f"https://www.twitch.tv/{m.group(1).lower()}"
    m = re.match(r"^https?://(?:m\.)?twitch\.tv/([A-Za-z0-9_]{2,25})/?(?:\?.*)?$", url)
    if m and m.group(1).lower() not in ("directory", "videos", "popout", "settings"):
        return f"https://www.twitch.tv/{m.group(1).lower()}"
    return url


def youtube_diagnosis(text: str, has_cookies: bool, tried: int = 1) -> str:
    """Turn yt-dlp's YouTube complaints into the one thing to do next."""
    ver = ""
    try:
        ver = subprocess.run(["yt-dlp", "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        pass
    if shutil.which("deno") is None or "No supported JavaScript runtime" in text:
        return (f"Deno isn't installed in the clipper image (yt-dlp {ver or '?'}), and YouTube needs it. "
                "Run .\\clip.cmd -Update once; it rebuilds the image with Deno and restarts the dashboard.")
    if "Sign in to confirm" in text or "not a bot" in text:
        return ("YouTube wants a signed-in viewer. Export your YouTube cookies to data\\youtube_cookies.txt "
                "(e.g. with the 'Get cookies.txt LOCALLY' browser extension) and it retries on its own.")
    if "n challenge" in text or "challenge solving failed" in text:
        return (f"Deno is installed but yt-dlp {ver} couldn't solve YouTube's challenge. Run .\\clip.cmd -Update "
                "to get the newest yt-dlp" + ("" if has_cookies else ", then add data\\youtube_cookies.txt if it still fails") + ".")
    if any(m in text for m in YT_RETRY_ON) and tried > 1:
        return (f"YouTube offered no recordable format for this stream, with or without cookies, in {tried} player apps "
                f"(yt-dlp {ver}). Usually a YouTube change: run .\\clip.cmd -Update for the newest yt-dlp. "
                "It keeps retrying on its own.")
    return (f"YouTube refused the stream (yt-dlp {ver}, Deno installed). "
            + ("Try fresh cookies in data\\youtube_cookies.txt (export them from a private window, then close it)." if has_cookies else
               "Add data\\youtube_cookies.txt (export from a private window signed in to YouTube, then close it)."))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def seg_start(name: str) -> datetime:
    return datetime.strptime(SEG_RE.match(name).group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


DEFAULTS = {
    "segment_seconds": 600, "window_minutes": 60.0, "overlap_minutes": 5.0, "clips_per_window": 5,
    "keep_hours": 6.0, "max_backlog_hours": 4.0, "quality": 720, "language": "", "layout": "",
    "cam": "", "crop_x": 0.5, "director": "auto", "whisper_model": "", "max_pending_jobs": 2,
    # Auto-clip (autoclip.py): clip on its own when the chat spikes, a trigger word is said or the room gets loud
    "auto_clip": False, "auto_chat": True, "auto_words": True, "auto_loud": True, "trigger_words": "",
    "auto_seconds": 60, "auto_max_per_hour": 4,
    "min_flush_seconds": 120.0,  # when the stream ends, clip what's left if at least this much
}


class LiveWatch:
    def __init__(self, data: Path, config: dict, submit: Callable[[dict], str],
                 job_status: Callable[[str], str]):
        self.data = data
        self.cfg = {**DEFAULTS, **config}
        self.id = self.cfg["id"]
        self.dir = data / "live" / self.id
        self.seg_dir = self.dir / "segments"
        self.win_dir = self.dir / "windows"
        self.seg_dir.mkdir(parents=True, exist_ok=True)
        self.win_dir.mkdir(parents=True, exist_ok=True)
        self.submit, self.job_status = submit, job_status
        self.stop_event = threading.Event()
        self.proc: subprocess.Popen | None = None
        self._yt_way: tuple[bool, str] | None = None  # the cookies/player combination that last found the stream
        self.lock = threading.Lock()
        self.tick_lock = threading.Lock()
        self.state = self._load_state()
        self.status = {"state": "starting", "since": iso(utcnow()), "message": "", "last_error": "",
                       "current_segment": None}
        self.durations: dict[str, float] = self.state.setdefault("durations", {})
        self.threads: list[threading.Thread] = []

    # ---------- persistence
    def _state_path(self) -> Path:
        return self.dir / "state.json"

    def _load_state(self) -> dict:
        try:
            return json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"processed": [], "windows": [], "skipped": []}

    def _save_state(self) -> None:
        tmp = self._state_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        os.replace(tmp, self._state_path())

    def _set(self, state: str, message: str = "", error: str = "") -> None:
        if state != self.status["state"]:
            self.status["since"] = iso(utcnow())
        self.status["state"] = state
        self.status["message"] = message
        if error:
            self.status["last_error"] = f"{iso(utcnow())} {error}"[:400]

    def _alert_key(self) -> str:
        return f"live:{self.id}"

    def _alert_name(self) -> str:
        return str(self.cfg.get("name") or self.cfg.get("campaign") or "Live watch")

    def log(self, msg: str) -> None:
        with (self.dir / "watch.log").open("a", encoding="utf-8") as f:
            f.write(f"{iso(utcnow())} {msg}\n")

    # ---------- lifecycle
    def start(self) -> None:
        self.stop_event.clear()
        # windows that were waiting when the dashboard last stopped: queue them again
        for w in self.state["windows"]:
            if w.get("status") in ("queued", "running") and (self.win_dir / w["file"]).exists() and w.get("spec"):
                w["job"] = self.submit(w["spec"])
                w["status"] = "queued"
                self.log(f"re-queued {w['file']} as job {w['job']}")
        self._save_state()
        for fn in (self._record_loop, self._window_loop, self._auto_loop):
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self.threads.append(t)

    def stop(self) -> None:
        self.stop_event.set()
        self._kill()
        self._set("stopped", "Stopped. Footage already recorded is still processed if you start again.")

    def _kill(self) -> None:
        p = self.proc
        if p and p.poll() is None:
            try:
                p.send_signal(signal.SIGINT)  # lets FFmpeg close the current segment cleanly
                p.wait(timeout=10)
            except Exception:
                p.kill()

    # ---------- recorder
    def resolve(self) -> tuple[list[str], str]:
        """Return (ffmpeg input options, input url)."""
        url = self.cfg["url"].strip()
        if url.startswith("test-file:"):  # used by the tests: replay a local file in real time, forever
            return ["-re", "-stream_loop", "-1"], url[len("test-file:"):]
        if re.match(r"^(rtmp|rtsp|srt)://", url) or url.endswith(".m3u8"):
            return [], url
        if shutil.which("yt-dlp") is None:
            raise RuntimeError("yt-dlp is not installed in this image")
        h = int(self.cfg["quality"])
        cookies = self.data / ("twitch_cookies.txt" if "twitch.tv" in url else "youtube_cookies.txt")
        has_cookies = cookies.is_file()
        tries = [(has_cookies, "")]
        if "youtube" in url:
            # YouTube serves different formats to different player apps, and signed-in viewers sometimes get
            # no recordable feed at all. If the usual way finds no format, try other apps, then without cookies.
            tries = list(dict.fromkeys(([self._yt_way] if self._yt_way else []) + [(has_cookies, "")] + YT_FALLBACKS))
            tries = [t for t in tries if has_cookies or not t[0]]
        texts = []
        for use_cookies, client in tries:
            cmd = ["yt-dlp", "--no-playlist", "-g",
                   "-f", f"best[height<={h}][protocol^=m3u8]/best[height<={h}]/best", url]
            if use_cookies:
                cmd[1:1] = ["--cookies", str(cookies)]
            if "youtube" in url:
                cmd[1:1] = ["--extractor-args", "youtube:" + (f"player_client={client};" if client else "") + YT_JS_VARIANT]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            lines = [line for line in r.stdout.splitlines() if line.startswith("http")]
            if r.returncode == 0 and lines:
                if (use_cookies, client) != (has_cookies, "") and (use_cookies, client) != self._yt_way:
                    self.log(f"found the stream via {client or 'the default'} player"
                             + ("" if use_cookies else " without cookies"))
                self._yt_way = (use_cookies, client) if "youtube" in url else None
                break
            text = (r.stderr or r.stdout).strip()
            texts.append(text)
            if not any(m in text for m in YT_RETRY_ON):
                break  # not live, sign-in, removed...: other player apps won't change that
        else:
            lines = []
        if not lines:
            text = "\n".join(texts)
            err = texts[-1].splitlines() if texts else []
            errors = [l for l in err if l.startswith("ERROR")] or err[-1:]
            if "youtube" in url and (any(m in text for m in YT_RETRY_ON) or "JavaScript runtime" in text
                                     or "n challenge" in text or "Sign in to confirm" in text):
                raise LookupError(youtube_diagnosis(text, has_cookies, len(texts)) + " Details: " + (errors[-1][:200] if errors else ""))
            raise LookupError(errors[-1][:300] if errors else "no stream found")
        return ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "30"], lines[0]

    def _record_loop(self) -> None:
        backoff = 15
        while not self.stop_event.is_set():
            self._set("resolving", "Finding the live stream…")
            try:
                opts, src = self.resolve()
            except LookupError as exc:
                text = str(exc)
                waiting = re.search(r"not (currently )?live|will begin|premieres|offline|no stream|does not exist", text, re.I)
                self._set("waiting", "The channel isn't live right now. Checking again shortly." if waiting
                          else "Couldn't open the stream. Retrying.", "" if waiting else text)
                self.log(f"resolve failed: {text}")
                if waiting:
                    notify.resolved(self._alert_key(), f"{self._alert_name()}: channel went offline",
                                    "Not an error. Recording resumes when they go live.")
                else:
                    notify.problem(self._alert_key(), f"{self._alert_name()} isn't recording",
                                   text.split(" Details:")[0][:300], after_s=600)
                self.stop_event.wait(backoff)
                backoff = min(300, backoff * 2)
                continue
            except Exception as exc:
                self._set("error", "Can't start recording.", str(exc))
                self.log(f"resolve error: {exc}")
                notify.problem(self._alert_key(), f"{self._alert_name()} can't start recording", str(exc)[:300], after_s=600)
                self.stop_event.wait(120)
                continue
            backoff = 15
            pattern = str(self.seg_dir / "%Y%m%dT%H%M%SZ.ts")
            cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *opts, "-i", src,
                   "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "segment",
                   "-segment_time", str(int(self.cfg["segment_seconds"])), "-segment_format", "mpegts",
                   "-reset_timestamps", "1", "-strftime", "1", pattern]
            env = {**os.environ, "TZ": "UTC"}
            self.log("recording started")
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env)
            self._set("recording", "Recording.")
            self.status["last_error"] = ""  # it works again: old errors are history (still in watch.log)
            last_size, last_change, cleared = -1, time.time(), False
            while self.proc.poll() is None and not self.stop_event.is_set():
                self.stop_event.wait(5)
                cur = self._newest_segment()
                self.status["current_segment"] = cur.name if cur else None
                size = cur.stat().st_size if cur else 0
                if size != last_size:
                    if last_size > 0 and not cleared:  # video is really coming in again
                        cleared = True
                        notify.resolved(self._alert_key(), f"{self._alert_name()} is recording again")
                    last_size, last_change = size, time.time()
                elif time.time() - last_change > STALL_SECONDS:
                    self.log("stream stalled; restarting recorder")
                    self._set("reconnecting", "Stream stalled. Reconnecting…")
                    self._kill()
                    break
            if self.stop_event.is_set():
                break
            err = (self.proc.stderr.read() if self.proc.stderr else "")[-300:].strip()
            self.status["current_segment"] = None
            self._set("reconnecting", "Stream ended or dropped. Reconnecting…", err)
            self.log(f"recorder exited {self.proc.returncode}: {err}")
            self.stop_event.wait(10)

    def _newest_segment(self) -> Path | None:
        segs = sorted(p for p in self.seg_dir.iterdir() if SEG_RE.match(p.name))
        return segs[-1] if segs else None

    # ---------- windower
    def completed_segments(self) -> list[dict]:
        names = sorted(p.name for p in self.seg_dir.iterdir() if SEG_RE.match(p.name))
        recording = self.proc is not None and self.proc.poll() is None
        if recording and names:
            names = names[:-1]  # the newest file is still being written
        out = []
        for n in names:
            if n not in self.durations:
                d = probe_duration(self.seg_dir / n)
                if d <= 0:
                    continue
                self.durations[n] = round(d, 3)
            out.append({"name": n, "start": seg_start(n), "dur": self.durations[n]})
        return out

    def _window_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.window_tick()
                self.retention_tick()
            except Exception as exc:  # keep the watch alive; show the problem
                self.status["last_error"] = f"{iso(utcnow())} window: {exc}"[:400]
                self.log(f"window error: {exc}")
            self.stop_event.wait(20)

    def _pending_jobs(self) -> int:
        n = 0
        for w in self.state["windows"]:
            if w.get("status") in ("queued", "running"):
                w["status"] = self.job_status(w["job"]) or w["status"]
                n += w["status"] in ("queued", "running")
        return n

    def window_tick(self, flush: bool = False) -> dict | None:
        with self.tick_lock:
            return self._window_tick(flush)

    def _window_tick(self, flush: bool) -> dict | None:
        segs = self.completed_segments()
        done = set(self.state["processed"]) | set(self.state["skipped"])
        new = [s for s in segs if s["name"] not in done]
        if not new:
            return None
        if self._pending_jobs() >= int(self.cfg["max_pending_jobs"]):
            backlog = sum(s["dur"] for s in new)
            self.status["message"] = f"Processing is behind ({backlog / 3600:.1f} h waiting). New windows wait for the queue."
            if backlog > float(self.cfg["max_backlog_hours"]) * 3600:  # drop the oldest hour so we stay near live
                drop = []
                acc = 0.0
                for s in new:
                    if acc >= 3600:
                        break
                    drop.append(s["name"])
                    acc += s["dur"]
                self.state["skipped"].extend(drop)
                self._save_state()
                self.log(f"backlog too large; skipped {len(drop)} segments")
            return None
        window_s = float(self.cfg["window_minutes"]) * 60
        # take new segments up to the window length, stopping at a gap
        take, total = [], 0.0
        for s in new:
            if take and (s["start"] - (take[-1]["start"] + timedelta(seconds=take[-1]["dur"]))).total_seconds() > GAP_TOLERANCE:
                break
            take.append(s)
            total += s["dur"]
            if total >= window_s:
                break
        hit_gap = len(take) < len(new) and total < window_s
        stream_idle = self.status["state"] in ("waiting", "stopped", "error") or flush
        if total < window_s and not hit_gap and not (stream_idle and total >= float(self.cfg["min_flush_seconds"])):
            return None  # wait for a full hour of footage
        # overlap: the end of the previous processed footage, if it is continuous with this window
        overlap, ov_total = [], 0.0
        by_name = {s["name"]: s for s in segs}
        for name in reversed(self.state["processed"]):
            s = by_name.get(name)
            if s is None:
                break
            nxt = overlap[0] if overlap else take[0]
            if (nxt["start"] - (s["start"] + timedelta(seconds=s["dur"]))).total_seconds() > GAP_TOLERANCE:
                break
            overlap.insert(0, s)
            ov_total += s["dur"]
            if ov_total >= float(self.cfg["overlap_minutes"]) * 60:
                break
        parts = overlap + take
        start = parts[0]["start"]
        out = self.win_dir / f"window_{start.strftime('%Y%m%dT%H%M%SZ')}.mp4"
        lst = self.win_dir / (out.stem + ".txt")
        lst.write_text("".join(f"file '{(self.seg_dir / p['name']).as_posix()}'\n" for p in parts), encoding="utf-8")
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                            "-i", str(lst), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-bsf:a", "aac_adtstoasc",
                            "-movflags", "+faststart", str(out)], capture_output=True, text=True, timeout=1800)
        lst.unlink(missing_ok=True)
        if r.returncode != 0:
            raise RuntimeError("couldn't join segments: " + r.stderr[-200:])
        end = take[-1]["start"] + timedelta(seconds=take[-1]["dur"])
        spec = {k: self.cfg[k] for k in ("campaign", "clips_per_window", "layout", "cam", "crop_x", "director",
                                          "whisper_model", "language")}
        spec.update({"input_path": str(out), "skip_before": round(ov_total, 1), "source_started_at": iso(start),
                     "label": f"Live · {self.cfg.get('name') or self.id} · {start:%b %d %H:%M}–{end:%H:%M} UTC",
                     "cleanup": True})
        avoid = []  # moments you already clipped with Clip now: don't make them twice
        for o in self.state.get("ondemand", []):
            a, b = datetime.fromisoformat(o["start"]), datetime.fromisoformat(o["end"])
            if b > start and a < end:
                avoid.append(f"{max(0.0, (a - start).total_seconds()):.1f}-{(b - start).total_seconds():.1f}")
        if avoid:
            spec["avoid"] = ";".join(avoid[-20:])
        # falling behind on the CPU: switch this window to the faster model until we catch up
        from .transcribe import engine
        remaining = sum(s["dur"] for s in new) - total
        if engine()[0] == "local" and remaining > 3600 and spec.get("whisper_model") in ("", "small", "medium"):
            spec["whisper_model"] = "base"
            self.status["message"] = (f"{remaining / 3600:.1f} h of footage waiting: using the faster 'base' model until "
                                      "caught up. A Groq key (.\\clip.cmd -SetKey -Provider groq) avoids this.")
            self.log("behind: using base model for this window")
        job = self.submit(spec)
        win = {"file": out.name, "start": iso(start), "end": iso(end), "minutes": round((total + ov_total) / 60, 1),
               "overlap_minutes": round(ov_total / 60, 1), "job": job, "status": "queued", "made_at": iso(utcnow()),
               "spec": spec}
        self.state["processed"].extend(s["name"] for s in take)
        self.state["windows"].append(win)
        self.state["windows"] = self.state["windows"][-200:]
        self._save_state()
        self.log(f"window {out.name} ({win['minutes']} min) queued as job {job}")
        return win

    # ---------- retention
    def retention_tick(self) -> None:
        with self.tick_lock:
            self._retention_tick()

    def _retention_tick(self) -> None:
        cutoff = utcnow() - timedelta(hours=float(self.cfg["keep_hours"]))
        processed = set(self.state["processed"]) | set(self.state["skipped"])
        keep_tail = set(self.state["processed"][-3:])  # needed for the next window's overlap
        for p in self.seg_dir.iterdir():
            m = SEG_RE.match(p.name)
            if m and p.name in processed and p.name not in keep_tail and seg_start(p.name) < cutoff:
                p.unlink(missing_ok=True)
                self.durations.pop(p.name, None)
        for w in self.state["windows"]:
            f = self.win_dir / w["file"]
            if f.exists() and w.get("status") in ("done", "failed") and \
                    datetime.fromisoformat(w["end"]) < cutoff:
                f.unlink(missing_ok=True)
                w["deleted"] = True
        for o in self.state.get("ondemand", []):  # Clip now sources: the clip keeps its own copy for edits
            f = self.dir / "ondemand" / o["file"]
            if f.exists() and self.job_status(o.get("job", "")) in ("done", "failed", "cancelled", "unknown") and \
                    datetime.fromisoformat(o["made_at"]) < utcnow() - timedelta(hours=1):
                f.unlink(missing_ok=True)
        self._save_state()

    # ---------- Clip now and the live viewer
    def _segments_between(self, start: datetime, end: datetime) -> list[tuple[str, float, float]]:
        """(segment name, in-point, out-point) covering start..end, the newest file included while it's written."""
        names = sorted(p.name for p in self.seg_dir.iterdir() if SEG_RE.match(p.name))
        out = []
        for i, n in enumerate(names):
            s0 = seg_start(n)
            nxt = seg_start(names[i + 1]) if i + 1 < len(names) else None
            dur = self.durations.get(n) or ((nxt - s0).total_seconds() if nxt else (utcnow() - s0).total_seconds())
            s1 = s0 + timedelta(seconds=dur)
            if s1 <= start or s0 >= end:
                continue
            out.append((n, max(0.0, (start - s0).total_seconds()), min(dur, (end - s0).total_seconds())))
        return out

    def recorded_until(self) -> datetime | None:
        """About how far the recording has got (a few seconds of buffering behind the wall clock)."""
        if self.status.get("state") != "recording":
            return None
        return utcnow() - timedelta(seconds=4)

    def _auto_loop(self) -> None:
        from .autoclip import AutoClipper
        self.auto = AutoClipper(self)
        self.auto.run()

    def clip_now(self, at: datetime | None = None, seconds: float = 60, after: float = 2.0, reason: str = "",
                 auto: bool = False) -> dict:
        """Clip the last `seconds` before `at` (default: now) as one clip, ahead of the regular windows."""
        seconds = max(10.0, min(180.0, float(seconds)))
        edge = self.recorded_until()
        if edge is None:
            raise ValueError("This stream isn't recording right now")
        end = min(edge, (at or edge) + timedelta(seconds=after))
        start = end - timedelta(seconds=seconds)
        parts = self._segments_between(start, end)
        if not parts:
            raise ValueError("That part of the stream isn't recorded (it may be older than the footage kept)")
        got = sum(b - a for _, a, b in parts)
        if got < min(10.0, seconds * 0.5):
            raise ValueError("Not enough footage recorded yet. Try again in a few seconds.")
        start = end - timedelta(seconds=got)
        d = self.dir / "ondemand"
        d.mkdir(exist_ok=True)
        out = d / f"clipnow_{end.strftime('%Y%m%dT%H%M%SZ')}.mp4"
        lst = d / (out.stem + ".txt")
        lst.write_text("".join(f"file '{(self.seg_dir / n).as_posix()}'\ninpoint {a:.3f}\noutpoint {b:.3f}\n"
                               for n, a, b in parts), encoding="utf-8")
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                            "-i", str(lst), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-bsf:a", "aac_adtstoasc",
                            "-movflags", "+faststart", str(out)], capture_output=True, text=True, timeout=300)
        lst.unlink(missing_ok=True)
        if r.returncode != 0 or not out.is_file():
            raise RuntimeError("couldn't cut the clip: " + r.stderr[-200:])
        spec = {k: self.cfg[k] for k in ("campaign", "layout", "cam", "crop_x", "director", "whisper_model", "language")}
        spec.update({"input_path": str(out), "clips": 1, "whole": True, "priority": True, "source_started_at": iso(start),
                     "label": f"{'Auto-clip' if auto else 'Clip now'} · {self.cfg.get('name') or self.id} · {end:%b %d %H:%M:%S} UTC",
                     "cleanup": True, "auto": auto,
                     "note": (f"Auto-clipped: {reason}" if auto else "Clipped on demand from the live stream")[:200]})
        job = self.submit(spec)
        o = {"file": out.name, "start": iso(start), "end": iso(end), "seconds": round(got, 1), "job": job,
             "made_at": iso(utcnow()), **({"auto": True, "reason": reason} if auto else {})}
        with self.tick_lock:
            self.state.setdefault("ondemand", []).append(o)
            self.state["ondemand"] = self.state["ondemand"][-100:]
            self._save_state()
        self.log(f"{'auto-clip' if auto else 'clip now'}: {got:.0f} s ending {iso(end)} queued as job {job}")
        return o

    def watch_from(self, back: float = 8.0) -> datetime:
        """Where the live viewer starts: a few seconds behind what's recorded, so it doesn't run dry."""
        edge = self.recorded_until()
        if edge is None:
            raise ValueError("This stream isn't recording right now")
        return edge - timedelta(seconds=max(2.0, min(60.0, float(back))))

    def watch_command(self, start: datetime) -> list[str]:
        """FFmpeg that plays the recording from `start` as fragmented MP4 a browser can play, following the file
        as it grows. It ends when the recorder moves to the next segment file; the page then reconnects."""
        parts = self._segments_between(start, utcnow() + timedelta(hours=1))
        if not parts:
            raise ValueError("Nothing recorded at that time")
        name, offset, _ = parts[0]
        return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-follow", "1", "-rw_timeout", "8000000",
                "-ss", f"{offset:.2f}", "-i", str(self.seg_dir / name), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                "-bsf:a", "aac_adtstoasc", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]

    # ---------- reporting
    def check(self) -> dict:
        """Is picture and sound really being captured? Grabs a frame and measures loudness of the newest footage."""
        segs = sorted(self.seg_dir.glob("*.ts"))
        if not segs:
            raise ValueError("Nothing recorded yet. If it says 'Waiting for the stream', the channel isn't live.")
        f = segs[-1]
        dur = probe_duration(f)
        if dur < 4 and len(segs) > 1:  # a brand-new file: look at the one before
            f, dur = segs[-2], probe_duration(segs[-2])
        age = time.time() - segs[-1].stat().st_mtime
        at = max(0.0, dur - 12)
        frame = self.dir / "check.jpg"
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(f), "-frames:v", "1",
                        "-vf", "scale=640:-2", "-q:v", "4", str(frame)], capture_output=True, timeout=60)
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{at:.2f}", "-t", "10", "-i", str(f), "-vn",
                            "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
        mean = re.search(r"mean_volume:\s*(-?[\d.]+|-inf)", r.stderr or "")
        peak = re.search(r"max_volume:\s*(-?[\d.]+|-inf)", r.stderr or "")
        num = lambda m: None if not m or m.group(1) == "-inf" else float(m.group(1))
        pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,r_frame_rate",
                             "-of", "json", str(f)], capture_output=True, text=True, timeout=60)
        try:
            streams = json.loads(pr.stdout or "{}").get("streams", [])
        except ValueError:
            streams = []
        v = next((x for x in streams if x.get("codec_type") == "video"), {})
        fps = v.get("r_frame_rate", "0/1").split("/")
        mean_db, peak_db = num(mean), num(peak)
        return {"at": iso(utcnow()), "file": f.name, "seconds_since_write": round(age, 1),
                "frame": frame.is_file(), "width": v.get("width"), "height": v.get("height"),
                "fps": round(int(fps[0]) / max(1, int(fps[1] or 1))) if fps[0].isdigit() else None,
                "has_audio": any(x.get("codec_type") == "audio" for x in streams),
                "mean_db": mean_db, "peak_db": peak_db,
                "audio_ok": mean_db is not None and mean_db > -60,
                "growing": age < 30}

    def info(self) -> dict:
        segs = [p for p in self.seg_dir.iterdir() if SEG_RE.match(p.name)] if self.seg_dir.exists() else []
        disk = sum(p.stat().st_size for p in segs) + sum(p.stat().st_size for p in self.win_dir.glob("*.mp4"))
        done = set(self.state["processed"]) | set(self.state["skipped"])
        backlog = sum(self.durations.get(p.name, 0) for p in segs if p.name not in done)
        wins = self.state["windows"][-8:]
        for w in wins:
            if w.get("status") in ("queued", "running"):
                w["status"] = self.job_status(w["job"]) or w["status"]
        wins = [{k: v for k, v in w.items() if k != "spec"} for w in wins]
        ondemand = [{**o, "status": self.job_status(o.get("job", ""))} for o in self.state.get("ondemand", [])[-5:]]
        return {"id": self.id, "config": self.cfg, **self.status, "segments": len(segs),
                "disk_gb": round(disk / 1e9, 2), "backlog_minutes": round(backlog / 60, 1),
                "windows": list(reversed(wins)), "windows_total": len(self.state["windows"]),
                "skipped_segments": len(self.state["skipped"]), "ondemand": list(reversed(ondemand)),
                "auto": self.auto.public() if getattr(self, "auto", None) else {"on": bool(self.cfg.get("auto_clip"))}}


class LiveManager:
    """Keeps the watch list in DATA/live/watches.json and runs the active ones."""

    def __init__(self, data: Path, submit, job_status):
        self.data, self.submit, self.job_status = data, submit, job_status
        self.path = data / "live" / "watches.json"
        self.watches: dict[str, LiveWatch] = {}
        self.lock = threading.Lock()
        for cfg in self._load():
            if cfg.get("active"):
                self._run(cfg)

    def _load(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")).get("watches", [])
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"watches": items}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _run(self, cfg: dict) -> None:
        w = LiveWatch(self.data, cfg, self.submit, self.job_status)
        self.watches[cfg["id"]] = w
        w.start()

    def start(self, cfg: dict) -> dict:
        url = normalize_url(str(cfg.get("url", "")))
        if not (re.match(r"^(https?|rtmp|rtsp|srt)://", url) or url.startswith("test-file:")):
            raise ValueError("Paste a live link: https://www.youtube.com/@channel/live or a Twitch channel / pop-out link")
        clean = {"id": cfg.get("id") or uuid.uuid4().hex[:8], "name": str(cfg.get("name") or "")[:60],
                 "campaign": cfg["campaign"], "url": url, "active": True, "created_at": iso(utcnow())}
        for k, default in DEFAULTS.items():
            if cfg.get(k) not in (None, ""):
                clean[k] = as_bool(cfg[k]) if isinstance(default, bool) else (
                    type(default)(cfg[k]) if not isinstance(default, str) else str(cfg[k]))
        if not 60 <= int(clean.get("segment_seconds", 600)) <= 1800 and not url.startswith("test-file:"):
            raise ValueError("Segment length must be 1–30 minutes")
        if not 10 <= float(clean.get("window_minutes", 60)) <= 180 and not url.startswith("test-file:"):
            raise ValueError("Window must be 10–180 minutes")
        with self.lock:
            dup = next((c for c in self._load() if c["id"] != clean["id"] and c.get("active", True)
                        and normalize_url(c.get("url", "")).rstrip("/").lower() == url.rstrip("/").lower()), None)
            if dup:
                raise ValueError(f"Already watching {url} ({dup.get('name') or dup['campaign']})")
            items = [c for c in self._load() if c["id"] != clean["id"]] + [clean]
            self._save(items)
            if clean["id"] in self.watches:
                self.watches[clean["id"]].stop()
            self._run(clean)
        return self.watches[clean["id"]].info()

    def stop(self, wid: str) -> dict:
        with self.lock:
            items = self._load()
            for c in items:
                if c["id"] == wid:
                    c["active"] = False
            self._save(items)
            w = self.watches.get(wid)
            if w is None:
                raise KeyError("No such live watch")
            w.stop()
            notify.forget(f"live:{wid}")  # you stopped it: not a problem to alert about
            threading.Thread(target=lambda: w.window_tick(flush=True), daemon=True).start()  # process the tail
            return w.info()

    def delete(self, wid: str) -> None:
        """Stop the recorder, forget the watch and delete its raw footage. Clips already made are kept."""
        with self.lock:
            items = self._load()
            if not any(c["id"] == wid for c in items):
                raise KeyError("No such live watch")
            self._save([c for c in items if c["id"] != wid])
            w = self.watches.pop(wid, None)
        if w is not None:
            w.stop()
        notify.forget(f"live:{wid}")
        shutil.rmtree(self.data / "live" / wid, ignore_errors=True)

    def update(self, wid: str, changes: dict) -> dict:
        """Edit a watch's settings. Clip settings apply from the next batch of clips without touching the
        recording; a new link or quality restarts the recorder (a few seconds of stream are missed)."""
        with self.lock:
            items = self._load()
            cfg = next((c for c in items if c["id"] == wid), None)
            if cfg is None:
                raise KeyError("No such live watch")
            new = {**DEFAULTS, **cfg}
            for k, v in changes.items():
                if k == "url":
                    if str(v).strip() in ("", cfg["url"]):
                        continue  # unchanged
                    url = normalize_url(str(v))
                    if not re.match(r"^(https?|rtmp|rtsp|srt)://", url):
                        raise ValueError("Paste a live link: https://www.youtube.com/@channel/live or a Twitch link")
                    new["url"] = url
                elif k == "name":
                    new["name"] = str(v or "")[:60]
                elif k == "campaign":
                    new["campaign"] = str(v)
                elif k in DEFAULTS and isinstance(DEFAULTS[k], bool):
                    new[k] = as_bool(v)
                elif k in DEFAULTS and k not in ("segment_seconds", "max_pending_jobs", "min_flush_seconds"):
                    d = DEFAULTS[k]
                    try:
                        new[k] = d if v in (None, "") and not isinstance(d, str) else (str(v) if isinstance(d, str) else type(d)(v))
                    except (TypeError, ValueError):
                        raise ValueError(f"{k.replace('_', ' ')} must be a number")
            if new["layout"] not in ("", "auto", "fit", "crop", "split", "stack"):
                raise ValueError("Layout must be auto, fit, crop, split or stack")
            if new["cam"] and not re.match(r"^\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*$", new["cam"]):
                raise ValueError("Facecam box must be x,y,w,h (fractions 0-1)")
            if new["layout"] == "split" and not new["cam"]:
                raise ValueError("Split layout needs the top box (e.g. the face cam): drag it on the frame or type x,y,w,h")
            if not 1 <= int(new["clips_per_window"]) <= 20:
                raise ValueError("Clips per window must be 1-20")
            if not 10 <= float(new["window_minutes"]) <= 180:
                raise ValueError("Clip every must be 10-180 minutes")
            if not 1 <= float(new["keep_hours"]) <= 72:
                raise ValueError("Keep footage must be 1-72 hours")
            if not 0 <= float(new["crop_x"]) <= 1:
                raise ValueError("Crop position must be between 0 and 1")
            if not 10 <= float(new["auto_seconds"]) <= 180:
                raise ValueError("Auto-clip length must be 10-180 seconds")
            if not 1 <= int(new["auto_max_per_hour"]) <= 30:
                raise ValueError("Auto clips per hour must be 1-30")
            new["trigger_words"] = str(new["trigger_words"])[:600]
            new["cam"] = new["cam"].replace(" ", "")
            restart = new["url"] != cfg["url"] or int(new["quality"]) != int(cfg.get("quality", DEFAULTS["quality"]))
            if not restart:
                stored = {k: v for k, v in new.items() if k in cfg or k in changes}
                self._save([stored if c["id"] == wid else c for c in items])
                w = self.watches.get(wid)
                if w is not None:
                    w.cfg.update(stored)
                    w.log("settings changed: " + ", ".join(sorted(k for k in changes if str(changes[k]) != str(cfg.get(k)))))
                    return w.info()
        if restart:
            return self.start({**new, "active": cfg.get("active", True)})
        return {"id": wid, "config": new}

    def clear_error(self, wid: str) -> dict:
        w = self.watches.get(wid)
        if w is None:
            raise KeyError("No such live watch")
        w.status["last_error"] = ""
        return w.info()

    def check(self, wid: str) -> dict:
        w = self.watches.get(wid)
        if w is None:
            raise KeyError("No such live watch")
        return w.check()

    def get(self, wid: str) -> "LiveWatch":
        w = self.watches.get(wid)
        if w is None:
            raise KeyError("No such live watch")
        return w

    def clip_now(self, wid: str, at: datetime | None = None, seconds: float = 60) -> dict:
        return self.get(wid).clip_now(at, seconds)

    def resume(self, wid: str) -> dict:
        for c in self._load():
            if c["id"] == wid:
                return self.start({**c, "active": True})
        raise KeyError("No such live watch")

    def list(self) -> list[dict]:
        out = []
        for c in self._load():
            w = self.watches.get(c["id"])
            if w:
                out.append(w.info())
            else:
                out.append({"id": c["id"], "config": c, "state": "stopped", "since": None, "message": "Stopped.",
                            "last_error": "", "segments": 0, "disk_gb": 0, "backlog_minutes": 0, "windows": [],
                            "windows_total": 0, "skipped_segments": 0})
        return out
