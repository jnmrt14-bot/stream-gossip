"""Clip Agent dashboard v2: a local web app over the clipper's real output.

  python -m clipper serve --host 0.0.0.0 --port 8770

Reads only what the clipper writes under DATA:
  campaigns.json                         campaigns you joined
  campaign_sources/**                    source videos you dropped in
  campaign_clips/<campaign>/<run>/clips.json + MP4/JPG
  campaign_clips/posts.csv               what you posted, views, payouts
  profiles.json / settings.json / publish_queue.json   where clips go (see publishing.py)
No database, no scanning of the old pipeline's thousands of segments.
Every write is atomic (temp file + rename). POSTs need the X-Clipper header,
so other websites can't trigger actions through your browser.
"""
from __future__ import annotations

import csv
import html
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import genres, notify, publishing
from . import trends as trends_mod
from . import usage as usage_mod
from .brand import RECOMMENDED as BRAND_RECOMMENDED, Brand
from .upkeep import cookie_status

WEB = Path(__file__).with_name("web")
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".webm", ".m4v"}
POST_FIELDS = ["posted_at", "campaign", "clip_id", "platform", "post_url", "views", "approved", "payout_usd", "profile_id", "views_checked_at"]
STATUSES = {"needs_review", "approved", "rejected", "posted"}
PLATFORMS = {"tiktok": "TikTok", "youtube_shorts": "YouTube Shorts", "instagram_reels": "Instagram Reels",
             "facebook_reels": "Facebook Reels", "x": "X"}
