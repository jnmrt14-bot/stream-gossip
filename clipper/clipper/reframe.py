"""Auto layout: the AI director frames each shot of a clip.

Shows, podcasts and IRL streams cut between camera angles. One fixed crop can't suit them all:
a two-person shot cut down the middle shows half of each face, and a wide shot cropped in the
middle shows the table. So while a clip is made:

  1. camera cuts are found by comparing small frames (no model needed)
  2. shots from the same camera angle are grouped, so each angle is judged once
  3. the AI director looks at one frame per angle and picks, for each:
       split  gameplay or a screen with a face-cam box: the face cam on top, the action below
              (the AI finds the box; one box is used for the whole clip so it doesn't jump)
       crop   one person, or people close together: fill the screen, centred on them
       stack  two people too far apart for one crop: left person on top, right person below
       fit    a wide shot, a crowd, or nothing to focus on: whole frame on a blurred background
  4. the render switches layout at each cut

Without an AI key the Auto layout uses Fit for the whole clip (nothing gets cut off).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

SAMPLE_FPS = 4      # frames per second compared for cut detection
CUT_DIFF = 26.0     # mean change (0-255) of a 64x36 frame that counts as a camera cut
MIN_SHOT = 0.8      # shots shorter than this (s) join the one before
SAME_ANGLE = 16.0   # keyframes closer than this are the same camera angle
MAX_ANGLES = 8      # most frames sent to the AI per clip
STACK_ZOOM = 0.78   # each stacked panel shows this share of the source height


def _small_frames(source: Path, start: float, dur: float):
    """64x36 grey frames at SAMPLE_FPS: [(t, array)]."""
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
           "-i", str(source), "-an", "-vf", f"fps={SAMPLE_FPS},scale=64:36", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=600).stdout
    n = len(out) // (64 * 36)
    arr = np.frombuffer(out[: n * 64 * 36], np.uint8).reshape(n, 36, 64).astype(np.int16)
    return [(i / SAMPLE_FPS, arr[i]) for i in range(n)]


def shots(source: Path, start: float, end: float) -> list[dict]:
    """[{start, end, thumb}] in seconds from the clip's start, split at camera cuts."""
    import numpy as np
    frames = _small_frames(source, start, end - start)
    if not frames:
        return [{"start": 0.0, "end": round(end - start, 2), "thumb": None}]
    out, cur = [], {"start": 0.0, "frames": [frames[0][1]]}
    for (t, f), (_, prev) in zip(frames[1:], frames):
        if float(np.abs(f - prev).mean()) > CUT_DIFF and t - cur["start"] >= MIN_SHOT:
            cur["end"] = t
            out.append(cur)
            cur = {"start": t, "frames": []}
        cur["frames"].append(f)
    cur["end"] = end - start
    out.append(cur)
    return [{"start": round(s["start"], 2), "end": round(s["end"], 2),
             "thumb": s["frames"][len(s["frames"]) // 2]} for s in out]


def angles(shot_list: list[dict]) -> list[int]:
    """Camera-angle number for each shot (same angle = same framing decision)."""
    import numpy as np
    reps, ids = [], []
    for s in shot_list:
        if s["thumb"] is None:  # couldn't read frames: one angle of its own
            reps.append(None)
            ids.append(len(reps) - 1)
            continue
        best = min(range(len(reps)), key=lambda i: float(np.abs(reps[i] - s["thumb"]).mean()) if reps[i] is not None else 1e9,
                   default=None)
        if best is not None and reps[best] is not None and float(np.abs(reps[best] - s["thumb"]).mean()) < SAME_ANGLE:
            ids.append(best)
        else:
            reps.append(s["thumb"])
            ids.append(len(reps) - 1)
    return ids


def keyframe(source: Path, at: float, width: int = 640, grid: bool = False) -> bytes:
    """One frame as JPEG; grid=True draws lines every 10% so the AI can measure positions."""
    vf = f"scale={width}:-2" + (",drawgrid=w=iw/10:h=ih/10:t=1:c=yellow@0.55" if grid else "")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(source),
           "-frames:v", "1", "-vf", vf, "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120).stdout


def clean(d: dict | None) -> dict:
    """Make an AI answer safe to render."""
    def f(v, lo=0.0, hi=1.0):
        try:
            return min(hi, max(lo, float(v)))
        except (TypeError, ValueError):
            return None
    d = d or {}
    mode = d.get("mode")
    cam = d.get("cam")
    if mode == "split" and isinstance(cam, (list, tuple)) and len(cam) == 4 and None not in [f(v) for v in cam]:
        cx, cy, cw, ch = [f(v) for v in cam]
        if 0.04 <= cw <= 0.7 and 0.04 <= ch <= 0.7 and cx + cw <= 1.02 and cy + ch <= 1.02:
            return {"mode": "split", "cam": [round(cx, 3), round(cy, 3), round(min(cw, 1 - cx), 3), round(min(ch, 1 - cy), 3)],
                    "x": f(d.get("x")) if f(d.get("x")) is not None else 0.5}
    if mode == "crop" and f(d.get("x")) is not None:
        return {"mode": "crop", "x": f(d["x"]), "y": f(d.get("y")) or 0.4}
    if mode == "stack" and None not in (f(d.get("x1")), f(d.get("x2"))):
        a = (f(d["x1"]), f(d.get("y1")) or 0.4)
        b = (f(d["x2"]), f(d.get("y2")) or 0.4)
        (x1, y1), (x2, y2) = sorted([a, b])
        if x2 - x1 > 0.08:
            return {"mode": "stack", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
    return {"mode": "fit"}


def plan(source: Path, start: float, end: float, src_w: int, src_h: int, context: str = "", log=print,
         feedback: str = "") -> list[dict]:
    """[{start, end, mode, ...}] per shot, decided by the AI director. Fit everywhere if it can't decide."""
    from . import director
    shot_list = shots(source, start, end)
    ids = angles(shot_list)
    n = max(ids) + 1 if ids else 1
    decisions = [{"mode": "fit"}] * n
    if director.available():
        # longest shot of each angle gives the clearest frame
        best = {}
        for s, a in zip(shot_list, ids):
            if a not in best or (s["end"] - s["start"]) > (best[a]["end"] - best[a]["start"]):
                best[a] = s
        order = sorted(best, key=lambda a: -(best[a]["end"] - best[a]["start"]))[:MAX_ANGLES]
        imgs = [keyframe(source, start + (best[a]["start"] + best[a]["end"]) / 2, 768, grid=True) for a in order]
        crop_share = (src_h * 1080 / 1920) / src_w
        try:
            answers = director.frame_shots([i for i in imgs if i], crop_share, context, feedback)
            for a, ans in zip(order, answers):
                decisions[a] = clean(ans)
        except Exception as exc:  # framing must never stop a clip from rendering
            log(f"auto layout: AI framing failed ({exc}); using fit")
    else:
        log("auto layout needs the AI director (API key); using fit")
    cams = [d["cam"] for d in decisions if d.get("mode") == "split"]
    if cams:  # a stream's face cam doesn't move: one box (the median) for the whole clip
        box = [sorted(c[i] for c in cams)[len(cams) // 2] for i in range(4)]
        decisions = [{**d, "cam": box} if d.get("mode") == "split" else d for d in decisions]
    # a stream has no camera cuts: a "cut" there is the game changing scene, so when most of the clip is
    # face cam over gameplay, the unsure answers (fit) become split too and the layout doesn't flicker
    if cams:
        split_s = sum(s["end"] - s["start"] for s, a in zip(shot_list, ids) if decisions[a].get("mode") == "split")
        if split_s >= 0.6 * max(0.1, end - start):
            ref = next(d for d in decisions if d.get("mode") == "split")
            decisions = [ref if d.get("mode") == "fit" else d for d in decisions]
    out = []
    for s, a in zip(shot_list, ids):
        d = {**decisions[a], "start": s["start"], "end": s["end"]}
        if out and out[-1]["mode"] == d["mode"] == "fit":
            out[-1]["end"] = d["end"]
        else:
            out.append(d)
    return out


# ---------------------------------------------------------------- the ffmpeg part
def _steps(plan: list[dict], value) -> str:
    """A piecewise-constant ffmpeg expression over t: value(seg) for each segment (others reuse a neighbour)."""
    vals, last = [], None
    for seg in plan:
        v = value(seg)
        vals.append(v if v is not None else last)
        last = vals[-1] if vals[-1] is not None else last
    first = next((v for v in vals if v is not None), 0)
    vals = [first if v is None else v for v in vals]
    expr = str(vals[-1])
    for seg, v in zip(reversed(plan[:-1]), reversed(vals[:-1])):
        expr = f"if(lt(t,{seg["end"]}),{v},{expr})"
    return expr


def _when(plan: list[dict], mode: str) -> str:
    return "+".join(f"between(t,{s["start"]},{s["end"] - 0.001:.3f})" for s in plan if s["mode"] == mode)


def graph(plan: list[dict], src_w: int, src_h: int, fit_fg_h: int, tail: str) -> str:
    """Filter graph for [0:v] -> [vm], switching layout at each cut."""
    modes = {s["mode"] for s in plan}
    sw = int(round(1920 * src_w / src_h / 2) * 2)  # width after scaling to 1920 tall
    ph = int(src_h * STACK_ZOOM) // 2 * 2           # stacked panel: source region height
    pw = min(src_w, int(ph * 1080 / 960) // 2 * 2)  # ... and width (panels are 1080x960)

    gw = int(round(1280 * src_w / src_h / 2) * 2)  # split: width of the action part after scaling to 1280 tall
    box = next((s["cam"] for s in plan if s["mode"] == "split"), None)
    if box:
        cw, ch = max(2, int(box[2] * src_w) // 2 * 2), max(2, int(box[3] * src_h) // 2 * 2)
        cam_x, cam_y = int(min(box[0] * src_w, src_w - cw)), int(min(box[1] * src_h, src_h - ch))

    def game_x(seg):
        if seg["mode"] != "split":
            return None
        return int(min(max(seg.get("x", 0.5) * gw - 540, 0), gw - 1080))

    def crop_x(seg):
        if seg["mode"] != "crop":
            return None
        return int(min(max(seg["x"] * sw - 540, 0), sw - 1080))

    def panel(seg, k, axis):
        if seg["mode"] != "stack":
            return None
        if axis == "x":
            return int(min(max(seg[f"x{k}"] * src_w - pw / 2, 0), src_w - pw))
        return int(min(max(seg[f"y{k}"] * src_h - ph * 0.42, 0), src_h - ph))  # face a little above the middle

    parts, layers = [], []
    n = len(modes)
    labels = {"fit": "[fa]", "stack": "[sa]", "crop": "[ca]", "split": "[pa]"}
    used = [m for m in ("fit", "stack", "crop", "split") if m in modes]
    parts.append(f"[0:v]split={n}" + "".join(labels[m] for m in used) if n > 1 else f"[0:v]null{labels[used[0]]}")
    if "fit" in modes:
        parts.append("[fa]split=2[fa1][fa2];"
                     "[fa1]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                     "boxblur=10:2,eq=brightness=-0.10:saturation=1.15,scale=1080:1920[bg];"
                     f"[fa2]scale=1080:{fit_fg_h}[fg];[bg][fg]overlay=0:(H-h)/2,setsar=1[fitv]")
        layers.append(("fit", "[fitv]"))
    if "stack" in modes:
        parts.append(f"[sa]split=2[sl][sr];"
                     f"[sl]crop={pw}:{ph}:'{_steps(plan, lambda s: panel(s, 1, 'x'))}':'{_steps(plan, lambda s: panel(s, 1, 'y'))}',"
                     "scale=1080:960,setsar=1[top];"
                     f"[sr]crop={pw}:{ph}:'{_steps(plan, lambda s: panel(s, 2, 'x'))}':'{_steps(plan, lambda s: panel(s, 2, 'y'))}',"
                     "scale=1080:960,setsar=1[bot];[top][bot]vstack=inputs=2[stkv]")
        layers.append(("stack", "[stkv]"))
    if "crop" in modes:
        parts.append(f"[ca]scale={sw}:1920,crop=1080:1920:'{_steps(plan, crop_x)}':0,setsar=1[crpv]")
        layers.append(("crop", "[crpv]"))
    if "split" in modes:
        parts.append(f"[pa]split=2[pc][pg];"
                     f"[pc]crop={cw}:{ch}:{cam_x}:{cam_y},scale=1080:640:force_original_aspect_ratio=increase,"
                     "crop=1080:640,setsar=1[pcam];"
                     f"[pg]scale={gw}:1280,crop=1080:1280:'{_steps(plan, game_x)}':0,setsar=1[pgame];"
                     "[pcam][pgame]vstack=inputs=2[splv]")
        layers.append(("split", "[splv]"))
    base = layers[0][1]
    for i, (mode, label) in enumerate(layers[1:]):
        out = f"[ov{i}]"
        parts.append(f"{base}{label}overlay=0:0:enable='{_when(plan, mode)}'{out}")
        base = out
    parts.append(f"{base}{tail}")
    return ";".join(parts)
