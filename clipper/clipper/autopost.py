"""Auto-posting: publish queued clips at their scheduled time through Upload-Post (upload-post.com).

Why a service: TikTok only lets audited apps post publicly, and Instagram needs an approved Meta app.
Upload-Post has done both, so one API key covers TikTok, Instagram Reels, Facebook Reels, YouTube Shorts and X.
In Upload-Post you create one "profile" per brand (e.g. colmadoclips) and connect its TikTok and Instagram there;
in the dashboard each posting profile names that Upload-Post profile.

Free TikTok route: a TikTok profile connected to your own TikTok developer app (tiktok.py) gets its clips
sent to that account's TikTok inbox as drafts instead; you finish them in the app. It needs no Upload-Post plan.

Safety rules, all enforced here:
  - off until switched on (Review & post); needs UPLOAD_POST_API_KEY or TikTok app keys in .env
  - only queue items that are due, for profiles linked to Upload-Post with auto-post on
  - only projects whose posting rights are "confirmed" ("tolerated" only if you allow it in Settings)
  - one upload per minute; after 3 failures in a row it switches itself off and says why
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import notify

PLATFORM = {"tiktok": "tiktok", "instagram_reels": "instagram", "facebook_reels": "facebook",
            "youtube_shorts": "youtube", "x": "x"}
DONE = {"completed", "complete", "success", "successful", "published", "posted", "done", "finished"}
FAILED = {"failed", "error", "errored", "rejected", "cancelled", "canceled"}
DEFAULTS = {"enabled": False, "tiktok_mode": "direct", "rights_check": "confirmed", "paused_reason": ""}
RIGHTS_CHECKS = ("confirmed", "tolerated", "off")  # which projects may post: confirmed only, + tolerated, or all
MAX_FAILS = 3


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PostError(RuntimeError):
    pass


class UploadPost:
    def __init__(self, key: str, base: str | None = None):
        self.key = key.strip()
        self.base = (base or os.environ.get("CLIPPER_UPLOADPOST_URL") or "https://api.upload-post.com/api").rstrip("/")

    def _req(self, method: str, path: str, params: dict | None = None, body: bytes | None = None,
             ctype: str | None = None, timeout: int = 120) -> dict:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Authorization": f"Apikey {self.key}", "Accept": "application/json", "User-Agent": "clip-agent/2.0"}
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode() or "{}"
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read().decode() or "{}")
                msg = d.get("message") or d.get("error") or d.get("detail") or ""
            except Exception:
                msg = ""
            hint = {401: "the Upload-Post API key was rejected", 402: "your Upload-Post plan doesn't cover this",
                    403: "not allowed on your Upload-Post plan", 429: "Upload-Post rate limit, will retry"}.get(e.code, "")
            raise PostError(f"HTTP {e.code}" + (f" - {hint}" if hint else "") + (f": {str(msg)[:200]}" if msg else "")) from None
        except urllib.error.URLError as e:
            raise PostError(f"can't reach Upload-Post ({e.reason})") from None
        try:
            return json.loads(raw)
        except ValueError:
            raise PostError("Upload-Post sent something that isn't JSON") from None

    def me(self) -> dict:
        return self._req("GET", "/uploadposts/me")

    def users(self) -> list[dict]:
        """[{name, platforms: [...]}] from Upload-Post's profile list (read defensively)."""
        d = self._req("GET", "/uploadposts/users")
        items = d.get("profiles") or d.get("users") or d.get("data") or (d if isinstance(d, list) else [])
        out = []
        for p in items if isinstance(items, list) else []:
            if not isinstance(p, dict):
                continue
            name = p.get("username") or p.get("user") or p.get("name")
            acc = p.get("social_accounts") or p.get("accounts") or {}
            if isinstance(acc, dict):
                plats = [k for k, v in acc.items() if v]
            else:
                plats = [a.get("platform") for a in acc if isinstance(a, dict) and a.get("platform")]
            if name:
                out.append({"name": name, "platforms": sorted(set(plats))})
        return out

    def upload(self, user: str, platform: str, video: Path, caption: str, tiktok_mode: str = "direct") -> dict:
        target = PLATFORM[platform]
        fields: list[tuple[str, str]] = [("user", user), ("platform[]", target), ("title", caption[:2200]),
                                         ("async_upload", "true")]
        if target == "tiktok":
            fields += [("tiktok_title", caption[:2200]), ("privacy_level", "PUBLIC_TO_EVERYONE"),
                       ("post_mode", "MEDIA_UPLOAD" if tiktok_mode == "drafts" else "DIRECT_POST")]
        elif target == "instagram":
            fields += [("instagram_title", caption[:2200]), ("media_type", "REELS")]
        elif target == "youtube":
            fields += [("title", caption.split("\n")[0][:95])]
        boundary = "----clipagent" + uuid.uuid4().hex
        parts = []
        for k, v in fields:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        ctype = mimetypes.guess_type(video.name)[0] or "video/mp4"
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="{video.name}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n".encode() + video.read_bytes() + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        d = self._req("POST", "/upload", body=b"".join(parts), ctype=f"multipart/form-data; boundary={boundary}", timeout=600)
        if d.get("success") is False:
            raise PostError(str(d.get("message") or d.get("error") or "upload refused")[:300])
        return d

    def status(self, request_id: str, platform: str) -> dict:
        d = self._req("GET", "/uploadposts/status", params={"request_id": request_id})
        return read_status(d, PLATFORM[platform])


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def read_status(d: dict, target: str) -> dict:
    """{"state": pending|done|failed, "url", "error"} from Upload-Post's status reply, whatever its exact shape."""
    results = d.get("results") or d.get("result") or {}
    mine = None
    if isinstance(results, dict) and target in results:
        mine = results[target]
    elif isinstance(results, list):
        mine = next((r for r in results if isinstance(r, dict) and str(r.get("platform", "")).lower() == target), None)
    scope = mine if isinstance(mine, dict) else d
    url = None
    for node in _walk(scope):
        for k in ("url", "post_url", "permalink", "platform_post_url", "video_url", "share_url"):
            v = node.get(k)
            if isinstance(v, str) and v.startswith("http") and "upload-post.com" not in v:
                url = url or v
    words = {str(n.get(k)).lower() for n in _walk(scope) for k in ("status", "state") if n.get(k) is not None}
    ok_flag = scope.get("success") if isinstance(scope, dict) else None
    err = next((str(n.get(k)) for n in _walk(scope) for k in ("error", "error_message", "message")
                if n.get(k) and (words & FAILED or ok_flag is False)), None)
    if words & FAILED or ok_flag is False:
        return {"state": "failed", "url": url, "error": (err or "Upload-Post reported a failure")[:300]}
    if words & DONE or url or ok_flag is True and not words - DONE:
        return {"state": "done", "url": url, "error": None}
    return {"state": "pending", "url": None, "error": None}


