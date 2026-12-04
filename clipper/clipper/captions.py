"""Burned-in, word-by-word captions (the "active word" style short-form clips use)
plus an on-screen hook title, written as an ASS subtitle file for FFmpeg/libass."""
from __future__ import annotations

import re
import textwrap

FONT = "DejaVu Sans"  # ships with Debian's ffmpeg/fontconfig, so it exists in the container
HIGHLIGHT = "&H0000E5FF&"  # BGR: warm yellow


def ts(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def clean(word: str) -> str:
    word = re.sub(r"[{}\\]", "", word).strip()
    return word.upper()


def chunk_words(words: list[dict], max_words: int = 3, max_chars: int = 16) -> list[list[dict]]:
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        text = clean(w["w"])
        if not text:
            continue
        length = sum(len(clean(x["w"])) + 1 for x in cur) + len(text)
        gap = (w["s"] - cur[-1]["e"]) if cur else 0
        ends_sentence = bool(cur) and re.search(r"[.!?]$", cur[-1]["w"].strip() or "")
        if cur and (len(cur) >= max_words or length > max_chars or gap > 0.6 or ends_sentence):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


COLORS = {"white": "&H00FFFFFF&", "yellow": "&H0000E5FF&", "red": "&H003838FF&", "green": "&H0060E070&",
          "black": "&H00111111&", "pink": "&H00B469FF&", "cyan": "&H00F0E040&", "orange": "&H00008CFF&"}
SIZES = {"s": 56, "m": 76, "l": 100, "xl": 130}


_EMOJI_FONT: bool | None = None


def emoji_font() -> bool:
    """True when a one-colour emoji font (Symbola) is installed; libass then draws emoji as outline glyphs."""
    global _EMOJI_FONT
    if _EMOJI_FONT is None:
        try:
            import subprocess
            out = subprocess.run(["fc-list", ":family"], capture_output=True, text=True, timeout=15).stdout
            _EMOJI_FONT = "symbola" in out.lower()
        except Exception:
            _EMOJI_FONT = False
    return _EMOJI_FONT


def safe_text(text: str) -> str:
    """Without an emoji font libass would show boxes, so emoji are dropped; with one (see Dockerfile) they stay."""
    keep = emoji_font()
    text = "".join(ch for ch in str(text) if (keep or ord(ch) <= 0xFFFF) and ch not in "\ufe0f\u200d")
    return re.sub(r"[{}\\]", "", text).strip()


def overlay_events(overlays: list[dict], dur: float) -> list[str]:
    """Free text placed on the frame: {text, start, end, x, y, x2?, y2?, size, style, color} (x/y as 0-1)."""
    out = []
    for o in overlays or []:
        text = safe_text(o.get("text", "")).upper() if o.get("upper", True) else safe_text(o.get("text", ""))
        if not text:
            continue
        a, b = max(0.0, float(o.get("start", 0))), min(dur, float(o.get("end", dur)))
        if b - a < 0.2:
            continue
        x, y = round(float(o.get("x", 0.5)) * 1080), round(float(o.get("y", 0.45)) * 1920)
        pos = f"\\pos({x},{y})"
        if o.get("x2") is not None and o.get("y2") is not None:
            pos = f"\\move({x},{y},{round(float(o['x2']) * 1080)},{round(float(o['y2']) * 1920)})"
        style = "OverB" if o.get("style") == "box" else "OverO"
        fs = SIZES.get(o.get("size"), 76)
        col = COLORS.get(o.get("color"), COLORS["white"])
        lines = "\\N".join(textwrap.wrap(text, width=max(8, int(1400 / fs)))[:3])
        out.append(f"Dialogue: 3,{ts(a)},{ts(b)},{style},,0,0,0,,{{\\an5{pos}\\fs{fs}\\c{col}\\fad(80,120)}}{lines}")
    return out


def build_ass(words: list[dict], clip_start: float, clip_end: float, hook: str, *,
              caption_top: int, hook_bottom: int, hook_seconds: float | None,
              overlays: list[dict] | None = None, show_captions: bool = True, highlight: str = HIGHLIGHT,
              hook_colors: tuple[str, str] | None = None, mark: dict | None = None, end_text: dict | None = None,
              clean_text: bool = True) -> str:
    """`caption_top`: y of the caption line's top edge. `hook_bottom`: y the hook
    block sits above. Times in `words` are absolute; output times are clip-relative.
    mark: text watermark {text, x, y, an, size, alpha}. end_text: {text, seconds} shown over the last seconds."""
    dur = clip_end - clip_start
    hook_fg, hook_bg = hook_colors or ("&H00111111&", "&H00FFFFFF&")
    if clean_text:  # on-screen text only; the audio is untouched
        from .clean import mask
        words = [dict(w, w=mask(w["w"])) for w in words]
        hook = mask(hook)
        overlays = [dict(o, text=mask(o.get("text", ""))) for o in (overlays or [])]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT},86,&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,7,3,8,60,60,{caption_top},1