SAFE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class Store:
    def __init__(self, data: Path):
        self.data = data
        self.clips_root = data / "campaign_clips"
        self.lock = threading.Lock()
        self.pub = publishing.PublishStore(data, self.lock, atomic_write)
        self.brand = Brand(data, self.lock)

    # ---------- campaigns
    def campaigns_path(self) -> Path:
        return self.data / "campaigns.json"

    def campaigns(self) -> list[dict]:
        p = self.campaigns_path()
        if not p.is_file():
            return []
        try:
            return json.loads(p.read_text(encoding="utf-8")).get("campaigns", [])
        except (json.JSONDecodeError, OSError):
            return []

    def save_campaigns(self, text: str) -> list[dict]:
        data = json.loads(text)
        items = data.get("campaigns") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError('Top level must be {"campaigns": [...]}')
        seen = set()
        for c in items:
            cid = c.get("id") if isinstance(c, dict) else None
            if not isinstance(cid, str) or not SAFE.match(cid):
                raise ValueError("Every campaign needs an id of letters, numbers, - or _")
            if cid in seen:
                raise ValueError(f"Duplicate campaign id: {cid}")
            seen.add(cid)
        with self.lock:
            atomic_write(self.campaigns_path(), json.dumps(data, indent=2, ensure_ascii=False))
        return items

    def save_campaign(self, body: dict) -> dict:
        from .campaigns import clean
        with self.lock:
            p = self.campaigns_path()
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {"campaigns": []}
            items = data.setdefault("campaigns", [])
            c = clean(body, items)
            idx = next((i for i, x in enumerate(items) if x.get("id") == c["id"]), None)
            if idx is None:
                items.append(c)
            else:
                items[idx] = c
            atomic_write(p, json.dumps(data, indent=2, ensure_ascii=False))
            return c

    def delete_campaign(self, cid: str) -> None:
        with self.lock:
            p = self.campaigns_path()
            data = json.loads(p.read_text(encoding="utf-8"))
            before = len(data.get("campaigns", []))
            data["campaigns"] = [c for c in data.get("campaigns", []) if c.get("id") != cid]
            if len(data["campaigns"]) == before:
                raise KeyError("Campaign not found")
            atomic_write(p, json.dumps(data, indent=2, ensure_ascii=False))

    def set_targeting(self, cid: str, niche: str, platform_cpm: dict | None = None) -> dict:
        """Edit one campaign's niche (and optional per-platform rate) without touching the rest of the file."""
        with self.lock:
            data = json.loads(self.campaigns_path().read_text(encoding="utf-8"))
            c = next((x for x in data.get("campaigns", []) if x.get("id") == cid), None)
            if c is None:
                raise KeyError("Campaign not found")
            n = publishing.slug(niche)
            if n:
                c["niche"] = n
            else:
                c.pop("niche", None)
            if platform_cpm is not None:
                clean = {}
                for k, v in platform_cpm.items():
                    if k in PLATFORMS and str(v).strip() != "":
                        clean[k] = float(v)
                if clean:
                    c["platform_cpm"] = clean
                else:
                    c.pop("platform_cpm", None)
            atomic_write(self.campaigns_path(), json.dumps(data, indent=2, ensure_ascii=False))
            return c

    def campaign(self, cid: str) -> dict:
        c = next((x for x in self.campaigns() if x.get("id") == cid), None)
        if c is None:
            raise KeyError("Campaign not found")
        return c

    # ---------- runs / clips
    def run_dir(self, campaign: str, run: str) -> Path:
        if not (SAFE.match(campaign) and SAFE.match(run)):
            raise ValueError("Bad campaign or run name")
        return self.clips_root / campaign / run

    def runs(self) -> list[dict]:
        out = []
        if not self.clips_root.is_dir():
            return out
        cache = self.__dict__.setdefault("_runs_cache", {})
        seen = set()
        for manifest in self.clips_root.glob("*/*/clips.json"):
            key = str(manifest)
            seen.add(key)
            try:
                info = manifest.stat()
                stamp = (info.st_mtime_ns, info.st_size)  # some drives round times to whole seconds: size helps
                if cache.get(key, (None,))[0] != stamp:  # only re-read files that changed
                    m = json.loads(manifest.read_text(encoding="utf-8"))
                    m["run"] = manifest.parent.name
                    m["campaign"] = manifest.parent.parent.name
                    # per-word timings are only needed by the edit command, which reads the file itself
                    m["clips"] = [{k: v for k, v in c.items() if k != "words"} for c in m.get("clips", [])]
                    cache[key] = (stamp, m)
            except (json.JSONDecodeError, OSError):
                continue
            out.append(cache[key][1])
        for key in set(cache) - seen:
            cache.pop(key, None)
        out.sort(key=lambda m: m.get("created_at", ""), reverse=True)
        return out

    def forget(self, manifest: Path) -> None:
        """Drop a clips.json from the read cache after writing it ourselves."""
        self.__dict__.get("_runs_cache", {}).pop(str(manifest), None)

    def update_clip(self, campaign: str, run: str, clip_id: str, **changes) -> dict:
        path = self.run_dir(campaign, run) / "clips.json"
        with self.lock:
            m = json.loads(path.read_text(encoding="utf-8"))
            for c in m.get("clips", []):
                if c.get("id") == clip_id:
                    c.update(changes)
                    c["updated_at"] = now()
                    atomic_write(path, json.dumps(m, indent=2, ensure_ascii=False))
                    self.forget(path)
                    return c
        raise KeyError("Clip not found")

    def clip(self, campaign: str, run: str, clip_id: str) -> dict:
        m = json.loads((self.run_dir(campaign, run) / "clips.json").read_text(encoding="utf-8"))
        c = next((x for x in m.get("clips", []) if x.get("id") == clip_id), None)
        if c is None:
            raise KeyError("Clip not found")
        return {**c, "run": run, "campaign": campaign, "language": c.get("language") or m.get("language")}

    def log_post(self, campaign: str, run: str, clip_id: str, platform: str, url: str, profile_id: str = "",
                 require_url: bool = True) -> dict:
        """Shared by Mark posted and the queue: clip -> posted, posts.csv row, matching queue item -> posted."""
        if platform not in PLATFORMS:
            raise ValueError("Pick a platform")
        camp = self.campaign(campaign)
        if camp.get("platforms") and platform not in camp["platforms"]:
            raise ValueError(f"This campaign doesn't allow {PLATFORMS[platform]}. Allowed: "
                             + ", ".join(PLATFORMS.get(p, p) for p in camp["platforms"]))
        if not re.match(r"^https?://", url) and (require_url or url):
            raise ValueError("Paste the post's link (https://...)")
        prof = None
        if profile_id:
            prof = next((p for p in self.pub.profiles() if p["id"] == profile_id), None)
            if not prof or prof["platform"] != platform:
                raise ValueError("That profile isn't on this platform")
        clip = self.update_clip(campaign, run, clip_id, status="posted")
        posted = clip.get("posted_to", [])
        posted.append({"platform": platform, "url": url, "at": now(), "profile_id": profile_id,
                       "handle": prof["handle"] if prof else ""})
        self.update_clip(campaign, run, clip_id, posted_to=posted)
        for q in self.pub.queue():
            if (q.get("campaign"), q.get("run"), q.get("clip_id"), q.get("profile_id")) == (campaign, run, clip_id, profile_id) \
                    and profile_id and q.get("status") in ("planned", "inbox", "posting", "failed"):
                self.pub.update(q["id"], status="posted", post_url=url, posted_at=now())
        return self.add_post(campaign, clip_id, platform, url, profile_id)

    # ---------- posts
    def posts_path(self) -> Path:
        return self.clips_root / "posts.csv"

    def posts(self) -> list[dict]:
        p = self.posts_path()
        if not p.is_file():
            return []
        with p.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        for i, r in enumerate(rows):
            r["row"] = i
            r["profile_id"] = r.get("profile_id") or ""
        return rows

    def _write_posts(self, rows: list[dict]) -> None:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=POST_FIELDS, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(rows)
        atomic_write(self.posts_path(), buf.getvalue())

    def add_post(self, campaign: str, clip_id: str, platform: str, url: str, profile_id: str = "") -> dict:
        row = {"posted_at": now(), "campaign": campaign, "clip_id": clip_id, "platform": platform,
               "post_url": url, "views": "", "approved": "", "payout_usd": "", "profile_id": profile_id}
        with self.lock:
            rows = self.posts()
            rows.append(row)
            self._write_posts(rows)
        return row

    def set_views(self, url: str, views: int) -> None:
        """Automatic view tracking: update the post with this link."""
        with self.lock:
            rows = self.posts()
            hit = [r for r in rows if r.get("post_url") == url]
            if not hit:
                raise KeyError("Post not found")
            for r in hit:
                r["views"], r["views_checked_at"] = str(int(views)), now()
            self._write_posts(rows)

    def set_post_url(self, campaign: str, run: str | None, clip_id: str, profile_id: str, url: str) -> int:
        """A post's link arrived later (TikTok drafts) or was pasted: fill it in everywhere it was blank."""
        if not re.match(r"^https?://\S+$", url or ""):
            raise ValueError("Paste the post's link (https://...)")
        n = 0
        with self.lock:
            rows = self.posts()
            for r in rows:
                if (r.get("campaign"), r.get("clip_id"), r.get("profile_id") or "") == (campaign, clip_id, profile_id or "") \
                        and not r.get("post_url"):
                    r["post_url"], n = url, n + 1
            if n:
                self._write_posts(rows)
        for q in self.pub.queue():
            if (q.get("campaign"), q.get("clip_id"), q.get("profile_id") or "") == (campaign, clip_id, profile_id or "") \
                    and q.get("status") == "posted" and not q.get("post_url"):
                self.pub.update(q["id"], post_url=url, note="")
                run = run or q.get("run")
        if run:
            try:
                clip = self.clip(campaign, run, clip_id)
                posted = clip.get("posted_to") or []
                for x in posted:
                    if (x.get("profile_id") or "") == (profile_id or "") and not x.get("url"):
                        x["url"] = url
                self.update_clip(campaign, run, clip_id, posted_to=posted)
            except (KeyError, OSError, ValueError):
                pass
        return n

    def queue_story(self, qid: str, undo: bool = False) -> dict:
        """You posted this clip as a story instead. Stories aren't tracked for views or earnings, so no posts.csv row;
        the clip counts as posted and the slot goes to the next clip. Undo puts the item back as it was."""
        q = self.pub.get(qid)
        try:
            clip = self.clip(q["campaign"], q["run"], q["clip_id"])
        except (KeyError, OSError, ValueError):
            clip = None
        if not undo:
            if q.get("status") not in ("planned", "inbox", "failed"):
                raise ValueError("Only planned, failed or inbox posts can be marked as a story")
            if clip is not None:
                posted = [x for x in (clip.get("posted_to") or []) if x.get("queue_id") != qid]
                posted.append({"platform": q["platform"], "url": "", "at": now(), "profile_id": q.get("profile_id") or "",
                               "handle": q.get("handle") or "", "story": True, "queue_id": qid})
                self.update_clip(q["campaign"], q["run"], q["clip_id"], status="posted", posted_to=posted)
            return self.pub.update(qid, status="story", story_from=q["status"], posted_at=now(), auto_hold="",
                                   note="Posted as a story: not tracked for views or earnings")
        if q.get("status") != "story":
            raise ValueError("This one isn't marked as a story")
        if clip is not None:
            posted = [x for x in (clip.get("posted_to") or []) if x.get("queue_id") != qid]
            self.update_clip(q["campaign"], q["run"], q["clip_id"], posted_to=posted,
                             status="posted" if posted else "approved")
        back = q.get("story_from") if q.get("story_from") in ("planned", "inbox", "failed") else "planned"
        return self.pub.update(qid, status=back, posted_at=None, note="")

    def update_post(self, row: int, clip_id: str, fields: dict) -> dict:
        if str(fields.get("post_url") or "").strip():
            rows = self.posts()
            if not 0 <= row < len(rows) or rows[row]["clip_id"] != clip_id:
                raise KeyError("That post changed; reload and try again")
            r = rows[row]
            if r.get("post_url"):
                raise ValueError("This post already has a link")
            self.set_post_url(r["campaign"], None, clip_id, r.get("profile_id") or "", str(fields["post_url"]).strip())
        with self.lock:
            rows = self.posts()
            if not 0 <= row < len(rows) or rows[row]["clip_id"] != clip_id:
                raise KeyError("That post changed; reload and try again")
            for k in ("views", "approved", "payout_usd"):
                if k in fields:
                    v = str(fields[k]).strip()
                    if k == "views" and v and not v.isdigit():
                        raise ValueError("Views must be a whole number")
                    if k == "payout_usd" and v:
                        float(v)
                    if k == "approved" and v not in ("", "yes", "no", "pending"):
                        raise ValueError("Approved must be yes, no or pending")
                    rows[row][k] = v
            self._write_posts(rows)
            return rows[row]

    # ---------- sources
    def sources(self) -> list[dict]:
        root = self.data / "campaign_sources"
        out = []
        if root.is_dir():
            for p in root.rglob("*"):
                if p.is_file() and p.suffix.lower() in VIDEO_EXT and not p.name.startswith("."):
                    st = p.stat()
                    out.append({"rel": p.relative_to(root).as_posix(),
                                "mb": round(st.st_size / 1e6, 1), "modified": st.st_mtime})
        out.sort(key=lambda s: -s["modified"])
        return out


