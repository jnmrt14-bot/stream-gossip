"""What's hot for a project right now, so clips are about what people are talking about.

A trend brief per project (data/trends/<project>.json), refreshed every few hours while the
project is active, or on demand from the dashboard:

  1. view scan (yt-dlp, no API key): the most-viewed recent videos about the show on YouTube,
     plus the recent uploads of rival clip accounts you've confirmed
  2. the AI director, with web search, reads that list and the news/fan chatter and writes:
       topics     storylines and fights people are discussing, with how hot they are (1-5)
       people     who's being talked about, with the names fans use
       phrases    slang and lines people are repeating
       upcoming   what's coming (nominations, eliminations, guests, streams) and when
       working    what's getting views in this niche: topics, title styles, lengths
       rivals     big clip accounts for this show (suggestions until you confirm them)
  3. moment picking, titles and live clipping read the brief (context() and terms())

Your own notes on the brief count more than what the AI found.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REFRESH_HOURS = 6
RETRY_HOURS = 2
SCAN_DAYS = 7


def now() -> datetime:
    return datetime.now(timezone.utc)


def _when(v) -> datetime | None:
    """A run's created_at: 20261119T214854Z or ISO."""
    for fmt in ("%Y%m%dT%H%M%SZ",):
        try:
            return datetime.strptime(str(v), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        t = datetime.fromisoformat(str(v))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _path(data: Path, cid: str) -> Path:
    if not re.match(r"^[A-Za-z0-9_-]{1,80}$", cid or ""):
        raise ValueError("Bad project id")
    return data / "trends" / f"{cid}.json"


def load(data: Path, cid: str) -> dict:
    try:
        return json.loads(_path(data, cid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(data: Path, cid: str, d: dict) -> None:
    p = _path(data, cid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def set_user(data: Path, cid: str, notes: str | None = None, rivals: list[str] | None = None) -> dict:
    """Your own additions: notes (count more than the AI's findings) and confirmed rival accounts."""
    d = load(data, cid)
    if notes is not None:
        d["notes"] = str(notes)[:2000]
    if rivals is not None:
        clean = []
        for r in rivals:
            r = str(r).strip()
            if r and r not in clean and re.match(r"^(https?://\S+|@?[A-Za-z0-9_.-]{2,40})$", r):
                clean.append(r)
        d["rivals"] = clean[:12]
    save(data, cid, d)
    return d


# ---------------------------------------------------------------- 1. view scan
def _ytdlp(target: str, limit: int, timeout: int = 90) -> list[dict]:
    if shutil.which("yt-dlp") is None:
        return []
    try:
        r = subprocess.run(["yt-dlp", "--no-warnings", "--flat-playlist", "-J", "--playlist-end", str(limit), target],
                           capture_output=True, text=True, timeout=timeout)
        d = json.loads(r.stdout or "{}")
    except Exception:  # a scan is best-effort: one failing source must not stop the brief
        return []
    out = []
    for e in (d.get("entries") or []) if isinstance(d, dict) else []:
        if not isinstance(e, dict) or not e.get("title"):
            continue
        out.append({"title": str(e["title"])[:200], "views": e.get("view_count"),
                    "channel": e.get("channel") or e.get("uploader") or "",
                    "seconds": e.get("duration"), "url": e.get("url") or e.get("webpage_url") or "",
                    "uploaded": e.get("upload_date") or e.get("timestamp")})
    return out


def _rival_url(r: str) -> str:
    if r.startswith("http"):
        return r
    h = r.lstrip("@")
    return f"https://www.youtube.com/@{h}/shorts"


def scan(project: dict, rivals: list[str], fetch=_ytdlp) -> dict:
    """Most-viewed recent videos about the show, and what confirmed rivals posted lately."""
    name = (project.get("name") or "").strip()
    terms = [name] + [t for t in (project.get("creator") or "").split() if t.startswith("@")][:1]
    search = []
    for q in [t for t in terms if t][:2]:
        search += fetch(f"ytsearchdate40:{q}", 40)
    seen, top = set(), []
    for v in sorted(search, key=lambda v: -(v.get("views") or 0)):
        key = v["url"] or v["title"]
        if key not in seen:
            seen.add(key)
            top.append(v)
    rival_posts = {}
    for r in rivals[:8]:
        items = fetch(_rival_url(r), 30)
        if items:
            rival_posts[r] = sorted(items, key=lambda v: -(v.get("views") or 0))[:10]
    return {"top": top[:25], "rivals": rival_posts, "at": now().isoformat(timespec="seconds")}


# ---------------------------------------------------------------- 2. the brief
BRIEF = """You keep a short-form clipping channel ahead of the conversation. Write today's trend brief for:
Project: {name}  ·  creator/show account: {creator}  ·  content: {content_type}  ·  language: {language}
{search_note}

Most-viewed recent videos about it on YouTube (title · views · channel · seconds):
{top}

Recent uploads of rival clip accounts (title · views):
{rivals}

The owner's own notes (these win over anything you find): {notes}

Reply with JSON only:
{{"summary": "two sentences: what people are talking about right now",
"topics": [{{"name": "a storyline, fight or moment people discuss", "why": "one line", "heat": 1-5}}],
"people": [{{"name": "as fans write it", "aka": ["nicknames", "other spellings"], "why": "why they're talked about now"}}],
"phrases": ["slang, catchphrases or lines people are repeating"],
"upcoming": [{{"what": "nomination, elimination, guest, collab, scheduled stream...", "when": "date or 'tonight', 'this week'"}}],
"working": ["what's getting views in this niche: topics, title styles, lengths (from the view numbers above)"],
"rivals": ["handles of the biggest clip accounts posting this show (YouTube or TikTok, with @)"],
"sources": [{{"title": "...", "url": "https://..."}}]}}
Up to 8 topics, 10 people, 10 phrases, 5 upcoming, 5 working, 6 rivals. Only include what you found or saw in the
numbers above; leave a list empty rather than guess. Write names exactly as fans do."""


def _lines(items: list[dict], n: int) -> str:
    return "\n".join(f"- {v['title']} · {v.get('views') or '?'} · {v.get('channel', '')} · {v.get('seconds') or '?'}"
                     for v in items[:n]) or "none found"


def build(project: dict, scan_result: dict, notes: str = "", max_searches: int = 5,
          bad_reply: Path | None = None) -> dict:
    from . import director
    p = director.provider()
    if p is None:
        raise director.DirectorError("Trend briefs need the AI director (an Anthropic or OpenAI key)")
    use_search = p[0] == "anthropic"
    rivals = "\n".join(f"{r}:\n" + _lines(v, 6) for r, v in (scan_result.get("rivals") or {}).items()) or "none confirmed yet"
    prompt = BRIEF.format(
        name=project.get("name") or project.get("id"), creator=project.get("creator") or "?",
        content_type=project.get("content_type") or project.get("niche") or "?", language=project.get("language") or "?",
        search_note=(f"Search the web first (up to {max_searches} searches: news, fan pages, social posts from the last few "
                     "days about the show and its people)." if use_search else "Use the view numbers and what you know."),
        top=_lines(scan_result.get("top") or [], 25), rivals=rivals, notes=notes or "none")
    with director.kind("trends"):
        raw = _brief_call(director, prompt, use_search, max_searches)
        try:
            d = director.parse_json(raw)
        except director.DirectorError:
            if bad_reply:  # kept so the cause can be seen; the next good brief doesn't remove it
                bad_reply.parent.mkdir(parents=True, exist_ok=True)
                bad_reply.write_text(raw or "", encoding="utf-8")
            d = director.parse_json(_fix_json(director, raw))
    return _clean_brief(d, p, use_search)


FIX = """This was meant to be one JSON object but it doesn't parse (often an unescaped " inside a string, or text
around it). Reply with the same content as one valid JSON object and nothing else. Keep every field and value;
escape quotes inside strings as \\".

{raw}"""


def _fix_json(director, raw: str) -> str:
    """One cheap retry with the fast model and no web search: rewrite a broken reply as valid JSON."""
    prompt = FIX.format(raw=(raw or "")[:20000])
    if director.provider()[0] == "anthropic":
        return director._ask_anthropic(prompt, 6000, model=director.fast_model())[0]
    return director._ask(prompt, 6000)


def _brief_call(director, prompt: str, use_search: bool, max_searches: int) -> str:
    if use_search:
        raw, _ = director._ask_anthropic(prompt, 4000, tools=[{"type": "web_search_20250305", "name": "web_search",
                                                               "max_uses": max_searches}], timeout=180)
    else:
        raw = director._ask(prompt, 4000)
    return raw


def _clean_brief(d: dict, p, use_search: bool) -> dict:
    def strs(v, n, k=200):
        return [str(x).strip()[:k] for x in (v if isinstance(v, list) else []) if str(x).strip()][:n]

    def objs(v, n, keys):
        return [{k: (x.get(k) if k != "aka" else strs(x.get(k), 6, 60)) for k in keys}
                for x in (v if isinstance(v, list) else []) if isinstance(x, dict) and x.get(keys[0])][:n]
    topics = objs(d.get("topics"), 8, ["name", "why", "heat"])
    for t in topics:
        try:
            t["heat"] = max(1, min(5, int(t.get("heat") or 3)))
        except (TypeError, ValueError):
            t["heat"] = 3
    return {"summary": str(d.get("summary") or "")[:600], "topics": topics,
            "people": objs(d.get("people"), 10, ["name", "aka", "why"]),
            "phrases": strs(d.get("phrases"), 10, 80), "upcoming": objs(d.get("upcoming"), 5, ["what", "when"]),
            "working": strs(d.get("working"), 5, 240), "rivals_suggested": strs(d.get("rivals"), 6, 60),
            "sources": [s for s in objs(d.get("sources"), 8, ["url", "title"]) if str(s.get("url", "")).startswith("http")],
            "updated_at": now().isoformat(timespec="seconds"), "model": p[1], "web_search": use_search}


def refresh(data: Path, project: dict, log=print, fetch=_ytdlp) -> dict:
    cid = project["id"]
    from . import usage
    usage.project.set(cid)
    d = load(data, cid)
    log(f"[trends] scanning views for {project.get('name') or cid}...")
    sc = scan(project, d.get("rivals") or [], fetch=fetch)
    brief = build(project, sc, d.get("notes") or "", bad_reply=data / "trends" / f"{cid}.bad-reply.txt")
    d.update(brief=brief, scan=sc, error="")
    d.pop("failed_at", None)
    save(data, cid, d)
    log(f"[trends] {cid}: {len(brief['topics'])} topics, {len(brief['people'])} people, {len(sc['top'])} top videos")
    return d


# ---------------------------------------------------------------- 3. using it
def terms(data: Path, cid: str) -> list[str]:
    """Names, nicknames, phrases and topic words to boost when they come up in a transcript."""
    d = load(data, cid)
    b = d.get("brief") or {}
    out = []
    for p in b.get("people") or []:
        out += [p.get("name") or ""] + list(p.get("aka") or [])
    out += b.get("phrases") or []
    out += [t["name"] for t in b.get("topics") or [] if (t.get("heat") or 0) >= 3 and len(t["name"].split()) <= 3]
    from .moments import normalize
    seen, keys = [], set()
    for t in out:
        t = str(t).strip().lower()
        k = normalize(t).strip()
        if len(k) >= 3 and k not in keys:  # "Vitalý" and "Vitaly" are one name
            keys.add(k)
            seen.append(t)
    return seen[:40]


def context(data: Path, cid: str, max_age_hours: float = 72) -> str:
    """The brief as text for the AI that picks moments and writes titles ("" if none or too old)."""
    d = load(data, cid)
    b = d.get("brief") or {}
    try:
        age = now() - datetime.fromisoformat(b["updated_at"])
    except (KeyError, ValueError, TypeError):
        age = None
    if not b or age is None or age > timedelta(hours=max_age_hours):
        return d.get("notes") and f"The owner's notes on what's hot: {d['notes']}" or ""
    parts = []
    if d.get("notes"):
        parts.append(f"The owner's notes (these win): {d['notes']}")
    if b.get("summary"):
        parts.append(b["summary"])
    if b.get("topics"):
        parts.append("Hot topics: " + "; ".join(f"{t['name']} (heat {t['heat']}/5: {t.get('why') or ''})" for t in b["topics"]))
    if b.get("people"):
        parts.append("People being talked about: " + "; ".join(
            p["name"] + (f" (aka {', '.join(p['aka'])})" if p.get("aka") else "") + (f": {p['why']}" if p.get("why") else "")
            for p in b["people"]))
    if b.get("phrases"):
        parts.append("Phrases people repeat: " + ", ".join(b["phrases"]))
    if b.get("working"):
        parts.append("What's getting views: " + " ".join(b["working"]))
    return "\n".join(parts)[:4000]


def matches(text: str, words: list[str]) -> list[str]:
    """Which trend terms a clip's transcript mentions."""
    from .moments import normalize  # accents and case don't matter: "Vitalý" matches "vitaly"
    low = normalize(text)
    return [w for w in words if normalize(w).strip() and normalize(w) in low][:5]


def public(data: Path, cid: str) -> dict:
    d = load(data, cid)
    sc = d.get("scan") or {}
    return {"brief": d.get("brief"), "notes": d.get("notes") or "", "rivals": d.get("rivals") or [],
            "top": (sc.get("top") or [])[:10], "scan_at": sc.get("at"), "error": d.get("error") or "",
            "running": bool(d.get("running"))}


# ---------------------------------------------------------------- background refresh
class Trends:
    """Refreshes briefs for active projects every REFRESH_HOURS, and on demand."""

    def __init__(self, store, live=None, log=print):
        self.store, self.live, self.log = store, live, log
        self.busy: set[str] = set()
        self.lock = threading.Lock()

    def active(self) -> list[dict]:
        camps = {c.get("id"): c for c in self.store.campaigns() if c.get("id") and not str(c["id"]).startswith("example")}
        recent = now() - timedelta(days=3)
        ids = set()
        watches = self.live.list() if self.live else []
        stopped = {w.get("id") for w in watches if w.get("state") in (None, "stopped") and w.get("id")}
        for m in self.store.runs():
            # clips cut from a watch the user stopped don't keep the project's brief refreshing
            src = re.search(r"/live/([^/]+)/", str(m.get("source_path") or "").replace("\\", "/"))
            if src and src.group(1) in stopped:
                continue
            t = _when(m.get("created_at"))
            if t is None or t > recent:
                ids.add(m.get("campaign"))
        for w in watches:
            if w.get("state") not in (None, "stopped"):
                ids.add((w.get("config") or {}).get("campaign"))
        return [camps[i] for i in ids if i in camps]

    def refresh_now(self, cid: str) -> bool:
        camp = next((c for c in self.store.campaigns() if c.get("id") == cid), None)
        if not camp:
            raise KeyError("Project not found")
        with self.lock:
            if cid in self.busy:
                return False
            self.busy.add(cid)

        def run():
            d = load(self.store.data, cid)
            d["running"] = True
            save(self.store.data, cid, d)
            try:
                refresh(self.store.data, camp, log=self.log)
            except Exception as exc:  # shown on the project, never crashes the dashboard
                d = load(self.store.data, cid)
                d["error"] = f"{type(exc).__name__}: {exc}"[:300]
                d["failed_at"] = now().isoformat(timespec="seconds")
                save(self.store.data, cid, d)
                self.log(f"[trends] {cid} failed: {exc}")
            finally:
                d = load(self.store.data, cid)
                d.pop("running", None)
                save(self.store.data, cid, d)
                with self.lock:
                    self.busy.discard(cid)
        threading.Thread(target=run, daemon=True).start()
        return True

    def due(self) -> list[str]:
        out = []
        for c in self.active():
            d = load(self.store.data, c["id"])
            b = d.get("brief") or {}
            try:
                age = now() - datetime.fromisoformat(b["updated_at"])
            except (KeyError, ValueError, TypeError):
                age = None
            try:  # after a failure, wait RETRY_HOURS instead of paying for web searches every loop
                if d.get("error") and now() - datetime.fromisoformat(d["failed_at"]) < timedelta(hours=RETRY_HOURS):
                    continue
            except (KeyError, ValueError, TypeError):
                pass
            if age is None or age > timedelta(hours=REFRESH_HOURS):
                out.append(c["id"])
        return out

    def loop(self) -> None:
        time.sleep(120)
        while True:
            from . import director
            if director.available():
                for cid in self.due():
                    try:
                        self.refresh_now(cid)
                    except KeyError:
                        pass
                    time.sleep(60)
            time.sleep(1800)

    def start(self) -> None:
        threading.Thread(target=self.loop, daemon=True).start()
