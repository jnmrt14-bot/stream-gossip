"""Edit a rendered clip from a plain-language request ("put RED FLAG on her face when she says four kids").

  python -m clipper edit --campaign C --run R --clip ID --prompt-file request.txt
  python -m clipper edit ... --plan-file plan.json          (apply a plan without the AI)

1. The AI director turns the request into an edit plan (trim, title, layout, captions, text overlays, template).
2. Text that should sit on someone's face is placed by looking at frames of the clip.
3. The clip is re-rendered from the original footage as a new version (the old one is kept for Undo).
   If the original footage is gone (live footage is only kept for a few hours), only overlays and trims
   can be applied, on top of the first render.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import campaigns, director
from .brand import Brand
from .clean import mask
from .render import render_clip, thumbnail

Y_FOR = {"top": 0.12, "upper": 0.28, "middle": 0.45, "lower": 0.62, "bottom": 0.74}
SHIFT = {"default": 0, "higher": -260, "lower": 140}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, obj) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def find_source(data: Path, m: dict, clip: dict) -> tuple[Path | None, float]:
    """(footage path, offset): offset is subtracted from the clip's absolute times (non-zero for saved slices)."""
    src = clip.get("src") or {}
    if src.get("path") and Path(src["path"]).is_file():
        return Path(src["path"]), float(src.get("offset", 0))
    if m.get("source_path") and Path(m["source_path"]).is_file():
        return Path(m["source_path"]), 0.0
    name = m.get("source")
    for root in (data / "campaign_sources", data / "live"):
        if name and root.is_dir():
            hit = next((p for p in root.rglob(name) if p.is_file()), None)
            if hit:
                return hit, 0.0
    return None, 0.0


def clip_words(data: Path, m: dict, clip: dict) -> list[dict]:
    if clip.get("words"):
        return [{"w": w, "s": s, "e": e} for w, s, e in clip["words"]]
    stem = Path(m.get("source") or "x").stem
    for f in sorted((data / "clipper_work").glob(f"{stem}.*.transcript.json")):
        try:
            t = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        words = [w for s in t.get("segments", []) for w in s.get("words", [])]
        if words:
            return words
    return []


def current_state(m: dict, clip: dict, camp: dict) -> dict:
    s = clip.get("edit_state")
    if s:
        return json.loads(json.dumps(s))
    return {"start": clip["start"], "end": clip["end"], "hook": clip.get("hook", ""), "hook_seconds": None,
            "layout": m.get("layout") or camp.get("layout", "fit"), "crop_x": m.get("crop_x", 0.5), "cam": m.get("cam"),
            "captions": True, "caption_position": "default", "overlays": [],
            "template": m.get("template") if m.get("template") is not None else camp.get("template_id")}


def transcript_lines(words: list[dict], start: float, end: float) -> str:
    rel = [w for w in words if w["e"] > start and w["s"] < end]
    lines, cur = [], []
    for w in rel:
        cur.append(w)
        if len(cur) >= 8 or w["w"].strip().endswith((".", "?", "!")):
            lines.append(f"[{max(0, cur[0]['s'] - start):.1f}] " + " ".join(x["w"].strip() for x in cur))
            cur = []
    if cur:
        lines.append(f"[{max(0, cur[0]['s'] - start):.1f}] " + " ".join(x["w"].strip() for x in cur))
    return "\n".join(lines) or "(no speech)"


def context_lines(words: list[dict], start: float, end: float, lo: float, hi: float) -> str:
    """What's said in the saved footage just before and after the clip (times from the clip's start)."""
    def lines(ws):
        out, cur = [], []
        for w in ws:
            cur.append(w)
            if len(cur) >= 8 or w["w"].strip().endswith((".", "?", "!")):
                out.append(f"[{cur[0]['s'] - start:.1f}] " + " ".join(x["w"].strip() for x in cur))
                cur = []
        if cur:
            out.append(f"[{cur[0]['s'] - start:.1f}] " + " ".join(x["w"].strip() for x in cur))
        return "\n".join(out)
    before = lines([w for w in words if lo <= w["s"] and w["e"] <= start])
    after = lines([w for w in words if end <= w["s"] and w["e"] <= hi])
    out = ""
    if before:
        out += "\nSaid BEFORE the clip (negative seconds, in footage you can extend into):\n" + before + "\n"
    if after:
        out += "\nSaid AFTER the clip (in footage you can extend into):\n" + after + "\n"
    return out


