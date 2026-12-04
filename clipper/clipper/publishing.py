"""Where clips go: posting profiles, publishing defaults, per-clip recommendations, and the queue.

Files under DATA (all optional, created on first save):
  profiles.json        {"profiles": [...]}   your accounts, several per platform, tagged by niche
  settings.json        {"publishing": {...}} posting defaults (caps, gaps, hours, warm-up)
  publish_queue.json   {"items": [...]}      what is planned / posted / skipped, per profile

Nothing here posts anything. The queue tells you what to post where and when, and
"Mark posted" logs the link so views and earnings are tracked per profile.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLATFORMS = {"tiktok": "TikTok", "youtube_shorts": "YouTube Shorts", "instagram_reels": "Instagram Reels",
             "facebook_reels": "Facebook Reels", "x": "X"}
STATUSES = ("active", "warming", "paused")

# Recommended starting points. Everything is editable on the Settings page.
DEFAULTS = {
    "timezone": "America/New_York",
    "posting_start_hour": 8,         # first post of the day, local time
    "posting_end_hour": 24,          # last slot before this hour (24 = midnight)
    "min_gap_minutes": 90,           # between two posts on the same profile
    "daily_cap": {"tiktok": 4, "instagram_reels": 3, "facebook_reels": 3, "x": 6, "youtube_shorts": 3},
    "warmup_days": 14,               # new accounts post gently for their first two weeks
    "warmup_daily_cap": 1,
    "fresh_hours": 12,               # live moments older than this are flagged as stale
    "one_profile_per_platform": True,  # never the same clip on two TikToks (duplicate-content flags)
    "min_posts_for_stats": 5,        # posts with views before a profile's own average is trusted
    "tiktok_rewards_min_seconds": 60,  # TikTok Creator Rewards pays for videos over 1 minute
    "delete_rejected_days": 1,       # rejected clips are deleted after this many days (0 = keep)
    "delete_unposted_days": 14,      # clips never queued or posted are deleted after this (0 = keep)
    "track_views": True,             # read each post's public view count once a day
    "queue_on_approve": True,        # approving a clip queues it for its recommended profiles
    "autopost": {"enabled": False, "tiktok_mode": "direct", "rights_check": "confirmed", "paused_reason": ""},
}

SLUG = re.compile(r"[^a-z0-9]+")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_time(s) -> datetime | None:
    if not s:
        return None
    s = str(s).strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$", s)
    if m:
        s = "{}-{}-{}T{}:{}:{}+00:00".format(*m.groups())
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def zone(name: str):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # no tz database in the container: Eastern standard time is close enough
        return timezone(timedelta(hours=-5))


def slug(s: str) -> str:
    return SLUG.sub("-", str(s).lower()).strip("-")[:60]


def tags(v) -> list[str]:
    """'Reality, gaming ' or ['Reality'] -> ['reality', 'gaming']"""
    items = v if isinstance(v, list) else re.split(r"[,\n]", str(v or ""))
    out = []
    for t in items:
        t = slug(t)
        if t and t not in out:
            out.append(t)
    return out


def merged_settings(raw: dict | None) -> dict:
    s = json.loads(json.dumps(DEFAULTS))
    for k, v in (raw or {}).items():
        if k in ("daily_cap", "autopost") and isinstance(v, dict):
            s[k].update(v)
        elif k in s:
            s[k] = v
    return s


def clean_settings(body: dict) -> dict:
    """Validate a settings form. Raises ValueError with a readable message."""
    s = merged_settings({})
    def whole(name, lo, hi, v):
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a whole number")
        if not lo <= n <= hi:
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return n
    if "timezone" in body:
        tz = str(body["timezone"]).strip()
        if not re.match(r"^[A-Za-z_]+(/[A-Za-z_+-]+)*$", tz):
            raise ValueError("Time zone looks wrong (e.g. America/New_York)")
        s["timezone"] = tz
    for k, name, lo, hi in [("posting_start_hour", "First post hour", 0, 23), ("posting_end_hour", "Last post hour", 1, 24),
                            ("min_gap_minutes", "Gap between posts", 0, 1440), ("warmup_days", "Warm-up days", 0, 90),
                            ("warmup_daily_cap", "Warm-up posts per day", 1, 20), ("fresh_hours", "Fresh for", 1, 168),
                            ("min_posts_for_stats", "Posts before stats count", 1, 50),
                            ("tiktok_rewards_min_seconds", "TikTok Rewards minimum", 0, 600),
                            ("delete_rejected_days", "Delete rejected clips after", 0, 365),
                            ("delete_unposted_days", "Delete unposted clips after", 0, 365)]:
        if k in body:
            s[k] = whole(name, lo, hi, body[k])
    if s["posting_end_hour"] <= s["posting_start_hour"]:
        raise ValueError("Last post hour must be after the first post hour")
    for p, v in (body.get("daily_cap") or {}).items():
        if p in PLATFORMS:
            s["daily_cap"][p] = whole(f"{PLATFORMS[p]} posts per day", 0, 50, v)
    if isinstance(body.get("autopost"), dict):
        a = body["autopost"]
        s["autopost"] = {"enabled": bool(a.get("enabled")),
                         "tiktok_mode": a.get("tiktok_mode") if a.get("tiktok_mode") in ("direct", "drafts") else "direct",
                         "rights_check": a.get("rights_check") if a.get("rights_check") in ("confirmed", "tolerated", "off")
                         else ("tolerated" if a.get("allow_tolerated") else "confirmed"),
                         "paused_reason": str(a.get("paused_reason") or "")[:400]}
    if "track_views" in body:
        s["track_views"] = bool(body["track_views"])
    if "queue_on_approve" in body:
        s["queue_on_approve"] = bool(body["queue_on_approve"])
    if "one_profile_per_platform" in body:
        s["one_profile_per_platform"] = bool(body["one_profile_per_platform"])
    return s


def clean_profile(body: dict, existing: list[dict]) -> dict:
    platform = body.get("platform")
    if platform not in PLATFORMS:
        raise ValueError("Pick a platform")
    handle = str(body.get("handle", "")).strip()
    if not handle:
        raise ValueError("Add the account handle (e.g. @alofoke.clips)")
    if platform in ("tiktok", "instagram_reels", "x") and not handle.startswith("@"):
        handle = "@" + handle
    status = body.get("status") or "active"
    if status not in STATUSES:
        raise ValueError("Status must be active, warming or paused")
    pid = str(body.get("id") or "").strip()
    old = next((p for p in existing if p["id"] == pid), None) if pid else None
    if not old:
        base = slug(f"{platform}-{handle}") or "profile"
        pid, n = base, 2
        while any(p["id"] == pid for p in existing):
            pid, n = f"{base}-{n}", n + 1
    dup = next((p for p in existing if p["id"] != pid and p["platform"] == platform
                and p["handle"].lower() == handle.lower()), None)
    if dup:
        raise ValueError(f"{handle} on {PLATFORMS[platform]} is already a profile")
    def opt_int(k, lo, hi, name):
        v = body.get(k)
        if v in (None, ""):
            return None
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a whole number or blank")
        if not lo <= n <= hi:
            raise ValueError(f"{name} must be between {lo} and {hi}")
        return n
    lang = str(body.get("language") or "").strip().lower()
    if lang and not re.match(r"^[a-z]{2}$", lang):
        raise ValueError("Language is a two-letter code (es, en) or blank")
    started = old.get("started_at") if old else None
    if status == "warming" and not (old and old.get("status") == "warming"):
        started = iso(now_utc())
    return {
        "id": pid, "platform": platform, "handle": handle,
        "niches": tags(body.get("niches")), "language": lang,
        "campaigns": [c for c in tags(body.get("campaigns"))],
        "status": status, "started_at": started or (old or {}).get("started_at") or iso(now_utc()),
        "daily_cap": opt_int("daily_cap", 0, 50, "Posts per day"),
        "min_gap_minutes": opt_int("min_gap_minutes", 0, 1440, "Gap between posts"),
        "extra_hashtags": str(body.get("extra_hashtags") or "").strip()[:300],
        "upload_post_user": re.sub(r"[^A-Za-z0-9_.@-]", "", str(body.get("upload_post_user") or ""))[:60],
        "autopost": body.get("autopost") not in (False, "false", "off", "0"),
        "notes": str(body.get("notes") or "").strip()[:500],
        "created_at": (old or {}).get("created_at") or iso(now_utc()),
    }


def effective_status(p: dict, s: dict, at: datetime) -> tuple[str, int | None]:
    """('warming', day) while inside the warm-up window, else the stored status."""
    if p.get("status") != "warming":
        return p.get("status", "active"), None
    start = parse_time(p.get("started_at")) or at
    day = (at - start).days + 1
    if day > int(s["warmup_days"]):
        return "active", None
    return "warming", day


def cap_and_gap(p: dict, s: dict, at: datetime) -> tuple[int, int]:
    st, _ = effective_status(p, s, at)
    cap = p.get("daily_cap")
    if cap is None:
        cap = s["warmup_daily_cap"] if st == "warming" else s["daily_cap"].get(p["platform"], 3)
    if st == "warming":
        cap = min(cap, s["warmup_daily_cap"])
    gap = p.get("min_gap_minutes")
    return int(cap), int(s["min_gap_minutes"] if gap is None else gap)


def profile_times(pid: str, queue: list[dict], posts: list[dict]) -> list[datetime]:
    out = []
    for q in queue:
        if q.get("profile_id") == pid and q.get("status") in ("planned", "posted", "posting", "inbox"):
            t = parse_time(q.get("posted_at") if q.get("status") == "posted" else q.get("scheduled_at"))
            if t:
                out.append(t)
    queued_posts = {q.get("post_url") for q in queue if q.get("profile_id") == pid}
    for r in posts:
        if r.get("profile_id") == pid and r.get("post_url") not in queued_posts:
            t = parse_time(r.get("posted_at"))
            if t:
                out.append(t)
    return sorted(out)


def next_slot(p: dict, s: dict, times: list[datetime], at: datetime) -> datetime | None:
    """Earliest time >= at inside posting hours, under the daily cap, and gap minutes from every other post."""
    tz = zone(s["timezone"])
    cap, gap = cap_and_gap(p, s, at)
    if cap <= 0:
        return None
    gap_td = timedelta(minutes=gap)
    t = at + timedelta(minutes=(5 - at.minute % 5) % 5)
    t = t.replace(second=0, microsecond=0)
    for _ in range(500):
        local = t.astimezone(tz)
        day0 = local.replace(hour=0, minute=0, second=0, microsecond=0)
        start = day0 + timedelta(hours=int(s["posting_start_hour"]))
        end = day0 + timedelta(hours=int(s["posting_end_hour"]))
        if local < start:
            t = start.astimezone(timezone.utc)
            continue
        if local >= end:
            t = (day0 + timedelta(days=1, hours=int(s["posting_start_hour"]))).astimezone(timezone.utc)
            continue
        same_day = [x for x in times if day0 <= x.astimezone(tz) < day0 + timedelta(days=1)]
        if len(same_day) >= cap:
            t = (day0 + timedelta(days=1, hours=int(s["posting_start_hour"]))).astimezone(timezone.utc)
            continue
        clash = [x for x in times if abs((x - t).total_seconds()) < gap_td.total_seconds()]
        if clash:
            t = max(clash) + gap_td
            continue
        return t
    return None


def profile_stats(posts: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in posts:
        pid = r.get("profile_id")
        if not pid:
            continue
        s = out.setdefault(pid, {"posts": 0, "with_views": 0, "views": 0})
        s["posts"] += 1
        if str(r.get("views", "")).isdigit():
            s["with_views"] += 1
            s["views"] += int(r["views"])
    for s in out.values():
        s["avg_views"] = round(s["views"] / s["with_views"]) if s["with_views"] else None
    return out


def clip_targets(queue: list[dict], campaign: str, run: str, clip_id: str) -> list[dict]:
    return [q for q in queue if q.get("campaign") == campaign and q.get("run") == run
            and q.get("clip_id") == clip_id and q.get("status") in ("planned", "posted", "posting", "inbox")]


def recommend(clip: dict, campaign: dict, profiles: list[dict], settings: dict, queue: list[dict],
              posts: list[dict], at: datetime | None = None) -> dict:
    """Per platform: is it allowed, and which of your profiles should get this clip, when, and why."""
    at = at or now_utc()
    s = merged_settings(settings)
    stats = profile_stats(posts)
    allowed = campaign.get("platforms") or list(PLATFORMS)
    niche = slug(campaign.get("niche") or "")
    lang = (clip.get("language") or campaign.get("language") or "").lower()
    rate_for = lambda p: float((campaign.get("platform_cpm") or {}).get(p, campaign.get("cpm_usd") or 0) or 0)
    fee = float(campaign.get("fee_pct", 10) or 0) / 100
    duration = float(clip.get("duration") or 0)
    targets = clip_targets(queue, campaign.get("id"), clip.get("run"), clip.get("id"))
    notes = []
    aired = parse_time(clip.get("aired_at"))
    if aired:
        age_h = (at - aired).total_seconds() / 3600
        if age_h > s["fresh_hours"]:
            notes.append({"tone": "warn", "text": f"Aired {int(age_h)} h ago. Live moments fade fast, so post soon or skip."})
        else:
            notes.append({"tone": "ok", "text": f"Fresh live moment ({max(1, int(age_h * 60)) if age_h < 1 else int(age_h)}"
                                               f"{' min' if age_h < 1 else ' h'} old). Post it first."})
    out = []
    for platform, label in PLATFORMS.items():
        entry = {"platform": platform, "label": label, "allowed": platform in allowed, "reason": "", "options": []}
        if not entry["allowed"]:
            entry["reason"] = "Not allowed by this campaign" + (
                " (YouTube is exclusive to the show's own channel)" if platform == "youtube_shorts"
                and "youtube" in (campaign.get("rules") or "").lower() else "")
            out.append(entry)
            continue
        cands = [p for p in profiles if p.get("platform") == platform]
        if not cands:
            entry["reason"] = "No profile yet. Add one in Settings."
            out.append(entry)
            continue
        taken = [q for q in targets if q.get("platform") == platform]
        platform_avgs = [stats[p["id"]]["avg_views"] for p in cands if stats.get(p["id"], {}).get("with_views", 0) >= s["min_posts_for_stats"]]
        for p in cands:
            st, day = effective_status(p, s, at)
            chips, warn, block = [], [], ""
            mine = next((q for q in taken if q.get("profile_id") == p["id"]), None)
            if st == "paused":
                block = "Paused"
            if p.get("campaigns") and slug(campaign.get("id", "")) not in p["campaigns"]:
                block = block or "Only posts other campaigns"
            niche_match = bool(niche and niche in (p.get("niches") or []))
            if niche_match:
                chips.append({"tone": "neutral", "text": f"Niche: {niche}"})
            elif niche and p.get("niches"):
                warn.append(f"Different niche ({', '.join(p['niches'])})")
            lang_ok = not (lang and p.get("language") and p["language"] != lang)
            if p.get("language"):
                chips.append({"tone": "neutral", "text": p["language"].upper()})
            if not lang_ok:
                warn.append(f"Profile is {p['language'].upper()}, clip is {lang.upper()}")
            if platform == "tiktok" and duration and duration <= s["tiktok_rewards_min_seconds"]:
                warn.append(f"{int(duration)} s: TikTok Creator Rewards only pays over {s['tiktok_rewards_min_seconds']} s")
            elif platform == "tiktok" and duration:
                chips.append({"tone": "neutral", "text": "Over 1 min, earns Creator Rewards"})
            if st == "warming":
                chips.append({"tone": "warn", "text": f"Warming up · day {day} of {s['warmup_days']}"})
            ps = stats.get(p["id"], {})
            if ps.get("with_views", 0) >= s["min_posts_for_stats"]:
                views, basis = ps["avg_views"], "own"
                chips.append({"tone": "neutral", "text": f"Avg {views:,} views"})
            elif platform_avgs:
                views, basis = round(sum(platform_avgs) / len(platform_avgs)), "platform"
                chips.append({"tone": "neutral", "text": f"New · {ps.get('with_views', 0)} posts with views"})
            else:
                views, basis = None, "none"
            rate = rate_for(platform)
            est = round(views / 1000 * rate * (1 - fee), 2) if views is not None and rate else None
            times = profile_times(p["id"], queue, posts)
            slot = None if (block or mine) else next_slot(p, s, times, at)
            cap, gap = cap_and_gap(p, s, at)
            tz = zone(s["timezone"])
            today = at.astimezone(tz).date()
            today_n = sum(1 for x in times if x.astimezone(tz).date() == today)
            if not block and not mine and slot is None:
                block = "No free slot in the next weeks (posts per day is 0?)"
            if taken and not mine and s["one_profile_per_platform"]:
                other = next((x for x in profiles if x["id"] == taken[0].get("profile_id")), {})
                block = block or f"Already going to {other.get('handle', 'another profile')} on {label}"
            out_opt = {"profile_id": p["id"], "handle": p["handle"], "status": st, "chips": chips, "warnings": warn,
                       "blocked": block, "scheduled_at": iso(slot) if slot else None, "today": today_n, "cap": cap,
                       "gap": gap, "views_basis": basis, "expected_views": views, "estimate_usd": est,
                       "niche_match": niche_match, "lang_ok": lang_ok,
                       "queued": {"id": mine["id"], "status": mine["status"], "scheduled_at": mine.get("scheduled_at"),
                                  "post_url": mine.get("post_url")} if mine else None,
                       "recommended": False, "selected": False}
            entry["options"].append(out_opt)
        # rank: allowed first, then niche match, language, expected value, sooner slot
        def rank(o):
            slot_t = parse_time(o["scheduled_at"]) or at + timedelta(days=365)
            return (bool(o["blocked"]) or bool(o["queued"]), not o["lang_ok"], not o["niche_match"], bool(o["warnings"]),
                    o["status"] == "warming", -(o["estimate_usd"] or 0), -(o["expected_views"] or 0), slot_t)
        entry["options"].sort(key=rank)
        best = entry["options"][0] if entry["options"] else None
        if best and not best["blocked"] and not best["queued"] and best["lang_ok"] and not taken:
            best["recommended"] = True
            best["selected"] = not (niche and best["warnings"] and not best["niche_match"])
            if best["niche_match"] and len([o for o in entry["options"] if not o["blocked"]]) > 1:
                best["chips"].insert(0, {"tone": "ok", "text": "Best match"})
        out.append(entry)
    return {"platforms": out, "notes": notes, "niche": niche, "language": lang}


class PublishStore:
    """profiles.json, settings.json and publish_queue.json, written atomically under the dashboard's lock."""

    def __init__(self, data: Path, lock, atomic_write):
        self.data, self.lock, self.write = data, lock, atomic_write

    def _read(self, name: str, key: str, default):
        p = self.data / name
        if not p.is_file():
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8")).get(key, default)
        except (json.JSONDecodeError, OSError, AttributeError):
            return default

    def _save(self, name: str, key: str, value) -> None:
        self.write(self.data / name, json.dumps({key: value}, indent=2, ensure_ascii=False))

    # profiles
    def profiles(self) -> list[dict]:
        return self._read("profiles.json", "profiles", [])

    def save_profile(self, body: dict) -> dict:
        with self.lock:
            items = self.profiles()
            p = clean_profile(body, items)
            items = [x for x in items if x["id"] != p["id"]] + [p]
            items.sort(key=lambda x: (list(PLATFORMS).index(x["platform"]), x["handle"].lower()))
            self._save("profiles.json", "profiles", items)
            return p

    def delete_profile(self, pid: str) -> None:
        with self.lock:
            items = self.profiles()
            if not any(p["id"] == pid for p in items):
                raise KeyError("Profile not found")
            planned = [q for q in self.queue() if q.get("profile_id") == pid and q.get("status") in ("planned", "posting", "inbox")]
            if planned:
                raise ValueError(f"{len(planned)} planned posts use this profile. Skip or move them first, or pause the profile.")
            self._save("profiles.json", "profiles", [p for p in items if p["id"] != pid])

    # settings
    def settings(self) -> dict:
        return merged_settings(self._read("settings.json", "publishing", {}))

    def save_settings(self, body: dict) -> dict:
        # a form only sends what it shows: keep everything else (like auto-posting) as it is; {} resets all
        s = clean_settings({**self.settings(), **body} if body else {})
        with self.lock:
            self._save("settings.json", "publishing", s)
        return s

    # queue
    def queue(self) -> list[dict]:
        return self._read("publish_queue.json", "items", [])

    def _save_queue(self, items: list[dict]) -> None:
        items.sort(key=lambda q: (q.get("status") != "planned", q.get("scheduled_at") or ""))
        self._save("publish_queue.json", "items", items)

    def add(self, clip: dict, campaign: dict, picks: list[dict], posts: list[dict] | None = None) -> list[dict]:
        """picks: [{profile_id, scheduled_at?, caption?}]. Validated against campaign platforms and the one-per-platform rule.
        The time is re-checked here: if another clip took that slot since the page loaded, it moves to the next free one."""
        if not picks:
            raise ValueError("Pick at least one profile")
        s = self.settings()
        with self.lock:
            profiles = {p["id"]: p for p in self.profiles()}
            items = self.queue()
            existing = clip_targets(items, campaign["id"], clip["run"], clip["id"])
            allowed = campaign.get("platforms") or list(PLATFORMS)
            seen_platforms = {q["platform"] for q in existing}
            added = []
            for pick in picks:
                p = profiles.get(pick.get("profile_id"))
                if not p:
                    raise ValueError("Unknown profile. Reload the page.")
                label = PLATFORMS[p["platform"]]
                if p["platform"] not in allowed:
                    raise ValueError(f"This campaign doesn't allow {label}")
                if p.get("status") == "paused":
                    raise ValueError(f"{p['handle']} is paused")
                if any(q["profile_id"] == p["id"] for q in existing + added):
                    raise ValueError(f"This clip is already queued for {p['handle']}")
                if s["one_profile_per_platform"] and p["platform"] in seen_platforms:
                    raise ValueError(f"This clip already goes to another {label} profile. "
                                     "Posting the same video on two accounts gets flagged as duplicate content.")
                seen_platforms.add(p["platform"])
                earliest = max(parse_time(pick.get("scheduled_at")) or now_utc(), now_utc() - timedelta(minutes=1))
                when = next_slot(p, s, profile_times(p["id"], items + added, posts or []), earliest) or earliest
                tail = " ".join(t for t in p.get("extra_hashtags", "").split() if t not in (clip.get("post_caption") or ""))
                caption = str(pick.get("caption") or ((clip.get("post_caption") or "") + (" " + tail if tail else ""))).strip()[:2200]
                added.append({"id": uuid.uuid4().hex[:10], "campaign": campaign["id"], "run": clip["run"],
                              "clip_id": clip["id"], "file": clip.get("file"), "thumbnail": clip.get("thumbnail"),
                              "hook": clip.get("hook"), "duration": clip.get("duration"), "aired_at": clip.get("aired_at"),
                              "profile_id": p["id"], "platform": p["platform"], "handle": p["handle"],
                              "scheduled_at": iso(when), "caption": caption, "status": "planned",
                              "post_url": "", "created_at": iso(now_utc()), "posted_at": None})
            self._save_queue(items + added)
            return added

    def get(self, qid: str) -> dict:
        q = next((x for x in self.queue() if x["id"] == qid), None)
        if not q:
            raise KeyError("Queue item not found. Reload the page.")
        return q

    def update(self, qid: str, **changes) -> dict:
        with self.lock:
            items = self.queue()
            q = next((x for x in items if x["id"] == qid), None)
            if not q:
                raise KeyError("Queue item not found. Reload the page.")
            if "scheduled_at" in changes:
                t = parse_time(changes["scheduled_at"])
                if not t:
                    raise ValueError("Pick a date and time")
                changes["scheduled_at"] = iso(t)
            if "caption" in changes:
                changes["caption"] = str(changes["caption"])[:2200]
            if "status" in changes and changes["status"] not in ("planned", "posted", "skipped", "posting", "failed", "inbox", "story"):
                raise ValueError("Unknown status")
            q.update(changes)
            self._save_queue(items)
            return q

    def remove(self, qid: str) -> None:
        with self.lock:
            items = self.queue()
            if not any(x["id"] == qid for x in items):
                raise KeyError("Queue item not found")
            self._save_queue([x for x in items if x["id"] != qid])

    def auto_queue(self, clip: dict, campaign: dict, posts: list[dict] | None = None, at: datetime | None = None) -> dict:
        """Approving a clip: queue it for the profiles the recommendations pick, at their next free slot.
        A live moment whose next slot is past twice its "fresh for" window isn't queued (it would post stale);
        returns {"added": [...], "why": "..."} with the reason when something wasn't queued."""
        at = at or now_utc()
        s = self.settings()
        if not s.get("queue_on_approve", True):
            return {"added": [], "why": "", "off": True}
        rec = recommend(clip, campaign, self.profiles(), s, self.queue(), posts or [], at)
        aired = parse_time(clip.get("aired_at"))
        stale_after = aired + timedelta(hours=2 * s["fresh_hours"]) if aired else None
        picks, why = [], []
        for e in rec["platforms"]:
            o = next((o for o in e["options"] if o["selected"]), None)
            if not o:
                continue
            slot = parse_time(o["scheduled_at"])
            if stale_after and slot and slot > stale_after:
                why.append(f"{o['handle']} has no free slot before this moment goes stale "
                           f"({2 * s['fresh_hours']} h after it aired)")
                continue
            picks.append({"profile_id": o["profile_id"], "scheduled_at": o["scheduled_at"]})
        if not picks:
            if not why and not any(o["queued"] for e in rec["platforms"] for o in e["options"]):
                why.append("no profile matches this campaign (check niches in Settings)")
            return {"added": [], "why": "; ".join(why)}
        return {"added": self.add(clip, campaign, picks, posts), "why": "; ".join(why)}

    def skip_clip(self, campaign: str, run: str, clip_id: str) -> int:
        """A rejected clip shouldn't stay in the queue."""
        with self.lock:
            items, n = self.queue(), 0
            for q in items:
                if (q.get("campaign"), q.get("run"), q.get("clip_id")) == (campaign, run, clip_id) and q.get("status") == "planned":
                    q["status"], n = "skipped", n + 1
            if n:
                self._save_queue(items)
            return n


UPLOAD_LINKS = {"tiktok": "https://www.tiktok.com/tiktokstudio/upload", "instagram_reels": "https://www.instagram.com/",
                "facebook_reels": "https://www.facebook.com/reels/create", "x": "https://x.com/compose/post",
                "youtube_shorts": "https://studio.youtube.com/"}
