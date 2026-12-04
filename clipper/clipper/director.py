"""Optional AI "director": reads the whole transcript and the top heuristic
candidates, then picks the best moments and writes the hook + post caption.

Works with either provider through plain HTTPS (no SDK needed):
  ANTHROPIC_API_KEY  -> Claude   (model: CLIPPER_LLM_MODEL, default claude-haiku-5-5)
  OPENAI_API_KEY     -> OpenAI   (model: CLIPPER_LLM_MODEL, default gpt-4.1-mini)
If neither key is set, or the call fails, the heuristic picks are kept.
"""
from __future__ import annotations

import contextvars
import functools
import json
import os
import re
import urllib.error
import urllib.request
from contextlib import contextmanager

from .moments import Candidate

PROMPT = """You are the editor for a short-form clipping channel paid per 1,000 views.
Pick the {n} moments most likely to stop someone scrolling on short-form video apps:
strong first 2 seconds, clear payoff, makes sense with no context, funny / shocking / heated / story.
Avoid moments that need earlier context or end mid-thought.
Keep the hook and caption clean: no swear words, slurs or sexual words (rephrase; the audio can stay as is).

Content: {content_type}
What makes a great clip in this content: {guidance}
What people are talking about right now (prefer strong moments about these topics and people; a hot
topic never rescues a weak moment; in hooks and captions use the names and phrases people search for):
{trends}
Campaign rules: {rules}
Posting to: {platforms}
Language: the transcript is in "{language}". Write the hook and caption in that same language,
in the natural slang of the speakers (e.g. Dominican Spanish stays Dominican Spanish).

Full transcript (seconds):
{transcript}

Loudest audio moments (seconds; often a pop, a bang, a scream, a crowd laugh or applause,
which the transcript can't show): {loud}

Candidate windows from a keyword scorer (choose by id; you may tighten start/end
to any time inside the window but keep {min_len}-{max_len} seconds):
{candidates}

If a better moment is NOT in the list, use "id": -1 and give its start/end from the
transcript timestamps ({min_len}-{max_len} seconds, starting at the start of a line).
Prefer that over a weak candidate.

Reply with JSON only, no prose:
{{"picks":[{{"id":0,"start":0.0,"end":0.0,"score":0-100,
"hook":"on-screen title, max 7 words, no emojis",
"caption":"post caption, max 150 chars, no hashtags","why":"one sentence"}}]}}"""


def _compact_transcript(transcript: dict, limit_chars: int = 200_000) -> str:
    # ~200k characters is ~55k tokens: a full 70-minute live window of nonstop talk, and still under
    # the 100k-token prompt size above which Haiku 5.5 charges more.
    lines = [f"[{s['start']:.0f}] {s['text']}" for s in transcript.get("segments", [])]
    text = "\n".join(lines)
    return text if len(text) <= limit_chars else text[:limit_chars] + "\n[...truncated]"


class DirectorError(RuntimeError):
    pass


def provider() -> tuple[str, str] | None:
    """(provider, model) from the environment, Anthropic first. Never returns the key."""
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return "anthropic", os.environ.get("CLIPPER_LLM_MODEL", "").strip() or "claude-haiku-5-5"
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return "openai", os.environ.get("CLIPPER_LLM_MODEL", "").strip() or "gpt-4.1-mini"
    return None


def fast_model() -> str | None:
    """The model for the many small image jobs (framing each shot, the layout check, finding a face):
    CLIPPER_FAST_MODEL, else the provider's cheap model, so a stronger CLIPPER_LLM_MODEL only
    pays for the judgment work (picking moments, titles, research, trend briefs, edit plans)."""
    p = provider()
    if p is None:
        return None
    return os.environ.get("CLIPPER_FAST_MODEL", "").strip() or ("claude-haiku-5-5" if p[0] == "anthropic" else "gpt-4.1-mini")


def available() -> bool:
    return provider() is not None


_kind = contextvars.ContextVar("ai_kind", default="other")  # what a request is for, for the running cost


@contextmanager
def kind(name: str):
    """Label the AI requests made inside this block (moments, framing, check, trends...)."""
    tok = _kind.set(name)
    try:
        yield
    finally:
        _kind.reset(tok)


def _labelled(name: str):
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **k):
            with kind(name):
                return fn(*a, **k)
        return inner
    return wrap


