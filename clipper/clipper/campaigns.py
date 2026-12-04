"""Campaigns are the starting point: each one says whose content you may clip,
where to post, what to tag, and what it pays. Keep them in data/campaigns.json."""
from __future__ import annotations

import json
from pathlib import Path

ALOFOKE_3 = {
    "id": "alofoke-3",
    "name": "La Casa de Alofoke 3",
    "marketplace": "Open permission from Alofoke Media Group (all platforms except YouTube)",
    "campaign_url": "https://acento.com.do/entretenimientos/alofoke-anuncia-la-casa-de-alofoke-3-y-permitira-monetizar-contenidos-del-reality-en-redes-sociales-9771928.html",
    "creator": "@alofokeradioshow",
    "live_url": "https://www.youtube.com/@alofokeradioshow/live",
    "cpm_usd": 0,
    "fee_pct": 0,
    "platforms": ["tiktok", "instagram_reels", "facebook_reels", "x"],
    "source_links": ["https://www.youtube.com/@alofokeradioshow/live"],
    "required_mentions": [],
    "required_hashtags": [],
    "extra_hashtags": ["#LaCasaDeAlofoke3", "#Alofoke", "#fyp"],
    "language": "es",
    "transcribe_prompt": "La Casa de Alofoke 3, Santiago Matías, Alofoke, klk, qué lo que, vaina, diablo, "
                         "mano, nominación, eliminado, la casa",
    "min_seconds": 61,
    "max_seconds": 90,
    "layout": "fit",
    "rules": "Alofoke Media Group lets creators share and monetize La Casa de Alofoke 3 on Facebook, "
             "Instagram, TikTok and X under each platform's own rules. NOT YouTube: distribution there "
             "is exclusive to the Alofoke Radio Show channel, so never post these clips to YouTube Shorts. "
             "TikTok's Creator Rewards only pays for original videos over 1 minute, hence 61-90 s clips. "
             "Season runs Nov 23, 2026 9:00 pm DR time to Jan 2, 2027, live 24/7.",
}

EXAMPLE = {
    "campaigns": [
        {
            "id": "example-gta6",
            "name": "EXAMPLE - replace with a real campaign you joined",
            "marketplace": "contentrewards / whop / vyro / direct deal",
            "campaign_url": "",
            "creator": "@creator_handle",
            "cpm_usd": 1.0,
            "fee_pct": 10,
            "max_payout_per_clip_usd": None,
            "platforms": ["tiktok", "youtube_shorts", "instagram_reels"],
            "source_links": ["https://www.youtube.com/watch?v=REPLACE"],
            "required_mentions": ["@creator_handle"],
            "required_hashtags": ["#gta6"],
            "extra_hashtags": ["#gaming", "#fyp"],
            "min_seconds": 15,
            "max_seconds": 60,
            "layout": "fit",
            "rules": "Paste the campaign brief here: banned content, watermark rules, "
                     "disclosure (#ad), language, anything that gets clips rejected.",
        },
        ALOFOKE_3,
    ]
}


def init(path: Path) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(EXAMPLE, indent=2), encoding="utf-8")
    return True


def load(path: Path, campaign_id: str) -> dict:
    if not path.is_file():
        raise SystemExit(f"No campaigns file at {path}. Run:  python -m clipper init")
    data = json.loads(path.read_text(encoding="utf-8"))
    for c in data.get("campaigns", []):
        if c.get("id") == campaign_id:
            return c
    ids = ", ".join(c.get("id", "?") for c in data.get("campaigns", []))
    raise SystemExit(f"Campaign '{campaign_id}' not found in {path}. Known: {ids}")


def post_caption(campaign: dict, hook: str, ai_caption: str = "") -> str:
    lead = ai_caption.strip() or hook.strip().capitalize()
    if not campaign.get("allow_profanity"):
        from .clean import mask
        lead = mask(lead)
    tags = []
    for t in campaign.get("required_mentions", []) + campaign.get("required_hashtags", []) \
            + campaign.get("extra_hashtags", []):
        if t and t not in tags:
            tags.append(t)
    return (lead + "\n\n" + " ".join(tags)).strip()


# ---------- form validation (dashboard Campaigns page)
import re as _re

PLATFORM_IDS = ["tiktok", "youtube_shorts", "instagram_reels", "facebook_reels", "x"]
_SLUG = _re.compile(r"[^a-z0-9]+")


def _slug(s: str) -> str:
    return _SLUG.sub("-", str(s).lower()).strip("-")[:60]


def _tokens(v, prefix: str = "") -> list[str]:
    items = v if isinstance(v, list) else _re.split(r"[\s,]+", str(v or ""))
    out = []
    for t in items:
        t = str(t).strip()
        if not t:
            continue
        if prefix and not t.startswith(prefix):
            t = prefix + t.lstrip("#@")
        if t not in out:
            out.append(t)
    return out


def _num(v, name: str, lo: float, hi: float, blank=None):
    if v in (None, ""):
        if blank is not None:
            return blank
        raise ValueError(f"{name} is required")
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if not lo <= n <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return n