_viewers: dict[str, int] = {}   # live viewer streams open per watch
_viewers_lock = threading.Lock()


def job_error(job: dict) -> str:
    """The line that says why a job failed, for the phone alert."""
    lines = [str(x) for x in job.get("log") or [] if str(x).strip()]
    why = next((x for x in reversed(lines) if re.search(r"error|failed|refused|denied|403|not found", x, re.I)
                and not x.lstrip().startswith(("File ", "Traceback"))), lines[-1] if lines else "no output")
    return f"{str(job.get('label') or '')[:80]}\n{why.strip()[:300]}".strip()


class Jobs:
    """One clip job at a time (transcription saturates the CPU); others wait in line."""

    def __init__(self, data: Path):
        self.data = data
        self.items: dict[str, dict] = {}
        self.order: deque[str] = deque()
        self.cv = threading.Condition()
        self.pending_path = data / "jobs_pending.json"
        threading.Thread(target=self._worker, daemon=True).start()
        self._restore()

    def _persist(self) -> None:
        """Remember Make clips jobs that haven't finished, so a restart doesn't lose them
        (live jobs are re-queued by their watch)."""
        specs = [j["_spec"] for j in self.items.values() if j.get("_spec") and j["status"] in ("queued", "running")]
        try:
            atomic_write(self.pending_path, json.dumps({"jobs": specs}, indent=1))
        except OSError:
            pass

    def _restore(self) -> None:
        try:
            specs = json.loads(self.pending_path.read_text(encoding="utf-8")).get("jobs", [])
        except (OSError, ValueError):
            return
        for spec in specs:
            try:
                self.submit({**spec, "label": (spec.get("label") or spec.get("url") or spec.get("source") or "") })
            except Exception:
                pass  # the source or project is gone: drop it
        self._persist()

    def submit(self, spec: dict) -> dict:
        args = ["make", "--campaign", spec["campaign"], "--clips", str(int(spec.get("clips") or spec.get("clips_per_window") or 5))]
        if spec.get("input_path"):  # live windows (internal only, never from the browser)
            src = Path(spec["input_path"]).resolve()
            if not str(src).startswith(str((self.data / "live").resolve())) or not src.is_file():
                raise ValueError("Live window file missing")
            args += ["--input", str(src), "--skip-before", str(float(spec.get("skip_before", 0))), "--cleanup"]
            if spec.get("source_started_at"):
                args += ["--source-started-at", str(spec["source_started_at"])]
        elif spec.get("url"):
            if not re.match(r"^https?://", spec["url"]):
                raise ValueError("Link must start with http:// or https://")
            args += ["--url", spec["url"]]
        else:
            src = (self.data / "campaign_sources" / spec.get("source", "")).resolve()
            if not str(src).startswith(str((self.data / "campaign_sources").resolve())) or not src.is_file():
                raise ValueError("Pick a source video from data/campaign_sources")
            args += ["--input", str(src)]
        if spec.get("layout") in ("auto", "fit", "crop", "split", "stack"):
            args += ["--layout", spec["layout"]]
        if spec.get("cam"):
            if not re.match(r"^\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*,\s*[0-9.]+\s*$", spec["cam"]):
                raise ValueError("Facecam box must be x,y,w,h")
            args += ["--cam", spec["cam"].replace(" ", "")]
        if spec.get("crop_x") not in (None, ""):
            args += ["--crop-x", str(float(spec["crop_x"]))]
        if spec.get("director") in ("auto", "on", "off"):
            args += ["--director", spec["director"]]
        if spec.get("whisper_model") in ("base", "small", "medium"):
            args += ["--whisper-model", spec["whisper_model"]]
            if spec.get("engine") is None and spec.get("from_ui"):
                args += ["--engine", "local"]  # user picked a CPU model on the Make clips page
        if spec.get("engine") in ("auto", "groq", "openai", "local"):
            args += ["--engine", spec["engine"]]
        if spec.get("language") and re.match(r"^[a-z]{2}$", str(spec["language"])):
            args += ["--language", spec["language"]]
        if spec.get("template") and SAFE.match(str(spec["template"])):
            args += ["--template", str(spec["template"])]
        if spec.get("whole") and spec.get("input_path"):
            args += ["--whole"]
            if spec.get("note"):
                args += ["--note", str(spec["note"])[:300]]
        if spec.get("avoid") and re.match(r"^[0-9.;-]+$", str(spec["avoid"])):
            args += ["--avoid", str(spec["avoid"])]
        job = {"id": uuid.uuid4().hex[:8], "campaign": spec["campaign"], "args": args,
               "label": spec.get("label") or spec.get("url") or spec.get("source"), "status": "queued", "queued_at": now(),
               "started_at": None, "ended_at": None, "log": deque(maxlen=300), "returncode": None}
        if spec.get("whole") and spec.get("input_path"):
            job["kind"] = "clip_now"  # you're waiting for it: goes before the regular windows
            job["auto"] = bool(spec.get("auto"))
        if not spec.get("input_path"):
            job["_spec"] = {k: v for k, v in spec.items() if k != "input_path"}
        with self.cv:
            self.items[job["id"]] = job
            self.order.append(job["id"])
            self.cv.notify()
        self._persist()
        return self.public(job)

    def _next_job(self) -> str:
        """Edits first (they're quick). Otherwise the project whose last job started longest ago goes next,
        so one busy live stream can't hold up the others; within a project, oldest first."""
        queued = sorted((j for j in self.order if self.items[j]["status"] == "queued"),
                        key=lambda j: self.items[j]["queued_at"])
        edit = next((j for j in queued if self.items[j].get("kind") == "edit"), None)
        if edit:
            return edit
        now_ = next((j for j in queued if self.items[j].get("kind") == "clip_now"), None)
        if now_:
            return now_
        last: dict[str, str] = {}
        for j in self.items.values():
            if j.get("started_at") and j.get("kind") != "edit":
                last[j["campaign"]] = max(last.get(j["campaign"], ""), j["started_at"])
        return min(queued, key=lambda j: (last.get(self.items[j]["campaign"], ""), self.items[j]["queued_at"]))

    def submit_edit(self, campaign: str, run: str, clip_id: str, prompt: str, hook: str = "") -> dict:
        if not (SAFE.match(campaign) and SAFE.match(run) and SAFE.match(clip_id)):
            raise ValueError("Bad clip")
        prompt = str(prompt).strip()
        if not prompt:
            raise ValueError("Describe the edit")
        if any(j.get("clip") == f"{campaign}/{run}/{clip_id}" and j["status"] in ("queued", "running") for j in self.items.values()):
            raise ValueError("This clip is already being edited")
        d = self.data / "campaign_clips" / campaign / run / ".edits"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{clip_id}.txt"
        f.write_text(prompt[:2000], encoding="utf-8")
        job = {"id": uuid.uuid4().hex[:8], "campaign": campaign, "kind": "edit", "clip": f"{campaign}/{run}/{clip_id}",
               "args": ["edit", "--campaign", campaign, "--run", run, "--clip", clip_id, "--prompt-file", str(f)],
               "label": f"Edit: {prompt[:60]}", "status": "queued", "queued_at": now(), "started_at": None,
               "ended_at": None, "log": deque(maxlen=300), "returncode": None}
        with self.cv:
            # edits are quick: run them before queued clip jobs
            self.items[job["id"]] = job
            self.order.appendleft(job["id"])
            self.cv.notify()
        return self.public(job)

    def _worker(self):
        while True:
            with self.cv:
                while not any(self.items[j]["status"] == "queued" for j in self.order):
                    self.cv.wait()
                jid = self._next_job()
                job = self.items[jid]
                job["status"], job["started_at"] = "running", now()
            cmd = [sys.executable, "-m", "clipper", "--data", str(self.data), *job["args"]]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                        bufsize=1, cwd=str(Path(__file__).resolve().parent.parent))
                job["pid"], job["_proc"] = proc.pid, proc
                for line in proc.stdout:  # type: ignore[union-attr]
                    job["log"].append(line.rstrip())
                proc.wait()
                job["returncode"] = proc.returncode
                if job["status"] != "cancelled":
                    job["status"] = "done" if proc.returncode == 0 else "failed"
            except Exception as exc:
                job["log"].append(f"[dashboard] could not start job: {exc}")
                job["status"] = "failed"
            job.pop("_proc", None)
            job["ended_at"] = now()
            self._persist()
            if job["status"] == "failed":
                notify.event(f"job:{job.get('campaign')}", f"Clip job failed: {job.get('campaign')}",
                             job_error(job), priority=4)
            elif job["status"] == "done" and job.get("kind") == "clip_now" and not job.get("auto"):
                notify.event(f"clipnow:{job['id']}", "Your Clip now is ready", f"{job.get('label') or ''}\nIt's in Review & post.",
                             priority=2, gap_s=0, tags=["scissors"], kind="info")

    @staticmethod
    def public(job: dict) -> dict:
        return {k: (list(v)[-60:] if k == "log" else v) for k, v in job.items() if k != "args" and not k.startswith("_")}

    def active(self, pred) -> list[dict]:
        """Queued or running jobs matching pred(job)."""
        return [j for j in self.items.values() if j["status"] in ("queued", "running") and pred(j)]

    def cancel(self, pred) -> int:
        """Cancel queued jobs and stop running ones that match pred(job)."""
        n = 0
        with self.cv:
            for j in self.active(pred):
                was = j["status"]
                j["status"], j["ended_at"] = "cancelled", now()
                j["log"].append("[dashboard] cancelled")
                if was == "running" and j.get("_proc") is not None:
                    try:
                        j["_proc"].terminate()
                    except Exception:
                        pass
                n += 1
        if n:
            self._persist()
        return n

    @staticmethod
    def for_watch(wid: str):
        return lambda j: any(f"/live/{wid}/" in str(a).replace("\\", "/") for a in j.get("args", []))

    def list(self) -> list[dict]:
        """Running and queued jobs first (edits are queued at the far end, so they'd fall off a plain
        newest-20 list), then the 20 most recent others."""
        live = [j for j in self.order if self.items[j]["status"] in ("running", "queued")]
        live.sort(key=lambda j: (self.items[j]["status"] != "running", self.items[j]["queued_at"]))
        rest = sorted((j for j in self.order if j not in live), key=lambda j: self.items[j]["queued_at"], reverse=True)
        return [self.public(self.items[j]) for j in live + rest[:20]]

    def status_of(self, jid: str) -> str:
        j = self.items.get(jid)
        return j["status"] if j else "done"  # unknown = from before a restart (re-queued by the watch on start)

    def submit_live(self, spec: dict) -> str:
        return self.submit(spec)["id"]