def _post(url: str, headers: dict, body: dict, timeout: int = 90) -> dict:
    reply = _post_raw(url, headers, body, timeout)
    from . import usage
    usage.track(_kind.get(), str(body.get("model") or ""), reply)
    return reply


def _post_raw(url: str, headers: dict, body: dict, timeout: int = 90) -> dict:
    headers = {**headers, "User-Agent": "clip-agent/2.0 (+local)", "Accept": "application/json"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read().decode()).get("error", {})
            msg = err.get("message") if isinstance(err, dict) else str(err)
        except Exception:
            msg = ""
        hint = {401: "the API key was rejected", 403: "the key isn't allowed to use this model",
                404: "unknown model name (check CLIPPER_LLM_MODEL)", 429: "rate limited or out of credit"}.get(exc.code, "")
        raise DirectorError(f"HTTP {exc.code}" + (f" - {hint}" if hint else "") + (f": {msg}" if msg else "")) from None
    except urllib.error.URLError as exc:
        raise DirectorError(f"can't reach the API ({exc.reason})") from None


def _repair(s: str) -> str:
    """Fix the slips models make in JSON: .5 for 0.5, trailing commas, copied placeholders and ranges."""
    s = re.sub(r'([:\[,]\s*)(-?)\.(\d)', r'\g<1>\g<2>0.\3', s)            # .5 -> 0.5
    s = re.sub(r':\s*(-?\d+(?:\.\d+)?)\s*-\s*\d+(?:\.\d+)?(?=\s*[,}\]])', r': \1', s)  # 0.0-1.0 -> 0.0
    s = re.sub(r':\s*\.\.\.?(?=\s*[,}\]])', ': null', s)                     # "x": .. -> null
    s = re.sub(r':\s*True\b', ': true', re.sub(r':\s*False\b', ': false', re.sub(r':\s*None\b', ': null', s)))
    return re.sub(r',\s*([}\]])', r'\1', s)                                     # trailing commas


def parse_json(raw: str, list_key: str | None = None) -> dict:
    """The JSON object in an AI reply, tolerant of code fences, chatter around it, small syntax slips,
    and (with list_key) a reply cut off part-way through that list: the complete items are kept."""
    text = re.sub(r"```(?:json)?", "", raw or "")
    i = text.find("{")
    if i < 0:
        raise DirectorError(f"the AI's reply had no JSON ({(raw or '').strip()[:120]!r})")
    text = text[i:]
    dec = json.JSONDecoder()
    for attempt in (text, _repair(text)):
        try:
            obj = dec.raw_decode(attempt)[0]
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    if list_key:
        fixed = _repair(text)
        m = re.search(r'"%s"\s*:\s*\[' % re.escape(list_key), fixed)
        if m:
            items, pos = [], m.end()
            while True:
                while pos < len(fixed) and fixed[pos] in " \t\r\n,":
                    pos += 1
                try:
                    item, pos = dec.raw_decode(fixed, pos)
                except ValueError:
                    break
                items.append(item)
            if items:
                return {list_key: items, "_salvaged": True}
    raise DirectorError(f"the AI's reply wasn't valid JSON ({text[:120]!r})")


def _ask_anthropic(content, max_tokens: int, tools: list | None = None, timeout: int = 90,
                   model: str | None = None) -> tuple[str, int]:
    """One Messages call (continuing on pause_turn when a server tool like web search runs long).
    content: a prompt string or a list of content blocks (text + images). Returns (text, searches used)."""
    model = model or provider()[1]
    msgs = [{"role": "user", "content": content}]
    body = {"model": model, "max_tokens": max_tokens, "messages": msgs}
    if tools:
        body["tools"] = tools
    text, searches = "", 0
    for _ in range(4):
        data = _post(os.environ.get("CLIPPER_ANTHROPIC_URL", "https://api.anthropic.com") + "/v1/messages",
                     {"x-api-key": os.environ["ANTHROPIC_API_KEY"].strip(), "anthropic-version": "2023-06-01",
                      "content-type": "application/json"}, body, timeout=timeout)
        blocks = data.get("content", [])
        text += "".join(b.get("text", "") for b in blocks if b.get("type", "text") == "text")
        searches += sum(1 for b in blocks if b.get("type") == "server_tool_use")
        if data.get("stop_reason") != "pause_turn":
            break
        msgs.append({"role": "assistant", "content": blocks})
    return text, searches