VISUAL = re.compile(r"\b(when|before|after|earlier|later|moment|start|begin|end|include|catch|capture|show|see|happen|"
                    r"throw|hit|fight|walk|enter|leave|fall|cuando|antes|despu[eé]s|momento|empie|comien|termin|inclu|"
                    r"captur|muestr|ver\b|pasa|tir[aoó]|lanz|golpe|pele|entra|sale|cae)", re.I)


def edit_frames(video: Path, offset: float, start: float, end: float, lo: float, hi: float,
                prompt: str) -> list[tuple[str, bytes]]:
    """Frames around the clip for requests about something seen on screen: the footage before the clip and its
    first seconds (every 2 s, every 1 s close to the start), and the end plus what follows when the request is
    about the end."""
    times: list[float] = []
    a = max(lo, start - 60)
    t = a
    while t < start + 12:
        times.append(t)
        t += 1.0 if t >= start - 20 else 2.0
    if re.search(r"\b(after|later|end|ending|despu[eé]s|final|termin)", prompt, re.I) and hi > end:
        t = max(start + 12, end - 8)
        while t < min(hi, end + 30):
            times.append(t)
            t += 1.5
    times = [x for x in times if lo <= x <= hi - 0.2][:70]
    out = []
    with tempfile.TemporaryDirectory() as td:
        for i, x in enumerate(times):
            f = Path(td) / f"{i}.jpg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{max(0, x - offset):.2f}", "-i", str(video),
                            "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", str(f)], timeout=60, check=False)
            if f.is_file():
                out.append((f"{x - start:+.1f} s:", f.read_bytes()))
    return out


def frames(video: Path, times: list[float]) -> list[bytes]:
    out = []
    with tempfile.TemporaryDirectory() as td:
        for i, t in enumerate(times):
            f = Path(td) / f"{i}.jpg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{max(0, t):.2f}", "-i", str(video),
                            "-frames:v", "1", "-vf", "scale=540:960", "-q:v", "4", str(f)], timeout=60, check=False)
            out.append(f.read_bytes() if f.is_file() else b"")
    return out


def apply_plan(state: dict, plan: dict, *, can_recut: bool, lo: float, hi: float, video: Path | None = None,
               locate=None) -> tuple[dict, list[str]]:
    """New state + notes for the user. `lo`/`hi`: footage bounds in absolute seconds."""
    s = json.loads(json.dumps(state))
    notes = []
    dur = s["end"] - s["start"]
    trim = plan.get("trim") or {}
    d0 = float(trim.get("start_offset") or 0)
    d1 = float(trim.get("end_offset") or 0)
    if d0 or d1:
        ns, ne = max(lo, s["start"] + d0), min(hi, s["end"] + d1)
        if ne - ns < 3:
            notes.append("Trim skipped: the clip would be under 3 seconds")
        else:
            if (ns, ne) != (s["start"] + d0, s["end"] + d1):
                notes.append("Trimmed as far as the saved footage allows")
            shift = ns - s["start"]
            s["start"], s["end"] = ns, ne
            for o in s["overlays"]:
                o["start"], o["end"] = o["start"] - shift, o["end"] - shift
            s["overlays"] = [o for o in s["overlays"] if o["end"] > 0.2 and o["start"] < ne - ns]
    recut_only = {"hook": plan.get("hook"), "hook_seconds": plan.get("hook_seconds"), "layout": plan.get("layout"),
                  "captions": plan.get("captions"), "caption_position": plan.get("caption_position"),
                  "template": plan.get("template")}
    for k, v in recut_only.items():
        if v is None:
            continue
        if not can_recut:
            notes.append(f"Couldn't change the {k.replace('_', ' ')}: the original footage is gone, so only text and trims can be added")
            continue
        if k == "layout" and v not in ("auto", "fit", "crop", "split", "stack"):
            continue
        if k == "layout" and v == "split" and not s.get("cam"):
            notes.append("No face-cam box saved for this clip, so the AI finds it (Auto layout)")
            v = "auto"
        if k == "caption_position" and v not in SHIFT:
            continue
        s[k] = v
    rm = plan.get("remove_texts")
    if rm == "all":
        s["overlays"] = []
    elif isinstance(rm, list):
        drop = {int(i) - 1 for i in rm if str(i).lstrip("-").isdigit()}
        s["overlays"] = [o for i, o in enumerate(s["overlays"]) if i not in drop]
    new_dur = s["end"] - s["start"]
    shift0 = s["start"] - state["start"]  # plan times are relative to the clip before this trim
    for t in plan.get("add_texts") or []:
        text = str(t.get("text") or "").strip()
        if not text:
            continue
        a = max(0.0, float(t.get("start") or 0) - shift0)
        b = min(new_dur, float(t.get("end") or a + 2.5) - shift0)
        if b - a < 0.3:
            b = min(new_dur, a + 2.5)
        o = {"text": text[:60], "start": round(a, 2), "end": round(b, 2), "x": 0.5,
             "y": Y_FOR.get(t.get("position"), 0.45), "size": t.get("size") if t.get("size") in ("s", "m", "l", "xl") else "m",
             "style": "outline" if t.get("style") == "outline" else "box", "color": t.get("color") or "white"}
        if t.get("position") == "face" and locate and video:
            times = [a + shift0 + 0.15] + ([b + shift0 - 0.15] if b - a > 1.5 else [])
            try:
                pts = locate(frames(video, times), str(t.get("who") or ""))
            except Exception as exc:  # fall back to the upper third
                pts, _ = [None], notes.append(f"Couldn't find the face ({exc}); placed the text in the upper third")
            if pts and pts[0]:
                o["x"], o["y"] = pts[0]["x"], pts[0]["y"]
                if len(pts) > 1 and pts[1]:
                    o["x2"], o["y2"] = pts[1]["x"], pts[1]["y"]
            elif pts and not pts[0]:
                notes.append(f"Couldn't see that face in the frame; placed \"{text}\" in the upper third")
                o["y"] = Y_FOR["upper"]
        s["overlays"].append(o)
    return s, notes