def dir_gb(path: Path) -> float:
    try:
        return round(sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / 1e9, 2) if path.is_dir() else 0.0
    except OSError:
        return 0.0


def earnings(campaigns: list[dict], posts: list[dict]) -> dict:
    by_id = {c.get("id"): c for c in campaigns}
    total_views = est = paid = 0.0
    per = {}
    for p in posts:
        c = by_id.get(p.get("campaign"), {})
        views = int(p["views"]) if str(p.get("views", "")).isdigit() else 0
        cpm = float(c.get("cpm_usd") or 0)
        cap = c.get("max_payout_per_clip_usd")
        fee = float(c.get("fee_pct", 10)) / 100
        gross = views / 1000 * cpm
        if cap:
            gross = min(gross, float(cap))
        e = 0.0 if p.get("approved") == "no" else gross * (1 - fee)
        pay = float(p["payout_usd"]) if p.get("payout_usd") not in ("", None) else 0.0
        total_views += views
        est += e
        paid += pay
        s = per.setdefault(p.get("campaign"), {"posts": 0, "views": 0, "estimate": 0.0, "paid": 0.0})
        s["posts"] += 1
        s["views"] += views
        s["estimate"] += e
        s["paid"] += pay
    return {"views": int(total_views), "estimate": round(est, 2), "paid": round(paid, 2),
            "per_campaign": {k: {**v, "estimate": round(v["estimate"], 2), "paid": round(v["paid"], 2)}
                             for k, v in per.items()}}