def _ask(prompt: str, max_tokens: int = 8000) -> str:
    p = provider()
    if p is None:
        raise DirectorError("No ANTHROPIC_API_KEY or OPENAI_API_KEY set")
    name, model = p
    if name == "anthropic":
        return _ask_anthropic(prompt, max_tokens)[0]
    data = _post(os.environ.get("CLIPPER_OPENAI_URL", "https://api.openai.com") + "/v1/chat/completions",
                 {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip(), "content-type": "application/json"},
                 {"model": model, "max_completion_tokens": max_tokens, "response_format": {"type": "json_object"},
                  "messages": [{"role": "user", "content": prompt}]})
    return data["choices"][0]["message"]["content"]


@_labelled("test")
def ping() -> dict:
    """Tiny real request to prove the key and model work. Costs a few tokens."""
    p = provider()
    if p is None:
        return {"ok": False, "provider": None, "model": None, "error": "No API key in .env"}
    try:
        reply = _ask('Reply with exactly this JSON: {"ok": true}', max_tokens=1024)
        return {"ok": True, "provider": p[0], "model": p[1], "reply": reply.strip()[:60]}
    except DirectorError as exc:
        return {"ok": False, "provider": p[0], "model": p[1], "error": str(exc)[:300]}


def _free_window(transcript: dict, start: float, end: float) -> Candidate | None:
    """A window the director chose outside the shortlist, snapped to whole transcript lines."""
    segs = [s for s in transcript.get("segments", []) if s.get("words") and s["end"] > start + 0.3 and s["start"] < end - 0.3]
    if not segs:
        return None
    words = [w for s in segs for w in s["words"]]
    return Candidate(max(0.0, segs[0]["start"] - 0.25), segs[-1]["end"] + 0.6, " ".join(s["text"] for s in segs), words)


@_labelled("moments")
def direct(transcript: dict, pool: list[Candidate], n: int, rules: str,
           min_len: float, max_len: float, language: str = "en", platforms: list | None = None,
           guidance: str = "", content_type: str = "", loud: list[float] | None = None,
           trends: str = "") -> list[Candidate]:
    shortlist = pool[:30]
    listing = "\n".join(f"id={i} {c.start:.1f}-{c.end:.1f}s heuristic={c.score:.0f}: {c.text[:300]}"
                        for i, c in enumerate(shortlist))
    prompt = PROMPT.format(n=n, rules=rules or "none", transcript=_compact_transcript(transcript),
                           candidates=listing, min_len=int(min_len), max_len=int(max_len),
                           language=language or "unknown", platforms=", ".join(platforms or []) or "short-form apps",
                           content_type=content_type or "not specified",
                           guidance=guidance or "use your judgement for this kind of content",
                           loud=", ".join(f"{t:.0f}" for t in (loud or [])) or "not available",
                           trends=trends or "no trend brief yet")
    budget = min(32000, max(8000, 900 * n))  # room for every pick's title, caption and reason
    try:
        picks = parse_json(_ask(prompt, budget), "picks").get("picks", [])
    except DirectorError:  # one more try: a bad reply is usually a one-off
        picks = parse_json(_ask(prompt, budget), "picks").get("picks", [])
    chosen: list[Candidate] = []
    for p in picks:
        try:
            pid = int(p["id"])
            if pid == -1:
                base = _free_window(transcript, float(p["start"]), float(p["end"]))
                if base is None or not (min_len - 1 <= base.duration <= max_len + 1):
                    continue
                base.score = 0.0
            else:
                base = shortlist[pid]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        start = float(p.get("start", base.start))
        end = float(p.get("end", base.end))
        if pid == -1 or not (base.start - 0.5 <= start < end <= base.end + 0.5) or not (min_len - 1 <= end - start <= max_len + 1):
            start, end = base.start, base.end
        words = [w for w in base.words if start - 0.05 <= w["s"] and w["e"] <= end + 0.05]
        c = Candidate(start, end, " ".join(w["w"] for w in words) or base.text, words or base.words,
                      score=max(0.0, min(100.0, float(p.get("score", base.score)))),
                      parts={**base.parts, "heuristic": base.score / 100}, category=base.category)
        c.hook = str(p.get("hook") or "").strip()[:60].upper() or base.hook
        c.reason = ("AI" + (" (found outside the shortlist)" if pid == -1 else "") + ": " + str(p.get("why", "")).strip())[:300]
        if pid == -1:
            c.category = "ai_pick"
        c.caption = str(p.get("caption") or "").strip()[:150]
        chosen.append(c)
        if len(chosen) >= n:
            break
    return chosen