def clean(body: dict, existing: list[dict]) -> dict:
    """Validate the campaign form. Unknown keys of an existing campaign are kept."""
    from .genres import PRESETS
    old_id = str(body.get("original_id") or "").strip()
    old = next((c for c in existing if c.get("id") == old_id), None) if old_id else None
    name = str(body.get("name") or "").strip()
    if not name:
        raise ValueError("Give it a name")
    kind = "content" if body.get("kind") == "content" else "campaign"
    if old:
        cid = old["id"]
    else:
        base = _slug(body.get("id") or name) or "campaign"
        cid, n = base, 2
        while any(c.get("id") == cid for c in existing):
            cid, n = f"{base}-{n}", n + 1
    platforms = [p for p in PLATFORM_IDS if p in (body.get("platforms") or [])]
    if not platforms:
        raise ValueError("Tick at least one platform")
    lo = int(_num(body.get("min_seconds"), "Shortest clip", 5, 600))
    hi = int(_num(body.get("max_seconds"), "Longest clip", 10, 600))
    if hi - lo < 8:
        raise ValueError("Longest clip must be at least 8 seconds more than the shortest")
    layout = body.get("layout") or "fit"
    if layout not in ("auto", "fit", "split", "crop", "stack"):
        raise ValueError("Layout must be auto, fit, crop, split or stack")
    lang = str(body.get("language") or "").strip().lower()
    if lang and not _re.match(r"^[a-z]{2}$", lang):
        raise ValueError("Language is a two-letter code (es, en) or blank")
    ctype = body.get("content_type") or ""
    if ctype and ctype not in PRESETS:
        raise ValueError("Unknown content type")
    links = [l.strip() for l in _re.split(r"[\n\s]+", str(body.get("source_links") or "")) if l.strip()] \
        if not isinstance(body.get("source_links"), list) else body["source_links"]
    for url in links + ([body["live_url"]] if body.get("live_url") else []):
        if not _re.match(r"^https?://", str(url)):
            raise ValueError(f"Links must start with https:// ({str(url)[:40]})")
    for url in [body.get("campaign_url")]:
        if url and not _re.match(r"^https?://", str(url)):
            raise ValueError("Campaign page must be a link (https://...)")
    c = dict(old or {})
    c.update({
        "id": cid, "name": name, "kind": kind, "content_type": ctype,
        "niche": _slug(body.get("niche") or ""), "language": lang,
        "platforms": platforms, "min_seconds": lo, "max_seconds": hi, "layout": layout,
        "creator": str(body.get("creator") or "").strip(),
        "source_links": links, "live_url": str(body.get("live_url") or "").strip(),
        "required_mentions": _tokens(body.get("required_mentions"), "@"),
        "required_hashtags": _tokens(body.get("required_hashtags"), "#"),
        "extra_hashtags": _tokens(body.get("extra_hashtags"), "#"),
        "clip_guidance": str(body.get("clip_guidance") or "").strip()[:2000],
        "keywords": [k for k in (x.strip().lower() for x in _re.split(r"[,\n]", str(body.get("keywords") or ""))) if k][:80],
        "transcribe_prompt": str(body.get("transcribe_prompt") or "").strip()[:800],
        "rules": str(body.get("rules") or "").strip()[:6000],
    })
    if kind == "campaign":
        c["marketplace"] = str(body.get("marketplace") or "").strip()
        c["campaign_url"] = str(body.get("campaign_url") or "").strip()
        c["cpm_usd"] = _num(body.get("cpm_usd"), "Rate per 1,000 views", 0, 1000, blank=0.0)
        c["fee_pct"] = _num(body.get("fee_pct"), "Fee", 0, 100, blank=0.0)
        cap = _num(body.get("max_payout_per_clip_usd"), "Max payout per clip", 0, 1_000_000, blank=-1)
        c["max_payout_per_clip_usd"] = None if cap == -1 else cap
    else:
        c.update({"marketplace": "Own content", "campaign_url": "", "cpm_usd": 0, "fee_pct": 0,
                  "max_payout_per_clip_usd": None})
        c.pop("platform_cpm", None)
    rights = str(body.get("rights") or "").strip()
    if rights not in ("", "confirmed", "tolerated", "unconfirmed"):
        raise ValueError("Unknown rights status")
    c["rights"] = rights or "unconfirmed"
    c["rights_note"] = str(body.get("rights_note") or "").strip()[:600]
    if body.get("allow_profanity") in (True, "on", "true", "1"):
        c["allow_profanity"] = True
    else:
        c.pop("allow_profanity", None)
    tpl = str(body.get("template_id") or "").strip()
    if tpl and not _re.match(r"^[A-Za-z0-9_-]{1,40}$", tpl):
        raise ValueError("Unknown branding template")
    if tpl:
        c["template_id"] = tpl
    else:
        c.pop("template_id", None)
    if body.get("ai_profile") not in (None, ""):
        try:
            prof = json.loads(body["ai_profile"]) if isinstance(body["ai_profile"], str) else body["ai_profile"]
        except ValueError:
            raise ValueError("AI research data is damaged; run it again")
        if isinstance(prof, dict):
            c["ai_profile"] = prof
    elif "ai_profile" in body:
        c.pop("ai_profile", None)
    for k in ("niche", "content_type", "live_url", "creator", "clip_guidance", "transcribe_prompt"):
        if c.get(k) in ("", None):
            c.pop(k, None)
    if not c.get("keywords"):
        c.pop("keywords", None)
    return c


def save_ai_profile(path: Path, campaign_id: str, profile: dict) -> None:
    """Store what the AI director researched, without touching anything else (atomic)."""
    import os
    import uuid as _uuid
    data = json.loads(path.read_text(encoding="utf-8"))
    for c in data.get("campaigns", []):
        if c.get("id") == campaign_id:
            c["ai_profile"] = profile
            if not c.get("content_type") and profile.get("content_type"):
                c["content_type"] = profile["content_type"]
            if not c.get("niche") and profile.get("niche"):
                c["niche"] = profile["niche"]
    tmp = path.with_name(f".{path.name}.{_uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
