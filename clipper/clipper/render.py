"""Cut a moment from the ORIGINAL source and render a 1080x1920 post-ready MP4.

Layouts (any kind of video: gaming, podcasts, IRL, shows)
  fit    full frame on a blurred background, hook above, captions below (safest:
         nothing gets cropped off)
  crop   fill the frame from a vertical slice (`--crop-x` picks where, 0=left 1=right);
         one person talking: IRL, just chatting, a single-camera podcast shot
  split  a box on top (`--cam x,y,w,h` as fractions of the source, e.g. a face cam),
         the rest of the frame below (gameplay)
  stack  left half of the frame on top, right half below: two people sitting side
         by side (podcasts, reactions, interviews)
  auto   the AI director frames every camera angle: crop, stack or fit per shot,
         switching at each cut (shows and podcasts filmed with several cameras)

Encoding is chosen for clean playback everywhere: H.264 High, yuv420p, constant
frame rate, +faststart, AAC 48 kHz, loudness normalised to -14 LUFS (the level
TikTok/YouTube/Instagram normalise to, so clips don't sound quiet next to others).
"""
from __future__ import annotations

from pathlib import Path

from .captions import build_ass
from .media import probe, run

W, H = 1080, 1920
LAYOUTS = ("auto", "fit", "crop", "split", "stack")