TITLE = """You title a short vertical clip someone just cut from a live stream (they picked the moment).
Language spoken: {language}. Write in that language.
Show guidance: {guidance}
Campaign rules: {rules}
What people are talking about right now: {trends}

Transcript of the clip:
{text}

Reply with JSON only: {{"hook": "on-screen title, max 6 words, ALL CAPS, makes people stop scrolling, true to the clip",
"caption": "post caption, max 150 characters, no hashtags"}}"""


@_labelled("moments")
def title_clip(text: str, language: str = "en", rules: str = "", guidance: str = "", trends: str = "") -> tuple[str, str]:
    """Hook and caption for a clip whose moment you chose yourself (Clip now)."""
    prompt = TITLE.format(language=language or "unknown", guidance=guidance or "none", rules=rules or "none",
                          trends=(trends or "no trend brief")[:3000], text=text[:6000])
    d = parse_json(_ask(prompt, 600))
    return str(d.get("hook") or "").strip()[:60].upper(), str(d.get("caption") or "").strip()[:150]


# ---------- research: the director gathers what a project's clips should look like
RESEARCH = """You set up a short-form clipping project. Research the show / creator below and work out
what makes its moments go viral as 15-90 second vertical clips.
{search_note}

Project name: {name}
Creator / show handle: {creator}
Content type picked by the user: {content_type}
Notes from the user: {notes}
Source links: {links}
Metadata of the source (from the link itself):
{meta}
{transcript}

Reply with JSON only, no prose, in this shape:
{{"name": "short name for this project, usually the show's name",
"creator": "the show's or creator's main @handle on TikTok/Instagram if you found it, else empty",
"content_type": one of {types},
"language": two-letter code of the language spoken in the show,
"niche": one short word for the audience niche (e.g. dating, reality, podcast, gaming),
"summary": "two sentences: what the show is and its format",
"guidance": "4-7 sentences, specific to THIS show: recurring segments and bits, the moments fans share,
  where a clip should start and end, what to avoid (dead air, ads, intros). Name the host and segments.",
"keywords": ["15-30 short phrases people actually SAY on the show right before or during great moments,
  in the show's language, lowercase"],
"names": "comma-separated proper names, show names and slang the transcriber should spell right",
"hashtags": ["5-8 hashtags clip pages commonly use for this show, with #"],
"cautions": "one sentence on posting rights or rules if you found any (e.g. an official clipping program,
  platforms that are off limits), else an empty string"}}"""


@_labelled("research")
def research(project: dict, meta: list[dict], transcript_sample: str = "", types: list[str] | None = None,
             max_searches: int = 5) -> dict:
    """Fill in what makes a great clip for a project. Uses Claude's web search tool when the
    Anthropic key is set (about $0.01 per search plus tokens), else the model's own knowledge."""
    p = provider()
    if p is None:
        raise DirectorError("Add an ANTHROPIC_API_KEY (or OPENAI_API_KEY) to let the AI research projects")
    use_search = p[0] == "anthropic" and max_searches > 0
    prompt = RESEARCH.format(
        search_note=("Use web search (a few targeted searches: the show's format, its host and cast, fan-favourite "
                     "moments, how clip pages caption it) before answering." if use_search else
                     "Use what you know; say less rather than guessing names."),
        name=project.get("name") or "?", creator=project.get("creator") or "?",
        content_type=project.get("content_type") or "not chosen", notes=(project.get("rules") or "")[:1500] or "none",
        links=", ".join(project.get("source_links") or []) or project.get("live_url") or "none",
        meta=json.dumps(meta, ensure_ascii=False)[:5000] if meta else "not available",
        transcript=("Transcript sample from one episode:\n" + transcript_sample[:6000]) if transcript_sample else "",
        types="|".join(types or ["other"]))
    searches = 0
    if p[0] == "anthropic":
        raw, searches = _ask_anthropic(prompt, 4000, tools=[{"type": "web_search_20250305", "name": "web_search",
                                                            "max_uses": max_searches}] if use_search else None,
                                       timeout=150)
    else:
        raw = _ask(prompt, 4000)
    try:
        d = parse_json(raw)
    except DirectorError:
        raise DirectorError("The AI didn't return a project profile. Try again.") from None
    as_list = lambda v: [str(x).strip() for x in (v if isinstance(v, list) else str(v or "").split(",")) if str(x).strip()]
    creator = str(d.get("creator") or "").strip().split()[0] if str(d.get("creator") or "").strip() else ""
    out = {"name": str(d.get("name") or "")[:60].strip(), "creator": ("@" + creator.lstrip("@")) if creator else "",
           "is_live": any(m.get("is_live") for m in meta or []),
           "content_type": d.get("content_type") if d.get("content_type") in (types or []) else "",
           "language": str(d.get("language") or "")[:2].lower(), "niche": str(d.get("niche") or "")[:30].lower(),
           "summary": str(d.get("summary") or "")[:600], "guidance": str(d.get("guidance") or "")[:2000],
           "keywords": [k.lower() for k in as_list(d.get("keywords"))][:40],
           "names": ", ".join(as_list(d.get("names")))[:800],
           "hashtags": ["#" + h.lstrip("#") for h in as_list(d.get("hashtags")) if " " not in h][:10],
           "cautions": str(d.get("cautions") or "")[:400], "model": p[1], "searches": searches}
    return out