Style: Hook,{FONT},64,{hook_fg},{hook_fg},{hook_bg},{hook_bg},-1,0,0,0,100,100,0,0,3,16,0,2,90,90,{1920 - hook_bottom},1
Style: OverO,{FONT},76,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,7,3,5,40,40,0,1
Style: OverB,{FONT},76,&H00FFFFFF,&H00FFFFFF,&H30000000,&H30000000,-1,0,0,0,100,100,1,0,3,18,0,5,40,40,0,1
Style: Mark,{FONT},44,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,3,1,7,0,0,0,1
Style: End,{FONT},60,&H00111111,&H00111111,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,18,0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: list[str] = []
    if hook:
        lines = textwrap.wrap(clean(hook), width=20)[:3]
        end = dur if hook_seconds is None else min(dur, hook_seconds)
        events.append(f"Dialogue: 1,{ts(0)},{ts(end)},Hook,,0,0,0,,{{\\fad(120,200)}}" + "\\N".join(lines))

    if mark and safe_text(mark.get("text", "")):
        events.append(f"Dialogue: 2,{ts(0)},{ts(dur)},Mark,,0,0,0,,{{\\an{mark.get('an', 7)}\\pos({mark['x']},{mark['y']})"
                      f"\\fs{mark.get('size', 44)}\\alpha{mark.get('alpha', '&H4C&')}}}{safe_text(mark['text'])}")
    if end_text and safe_text(end_text.get("text", "")) and dur > 2:
        secs = min(float(end_text.get("seconds", 3)), dur - 1)
        events.append(f"Dialogue: 2,{ts(dur - secs)},{ts(dur)},End,,0,0,0,,{{\\an5\\pos(540,960)\\fad(150,0)}}"
                      + "\\N".join(textwrap.wrap(safe_text(end_text["text"]).upper(), width=22)[:2]))
    events += overlay_events(overlays or [], dur)
    if not show_captions:
        return header + "\n".join(events) + "\n"

    rel = [dict(w, s=w["s"] - clip_start, e=w["e"] - clip_start) for w in words
           if w["e"] > clip_start and w["s"] < clip_end]
    chunks = chunk_words(rel)
    for ci, chunk in enumerate(chunks):
        c_start = max(0.0, chunk[0]["s"])
        nxt = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else dur
        c_end = min(dur, nxt if nxt - chunk[-1]["e"] < 0.5 else chunk[-1]["e"] + 0.25)
        for wi, w in enumerate(chunk):
            w_start = c_start if wi == 0 else max(c_start, w["s"])
            w_end = c_end if wi == len(chunk) - 1 else max(w_start + 0.05, chunk[wi + 1]["s"])
            if w_end <= w_start:
                continue
            parts = []
            for k, x in enumerate(chunk):
                t = clean(x["w"])
                parts.append(f"{{\\c{highlight}\\fscx108\\fscy108}}{t}{{\\r}}" if k == wi else t)
            events.append(f"Dialogue: 0,{ts(w_start)},{ts(w_end)},Cap,,0,0,0,,{' '.join(parts)}")
    return header + "\n".join(events) + "\n"
