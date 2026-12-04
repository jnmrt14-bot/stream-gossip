"""Phone alerts for things that need you: a live recording that stopped, a failed clip job, a failed auto-post,
a TikTok draft waiting in your inbox, expiring YouTube cookies, a full disk.

Sent through ntfy (https://ntfy.sh): free, no account. Install the ntfy app, subscribe to your topic and paste the
same topic in Settings -> Phone alerts. Anyone who knows a topic name can read it, so topics are long and random.

  data/alerts.json   {"enabled", "topic", "server", "open": {key: problem}, "last_event": {key: time}, "sent": [...],
                      "feed": [...]}   feed = what the dashboard's alert overlay shows, phone alerts on or off

A problem alerts once when it has lasted a while, and once more when it's fixed (no repeat every few minutes).
One-off events (a failed job) are rate limited per key. Alerts never raise: a broken phone link can't break clipping.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SERVER = "https://ntfy.sh"
EVENT_GAP_S = 1800          # the same one-off event alerts at most every 30 minutes
TOPIC = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_SENT = 30
MAX_FEED = 50


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def _parse(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None


def new_topic() -> str:
    return "clipper-" + secrets.token_hex(6)


class Notifier:
    def __init__(self, data: Path, log=print, post=None):
        self.path = Path(data) / "alerts.json"
        self.log = log
        self.lock = threading.RLock()
        self._post = post or self._http

    # ---------- storage
    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            d = {}
        for k, v in (("enabled", False), ("topic", ""), ("server", ""), ("open", {}), ("last_event", {}), ("sent", []),
                     ("feed", [])):
            d.setdefault(k, v)
        return d

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".alerts.{secrets.token_hex(3)}.tmp")
        tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _feed(d: dict, kind: str, key: str, title: str, message: str = "") -> None:
        """kind: problem | fixed | event | info. Shown in the dashboard whether or not phone alerts are on."""
        d["feed"] = (d["feed"] + [{"id": secrets.token_hex(4), "at": _iso(), "kind": kind, "key": key,
                                   "title": title, "message": message[:300]}])[-MAX_FEED:]

    def public(self) -> dict:
        d = self.load()
        return {"enabled": bool(d["enabled"]), "topic": d["topic"], "server": d["server"] or SERVER,
                "ready": bool(d["enabled"] and d["topic"]), "suggested_topic": d["topic"] or new_topic(),
                "open": [{"key": k, **v} for k, v in d["open"].items()],
                "sent": list(reversed(d["sent"][-8:])), "feed": list(reversed(d["feed"][-20:]))}

    def configure(self, enabled=None, topic=None) -> dict:
        with self.lock:
            d = self.load()
            if topic is not None:
                topic = str(topic).strip()
                if topic and not TOPIC.match(topic):
                    raise ValueError("Topic: 8 to 64 letters, numbers, - or _ (no spaces)")
                d["topic"] = topic
            if enabled is not None:
                d["enabled"] = bool(enabled) and enabled not in ("false", "off", "0")
            if d["enabled"] and not d["topic"]:
                raise ValueError("Add a topic first")
            self._save(d)
        return self.public()

    # ---------- sending
    @staticmethod
    def _http(server: str, topic: str, title: str, message: str, priority: int, tags: list[str], click: str | None) -> None:
        body = {"topic": topic, "title": title[:120], "message": message[:1000] or title, "priority": int(priority),
                "tags": tags}
        if click:
            body["click"] = click
        req = urllib.request.Request(server.rstrip("/"), data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "clip-agent/2.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()

    def send(self, title: str, message: str = "", priority: int = 3, tags: list[str] | None = None,
             click: str | None = None, force: bool = False) -> bool:
        d = self.load()
        if not d["topic"] or not (d["enabled"] or force):
            return False
        ok, err = True, ""
        try:
            self._post(d["server"] or SERVER, d["topic"], title, message, priority, tags or [], click)
        except Exception as exc:
            ok, err = False, str(exc)[:200]
            self.log(f"[alerts] couldn't send {title!r}: {exc}")
        with self.lock:
            d = self.load()
            d["sent"] = (d["sent"] + [{"at": _iso(), "title": title, "message": message[:300], "ok": ok, "error": err}])[-MAX_SENT:]
            self._save(d)
        return ok

    def test(self) -> bool:
        if not self.load()["topic"]:
            raise ValueError("Add a topic first")
        ok = self.send("Clip Agent alerts work", "You'll get a message like this when something needs you.",
                       3, ["white_check_mark"], force=True)
        if not ok:
            raise ValueError("Couldn't reach ntfy: " + (self.load()["sent"][-1].get("error") or "unknown error"))
        return ok

    # ---------- what the rest of the app calls
    def problem(self, key: str, title: str, message: str = "", after_s: int = 600, priority: int = 4) -> bool:
        """Something is wrong. Alerts once it has lasted after_s seconds; not again until fixed and broken again."""
        with self.lock:
            d = self.load()
            o = d["open"].get(key)
            if o is None:
                o = d["open"][key] = {"since": _iso(), "notified": False}
            o.update(title=title, message=message[:300])
            since = _parse(o["since"]) or _now()
            due = not o["notified"] and (_now() - since).total_seconds() >= after_s
            if due:
                o["notified"] = True
                self._feed(d, "problem", key, title, message)
            self._save(d)
        return self.send(title, message, priority, ["warning"]) if due else False

    def resolved(self, key: str, title: str, message: str = "") -> bool:
        """It works again. Sends the all-clear only if the problem had been alerted."""
        with self.lock:
            d = self.load()
            o = d["open"].pop(key, None)
            if o is None:
                return False
            if o.get("notified"):
                self._feed(d, "fixed", key, title, message)
            self._save(d)
        return self.send(title, message or "Back to normal.", 3, ["white_check_mark"]) if o.get("notified") else False

    def forget(self, key: str) -> None:
        """Drop a problem without an all-clear (the watch was stopped or removed)."""
        with self.lock:
            d = self.load()
            if d["open"].pop(key, None) is not None:
                self._save(d)

    def is_open(self, key: str) -> bool:
        return key in self.load()["open"]

    def event(self, key: str, title: str, message: str = "", priority: int = 4, gap_s: int = EVENT_GAP_S,
              tags: list[str] | None = None, kind: str = "event") -> bool:
        """A one-off thing (a job failed). The same key alerts at most once per gap_s."""
        with self.lock:
            d = self.load()
            last = _parse(d["last_event"].get(key))
            if last and (_now() - last).total_seconds() < gap_s:
                return False
            d["last_event"][key] = _iso()
            self._feed(d, kind, key, title, message)
            if len(d["last_event"]) > 300:  # keep the file small
                d["last_event"] = dict(sorted(d["last_event"].items(), key=lambda kv: kv[1])[-200:])
            self._save(d)
        return self.send(title, message, priority, tags or ["warning"])


# ---------- module-level helpers: no-ops until the dashboard sets one up, and they never raise
_current: Notifier | None = None


def setup(data: Path, log=print) -> Notifier:
    global _current
    _current = Notifier(data, log)
    return _current


def get(data: Path | None = None) -> Notifier | None:
    if _current is not None:
        return _current
    return Notifier(data) if data is not None else None


def _safe(name: str, *args, **kwargs):
    n = _current
    if n is None:
        return False
    try:
        return getattr(n, name)(*args, **kwargs)
    except Exception as exc:  # alerts must never break recording, jobs or posting
        try:
            n.log(f"[alerts] {name} failed: {exc}")
        except Exception:
            pass
        return False


def problem(*args, **kwargs):
    return _safe("problem", *args, **kwargs)


def resolved(*args, **kwargs):
    return _safe("resolved", *args, **kwargs)


def event(*args, **kwargs):
    return _safe("event", *args, **kwargs)


def forget(*args, **kwargs):
    return _safe("forget", *args, **kwargs)
