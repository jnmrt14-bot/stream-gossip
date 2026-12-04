"""Housekeeping the dashboard does on its own, about once an hour:

  retention   delete rejected clips after N days and never-posted clips after M days (Settings; 0 = keep forever).
              Posted clips and clips with a planned post are never deleted.
  views       once a day, read each post's public view count from its link (yt-dlp) into posts.csv.
  cookies     report when the YouTube / Twitch cookie files are about to expire.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOGIN_COOKIES = {"youtube": ("LOGIN_INFO", "__Secure-3PSID", "__Secure-1PSID", "SID"), "twitch": ("auth-token",)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(s) -> datetime | None:
    from .publishing import parse_time
    return parse_time(s)


# ---------- cookies
def cookie_status(data: Path) -> dict:
    out = {}
    for site, names in LOGIN_COOKIES.items():
        f = data / f"{site}_cookies.txt"
        wrong = next((p.name for p in data.glob(f"{site}_cookies*") if p.name != f.name), None)
        if not f.is_file():
            out[site] = {"present": False, "misnamed": wrong}
            continue
        expiries = []
        try:
            for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split("\t")
                if len(parts) >= 7 and parts[5] in names and parts[4].isdigit() and int(parts[4]) > 0:
                    expiries.append(int(parts[4]))
        except OSError:
            pass
        info = {"present": True, "signed_in": bool(expiries), "misnamed": None,
                "saved_days_ago": round((time.time() - f.stat().st_mtime) / 86400, 1)}
        if expiries:
            left = (min(expiries) - time.time()) / 86400
            info.update(days_left=round(left, 1), expired=left <= 0)
        out[site] = info
    return out


# ---------- views
def fetch_views(url: str, data: Path, timeout: int = 90) -> int | None:
    """Public view count of a post, or None when the site doesn't give one without signing in."""
    if shutil.which("yt-dlp") is None:
        return None
    cmd = ["yt-dlp", "--no-warnings", "-J", "--skip-download", "--no-playlist", url]
    cookies = data / "youtube_cookies.txt"
    if "youtu" in url and cookies.is_file():
        cmd[1:1] = ["--cookies", str(cookies)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        d = json.loads(r.stdout or "{}")
    except Exception:
        return None
    v = d.get("view_count") if isinstance(d, dict) else None
    return int(v) if isinstance(v, (int, float)) and v >= 0 else None


def refresh_views(store, log=print, max_age_days: int = 45, fetch=None) -> dict:
    """Update views for posts from the last `max_age_days` days. Never lowers a number you typed in."""
    fetch = fetch or (lambda url: fetch_views(url, store.data))
    checked = updated = failed = 0
    for p in store.posts():
        url = p.get("post_url") or ""
        at = _parse(p.get("posted_at"))
        if not url.startswith("http") or (at and _now() - at > timedelta(days=max_age_days)):
            continue
        checked += 1
        v = fetch(url)
        if v is None:
            failed += 1
            continue
        old = int(p["views"]) if str(p.get("views", "")).isdigit() else -1
        if v > old:
            try:
                store.set_views(url, v)
                updated += 1
            except KeyError:
                pass
    out = {"at": _now().isoformat(timespec="seconds"), "checked": checked, "updated": updated, "no_count": failed}
    log(f"[upkeep] views: {out}")
    return out


# ---------- clip retention
def prune_clips(store, settings: dict, log=print, now: datetime | None = None) -> dict:
    now = now or _now()
    rej_days = float(settings.get("delete_rejected_days") or 0)
    old_days = float(settings.get("delete_unposted_days") or 0)
    if not rej_days and not old_days:
        return {"deleted": 0}
    keep = {(q.get("campaign"), q.get("run"), q.get("clip_id")) for q in store.pub.queue() if q.get("status") in ("planned", "posted", "posting", "inbox", "failed")}
    deleted, freed = 0, 0
    for manifest in list(store.clips_root.glob("*/*/clips.json")):
        run_dir = manifest.parent
        campaign, run = run_dir.parent.name, run_dir.name
        with store.lock:
            try:
                m = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            made = _parse(m.get("created_at")) or datetime.fromtimestamp(manifest.stat().st_mtime, timezone.utc)
            kept, gone = [], []
            for c in m.get("clips", []):
                status = c.get("status") or "needs_review"
                changed = _parse(c.get("updated_at")) or made
                drop = False
                if status == "posted" or c.get("posted_to") or (campaign, run, c.get("id")) in keep:
                    drop = False
                elif status == "rejected" and rej_days:
                    drop = now - changed > timedelta(days=rej_days)
                elif status in ("needs_review", "approved") and old_days:
                    drop = now - max(made, changed) > timedelta(days=old_days)
                (gone if drop else kept).append(c)
            if not gone:
                continue
            for c in gone:
                names = {c.get("file"), c.get("thumbnail"), c.get("original_file")}
                for v in c.get("versions", []):
                    names |= {v.get("file"), v.get("thumbnail")}
                files = [run_dir / n for n in names if n]
                files += [f.with_suffix(".ass") for f in files if f.suffix == ".mp4"]
                files += [f.with_suffix(".outro.ass") for f in files if f.suffix == ".mp4"]
                files.append(run_dir / ".src" / f"{c.get('id')}.mp4")
                for f in files:
                    try:
                        freed += f.stat().st_size
                        f.unlink()
                    except OSError:
                        pass
                deleted += 1
            if kept:
                m["clips"] = kept
                tmp = manifest.with_name(".clips.json.prune.tmp")
                tmp.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
                tmp.replace(manifest)
            else:
                shutil.rmtree(run_dir, ignore_errors=True)
            store.forget(manifest)
    out = {"deleted": deleted, "freed_mb": round(freed / 1e6)}
    if deleted:
        log(f"[upkeep] removed {deleted} old clips ({out['freed_mb']} MB)")
    return out


# ---------- health: problems worth a phone alert
LOW_DISK_GB = 10


def check_health(store, log=print) -> dict:
    """Hourly: a nearly full disk and expiring YouTube cookies (YouTube downloads start failing without them)."""
    from . import notify
    out = {}
    try:
        free_gb = shutil.disk_usage(store.data).free / 1e9
        out["free_gb"] = round(free_gb, 1)
        if free_gb < LOW_DISK_GB:
            notify.problem("disk", "Disk almost full",
                           f"{free_gb:.1f} GB free. Recording and clipping stop when it's full. "
                           "Delete rejected clips or old projects.", after_s=0, priority=5)
        else:
            notify.resolved("disk", "Disk space is fine again", f"{free_gb:.0f} GB free.")
    except OSError as exc:
        log(f"[upkeep] disk check failed: {exc}")
    yt = cookie_status(store.data).get("youtube") or {}
    out["youtube_cookies"] = yt
    if yt.get("present") and (yt.get("expired") or (yt.get("days_left") is not None and yt["days_left"] < 2)):
        notify.problem("cookies:youtube", "YouTube cookies " + ("expired" if yt.get("expired") else "expire soon"),
                       "YouTube downloads and recordings may start failing. Export fresh cookies to "
                       "data\\youtube_cookies.txt (from a private window, then close it).", after_s=0)
    elif yt.get("present") and yt.get("signed_in"):
        notify.resolved("cookies:youtube", "YouTube cookies updated")
    return out


class Upkeep:
    def __init__(self, store, log=print):
        self.store, self.log = store, log
        self.last_views: dict | None = None
        self.last_prune: dict | None = None
        self.last_health: dict | None = None
        self._views_lock = threading.Lock()

    def views_now(self) -> bool:
        """Start a view refresh in the background. False if one is already running."""
        if not self._views_lock.acquire(blocking=False):
            return False

        def run():
            try:
                self.last_views = refresh_views(self.store, self.log)
            finally:
                self._views_lock.release()
        threading.Thread(target=run, daemon=True).start()
        return True

    def loop(self) -> None:
        time.sleep(90)  # let the dashboard start first
        last_views_day = None
        while True:
            try:
                s = self.store.pub.settings()
                self.last_prune = prune_clips(self.store, s, self.log)
                self.last_health = check_health(self.store, self.log)
                today = _now().date()
                if s.get("track_views", True) and last_views_day != today and self.store.posts():
                    last_views_day = today
                    self.views_now()
            except Exception as exc:  # never let housekeeping take the dashboard down
                self.log(f"[upkeep] error: {exc}")
            time.sleep(3600)

    def start(self) -> None:
        threading.Thread(target=self.loop, daemon=True).start()