def run_edit(data: Path, campaign: str, run: str, clip_id: str, prompt: str = "", plan: dict | None = None,
             log=print) -> dict:
    run_dir = data / "campaign_clips" / campaign / run
    mpath = run_dir / "clips.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    clip = next((c for c in m["clips"] if c["id"] == clip_id), None)
    if clip is None:
        raise SystemExit("Clip not found")
    camp = campaigns.load(data / "campaigns.json", campaign)
    brand = Brand(data)
    state = current_state(m, clip, camp)
    src, offset = find_source(data, m, clip)
    words = clip_words(data, m, clip)
    cur = run_dir / clip["file"]
    if src is not None:
        from .media import probe
        lo, hi = offset, offset + probe(src)["duration"]
    else:
        lo, hi = state["start"], state["end"]  # only within what was rendered
        log("original footage not found: only text overlays and trims can be applied")
    if plan is None:
        if not director.available():
            raise SystemExit("Editing needs the AI director (add an ANTHROPIC_API_KEY)")
        templates = brand.load()["templates"]
        info = {"dur": state["end"] - state["start"], "room_before": max(0, state["start"] - lo),
                "room_after": max(0, hi - state["end"]),
                "recut_note": "" if src else " (original footage is gone: only text and trims are possible)",
                "hook": json.dumps(state["hook"], ensure_ascii=False), "layout": state["layout"],
                "captions": "on" if state["captions"] else "off",
                "overlays": "; ".join(f"{i + 1}. \"{o['text']}\" {o['start']:.1f}-{o['end']:.1f}s"
                                      for i, o in enumerate(state["overlays"])) or "none",
                "templates": ", ".join(f"{t['id']} ({t['name']})" for t in templates) or "none",
                "template": state.get("template") or "campaign default",
                "transcript": transcript_lines(words, state["start"], state["end"]),
                "context": context_lines(words, state["start"], state["end"], lo, hi) if src else ""}
        pics = []
        if src is not None and VISUAL.search(prompt or ""):
            log("looking at the footage around the clip...")
            try:
                pics = edit_frames(src, offset, state["start"], state["end"], lo, hi, prompt)
            except Exception as exc:  # the plan still works from the transcript
                log(f"couldn't grab frames ({exc})")
        log("AI director is reading your request...")
        plan = director.plan_edit(prompt, info, pics or None)
    log("plan: " + json.dumps(plan, ensure_ascii=False)[:600])
    new, notes = apply_plan(state, plan, can_recut=src is not None, lo=lo, hi=hi, video=cur,
                            locate=director.locate if director.available() else None)
    for n in notes + ([plan["cannot"]] if plan.get("cannot") else []):
        log("note: " + n)
    version = len(clip.get("versions", [])) + 2
    out = run_dir / f"{Path(clip.get('original_file') or clip['file']).stem.split('.v')[0]}.v{version}.mp4"
    log(f"rendering version {version}...")
    check = None
    if src is not None:
        common = dict(start=new["start"] - offset, end=new["end"] - offset,
                      words=[dict(w, s=w["s"] - offset, e=w["e"] - offset) for w in words], hook=new["hook"],
                      hook_seconds=new.get("hook_seconds"), overlays=new["overlays"], captions=bool(new["captions"]),
                      caption_shift=SHIFT.get(new.get("caption_position") or "default", 0),
                      brand=brand.resolve(new.get("template"), camp.get("language") or None),
                      clean_text=not camp.get("allow_profanity"))
        ctx = camp.get("content_type") or camp.get("niche") or ""
        if new["layout"] == "auto":  # same check as new clips: framed, checked, fixed
            from .qa import render_checked
            _, check = render_checked(src, out, context=ctx, log=log, **common)
        else:
            render_clip(src, out, layout=new["layout"], crop_x=float(new.get("crop_x") or 0.5),
                        cam=tuple(new["cam"]) if isinstance(new.get("cam"), list) else None,
                        context=ctx, log=log, **common)
    else:
        base = run_dir / (clip.get("original_file") or clip["file"])
        a = new["start"] - clip.get("orig_start", clip["start"])
        render_clip(base, out, start=max(0, a), end=a + (new["end"] - new["start"]), words=[], hook="",
                    layout="none", overlays=new["overlays"], brand=None, clean_text=not camp.get("allow_profanity"))
    thumbnail(out, min(1.0, (new["end"] - new["start"]) / 2), out.with_suffix(".jpg"))
    m = json.loads(mpath.read_text(encoding="utf-8"))  # re-read: the dashboard may have changed status meanwhile
    clip = next(c for c in m["clips"] if c["id"] == clip_id)
    clip.setdefault("original_file", clip["file"])
    clip.setdefault("orig_start", clip["start"])
    clip.setdefault("versions", []).append({"file": clip["file"], "thumbnail": clip.get("thumbnail"),
                                            "state": state, "start": clip["start"], "end": clip["end"],
                                            "hook": clip.get("hook"), "at": now()})
    summary = str(plan.get("summary") or prompt or "edit")[:200]
    clip.setdefault("edit_log", []).append({"at": now(), "prompt": prompt[:500], "summary": summary,
                                            "notes": notes + ([plan["cannot"]] if plan.get("cannot") else []),
                                            "version": version})
    clip.update({"file": out.name, "thumbnail": out.with_suffix(".jpg").name, "edit_state": new,
                 "start": round(new["start"], 3), "end": round(new["end"], 3),
                 "duration": round(new["end"] - new["start"], 3), "updated_at": now(),
                "hook": new["hook"] if camp.get("allow_profanity") else mask(new["hook"])})
    if check:
        clip["check"] = check
    elif new["layout"] != "auto":
        clip.pop("check", None)  # you picked the layout yourself
    _write_json(mpath, m)
    log(f"done: {summary}")
    return clip


def undo(mpath: Path, clip_id: str) -> dict:
    m = json.loads(mpath.read_text(encoding="utf-8"))
    clip = next((c for c in m["clips"] if c["id"] == clip_id), None)
    if not clip or not clip.get("versions"):
        raise ValueError("Nothing to undo")
    prev = clip["versions"].pop()
    clip.update({"file": prev["file"], "thumbnail": prev.get("thumbnail"), "edit_state": prev["state"],
                 "start": prev["start"], "end": prev["end"], "duration": round(prev["end"] - prev["start"], 3),
                 "hook": prev.get("hook", clip.get("hook")), "updated_at": now()})
    if clip.get("edit_log"):
        clip["edit_log"][-1]["undone"] = True
    if not clip["versions"]:
        clip.pop("edit_state", None)
    _write_json(mpath, m)
    return clip
