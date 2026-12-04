"""Layout check: every Auto clip is looked at before it reaches Review & post.

  1. render with the AI's framing
  2. check the finished vertical clip:
       pixels  a panel that's black or flat (an empty face-cam box, a dead stack half)
       AI      sample frames, each with what it should show: a face missing or cut in half,
               a panel showing chat, a map, a menu, an overlay or blur instead of the person
  3. if it fails: frame again with the problems spelled out, render, check again
  4. still failing: render Fit (the whole frame, nothing cut off) and say why

The result is stored on the clip as "check" and shown in Review & post:
  ok        passed first time
  fixed     failed, reframed, passed
  fallback  couldn't be framed automatically; shown full-frame
  unchecked no AI key, or the check itself errored (the clip is kept as rendered)
"""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

DARK = 16.0   # mean brightness (0-255) of a panel below this = black
FLAT = 7.0    # brightness spread below this = a flat colour or heavy blur
WHAT = {"split": "top third: the streamer's webcam with their face; below: the game or screen",
        "crop": "one person (or a few close together) filling the frame, faces fully visible",
        "stack": "two people: one in the top half, the other in the bottom half, both faces visible",
        "fit": "the whole original frame in the middle on a blurred background (wide shot)"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sample_times(plan: list[dict], dur: float, n: int = 4) -> list[tuple[float, str]]:
    """Frames to check: the middle of the longest shot of each layout, then the longest remaining shots."""
    segs = sorted(plan or [{"start": 0, "end": dur, "mode": "fit"}], key=lambda s: -(s["end"] - s["start"]))
    picked, seen = [], set()
    for s in segs:
        if s["mode"] not in seen:
            seen.add(s["mode"])
            picked.append(s)
    for s in segs:
        if len(picked) >= n:
            break
        if s not in picked and s["end"] - s["start"] >= 1.5:
            picked.append(s)
    return [(min(dur - 0.2, (s["start"] + s["end"]) / 2), s["mode"]) for s in picked[:n]]


def frame(clip: Path, at: float, width: int = 360) -> bytes:
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, at):.2f}", "-i", str(clip),
           "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60).stdout


def gray(clip: Path, at: float):
    """A 90x160 grey frame of the rendered clip, as a numpy array."""
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, at):.2f}", "-i", str(clip),
           "-frames:v", "1", "-vf", "scale=90:160", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60).stdout
    return np.frombuffer(raw, np.uint8).reshape(160, 90).astype(float) if len(raw) == 90 * 160 else None


def empty_panels(img, mode: str) -> list[str]:
    """Panels that are black or flat, from pixels alone (no AI needed)."""
    if img is None:
        return []
    # rows of a 160-tall frame, skipping the title (top) and caption (middle) bands
    panels = {"split": [("face-cam panel", img[22:53])], "stack": [("top half", img[22:70]), ("bottom half", img[88:150])],
              "crop": [("frame", img[90:150])]}.get(mode, [])
    out = []
    for name, part in panels:
        if part.mean() < DARK:
            out.append(f"the {name} is black")
        elif part.std() < FLAT:
            out.append(f"the {name} is a flat colour or heavy blur, nothing to see")
    return out


def check(clip: Path, plan: list[dict], dur: float, context: str = "") -> dict:
    """{"ok": bool, "problems": [...], "advice": str}"""
    from . import director
    times = sample_times(plan, dur)
    problems = []
    for at, mode in times:
        for p in empty_panels(gray(clip, at), mode):
            problems.append(f"at {at:.0f}s ({mode}): {p}")
    advice = ""
    if director.available():
        imgs = [(at, mode, frame(clip, at)) for at, mode in times]
        imgs = [x for x in imgs if x[2]]
        if imgs:
            verdict = director.check_frames([(f"{at:.0f}s, layout {mode}: should show {WHAT.get(mode, mode)}", img)
                                             for at, mode, img in imgs], context)
            for i, f in enumerate(verdict.get("frames") or []):
                if isinstance(f, dict) and f.get("ok") is False and i < len(imgs):
                    problems.append(f"at {imgs[i][0]:.0f}s ({imgs[i][1]}): {str(f.get('problem') or 'looks wrong')[:160]}")
            advice = str(verdict.get("advice") or "")[:300]
    return {"ok": not problems, "problems": problems[:6], "advice": advice}


def render_checked(source: Path, out_mp4: Path, *, log=print, context: str = "", **kw) -> tuple[dict, dict]:
    """render_clip with layout="auto", checked and fixed before anyone sees it. Returns (rendered, check)."""
    from . import director
    from .render import render_clip
    dur = kw["end"] - kw["start"]
    r = render_clip(source, out_mp4, layout="auto", context=context, log=log, **kw)
    if not director.available():
        return r, {"status": "unchecked", "notes": "no AI key for the layout check", "at": now()}
    try:
        c1 = check(out_mp4, r.get("reframe") or [], dur, context)
    except Exception as exc:  # a check must never lose a clip
        log(f"layout check skipped ({exc})")
        return r, {"status": "unchecked", "notes": f"check failed to run: {exc}"[:200], "at": now()}
    if c1["ok"]:
        log("layout check: ok")
        return r, {"status": "ok", "at": now()}
    first = "; ".join(c1["problems"]) + (f". Advice: {c1['advice']}" if c1["advice"] else "")
    log(f"layout check: problems ({first[:300]}); reframing")
    from .reframe import plan as make_plan
    from .media import probe
    meta = probe(source)
    try:
        plan2 = make_plan(source, kw["start"], kw["end"], meta["width"], meta["height"], context, log=log, feedback=first)
        r2 = render_clip(source, out_mp4, layout="auto", context=context, log=log, reframe_plan=plan2, **kw)
        c2 = check(out_mp4, r2.get("reframe") or [], dur, context)
    except Exception as exc:
        c2, r2 = {"ok": False, "problems": [f"reframing failed: {exc}"[:200]], "advice": ""}, r
    if c2["ok"]:
        log("layout check: fixed on the second try")
        return r2, {"status": "fixed", "notes": first[:400], "at": now()}
    log("layout check: still wrong; using the whole frame (fit)")
    r3 = render_clip(source, out_mp4, layout="fit", context=context, log=log, **kw)
    r3["reframe"] = [{"mode": "fit", "start": 0.0, "end": round(dur, 2)}]
    return r3, {"status": "fallback", "notes": ("; ".join(c2["problems"]) or first)[:400], "at": now()}