# ---------- edits: turn "put RED FLAG on her face when she says four kids" into an edit plan
EDIT = """You edit one short vertical clip (1080x1920) for a clipping page. Turn the user's request into an edit plan.

User's request: {prompt}

The clip right now:
- length {dur:.1f} s; can start up to {room_before:.0f} s earlier and end up to {room_after:.0f} s later{recut_note}
- on-screen title (hook): {hook}
- layout: {layout}; captions: {captions}
- text overlays already on it: {overlays}
- branding templates you can switch to: {templates} (current: {template})

Transcript of the clip (seconds from the clip's start):
{transcript}
{context}{frames_note}

Reply with JSON only, no prose:
{{"summary": "what you changed, one short sentence",
"cannot": "anything in the request you couldn't do, else empty",
"trim": {{"start_offset": seconds (negative = start earlier, positive = cut the beginning), "end_offset": seconds (positive = longer)}} or null,
"hook": new title text with no swear words, "" to remove it, or null to keep,
"hook_seconds": seconds the title stays on screen, or null to keep,
"layout": "auto" | "fit" | "crop" | "split" | "stack" or null,
"captions": true | false | null,
"caption_position": "default" | "higher" | "lower" | null,
"remove_texts": "all" or a list of overlay numbers to remove, or null,
"add_texts": [{{"text": "max 6 words; an emoji only if the user asked for one", "start": s, "end": s,
   "position": "face" | "top" | "upper" | "middle" | "lower" | "bottom",
   "who": "for position face: which person, e.g. 'the woman in red on the left'",
   "size": "s" | "m" | "l" | "xl", "style": "box" | "outline",
   "color": "white" | "yellow" | "red" | "green" | "pink" | "cyan" | "orange" | "black"}}],
"template": a template id, "none", or null to keep}}
Times are seconds from the start of the clip as it is NOW. When the request ties text to something said,
use the transcript times (start a beat before the words, keep it 1.5-3 s unless asked)."""


FRAMES_NOTE = """
Frames from the footage are attached, each labelled with its time in seconds from the clip's current start
(negative = before the clip starts, beyond {dur:.0f} = after it ends). Use them to find what the request describes
happening on screen (someone throwing something, walking in, a fight starting...). When the request wants that
moment in the clip, trim so the clip starts 2-3 s before it (and ends a few seconds after, if it's at the end).
If you can't see it in any frame, say so in "cannot" and don't guess."""


def _ask_images(items: list[tuple[str, bytes]], text: str, max_tokens: int, model: str | None = None) -> str:
    """One request with labelled frames, then the instructions. Anthropic or OpenAI."""
    import base64
    p = provider()
    if p is None:
        raise DirectorError("No API key for the AI director")
    content = []
    for label, jpg in items:
        if jpg:
            content += [{"type": "text", "text": label},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(jpg).decode()}}]
    if p[0] == "anthropic":
        return _ask_anthropic(content + [{"type": "text", "text": text}], max_tokens, timeout=120, model=model)[0]
    parts = [{"type": "text", "text": c["text"]} if c["type"] == "text" else
             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + c["source"]["data"]}} for c in content]
    data = _post(os.environ.get("CLIPPER_OPENAI_URL", "https://api.openai.com") + "/v1/chat/completions",
                 {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip(), "content-type": "application/json"},
                 {"model": model or p[1], "max_completion_tokens": max_tokens, "response_format": {"type": "json_object"},
                  "messages": [{"role": "user", "content": parts + [{"type": "text", "text": text}]}]}, timeout=120)
    return data["choices"][0]["message"]["content"]