def _esc(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def layout_geometry(layout: str, src_w: int, src_h: int) -> dict:
    if layout == "fit":
        fg_h = min(H, round(W * src_h / src_w / 2) * 2)
        top = (H - fg_h) // 2
        return {"caption_top": top + fg_h + 50, "hook_bottom": top - 50, "fg_h": fg_h}
    if layout == "auto":  # captions where they suit every shot type: the seam of a stack, just below a crop's faces
        return {"caption_top": 880, "hook_bottom": 230, "fg_h": min(H, round(W * src_h / src_w / 2) * 2)}
    if layout == "crop":
        return {"caption_top": 1180, "hook_bottom": 520}
    if layout == "split":
        return {"caption_top": 600, "hook_bottom": 230}  # title over the top of the facecam; bottom is covered by app UI
    if layout == "stack":
        return {"caption_top": 880, "hook_bottom": 230}  # captions sit on the seam between the two people
    if layout == "none":  # re-editing an already rendered 1080x1920 clip (original footage is gone)
        return {"caption_top": 1300, "hook_bottom": 520}
    raise ValueError("layout must be fit, crop, split or stack")


def video_graph(layout: str, geo: dict, ass: Path, fps: float, crop_x: float = 0.5,
                cam: tuple[float, float, float, float] | None = None, plan: list[dict] | None = None,
                src: tuple[int, int] = (1920, 1080)) -> str:
    tail = f"ass=filename='{_esc(ass)}',fps={fps},format=yuv420p,setsar=1[vm]"
    if layout == "auto":
        from .reframe import graph
        return graph(plan or [{"mode": "fit", "start": 0, "end": 1e9}], src[0], src[1], geo["fg_h"], tail)
    if layout == "none":
        return f"[0:v]scale=1080:1920,setsar=1,{tail}"
    if layout == "fit":
        return ("[0:v]split=2[a][b];"
                "[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                "boxblur=10:2,eq=brightness=-0.10:saturation=1.15,scale=1080:1920[bg];"
                f"[b]scale=1080:{geo['fg_h']}[fg];"
                f"[bg][fg]overlay=0:(H-h)/2,{tail}")
    if layout == "crop":
        cx = min(1.0, max(0.0, crop_x))
        return (f"[0:v]scale=-2:1920,crop=1080:1920:(iw-1080)*{cx}:0,{tail}")
    if layout == "split":
        if not cam:
            raise ValueError("split layout needs --cam x,y,w,h")
        x, y, w, h = cam
        cx = min(1.0, max(0.0, crop_x))
        return ("[0:v]split=2[c][g];"
                f"[c]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},scale=1080:640:force_original_aspect_ratio=increase,"
                "crop=1080:640[cam];"
                f"[g]scale=-2:1280,crop=1080:1280:(iw-1080)*{cx}:0[game];"
                f"[cam][game]vstack=inputs=2,{tail}")
    if layout == "stack":
        return ("[0:v]split=2[l][r];"
                "[l]crop=iw/2:ih:0:0,scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960[top];"
                "[r]crop=iw/2:ih:iw/2:0,scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960[bot];"
                f"[top][bot]vstack=inputs=2,{tail}")
    raise ValueError("layout must be fit, crop, split or stack")


def _hex_bgr(color: str) -> str:
    c = color.lstrip("#")
    return f"0x{c[0:2]}{c[2:4]}{c[4:6]}"


def render_clip(source: Path, out_mp4: Path, *, start: float, end: float, words: list[dict],
                hook: str, layout: str = "fit", crop_x: float = 0.5, cam=None,
                hook_seconds: float | None = None, preset: str = "veryfast", crf: int = 20,
                overlays: list[dict] | None = None, captions: bool = True, caption_shift: int = 0,
                brand: dict | None = None, clean_text: bool = True, context: str = "",
                reframe_plan: list[dict] | None = None, log=print) -> dict:
    """clean_text: mask swear words in the title, captions and overlays (the audio is untouched).
    brand: a template from brand.Brand.resolve() (watermark, end text, outro card, colours) or None.
    layout "auto": the AI director frames each shot (reframe.py); context = the kind of video, for it.
    The plan it used comes back as rendered["reframe"]."""
    from .brand import HIGHLIGHTS, HOOK_STYLES, POSITIONS
    meta = probe(source)
    if not meta["width"]:
        raise ValueError("Source has no video")
    if not (0 <= start < end <= meta["duration"] + 0.5):
        raise ValueError("Clip window is outside the source video")
    end = min(end, meta["duration"])
    fps = 60 if meta["fps"] > 45 else 30
    geo = layout_geometry(layout, meta["width"], meta["height"])
    plan = None
    if layout == "auto":
        from .reframe import plan as make_plan
        plan = reframe_plan or make_plan(source, start, end, meta["width"], meta["height"], context, log=log)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    brand = brand or {}
    wm = brand.get("watermark") or {}
    mark = None
    def wm_y(y: int) -> int:
        # split layout: the title sits at the top of the facecam, so a top watermark goes just below it
        if layout in ("split", "stack", "auto") and str(wm.get("position", "top-left")).startswith("top") and hook:
            return geo["hook_bottom"] + 24
        return y
    if wm.get("type") == "text" and wm.get("text"):
        x, y = POSITIONS.get(wm.get("position"), POSITIONS["top-left"])
        y = wm_y(y)
        an = 9 if x is None else 8 if x == "center" else 7
        mark = {"text": wm["text"], "x": 1032 if x is None else 540 if x == "center" else x, "y": y, "an": an,
                "size": int(28 + float(wm.get("size_pct", 16)) * 1.6),
                "alpha": f"&H{int((1 - float(wm.get('opacity', 0.7))) * 255):02X}&"}
    et = brand.get("end_text") or {}
    ass = out_mp4.with_suffix(".ass")
    ass.write_text(build_ass(words, start, end, hook, caption_top=geo["caption_top"] + int(caption_shift),
                             hook_bottom=geo["hook_bottom"], hook_seconds=hook_seconds, overlays=overlays,
                             show_captions=captions and layout != "none",
                             highlight=HIGHLIGHTS.get(brand.get("highlight"), HIGHLIGHTS["yellow"]),
                             hook_colors=HOOK_STYLES.get(brand.get("hook_style")), mark=mark,
                             end_text=et if et.get("enabled") else None, clean_text=clean_text), encoding="utf-8")
    dur = round(end - start, 3)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}", "-t", f"{dur}", "-i", str(source)]
    n_in = 1
    if meta["has_audio"]:
        audio_in = "[0:a:0]"
    else:
        cmd += ["-f", "lavfi", "-t", f"{dur}", "-i", "anullsrc=r=48000:cl=stereo"]
        audio_in, n_in = "[1:a]", 2
    aform = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
    graph = [video_graph(layout, geo, ass, fps, crop_x, cam, plan, (meta["width"], meta["height"])),
             f"{audio_in}loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,{aform}[am]"]
    vlabel = "[vm]"
    if wm.get("type") == "image" and wm.get("image"):
        cmd += ["-loop", "1", "-i", str(wm["image"])]
        w = int(1080 * float(wm.get("size_pct", 16)) / 100)
        x, y = POSITIONS.get(wm.get("position"), POSITIONS["top-left"])
        y = wm_y(y)
        xe = "W-w-48" if x is None else "(W-w)/2" if x == "center" else str(x)
        graph.append(f"[{n_in}:v]scale={w}:-1,format=rgba,colorchannelmixer=aa={float(wm.get('opacity', 0.7)):.2f}[wm];"
                     f"{vlabel}[wm]overlay={xe}:{y}:shortest=1,format=yuv420p[vw]")
        vlabel, n_in = "[vw]", n_in + 1
    ou = brand.get("outro") or {}
    outro_s = float(ou.get("seconds", 1.5)) if ou.get("enabled") else 0.0
    if outro_s:
        bg = _hex_bgr(ou.get("background") or "#000000")
        oass = out_mp4.with_suffix(".outro.ass")
        text = ou.get("text") or ""
        oass.write_text(build_ass([], 0, outro_s, "", caption_top=1300, hook_bottom=600, hook_seconds=None,
                                  show_captions=False,
                                  overlays=[{"text": text, "start": 0, "end": outro_s, "x": 0.5,
                                             "y": 0.72 if ou.get("image") else 0.5, "size": "l", "style": "outline"}]
                                  if text else []), encoding="utf-8")
        if ou.get("image"):
            cmd += ["-loop", "1", "-t", f"{outro_s}", "-i", str(ou["image"])]
            graph.append(f"[{n_in}:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
                         f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color={bg},")
        else:
            cmd += ["-f", "lavfi", "-t", f"{outro_s}", "-i", f"color=c={bg}:s=1080x1920:r={fps}"]
            graph.append(f"[{n_in}:v]")
        graph[-1] += f"ass=filename='{_esc(oass)}',fps={fps},format=yuv420p,setsar=1[ov]"
        cmd += ["-f", "lavfi", "-t", f"{outro_s}", "-i", "anullsrc=r=48000:cl=stereo"]
        graph.append(f"[{n_in + 1}:a]{aform}[ao]")
        graph.append(f"{vlabel}[am][ov][ao]concat=n=2:v=1:a=1[v][a]")
    else:
        graph.append(f"{vlabel}null[v];[am]anull[a]")
    tmp = out_mp4.with_name("." + out_mp4.name)
    cmd += ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high",
            "-level:v", "4.2", "-pix_fmt", "yuv420p", "-g", str(fps * 2),
            "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-movflags", "+faststart",
            "-f", "mp4", str(tmp)]
    try:
        run(cmd, timeout=1800)
        tmp.replace(out_mp4)
    finally:
        tmp.unlink(missing_ok=True)
    rendered = probe(out_mp4)
    if (rendered["width"], rendered["height"]) != (W, H):
        raise RuntimeError("Rendered clip is not 1080x1920")
    if plan is not None:
        rendered["reframe"] = plan
    return rendered


def thumbnail(clip: Path, at: float, dest: Path) -> Path:
    run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0, at):.2f}",
         "-i", str(clip), "-frames:v", "1", "-q:v", "3", str(dest)], timeout=120)
    return dest
