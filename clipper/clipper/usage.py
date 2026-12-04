"""Running cost: every AI and cloud-transcription request is logged with what it cost.

Each request's token counts come back in the API reply. They're priced from the list prices below
and appended to data/ai_usage.jsonl (one line per request; job processes and the dashboard both
write to it). The Overview adds them up: today, last 7 days, this month, by job and by model.

These are estimates from list prices: your provider's console has the real bill.
"""
from __future__ import annotations

import contextvars
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

# USD per million tokens (input, output). Anthropic's model page, November 2026; Haiku's is its lowest tier.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
WEB_SEARCH = 0.01                       # per web search ($10 per 1,000)
TRANSCRIBE_PER_HOUR = {"groq": 0.04, "openai": 0.36}    # per hour of audio
KINDS = {"moments": "Picking moments", "framing": "Framing shots", "check": "Layout checks",
         "trends": "Trend briefs", "research": "Project research", "edits": "Edits",
         "transcription": "Transcription", "test": "Tests", "other": "Other"}

project = contextvars.ContextVar("usage_project", default="")


def path() -> Path | None:
    d = os.environ.get("CLIPPER_DATA", "").strip()
    return Path(d) / "ai_usage.jsonl" if d else None


def price(model: str, inp: int, out: int, searches: int = 0) -> float | None:
    p = PRICES.get(model) or next((v for k, v in PRICES.items() if model.startswith(k)), None)
    if p is None:
        return None
    return round(inp / 1e6 * p[0] + out / 1e6 * p[1] + searches * WEB_SEARCH, 6)


def record(kind: str, model: str, inp: int = 0, out: int = 0, searches: int = 0, cost: float | None = None,
           seconds: float = 0.0) -> None:
    """Append one request. Never raises: losing a cost line must never break a clip."""
    p = path()
    if p is None:
        return
    if cost is None:
        cost = price(model, inp, out, searches)
    line = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind if kind in KINDS else "other",
            "model": model, "in": int(inp), "out": int(out), "searches": int(searches),
            "seconds": round(float(seconds), 1), "usd": cost, "project": project.get()}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass


def track(kind: str, model: str, reply: dict) -> None:
    """Log an API reply's usage (Anthropic or OpenAI format)."""
    u = (reply or {}).get("usage") or {}
    inp = (u.get("input_tokens") or u.get("prompt_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) \
        + (u.get("cache_read_input_tokens") or 0)
    out = u.get("output_tokens") or u.get("completion_tokens") or 0
    searches = ((u.get("server_tool_use") or {}).get("web_search_requests") or 0)
    record(kind, model, inp, out, searches)


_cache: dict = {}


def _rows(p: Path) -> list[dict]:
    try:
        st = p.stat()
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    if _cache.get("key") != key:
        rows = []
        with open(p, encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    rows.append(json.loads(ln))
                except ValueError:
                    continue
        _cache.update(key=key, rows=rows)
    return _cache["rows"]


def summary(data: Path, tz: str = "") -> dict:
    """Totals for the Overview. Days start at midnight in your time zone."""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz) if tz else timezone.utc
    except Exception:
        zone = timezone.utc
    now = datetime.now(zone)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week0, month0, year0 = day0 - timedelta(days=6), day0.replace(day=1), day0.replace(month=1, day=1)
    out = {"today": 0.0, "week": 0.0, "month": 0.0, "year": 0.0, "all": 0.0, "since": None, "requests_today": 0,
           "requests": {"today": 0, "week": 0, "month": 0, "year": 0, "all": 0}, "unpriced": 0,
           "by_kind": {}, "by_model": {}, "by_project": {}, "daily": {}}
    for r in _rows(data / "ai_usage.jsonl"):
        try:
            t = datetime.fromisoformat(r["at"]).astimezone(zone)
        except (KeyError, ValueError, TypeError):
            continue
        usd = r.get("usd")
        if usd is None:
            out["unpriced"] += 1
            usd = 0.0
        out["all"] += usd
        out["requests"]["all"] += 1
        out["since"] = min(out["since"] or r["at"], r["at"])
        if t >= year0:
            out["year"] += usd
            out["requests"]["year"] += 1
        if t < min(week0, month0):
            continue
        if t >= week0:
            out["week"] += usd
            out["requests"]["week"] += 1
            d = t.strftime("%Y-%m-%d")
            out["daily"][d] = out["daily"].get(d, 0.0) + usd
        if t >= day0:
            out["today"] += usd
            out["requests_today"] += 1
            out["requests"]["today"] += 1
        if t >= month0:
            out["month"] += usd
            out["requests"]["month"] += 1
            for k, v in (("by_kind", r.get("kind") or "other"), ("by_model", r.get("model") or "?"),
                         ("by_project", r.get("project") or "")):
                out[k][v] = out[k].get(v, 0.0) + usd
    for k in ("today", "week", "month", "year", "all"):
        out[k] = round(out[k], 4)
    for k in ("by_kind", "by_model", "by_project", "daily"):
        out[k] = {a: round(b, 4) for a, b in sorted(out[k].items(), key=lambda x: -x[1] if k != "daily" else 0)}
    out["kinds"] = KINDS
    return out