class AutoPoster:
    def __init__(self, store, log=print, client_factory=None, tiktok=None):
        self.store, self.log = store, log
        self.client_factory = client_factory or (lambda key: UploadPost(key))
        self.tiktok = tiktok  # TikTok (tiktok.py) or None
        self.fails = 0
        self.last_run: str | None = None
        self.last_error: str = ""
        self.lock = threading.Lock()

    # ---------- settings
    @staticmethod
    def key() -> str:
        return os.environ.get("UPLOAD_POST_API_KEY", "").strip()

    def ready(self) -> bool:
        return bool(self.key() or (self.tiktok and self.tiktok.configured()))

    def route(self, p: dict, platform: str) -> str:
        """How this profile's posts go out: "tiktok" (free drafts), "uploadpost", or "" (not linked)."""
        if platform == "tiktok" and self.tiktok and self.tiktok.configured() and self.tiktok.connected(p["id"]):
            return "tiktok"
        if p.get("upload_post_user") and self.key():
            return "uploadpost"
        return ""

    def settings(self) -> dict:
        s = self.store.pub.settings().get("autopost") or {}
        return {**DEFAULTS, **s}

    def save(self, changes: dict) -> dict:
        s = self.settings()
        if "enabled" in changes:
            s["enabled"] = bool(changes["enabled"])
            if s["enabled"]:
                if not self.ready():
                    raise ValueError("Connect a way to post first: TikTok app keys (.\\clip.cmd -SetKey -Provider tiktok) "
                                     "or an Upload-Post key (.\\clip.cmd -SetKey -Provider uploadpost)")
                s["paused_reason"], self.fails = "", 0
        if changes.get("tiktok_mode") in ("direct", "drafts"):
            s["tiktok_mode"] = changes["tiktok_mode"]
        if changes.get("rights_check") in RIGHTS_CHECKS:
            s["rights_check"] = changes["rights_check"]
        elif "allow_tolerated" in changes:  # older form
            s["rights_check"] = "tolerated" if changes["allow_tolerated"] else "confirmed"
        self.store.pub.save_settings({**self.store.pub.settings(), "autopost": s})
        return s

    # ---------- what may go out
    def blocker(self, q: dict, profiles: dict, camps: dict, s: dict) -> str:
        """Why this queue item won't be auto-posted ("" = it will)."""
        p = profiles.get(q.get("profile_id"))
        if not p:
            return "profile no longer exists"
        if not self.route(p, q.get("platform")):
            return ("TikTok isn't connected for this profile (Settings), and it has no Upload-Post profile"
                    if q.get("platform") == "tiktok" else "profile isn't linked to Upload-Post")
        if p.get("autopost") is False:
            return "auto-post is off for this profile"
        if q.get("platform") not in PLATFORM:
            return "platform not supported"
        rights = (camps.get(q.get("campaign")) or {}).get("rights") or "unconfirmed"
        check = s.get("rights_check") or ("tolerated" if s.get("allow_tolerated") else "confirmed")
        if check != "off" and rights != "confirmed" and not (rights == "tolerated" and check == "tolerated"):
            return "posting rights not confirmed for this project"
        return ""

    def send_now(self, qid: str, at: datetime | None = None) -> dict:
        """Post this planned item right away instead of at its slot (daily cap and gap don't apply to it)."""
        at = at or datetime.now(timezone.utc)
        q = self.store.pub.get(qid)
        if q.get("status") != "planned":
            raise ValueError("Only planned posts can be sent now")
        s = self.settings()
        if not s["enabled"] or not self.ready():
            raise ValueError("Auto-posting is off. Switch it on in Review & post, or post this one yourself.")
        profiles = {p["id"]: p for p in self.store.pub.profiles()}
        camps = {c.get("id"): c for c in self.store.campaigns()}
        why = self.blocker(q, profiles, camps, s)
        if why:
            raise ValueError(f"Can't send it automatically: {why}")
        item = self.store.pub.update(qid, scheduled_at=at.isoformat(timespec="seconds"), send_now=True, auto_hold="")
        threading.Thread(target=self.tick, daemon=True).start()  # don't wait for the next minute
        return item

    def summary(self) -> dict:
        s = self.settings()
        q = self.store.pub.queue()
        profiles = {p["id"]: p for p in self.store.pub.profiles()}
        camps = {c.get("id"): c for c in self.store.campaigns()}
        planned = [x for x in q if x.get("status") == "planned"]
        ready = [x for x in planned if not self.blocker(x, profiles, camps, s)]
        return {**s, "key": bool(self.key()), "ready": self.ready(),
                "tiktok_app": bool(self.tiktok and self.tiktok.configured()),
                "linked_profiles": sum(1 for p in profiles.values() if self.route(p, p.get("platform"))),
                "inbox": sum(1 for x in q if x.get("status") == "inbox"),
                "will_post": len(ready), "held": len(planned) - len(ready),
                "posting": sum(1 for x in q if x.get("status") == "posting"),
                "failed": sum(1 for x in q if x.get("status") == "failed"),
                "last_run": self.last_run, "last_error": self.last_error}

    # ---------- the loop
    def tick(self, at: datetime | None = None) -> dict:
        with self.lock:
            return self._tick(at or datetime.now(timezone.utc))

    def _tick(self, at: datetime) -> dict:
        from .publishing import parse_time
        s = self.settings()
        self.last_run = now()
        if not s["enabled"] or not self.ready():
            return {"skipped": "off"}
        clients: dict = {}

        def client():  # only made when an Upload-Post call is actually needed
            if "c" not in clients:
                clients["c"] = self.client_factory(self.key())
            return clients["c"]

        from .tiktok import TikTokAuth, TikTokBusy, TikTokError
        q = self.store.pub.queue()
        did = {"checked": 0, "uploaded": 0, "posted": 0, "failed": 0}
        # 1. follow up on uploads in progress, and on TikTok drafts waiting in the inbox
        for item in [x for x in q if x.get("status") in ("posting", "inbox") and x.get("request_id")]:
            via_tt = item.get("via") == "tiktok"
            if item["status"] == "inbox":
                # see if you've posted the draft yet: every 10 minutes, for 3 days
                sent, last = parse_time(item.get("inbox_at")), parse_time(item.get("checked_at"))
                if not via_tt or (sent and (at - sent).total_seconds() > 3 * 86400) \
                        or (last and (at - last).total_seconds() < 600):
                    continue
            did["checked"] += 1
            try:
                if via_tt:
                    st = self.tiktok.status(item["profile_id"], item["request_id"], item.get("handle") or "")
                else:
                    st = client().status(item["request_id"], item["platform"])
            except (PostError, TikTokError) as e:
                self.last_error = str(e)
                continue
            if item["status"] == "inbox" and st["state"] != "done":
                self.store.pub.update(item["id"], checked_at=at.isoformat(timespec="seconds"))
                continue
            if st["state"] == "inbox":
                self.store.pub.update(item["id"], status="inbox", inbox_at=at.isoformat(timespec="seconds"),
                                      checked_at=at.isoformat(timespec="seconds"), auto_hold="",
                                      note="In your TikTok inbox: open TikTok, paste the caption and press Post")
                self.fails = 0
                self.log(f"[autopost] draft is in the TikTok inbox of {item.get('handle')}")
                notify.event(f"inbox:{item['id']}", f"TikTok draft ready for {item.get('handle')}",
                             f"{(item.get('hook') or '')[:100]}\nOpen the TikTok app > Inbox > System notifications, "
                             "add the caption and post.", priority=3, gap_s=0, tags=["inbox_tray"], kind="info")
            elif st["state"] == "done":
                self._posted(item, st.get("url"))
                did["posted"] += 1
                self.fails = 0
            elif st["state"] == "failed":
                self._failed(item, st.get("error") or "failed")
                did["failed"] += 1
            elif parse_time(item.get("upload_started_at")) and (at - parse_time(item["upload_started_at"])).total_seconds() > 6 * 3600:
                self._failed(item, "no confirmation within 6 hours; check the app")
                did["failed"] += 1
        # 1b. TikTok drafts you posted: TikTok gives the post's id only once it's public (after its review),
        #     so ask again every 30 minutes for 3 days; views can't be read without the link
        for item in [x for x in (self.store.pub.queue() if self.tiktok else []) if x.get("status") == "posted" and x.get("via") == "tiktok"
                     and not x.get("post_url") and x.get("request_id")]:
            posted, last = parse_time(item.get("posted_at")), parse_time(item.get("url_checked_at"))
            if (posted and (at - posted).total_seconds() > 3 * 86400) or (last and (at - last).total_seconds() < 1800):
                continue
            try:
                st = self.tiktok.status(item["profile_id"], item["request_id"], item.get("handle") or "")
            except TikTokError as e:
                self.last_error = str(e)
                continue
            if st.get("url"):
                self.store.set_post_url(item["campaign"], item.get("run"), item["clip_id"], item["profile_id"], st["url"])
                self.log(f"[autopost] got the link of {item.get('handle')}'s post: {st['url']}")
                self._read_views(st["url"])
            else:
                self.store.pub.update(item["id"], url_checked_at=at.isoformat(timespec="seconds"))
        # 2. start the next due upload (one per tick)
        profiles = {p["id"]: p for p in self.store.pub.profiles()}
        camps = {c.get("id"): c for c in self.store.campaigns()}
        due = sorted((x for x in self.store.pub.queue() if x.get("status") == "planned"
                      and (parse_time(x.get("scheduled_at")) or at) <= at),
                     key=lambda x: (not x.get("send_now"), x.get("scheduled_at") or ""))  # Send now goes first
        for item in due:
            why = self.blocker(item, profiles, camps, s)
            if why:
                if item.get("auto_hold") != why:
                    self.store.pub.update(item["id"], auto_hold=why)
                continue
            try:
                clip = self.store.clip(item["campaign"], item["run"], item["clip_id"])
            except (KeyError, ValueError, OSError):
                self.store.pub.update(item["id"], status="skipped", auto_hold="clip was deleted")
                continue
            video = self.store.run_dir(item["campaign"], item["run"]) / clip["file"]
            if not video.is_file():
                self.store.pub.update(item["id"], status="skipped", auto_hold="video file is missing")
                continue
            p = profiles[item["profile_id"]]
            if self.route(p, item["platform"]) == "tiktok":
                try:
                    pid = self.tiktok.upload_draft(p["id"], video)
                except TikTokBusy as e:  # inbox full or rate limit: wait, not a failure
                    self.store.pub.update(item["id"], auto_hold=str(e))
                    break
                except (TikTokAuth, TikTokError, OSError) as e:
                    self._failed(item, str(e))
                    did["failed"] += 1
                    break
                self.store.pub.update(item["id"], status="posting", via="tiktok", request_id=pid,
                                      upload_started_at=now(), auto_hold="")
                did["uploaded"] += 1
                self.log(f"[autopost] sent {clip.get('hook', item['clip_id'])!r} to the TikTok inbox of {p['handle']}")
                break
            try:
                r = client().upload(p["upload_post_user"], item["platform"], video, item.get("caption") or "", s["tiktok_mode"])
            except PostError as e:
                self._failed(item, str(e))
                did["failed"] += 1
                break
            rid = r.get("request_id") or r.get("job_id")
            if rid:
                self.store.pub.update(item["id"], status="posting", via="uploadpost", request_id=str(rid),
                                      upload_started_at=now(), auto_hold="")
            else:  # finished synchronously
                st = read_status(r, PLATFORM[item["platform"]])
                if st["state"] == "failed":
                    self._failed(item, st["error"])
                    did["failed"] += 1
                    break
                self._posted(item, st.get("url"))
                did["posted"] += 1
            did["uploaded"] += 1
            self.log(f"[autopost] sent {clip.get('hook', item['clip_id'])!r} to {p['handle']} on {item['platform']}")
            break
        return did

    def _posted(self, item: dict, url: str | None) -> None:
        self.store.log_post(item["campaign"], item["run"], item["clip_id"], item["platform"], url or "",
                            item["profile_id"], require_url=False)
        self.store.pub.update(item["id"], status="posted", post_url=url or "", posted_at=now(), auto_hold="",
                              note="" if url else "Posted; paste the post link to track views")
        self.fails = 0

    def _read_views(self, url: str) -> None:
        def run():
            from .upkeep import fetch_views
            v = fetch_views(url, self.store.data)
            if v is not None:
                try:
                    self.store.set_views(url, v)
                except KeyError:
                    pass
        threading.Thread(target=run, daemon=True).start()

    def _failed(self, item: dict, error: str) -> None:
        self.fails += 1
        self.last_error = error
        self.store.pub.update(item["id"], status="failed", error=error[:300], failed_at=now())
        self.log(f"[autopost] failed for {item.get('handle')}: {error}")
        if self.fails >= MAX_FAILS:
            s = self.settings()
            s.update(enabled=False, paused_reason=f"Switched off after {MAX_FAILS} failed posts in a row. Last error: {error[:200]}")
            self.store.pub.save_settings({**self.store.pub.settings(), "autopost": s})
            self.log("[autopost] switched off after repeated failures")
            notify.event("autopost:off", "Auto-posting switched itself off",
                         f"{MAX_FAILS} posts failed in a row. Last error: {error[:200]}\nFix it, then switch it back on in Review & post.",
                         priority=5)
        else:
            notify.event(f"post:{item.get('handle')}", f"Post failed for {item.get('handle')}",
                         f"{(item.get('hook') or '')[:80]}\n{error[:250]}", priority=4)

    def loop(self) -> None:
        time.sleep(30)
        while True:
            try:
                self.tick()
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.log(f"[autopost] error: {exc}")
            time.sleep(60)

    def start(self) -> None:
        threading.Thread(target=self.loop, daemon=True).start()