@_labelled("edits")
def plan_edit(prompt: str, info: dict, frames: list[tuple[str, bytes]] | None = None) -> dict:
    """frames: [(label, jpeg)] from around the clip, for requests about something seen on screen."""
    info = {"context": "", **info, "frames_note": FRAMES_NOTE.format(dur=info["dur"]) if frames else ""}
    text = EDIT.format(prompt=prompt.strip()[:1500], **info)
    raw = _ask_images(frames, text, 2000) if frames else _ask(text, max_tokens=2000)
    try:
        return parse_json(raw)
    except DirectorError:
        raise DirectorError("The AI didn't return an edit plan. Try rewording the request.") from None


@_labelled("framing")
def frame_shots(images_jpeg: list[bytes], crop_share: float, context: str = "", feedback: str = "") -> list[dict]:
    """Framing for a vertical clip, one decision per camera angle (one frame each).
    Returns [{mode: crop|stack|fit, x, y | x1, y1, x2, y2}] with positions as 0-1 fractions of the frame."""
    import base64
    p = provider()
    if p is None:
        raise DirectorError("No API key for the AI director")
    pct = round(crop_share * 100)
    ask = (f"Each image is one camera angle from a horizontal video{' (' + context + ')' if context else ''}. "
           "Thin yellow grid lines are drawn every 10% of the width and height: use them to measure positions "
           "exactly (the lines are not part of the video).\n"
           + (f"A first try at framing this clip was checked and looked wrong: {feedback}\nLook again carefully "
              "and correct it.\n" if feedback else "")
           + "We are turning it into a vertical 9:16 clip. For EACH image, in order, pick how to frame it:\n"
           f'- "crop": the person (or people) who matter fit inside one vertical slice {pct}% of the image width. '
           "Give x = horizontal centre of that slice (centre of their faces) and y = height of their faces.\n"
           '- "stack": exactly two people matter and they are too far apart for one slice (a two-shot). '
           "Give x1, y1 = face centre of the LEFT person and x2, y2 = face centre of the RIGHT person.\n"
           '- "split": a screen recording (a game, a video, a website) with a small webcam / face-cam box of the '
           "streamer on top of it. Give cam = [left, top, width, height] of that face-cam box: the rectangle "
           "showing a real person's face from their webcam, tight around it. Never the chat, the minimap, a menu, "
           "alerts, subscriber goals or a game character. Give x = horizontal centre of the main action in the game.\n"
           '- "fit": a wide shot of a group or a room, faces small, or nothing to centre on.\n'
           "Prefer split whenever there is a face-cam over a game or screen, crop for a single person or a close-up "
           "(including a streamer whose camera fills the frame), stack for two people side by side, fit for wide shots. "
           "Never pick crop if it would cut a face in half.\n"
           "Positions are fractions of the image: x from 0 (left edge) to 1 (right edge), y from 0 (top) to 1 (bottom).\n"
           "Reply with JSON only, one entry per image in order, numbers written like 0.42, for example:\n"
           '{"shots": [{"mode": "crop", "x": 0.42, "y": 0.35}, {"mode": "stack", "x1": 0.25, "y1": 0.4, "x2": 0.7, '
           '"y2": 0.38}, {"mode": "split", "cam": [0.0, 0.37, 0.23, 0.23], "x": 0.5}, {"mode": "fit"}]}')
    b64 = [base64.b64encode(b).decode() for b in images_jpeg]
    if p[0] == "anthropic":
        content = []
        for i, d in enumerate(b64):
            content += [{"type": "text", "text": f"Image {i + 1}:"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": d}}]
        call = lambda: _ask_anthropic(content + [{"type": "text", "text": ask}], 1500, model=fast_model())[0]
    else:
        def call():
            data = _post(os.environ.get("CLIPPER_OPENAI_URL", "https://api.openai.com") + "/v1/chat/completions",
                         {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip(), "content-type": "application/json"},
                         {"model": fast_model(), "max_completion_tokens": 1500, "response_format": {"type": "json_object"},
                          "messages": [{"role": "user", "content": [{"type": "text", "text": ask}, *(
                              {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + d}} for d in b64)]}]})
            return data["choices"][0]["message"]["content"]
    try:
        shots = parse_json(call(), "shots").get("shots", [])
    except DirectorError:  # one retry: a malformed reply is usually a one-off
        shots = parse_json(call(), "shots").get("shots", [])
    return [shots[i] if i < len(shots) and isinstance(shots[i], dict) else {"mode": "fit"} for i in range(len(images_jpeg))]


@_labelled("check")
def check_frames(items: list[tuple[str, bytes]], context: str = "") -> dict:
    """Look at frames of a finished vertical clip and say whether the framing works.
    items: [(what this frame should show, jpeg)]. Returns {"frames": [{"ok", "problem"}], "advice"}."""
    import base64
    p = provider()
    if p is None:
        raise DirectorError("No API key for the AI director")
    ask = ("These are frames from one finished vertical (9:16) short-form clip"
           f"{' made from a ' + context + ' video' if context else ''}. Each frame says what it should show. "
           "Judge only the framing, as a viewer scrolling past would see it:\n"
           "- a face that should be there is missing, cut in half, or pushed off the edge\n"
           "- a panel that should show a person shows chat, a minimap, a menu, an overlay, a donation alert, "
           "an empty wall, black or blur instead\n"
           "- the main person or action is not in the frame\n"
           "Titles, captions and the blurred background of a full-frame shot are fine. A game character is not "
           "the streamer's face. Be strict about faces, relaxed about everything else.\n"
           'Reply with JSON only: {"frames": [{"ok": true}, {"ok": false, "problem": "top panel shows the chat, '
           'not his face"}], "advice": "one sentence on how to fix it, e.g. where the webcam really is, '
           'or empty if all ok"}')
    content = []
    for i, (what, jpg) in enumerate(items):
        content += [{"type": "text", "text": f"Frame {i + 1} ({what}):"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(jpg).decode()}}]
    if p[0] == "anthropic":
        call = lambda: _ask_anthropic(content + [{"type": "text", "text": ask}], 800, model=fast_model())[0]
    else:
        def call():
            parts = []
            for c in content:
                parts.append({"type": "text", "text": c["text"]} if c["type"] == "text" else
                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + c["source"]["data"]}})
            data = _post(os.environ.get("CLIPPER_OPENAI_URL", "https://api.openai.com") + "/v1/chat/completions",
                         {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip(), "content-type": "application/json"},
                         {"model": fast_model(), "max_completion_tokens": 800, "response_format": {"type": "json_object"},
                          "messages": [{"role": "user", "content": parts + [{"type": "text", "text": ask}]}]})
            return data["choices"][0]["message"]["content"]
    try:
        return parse_json(call(), "frames")
    except DirectorError:
        return parse_json(call(), "frames")