_last_test: dict = {}
_test_lock = threading.Lock()


def transcriber_status() -> dict:
    from .transcribe import engine
    eng, model = engine()
    return {"engine": eng, "model": model, "cloud_ready": bool(os.environ.get("GROQ_API_KEY", "").strip())}


def director_status() -> dict | None:
    from . import director
    p = director.provider()
    if p is None:
        return None
    return {"provider": p[0], "model": p[1], "fast_model": director.fast_model(), "last_test": _last_test.get(p)}


def director_test() -> dict:
    from . import director
    if not _test_lock.acquire(blocking=False):
        raise ValueError("A test is already running")
    try:
        result = director.ping()
        result["at"] = now()
        if result.get("provider"):
            _last_test[(result["provider"], result["model"])] = result
        return result
    finally:
        _test_lock.release()


def make_handler(store: Store, jobs: Jobs, live=None, upkeep=None, autoposter=None, tiktok=None, trends=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ClipAgent/2"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _live_stream(self, wid: str):
            """The live viewer: the recording as it's written, remuxed to MP4 a browser plays (no re-encoding)."""
            if not live:
                return self._error(404, "Not found")
            q = parse_qs(urlparse(self.path).query)
            try:
                w = live.get(wid)
                start = datetime.fromisoformat((q.get("from") or [""])[0])
                if start.tzinfo is None:
                    raise ValueError("bad time")
                cmd = w.watch_command(start)
            except (KeyError, ValueError) as exc:
                return self._error(404, str(exc))
            with _viewers_lock:
                if _viewers.get(wid, 0) >= 3:
                    return self._error(429, "Too many viewers on this stream")
                _viewers[wid] = _viewers.get(wid, 0) + 1
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = proc.stdout.read(64 * 1024)  # type: ignore[union-attr]
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass  # the viewer closed the player
            finally:
                proc.kill()
                proc.wait()
                with _viewers_lock:
                    _viewers[wid] = max(0, _viewers.get(wid, 1) - 1)
                self.close_connection = True

        def _error(self, code, msg):
            self._json({"error": msg}, code)

        def _page(self, title: str, msg: str, ok: bool):
            # the small page TikTok sends you back to after signing in
            body = (f'<!doctype html><meta charset="utf-8"><title>{html.escape(title)}</title>'
                    f'{"<meta http-equiv=refresh content=3;url=/#/settings>" if ok else ""}'
                    '<body style="font:16px system-ui;max-width:520px;margin:15vh auto;padding:0 20px">'
                    f'<h2>{html.escape(title)}</h2><p>{html.escape(msg)}</p><p><a href="/#/settings">Back to the dashboard</a></p>').encode()
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path: Path, cache: bool = False):
            if not path.is_file():
                return self._error(404, "Not found")
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            rng = self.headers.get("Range")
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if not m or (not m.group(1) and not m.group(2)):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-cache")
            self.end_headers()
            if self.command == "HEAD":
                return
            with path.open("rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # browser seeked or closed the player

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = unquote(urlparse(self.path).path)
            if path in ("/", "/index.html"):
                return self._file(WEB / "index.html")
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                if SAFE.match(name):
                    return self._file(WEB / name)
                return self._error(404, "Not found")
            if path.startswith("/media/"):
                parts = path[len("/media/"):].split("/")
                if len(parts) == 3 and all(SAFE.match(p) for p in parts) and parts[2].rsplit(".", 1)[-1] in ("mp4", "jpg"):
                    return self._file(store.run_dir(parts[0], parts[1]) / parts[2], cache=True)
                return self._error(404, "Not found")
            m = re.match(r"^/live-watch/([A-Za-z0-9_-]{1,40})\.mp4$", path)
            if m:
                return self._live_stream(m.group(1))
            m = re.match(r"^/live-check/([A-Za-z0-9_-]{1,40})\.jpg$", path)
            if m:
                return self._file(store.data / "live" / m.group(1) / "check.jpg")
            if path.startswith("/brand/"):
                name = path[len("/brand/"):]
                if SAFE.match(name):
                    return self._file(store.brand.root / "assets" / name, cache=True)
                return self._error(404, "Not found")
            if path.rstrip("/") == "/tiktok/callback":
                q = parse_qs(urlparse(self.path).query)
                if not tiktok:
                    return self._page("TikTok isn't set up", "Restart the dashboard and try again.", False)
                if q.get("error"):
                    return self._page("TikTok wasn't connected", (q.get("error_description") or q["error"])[0][:300], False)
                try:
                    pid, acc = tiktok.finish((q.get("state") or [""])[0], (q.get("code") or [""])[0])
                except Exception as exc:  # shown to you, not swallowed
                    return self._page("TikTok wasn't connected", str(exc)[:300], False)
                prof = next((x for x in store.pub.profiles() if x["id"] == pid), {})
                who = acc.get("display_name") or "your account"
                return self._page("TikTok connected", f"{who} is connected to {prof.get('handle', 'the profile')}. "
                                  "Its queued clips will go to that account's TikTok inbox.", True)
            if path == "/api/state":
                camps = store.campaigns()
                posts = store.posts()
                return self._json({"campaigns": camps, "runs": store.runs(), "posts": posts,
                                   "sources": store.sources(), "jobs": jobs.list(),
                                   "earnings": earnings(camps, posts),
                                   "campaigns_text": store.campaigns_path().read_text(encoding="utf-8")
                                   if store.campaigns_path().is_file() else "",
                                   "director": director_status(),
                                   "transcriber": transcriber_status(),
                                   "live": live.list() if live else [],
                                   "profiles": store.pub.profiles(), "publishing": store.pub.settings(),
                                   "publishing_defaults": publishing.DEFAULTS, "queue": store.pub.queue(),
                                   "profile_stats": publishing.profile_stats(posts),
                                   "upload_links": publishing.UPLOAD_LINKS,
                                   "content_types": genres.PRESETS,
                                   "cookies": cookie_status(store.data),
                                   "autopost": autoposter.summary() if autoposter else None,
                                   "tiktok": tiktok.public() if tiktok else {"configured": False, "accounts": {}},
                                   "alerts": notify.get(store.data).public(),
                                   "costs": usage_mod.summary(store.data, store.pub.settings().get("timezone") or ""),
                                   "trends": {c["id"]: trends_mod.public(store.data, c["id"]) for c in camps
                                              if SAFE.match(str(c.get("id") or ""))},
                                   "upkeep": {"views": upkeep.last_views, "prune": upkeep.last_prune} if upkeep else {},
                                   "brand": store.brand.load(), "brand_recommended": BRAND_RECOMMENDED,
                                   "data_dir": os.environ.get("CLIPPER_DATA_LABEL", str(store.data)), "server_time": now()})
            return self._error(404, "Not found")

        def do_POST(self):
            if self.headers.get("X-Clipper") != "1":
                return self._error(403, "Missing X-Clipper header")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                limit = 12_000_000 if urlparse(self.path).path == "/api/brand/upload" else 2_000_000
                if length > limit:
                    return self._error(413, "Too large (images up to 8 MB)")
                body = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                return self._error(400, "Bad JSON")
            path = urlparse(self.path).path
            try:
                if path == "/api/clip/status":
                    if body.get("status") not in STATUSES:
                        raise ValueError("Unknown status")
                    old = store.clip(body["campaign"], body["run"], body["id"]).get("status", "needs_review")
                    clip = store.update_clip(body["campaign"], body["run"], body["id"], status=body["status"])
                    if body["status"] == "rejected" or (body["status"] == "needs_review" and old == "approved"):
                        store.pub.skip_clip(body["campaign"], body["run"], body["id"])  # un-approving takes it out too
                    if body["status"] == "approved" and old != "approved":
                        try:
                            queued = store.pub.auto_queue(store.clip(body["campaign"], body["run"], body["id"]),
                                                          store.campaign(body["campaign"]), store.posts())
                        except (ValueError, KeyError) as e:
                            queued = {"added": [], "why": str(e)}
                        return self._json({**clip, "auto_queue": queued})
                    return self._json(clip)
                if path == "/api/clip/caption":
                    text = str(body.get("post_caption", ""))[:2200]
                    return self._json(store.update_clip(body["campaign"], body["run"], body["id"], post_caption=text))
                if path == "/api/posted":
                    return self._json(store.log_post(body["campaign"], body["run"], body["id"], body.get("platform"),
                                                     str(body.get("url", "")).strip(), str(body.get("profile_id") or "")))
                if path == "/api/profiles/save":
                    return self._json(store.pub.save_profile(body))
                if path == "/api/profiles/delete":
                    store.pub.delete_profile(str(body.get("id")))
                    if tiktok and tiktok.connected(str(body.get("id"))):
                        tiktok.disconnect(str(body.get("id")))
                    return self._json({"ok": True})
                if path == "/api/settings":
                    return self._json(store.pub.save_settings({} if body.get("reset") else body))
                if path == "/api/campaign/research":
                    from . import director
                    from .media import source_info
                    from .live import normalize_url
                    links = [l for l in re.split(r"\s+", str(body.get("source_links") or "")) if l.startswith("http")]
                    if body.get("live_url"):
                        links.append(str(body["live_url"]))
                    links = [normalize_url(l) for l in links]  # pop-out / player links -> the channel
                    project = {"name": body.get("name"), "creator": body.get("creator"), "content_type": body.get("content_type"),
                               "rules": body.get("rules"), "source_links": links[:3]}
                    if not (project["name"] or links):
                        raise ValueError("Give the project a name or a source link first")
                    meta = [m for m in (source_info(u, timeout=45) for u in links[:2]) if m]
                    try:
                        prof = director.research(project, meta, "", list(genres.PRESETS))
                    except director.DirectorError as exc:
                        raise ValueError(str(exc))
                    prof["at"] = now()
                    prof["from_links"] = len(meta)
                    return self._json(prof)
                if path == "/api/clip/edit":
                    from . import director
                    if not director.available():
                        raise ValueError("Editing needs the AI director. Add an ANTHROPIC_API_KEY with .\\clip.cmd -SetKey")
                    store.clip(body["campaign"], body["run"], body["id"])  # exists?
                    return self._json(jobs.submit_edit(body["campaign"], body["run"], body["id"], body.get("prompt", "")))
                if path == "/api/clip/undo":
                    from .edit import undo
                    with store.lock:
                        manifest = store.run_dir(body["campaign"], body["run"]) / "clips.json"
                        out = undo(manifest, body["id"])
                        store.forget(manifest)
                        return self._json(out)
                if path == "/api/brand/upload":
                    import base64
                    raw = str(body.get("data") or "")
                    raw = raw.split(",", 1)[1] if raw.startswith("data:") else raw
                    try:
                        blob = base64.b64decode(raw, validate=True)
                    except ValueError:
                        raise ValueError("Upload failed (bad data); try again")
                    return self._json(store.brand.add_asset(blob, str(body.get("name") or "")))
                if path == "/api/brand/asset/delete":
                    store.brand.delete_asset(str(body.get("id")))
                    return self._json({"ok": True})
                if path == "/api/brand/template/save":
                    return self._json(store.brand.save_template(body))
                if path == "/api/brand/template/delete":
                    store.brand.delete_template(str(body.get("id")))
                    return self._json({"ok": True})
                if path == "/api/brand/default":
                    store.brand.set_default(body.get("id") or None)
                    return self._json({"ok": True})
                if path == "/api/campaign/save":
                    return self._json(store.save_campaign(body))
                if path == "/api/campaign/delete":
                    # without force: only report what deleting would stop and remove (the page asks you to confirm)
                    cid = str(body.get("id"))
                    store.campaign(cid)
                    watches = [w for w in (live.list() if live else []) if w["config"].get("campaign") == cid]
                    jobs_now = jobs.active(lambda j: j.get("campaign") == cid)
                    clips_dir, src_dir = store.clips_root / cid, store.data / "campaign_sources" / cid
                    planned = [q for q in store.pub.queue() if q.get("campaign") == cid and q.get("status") == "planned"]
                    impact = {"id": cid, "name": store.campaign(cid).get("name") or cid,
                              "watches": [{"id": w["id"], "name": w["config"].get("name") or w["id"], "state": w["state"]} for w in watches],
                              "jobs": [{"label": j.get("label"), "status": j["status"]} for j in jobs_now],
                              "clips": sum(len(r.get("clips", [])) for r in store.runs() if r.get("campaign") == cid),
                              "clips_gb": dir_gb(clips_dir), "sources_gb": dir_gb(src_dir), "planned_posts": len(planned)}
                    if not body.get("force"):
                        return self._json({"confirm": impact})
                    for w in watches:
                        live.delete(w["id"])
                    cancelled = jobs.cancel(lambda j: j.get("campaign") == cid)
                    for q in planned:
                        store.pub.remove(q["id"])
                    store.delete_campaign(cid)
                    if body.get("delete_files"):
                        import shutil
                        shutil.rmtree(clips_dir, ignore_errors=True)
                        shutil.rmtree(src_dir, ignore_errors=True)
                    return self._json({"ok": True, "cancelled_jobs": cancelled, "removed_watches": len(watches)})
                if path == "/api/live/delete":
                    wid = str(body.get("id"))
                    w = next((x for x in live.list() if x["id"] == wid), None)
                    if w is None:
                        raise KeyError("No such live watch")
                    jobs_now = jobs.active(Jobs.for_watch(wid))
                    impact = {"id": wid, "name": w["config"].get("name") or wid, "state": w["state"],
                              "footage_gb": dir_gb(store.data / "live" / wid),
                              "jobs": [{"label": j.get("label"), "status": j["status"]} for j in jobs_now]}
                    if not body.get("force"):
                        return self._json({"confirm": impact})
                    cancelled = jobs.cancel(Jobs.for_watch(wid))
                    live.delete(wid)
                    return self._json({"ok": True, "cancelled_jobs": cancelled})
                if path == "/api/campaign/targeting":
                    return self._json(store.set_targeting(str(body.get("id")), str(body.get("niche") or ""),
                                                          body.get("platform_cpm")))
                if path == "/api/publish/recommend":
                    camps, profiles = {c.get("id"): c for c in store.campaigns()}, store.pub.profiles()
                    settings, queue, posts = store.pub.settings(), store.pub.queue(), store.posts()
                    out = {}
                    for k in (body.get("clips") or [])[:60]:
                        try:
                            clip = store.clip(k["campaign"], k["run"], k["id"])
                        except (KeyError, ValueError, OSError):
                            continue
                        camp = camps.get(k["campaign"], {"id": k["campaign"]})
                        out[f'{k["campaign"]}/{k["run"]}/{k["id"]}'] = publishing.recommend(clip, camp, profiles, settings, queue, posts)
                    return self._json(out)
                if path == "/api/queue/add":
                    clip = store.clip(body["campaign"], body["run"], body["id"])
                    added = store.pub.add(clip, store.campaign(body["campaign"]), body.get("picks") or [], store.posts())
                    if clip.get("status", "needs_review") == "needs_review":
                        store.update_clip(body["campaign"], body["run"], body["id"], status="approved")
                    return self._json({"added": added})
                if path == "/api/queue/update":
                    changes = {k: body[k] for k in ("scheduled_at", "caption") if k in body}
                    if body.get("status") in ("planned", "skipped"):
                        changes["status"] = body["status"]
                    return self._json(store.pub.update(str(body.get("id")), **changes))
                if path == "/api/queue/remove":
                    store.pub.remove(str(body.get("id")))
                    return self._json({"ok": True})
                if path == "/api/queue/story":
                    return self._json(store.queue_story(str(body.get("id")), bool(body.get("undo"))))
                if path == "/api/queue/posted":
                    q = store.pub.get(str(body.get("id")))
                    if q.get("status") == "posted":
                        raise ValueError("Already marked posted")
                    url = str(body.get("url", "")).strip()
                    row = store.log_post(q["campaign"], q["run"], q["clip_id"], q["platform"], url, q["profile_id"],
                                         require_url=q.get("status") == "planned")  # a TikTok draft you posted: link optional
                    store.pub.update(q["id"], status="posted", post_url=url, posted_at=now(), note="")
                    return self._json(row)
                if path == "/api/trends/refresh":
                    if trends is None:
                        raise ValueError("Trend briefs aren't available")
                    from . import director as _d
                    if not _d.available():
                        raise ValueError("Trend briefs need the AI director: add an Anthropic key (.\\clip.cmd -SetKey)")
                    started = trends.refresh_now(str(body.get("campaign") or ""))
                    return self._json({"started": started})
                if path == "/api/trends/save":
                    cid = str(body.get("campaign") or "")
                    store.campaign(cid)  # must exist
                    trends_mod.set_user(store.data, cid, notes=body.get("notes"),
                                        rivals=body.get("rivals") if isinstance(body.get("rivals"), list) else None)
                    return self._json(trends_mod.public(store.data, cid))
                if path == "/api/tiktok/connect":
                    if not tiktok:
                        raise ValueError("TikTok posting isn't available")
                    pid = str(body.get("profile_id") or "")
                    prof = next((x for x in store.pub.profiles() if x["id"] == pid), None)
                    if not prof or prof["platform"] != "tiktok":
                        raise ValueError("Pick a TikTok profile")
                    return self._json({"url": tiktok.start(pid, self.headers.get("Host", ""))})
                if path == "/api/tiktok/disconnect":
                    if tiktok:
                        tiktok.disconnect(str(body.get("profile_id") or ""))
                    return self._json({"ok": True})
                if path == "/api/autopost":
                    if autoposter is None:
                        raise ValueError("Auto-posting isn't available")
                    autoposter.save(body)
                    return self._json(autoposter.summary())
                if path == "/api/autopost/test":
                    from .autopost import PostError, UploadPost
                    if not autoposter or not autoposter.key():
                        raise ValueError("No Upload-Post key yet: run .\\clip.cmd -SetKey -Provider uploadpost")
                    try:
                        c = UploadPost(autoposter.key())
                        me = c.me()
                        return self._json({"ok": True, "plan": me.get("plan") or me.get("subscription") or "",
                                           "email": me.get("email") or "", "profiles": c.users()})
                    except PostError as e:
                        raise ValueError(f"Upload-Post: {e}")
                if path == "/api/queue/send-now":
                    if not autoposter:
                        raise ValueError("Auto-posting isn't running")
                    return self._json(autoposter.send_now(str(body.get("id"))))
                if path == "/api/queue/retry":
                    q = store.pub.get(str(body.get("id")))
                    if q.get("status") not in ("failed", "skipped", "inbox"):
                        raise ValueError("Only failed, skipped or unfinished drafts can be sent again")
                    return self._json(store.pub.update(q["id"], status="planned", error="", auto_hold="", request_id="",
                                                       note="", via=""))
                if path == "/api/posts/refresh-views":
                    if upkeep is None:
                        raise ValueError("View tracking isn't running")
                    return self._json({"started": upkeep.views_now()})
                if path == "/api/posts/update":
                    row = store.update_post(int(body["row"]), str(body["clip_id"]), body)
                    if str(body.get("post_url") or "").strip() and upkeep:
                        upkeep.views_now()  # read its views right away
                    return self._json(row)
                if path == "/api/live/start":
                    if body.get("campaign") not in {c.get("id") for c in store.campaigns()}:
                        raise ValueError("Pick a campaign")
                    if str(body.get("url", "")).startswith("test-file:"):
                        raise ValueError("Paste a live link")
                    return self._json(live.start(body))
                if path == "/api/live/stop":
                    return self._json(live.stop(str(body.get("id"))))
                if path == "/api/alerts":
                    return self._json(notify.get(store.data).configure(body.get("enabled"), body.get("topic")))
                if path == "/api/alerts/test":
                    n = notify.get(store.data)
                    n.test()
                    return self._json(n.public())
                if path == "/api/live/update":
                    changes = {k: v for k, v in body.items() if k != "id"}
                    if "campaign" in changes and changes["campaign"] not in {c.get("id") for c in store.campaigns()}:
                        raise ValueError("Pick a project")
                    return self._json(live.update(str(body.get("id")), changes))
                if path == "/api/live/clip-now":
                    if not live:
                        raise ValueError("Live streams aren't running")
                    at = None
                    if body.get("at"):
                        at = datetime.fromisoformat(str(body["at"]).replace("Z", "+00:00"))
                        if at.tzinfo is None:
                            raise ValueError("Bad time")
                    return self._json(live.clip_now(str(body.get("id")), at, float(body.get("seconds") or 60)))
                if path == "/api/live/watch":
                    if not live:
                        raise ValueError("Live streams aren't running")
                    w = live.get(str(body.get("id")))
                    start = w.watch_from(float(body.get("back") or 8))
                    return self._json({"from": start.isoformat(timespec="milliseconds"),
                                       "url": f"/live-watch/{w.id}.mp4?from=" + quote(start.isoformat(timespec="milliseconds"))})
                if path == "/api/live/clear-error":
                    return self._json(live.clear_error(str(body.get("id"))))
                if path == "/api/live/check":
                    return self._json(live.check(str(body.get("id"))))
                if path == "/api/live/resume":
                    return self._json(live.resume(str(body.get("id"))))
                if path == "/api/director/test":
                    return self._json(director_test())
                if path == "/api/campaigns":
                    return self._json({"campaigns": store.save_campaigns(str(body.get("text", "")))})
                if path == "/api/jobs":
                    body.pop("input_path", None)  # internal-only field
                    body["from_ui"] = True
                    if body.get("campaign") not in {c.get("id") for c in store.campaigns()}:
                        raise ValueError("Pick a campaign")
                    return self._json(jobs.submit(body))
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                return self._error(400, str(exc).strip("'\""))
            except Exception as exc:  # never drop the connection: the browser would only say "Failed to fetch"
                import traceback
                traceback.print_exc()
                return self._error(500, f"Something went wrong on the dashboard ({type(exc).__name__}: {str(exc)[:200]})")
            return self._error(404, "Not found")

    return Handler


def serve(data: Path, host: str, port: int) -> None:
    from .live import LiveManager
    notify.setup(data, log=lambda m: print(m, flush=True))
    store, jobs = Store(data), Jobs(data)
    live = LiveManager(data, jobs.submit_live, jobs.status_of)
    from .upkeep import Upkeep
    upkeep = Upkeep(store, log=lambda m: print(m, flush=True))
    upkeep.start()
    from .trends import Trends
    trends = Trends(store, live, log=lambda m: print(m, flush=True))
    trends.start()
    from .autopost import AutoPoster
    from .tiktok import TikTok
    tiktok = TikTok(data)
    autoposter = AutoPoster(store, log=lambda m: print(m, flush=True), tiktok=tiktok)
    autoposter.start()
    httpd = ThreadingHTTPServer((host, port), make_handler(store, jobs, live, upkeep, autoposter, tiktok, trends))
    httpd.daemon_threads = True
    print(f"[clipper] dashboard on http://127.0.0.1:{port}  (data: {data})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