@_labelled("edits")
def locate(images_jpeg: list[bytes], who: str) -> list[dict | None]:
    """Where is `who`'s face in each frame? Returns [{x, y}] as 0-1 fractions of the frame (or None)."""
    import base64
    p = provider()
    if p is None:
        raise DirectorError("No API key for the AI director")
    ask = (f"Each image is a frame from a 9:16 video. Find the face of: {who or 'the main person on screen'}. "
           'Reply with JSON only: {"points": [{"x": 0.0-1.0, "y": 0.0-1.0} or null for each image, in order]} '
           "giving the centre of that face as fractions of the image width and height.")
    b64 = [base64.b64encode(b).decode() for b in images_jpeg]
    if p[0] == "anthropic":
        content = [*({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": d}} for d in b64),
                   {"type": "text", "text": ask}]
        raw = _ask_anthropic(content, 400, model=fast_model())[0]
    else:
        data = _post(os.environ.get("CLIPPER_OPENAI_URL", "https://api.openai.com") + "/v1/chat/completions",
                     {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"].strip(), "content-type": "application/json"},
                     {"model": fast_model(), "max_completion_tokens": 400, "response_format": {"type": "json_object"},
                      "messages": [{"role": "user", "content": [{"type": "text", "text": ask}, *(
                          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + d}} for d in b64)]}]})
        raw = data["choices"][0]["message"]["content"]
    try:
        pts = parse_json(raw, "points").get("points", [])
    except DirectorError:
        pts = []
    out = []
    for i in range(len(images_jpeg)):
        q = pts[i] if i < len(pts) else None
        try:
            out.append({"x": min(0.95, max(0.05, float(q["x"]))), "y": min(0.92, max(0.08, float(q["y"])))} if q else None)
        except (TypeError, KeyError, ValueError):
            out.append(None)
    return out
