"""Clipper CLI.

  python -m clipper init
  python -m clipper make --campaign ID --input /data/campaign_sources/video.mp4
  python -m clipper make --campaign ID --url https://...        (needs yt-dlp in the image)
  python -m clipper posted --campaign ID --clip CLIP_ID --platform tiktok --url https://...
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import campaigns, director, genres
from .media import download, energy_envelope, extract_wav, load_wav, probe
from .moments import Candidate, build_candidates, default_hook, pick
from .render import render_clip, thumbnail
from .transcribe import load_transcript, transcribe

HOP = 0.5


def log(msg: str) -> None:
    print(f"[clipper] {msg}", flush=True)


def loud_moments(env, hop: float, skip_before: float = 0.0, n: int = 25, apart: float = 20.0) -> list[float]:
    """Times of the loudest spikes (z-score > 3), at least `apart` seconds from each other:
    pops, bangs, screams, crowd laughs. The director sees these next to the transcript."""
    import numpy as np
    if not len(env):
        return []
    out: list[float] = []
    for i in np.argsort(env)[::-1]:
        if env[i] < 3.0 or len(out) >= n:
            break
        t = float(i) * hop
        if t >= skip_before and all(abs(t - o) >= apart for o in out):
            out.append(t)
    return sorted(out)


SLICE_DAYS = float(os.environ.get("CLIPPER_EDIT_FOOTAGE_DAYS", "3"))


MIN_BACKUP_SCORE = 30     # keyword-scorer picks below this are filler
MIN_WORDS_PER_S = 1.0     # normal talk is 2-3 words a second; less is music, silence or a countdown


def whole_clip(transcript: dict, duration: float) -> Candidate:
    """Clip now: the whole cut is the clip (you chose the moment), with every word in it for captions."""
    words = [w for s_ in transcript.get("segments", []) for w in s_.get("words", []) if w["e"] <= duration + 0.5]
    return Candidate(0.0, duration, " ".join(w["w"] for w in words), words, score=0.0, category="clip_now",
                     reason="Clipped on demand from the live stream")


def avoid_ranges(text: str) -> list[tuple[float, float]]:
    out = []
    for part in (text or "").split(";"):
        try:
            a_, b_ = (float(x) for x in part.split("-", 1))
            if b_ > a_:
                out.append((a_, b_))
        except ValueError:
            continue
    return out


def clipped_already(c, ranges: list[tuple[float, float]]) -> bool:
    """Mostly inside a moment you already clipped (more than 40% of this clip)."""
    return any(max(0.0, min(c.end, b_) - max(c.start, a_)) > 0.4 * c.duration for a_, b_ in ranges)


PAD_BEFORE = 60.0   # footage kept before each clip, so "start earlier" edits can reach back a minute
PAD_AFTER = 30.0


def save_slice(source: Path, out_dir: Path, cid: str, start: float, end: float, pad: float,
               pad_after: float | None = None) -> dict | None:
    """Live footage is deleted after a few hours; keep a re-encoded copy around each clip (a minute before,
    30 s after) so it can still be re-cut from the AI edit box (20-40 MB per clip, kept
    CLIPPER_EDIT_FOOTAGE_DAYS days)."""
    import subprocess
    a = max(0.0, start - pad)
    after = pad if pad_after is None else pad_after
    f = out_dir / ".src" / f"{cid}.mp4"
    f.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{end - a + after:.3f}",
                        "-i", str(source), "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-b:a", "128k",
                        "-movflags", "+faststart", str(f)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not f.is_file():
        log(f"couldn't keep editable footage for {cid}: {(r.stderr or '').strip()[:160]}")
        return None
    return {"path": str(f.resolve()), "offset": a}


def prune_slices(camp_dir: Path) -> None:
    cutoff = time.time() - SLICE_DAYS * 86400
    for f in camp_dir.glob("*/.src/*.mp4"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def parse_cam(value: str | None):
    if not value:
        return None
    parts = [float(x) for x in value.split(",")]
    if len(parts) != 4 or not all(0 <= p <= 1 for p in parts):
        raise SystemExit("--cam must be x,y,w,h as fractions 0-1, e.g. 0.72,0.04,0.26,0.30")
    return tuple(parts)


def cmd_make(a) -> int:
    data = Path(a.data)
    camp = campaigns.load(Path(a.campaigns or data / "campaigns.json"), a.campaign)
    from . import usage
    usage.project.set(camp["id"])  # running cost per project
    if a.url:
        log(f"downloading {a.url}")
        source = download(a.url, data / "campaign_sources" / camp["id"])
    else:
        source = Path(a.input)
    if not source.is_file():
        raise SystemExit(f"Source not found: {source}")
    meta = probe(source)
    log(f"source {source.name}: {meta['width']}x{meta['height']} {meta['fps']}fps "
        f"{meta['duration'] / 60:.1f} min")

    work = data / "clipper_work"
    t0 = time.time()
    if a.transcript:
        transcript = load_transcript(Path(a.transcript))
    else:
        if a.engine != "auto":
            os.environ["CLIPPER_TRANSCRIBE"] = a.engine
        from .transcribe import engine
        eng, eng_model = engine()
        log(f"transcribing with {eng} {eng_model if eng != 'local' else a.whisper_model} (cached after the first run)...")
        transcript = transcribe(source, work, a.whisper_model, a.language or camp.get("language") or None,
                                prompt=genres.transcribe_prompt(camp))
    from .transcribe import drop_hallucinations
    transcript, junk = drop_hallucinations(transcript)
    log(f"transcript: {len(transcript['segments'])} segments ({time.time() - t0:.0f}s)"
        + (f"; dropped {junk} that were music or silence misheard as words" if junk else ""))

    wav = work / f"{source.stem}.16k.wav"
    if not wav.is_file():
        extract_wav(source, wav)
    env = energy_envelope(load_wav(wav), HOP)

    min_len = float(a.min or camp.get("min_seconds", 18))
    max_len = float(a.max or camp.get("max_seconds", 58))
    if max_len - min_len < 8:
        raise SystemExit("max_seconds must be at least 8 seconds longer than min_seconds")
    # preferred length: 25-45 s for normal shorts; the whole allowed range for long-form rules (e.g. TikTok 60 s+)
    target = (max(min_len, 25), min(max_len, 45)) if max_len <= 60 else (min_len, max_len)
    if not camp.get("ai_profile") and a.director != "off" and director.available():
        # first job for this project: let the director look the show up once and remember it
        log("AI director is researching this project (one time; uses a few web searches)...")
        try:
            from .media import source_info
            src_meta = [source_info(a.url)] if a.url else [{"file": source.name}]
            sample = "\n".join(s_["text"] for s_ in transcript.get("segments", []))[:6000]
            prof = director.research(camp, [m for m in src_meta if m], sample, list(genres.PRESETS))
            prof["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            prof["auto"] = True
            campaigns.save_ai_profile(Path(a.campaigns or data / "campaigns.json"), camp["id"], prof)
            camp["ai_profile"] = prof
            camp.setdefault("content_type", prof.get("content_type") or "")
            log(f"research done: {prof.get('summary', '')[:160]}")
        except Exception as exc:
            log(f"research skipped ({exc})")
    ctype, guidance, keywords = genres.resolve(camp)
    if ctype:
        log(f"content type: {ctype}" + (f" · {len(keywords)} keywords" if keywords else ""))
    from . import trends
    hot_terms = trends.terms(data, camp["id"])
    hot_text = trends.context(data, camp["id"])
    if hot_terms or hot_text:
        keywords = keywords + [t for t in hot_terms if t not in keywords]
        log(f"trend brief: {len(hot_terms)} names and topics to look for")
    if a.whole:  # Clip now: you picked the moment; make exactly this into one clip
        lang = (transcript.get("language") or camp.get("language") or a.language or "en")
        picks, selector = [whole_clip(transcript, meta["duration"])], "clip now"
        c = picks[0]
        if a.note:
            c.reason = a.note[:300]
        if director.available() and a.director != "off" and c.words:
            try:
                c.hook, c.caption = director.title_clip(c.text, lang, camp.get("rules", ""), guidance, hot_text)
            except Exception as exc:
                log(f"AI title skipped ({exc})")
        c.hook = c.hook or default_hook(c, lang)
        log(f"clip now: {c.duration:.0f} s, '{c.hook}'")
    else:
        pool = build_candidates(transcript, env, HOP, meta["duration"], min_len=max(min_len, 12),
                                max_len=max_len, target=target, keywords=keywords)
        if a.skip_before:
            # live windows start with a few minutes already covered by the previous window
            pool = [c for c in pool if c.end > a.skip_before + 2]
        if not pool:
            raise SystemExit("No usable moments found (is there speech in this video?)")
        ranked = sorted(pool, key=lambda c: -c.score)
        lang = (transcript.get("language") or camp.get("language") or a.language or "en")
        picks = []
        selector = "heuristic"
        ai_answered = False  # the AI read the transcript and gave its picks (possibly none)
        dropped = 0          # AI picks removed for overlapping another pick: those slots get replaced
        use_ai = a.director == "on" or (a.director == "auto" and director.available())
        if a.director == "on" and not director.available():
            log("AI director requested but no ANTHROPIC_API_KEY / OPENAI_API_KEY is set; using heuristic picks")
        elif use_ai:
            name, model = director.provider()
            log(f"AI director: {name} {model} is reading the transcript...")
            diverse = pick(ranked, 30, max_overlap=0.5, lang=lang)
            try:
                picks = director.direct(transcript, diverse, a.clips, camp.get("rules", ""), min_len, max_len,
                                        language=lang, platforms=camp.get("platforms", []), guidance=guidance,
                                        content_type=ctype, loud=loud_moments(env, HOP, a.skip_before or 0),
                                        trends=hot_text)
                kept = []  # the AI may choose overlapping windows; keep the higher-ranked one of each pair
                for c in picks:
                    if all(max(0.0, min(c.end, o.end) - max(c.start, o.start)) / min(c.duration, o.duration) <= 0.25
                           for o in kept):
                        kept.append(c)
                if len(kept) < len(picks):
                    dropped = len(picks) - len(kept)
                    log(f"dropped {dropped} overlapping AI pick(s); filling with other moments")
                picks = kept
                ai_answered = True
                log(f"AI director picked {len(picks)} moments")
                if picks:
                    selector = f"ai_director ({model})"
            except Exception as exc:  # keep going with heuristic picks
                log(f"AI director failed ({exc}); using heuristic picks")
        def real_talk(c):  # not filler: a decent score and people actually talking
            return c.score >= MIN_BACKUP_SCORE and len(c.words) / max(1.0, c.duration) >= MIN_WORDS_PER_S

        if ai_answered and len(picks) < a.clips:
            # the AI read everything and chose fewer (or none): trust it rather than fill up with filler.
            # Only picks it lost to overlaps get replaced, with real moments that don't overlap the rest.
            if not picks:
                log("AI director found nothing worth clipping here (no talking, a countdown, a break...); no clips made")
                if a.cleanup:
                    (work / f"{source.stem}.16k.wav").unlink(missing_ok=True)
                return 0
            want = min(a.clips, len(picks) + dropped)
            for c in ranked:
                if len(picks) >= want:
                    break
                if real_talk(c) and all(max(0.0, min(c.end, o.end) - max(c.start, o.start)) / min(c.duration, o.duration) <= 0.25
                                        for o in picks):
                    c.hook = c.hook or default_hook(c, lang)
                    picks.append(c)
            if len(picks) < a.clips:
                log(f"AI director chose {len(picks)} of {a.clips}; not filling the rest with weaker moments")
        elif not picks:
            # no AI (or it failed): the keyword scorer, but only moments with real talking and a real score
            ok = [c for c in ranked if real_talk(c)]
            picks = pick(ok, a.clips, lang=lang)
            if not picks:
                log("no moment with enough talking to clip here; no clips made")
                return 0

    if avoid_ranges(a.avoid) and not a.whole:
        before = len(picks)
        picks = [c for c in picks if not clipped_already(c, avoid_ranges(a.avoid))]
        if len(picks) < before:
            log(f"left out {before - len(picks)} moment(s) you already clipped with Clip now")
        if not picks:
            log("everything worth clipping here was already clipped with Clip now; no clips made")
            return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = data / "campaign_clips" / camp["id"] / f"{source.stem}-{stamp}"
    layout = a.layout or camp.get("layout", "fit")
    cam = parse_cam(a.cam)
    if layout == "split" and not cam:  # no face-cam box typed in: let the AI find it (Auto), never shrink to fit
        log("split layout without a face-cam box: using auto, so the AI finds the face cam")
        layout = "auto"
    from .brand import Brand
    template_id = a.template or camp.get("template_id") or None
    brand_t = Brand(data).resolve(template_id, camp.get("language") or None)
    if brand_t:
        log(f"branding: {brand_t['name']}")
    all_words = [w for s_ in transcript.get("segments", []) for w in s_.get("words", [])]
    clips = []
    for n, c in enumerate(picks, 1):
        cid = hashlib.sha1(f"{source.name}|{c.start:.2f}|{c.end:.2f}".encode()).hexdigest()[:10]
        mp4 = out_dir / f"{n:02d}-{cid}.mp4"
        log(f"rendering {n}/{len(picks)}  {c.start:.1f}-{c.end:.1f}s  score {c.score:.0f}  '{c.hook}'")
        check = None
        if layout == "auto":  # framed by the AI, then checked (and fixed) before it reaches Review & post
            from .qa import render_checked
            r, check = render_checked(source, mp4, start=c.start, end=c.end, words=c.words, hook=c.hook,
                                      hook_seconds=a.hook_seconds, preset=a.preset, crf=a.crf, brand=brand_t,
                                      clean_text=not camp.get("allow_profanity"),
                                      context=ctype or camp.get("niche") or "", log=log)
        else:
            r = render_clip(source, mp4, start=c.start, end=c.end, words=c.words, hook=c.hook,
                            layout=layout, crop_x=a.crop_x, cam=cam,
                            hook_seconds=a.hook_seconds, preset=a.preset, crf=a.crf, brand=brand_t,
                            clean_text=not camp.get("allow_profanity"), context=ctype or camp.get("niche") or "",
                            log=log)
        if r.get("reframe"):
            kinds = [s_["mode"] for s_ in r["reframe"]]
            log("framing: " + ", ".join(f"{kinds.count(k)} {k}" for k in ("crop", "stack", "fit") if k in kinds))
        if not camp.get("allow_profanity"):
            from .clean import mask
            c.hook = mask(c.hook)
        thumbnail(mp4, min(1.0, c.duration / 2), mp4.with_suffix(".jpg"))
        # for later edits: the words around the clip, and footage that outlives live retention
        near = [[w["w"], round(w["s"], 2), round(w["e"], 2)] for w in all_words
                if c.start - PAD_BEFORE <= w["s"] <= c.end + PAD_AFTER]
        src = {"path": str(source.resolve()), "offset": 0.0}
        if a.cleanup:
            src = save_slice(source, out_dir, cid, c.start, c.end, PAD_BEFORE, PAD_AFTER) or src
        clips.append({"id": cid, "rank": n, "file": mp4.name, "thumbnail": mp4.with_suffix(".jpg").name,
                      **c.as_dict(), "post_caption": campaigns.post_caption(camp, c.hook, c.caption),
                      "rendered": r, "status": "needs_review", "words": near, "src": src,
                      "trending": trends.matches(f"{c.text} {c.hook}", hot_terms) if hot_terms else [],
                      **({"check": check} if check else {})})
    if a.source_started_at:
        base = datetime.fromisoformat(a.source_started_at)
        for c in clips:
            c["aired_at"] = (base + timedelta(seconds=c["start"])).isoformat(timespec="seconds")
    manifest = {"campaign": camp["id"], "campaign_name": camp.get("name"), "source": source.name,
                "source_url": a.url, "source_path": str(source.resolve()), "created_at": stamp, "layout": layout,
                "crop_x": a.crop_x, "cam": list(cam) if cam else None, "template": template_id,
                "source_started_at": a.source_started_at, "language": transcript.get("language"),
                "selector": selector, "platforms": camp.get("platforms", []), "clips": clips}
    (out_dir / "clips.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    write_review_page(out_dir, manifest)
    if a.cleanup:  # live windows: the 16 kHz audio copy is ~115 MB per hour; the transcript stays cached
        wav.unlink(missing_ok=True)
        prune_slices(data / "campaign_clips" / camp["id"])
    log(f"done: {len(clips)} clips in {out_dir}  (open review.html)")
    return 0


def write_review_page(out_dir: Path, m: dict) -> None:
    cards = []
    for c in m["clips"]:
        cards.append(f"""
<article>
  <video src="{html.escape(c['file'])}" poster="{html.escape(c['thumbnail'])}" controls preload="metadata"></video>
  <div class="meta">
    <div class="top"><b>#{c['rank']}</b> <span class="score">{c['score']:.0f}</span>
      <span class="tag">{html.escape(c['category'])}</span> <span class="dim">{c['start']:.1f}-{c['end']:.1f}s · {c['duration']:.0f}s</span></div>
    <h3>{html.escape(c['hook'])}</h3>
    <label>Post caption</label>
    <textarea rows="4">{html.escape(c['post_caption'])}</textarea>
    <button onclick="navigator.clipboard.writeText(this.previousElementSibling.value);this.textContent='Copied'">Copy caption</button>
    <details><summary>Transcript & why</summary><p>{html.escape(c['transcript'])}</p><p class="dim">{html.escape(c['reason'])}</p></details>
  </div>
</article>""")
    page = f"""<!doctype html><meta charset="utf-8"><title>Clips · {html.escape(m['campaign'])}</title>
<style>
body{{font:15px/1.45 system-ui,sans-serif;background:#0e0f12;color:#e8e8ea;margin:0;padding:28px}}
h1{{font-size:20px;margin:0 0 4px}} .dim{{color:#8b8d96;font-size:13px}}
main{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:22px;margin-top:22px}}
article{{background:#17181d;border:1px solid #262832;border-radius:14px;overflow:hidden}}
video{{width:100%;aspect-ratio:9/16;background:#000;display:block}}
.meta{{padding:14px}} h3{{font-size:16px;margin:8px 0 10px}}
.score{{background:#ffe14d;color:#111;border-radius:6px;padding:1px 7px;font-weight:700}}
.tag{{border:1px solid #3a3d4a;border-radius:6px;padding:0 6px;font-size:12px}}
label{{font-size:12px;color:#8b8d96}} textarea{{width:100%;box-sizing:border-box;background:#0e0f12;color:#e8e8ea;border:1px solid #2c2f3a;border-radius:8px;padding:8px;font:inherit}}
button{{margin-top:6px;background:#2d6cdf;color:#fff;border:0;border-radius:8px;padding:7px 12px;font-weight:600;cursor:pointer}}
details{{margin-top:10px}} summary{{cursor:pointer;color:#8b8d96}}
</style>
<h1>{html.escape(m.get('campaign_name') or m['campaign'])}</h1>
<div class="dim">{html.escape(m['source'])} · {len(m['clips'])} clips · picked by {m['selector']} · post to: {', '.join(m['platforms'])}</div>
<main>{''.join(cards)}</main>"""
    (out_dir / "review.html").write_text(page, encoding="utf-8")


def cmd_init(a) -> int:
    path = Path(a.campaigns or Path(a.data) / "campaigns.json")
    if campaigns.init(path):
        log(f"created {path} - edit it with the campaigns you joined")
    else:
        log(f"{path} already exists")
    (Path(a.data) / "campaign_sources").mkdir(parents=True, exist_ok=True)
    return 0


def cmd_posted(a) -> int:
    path = Path(a.data) / "campaign_clips" / "posts.csv"
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["posted_at", "campaign", "clip_id", "platform", "post_url",
                        "views", "approved", "payout_usd"])
        w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), a.campaign, a.clip,
                    a.platform, a.url, "", "", ""])
    log(f"logged post in {path}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="clipper", description="Campaign-first short-form clip maker")
    p.add_argument("--data", default=os.environ.get("CLIPPER_DATA", "/data"))
    p.add_argument("--campaigns", default=None, help="path to campaigns.json (default DATA/campaigns.json)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create data/campaigns.json from the example")

    m = sub.add_parser("make", help="find moments and render vertical clips")
    m.add_argument("--campaign", required=True)
    src = m.add_mutually_exclusive_group(required=True)
    src.add_argument("--input")
    src.add_argument("--url")
    m.add_argument("--clips", type=int, default=5)
    m.add_argument("--layout", choices=["auto", "fit", "crop", "split", "stack"])
    m.add_argument("--cam", help="facecam box for split layout: x,y,w,h fractions")
    m.add_argument("--crop-x", type=float, default=0.5, help="horizontal focus 0..1 for crop/split")
    m.add_argument("--min", type=float)
    m.add_argument("--max", type=float)
    m.add_argument("--hook-seconds", type=float, default=None, help="show hook only this long (default: whole clip)")
    m.add_argument("--director", choices=["auto", "on", "off"], default="auto")
    m.add_argument("--whisper-model", default=os.environ.get("CLIPPER_WHISPER_MODEL", "small"))
    m.add_argument("--language", default=None)
    m.add_argument("--transcript", help="reuse an existing transcript JSON")
    m.add_argument("--engine", choices=["auto", "groq", "openai", "local"], default="auto",
                   help="transcription engine (auto = Groq when GROQ_API_KEY is set, else local CPU)")
    m.add_argument("--preset", default="veryfast")
    m.add_argument("--crf", type=int, default=20)
    m.add_argument("--skip-before", type=float, default=0.0, help="ignore moments ending before this second (live overlap)")
    m.add_argument("--source-started-at", default=None, help="UTC time the source video starts (live windows)")
    m.add_argument("--cleanup", action="store_true", help="delete the temporary audio file afterwards")
    m.add_argument("--template", help="branding template id, or none (default: the campaign's, else the brand kit default)")
    m.add_argument("--whole", action="store_true", help="one clip of the whole input (Clip now on a live stream)")
    m.add_argument("--note", default="", help="why this clip was made (shown in Review & post)")
    m.add_argument("--avoid", default="", help="seconds already clipped, e.g. 120-180;300-360: don't pick them again")

    lv = sub.add_parser("live", help="watch a YouTube live (or HLS/RTMP) and make clips every hour")
    lv.add_argument("--campaign", required=True)
    lv.add_argument("--url", required=True, help="e.g. https://www.youtube.com/@alofokeradioshow/live")
    lv.add_argument("--clips", type=int, default=5, help="clips per window")
    lv.add_argument("--window-minutes", type=float, default=60)
    lv.add_argument("--quality", type=int, default=720)
    lv.add_argument("--keep-hours", type=float, default=6)

    po = sub.add_parser("posted", help="log that you posted a clip (for payout tracking)")
    po.add_argument("--campaign", required=True)
    po.add_argument("--clip", required=True)
    po.add_argument("--platform", required=True, choices=["tiktok", "youtube_shorts", "instagram_reels", "facebook_reels", "x"])
    po.add_argument("--url", required=True)

    bn = sub.add_parser("bench", help="measure transcription speed on this PC (and Groq, if a key is set)")
    bn.add_argument("--input", required=True)
    bn.add_argument("--seconds", type=float, default=300)

    ed = sub.add_parser("edit", help="edit one clip from a plain-language request (AI director)")
    ed.add_argument("--campaign", required=True)
    ed.add_argument("--run", required=True)
    ed.add_argument("--clip", required=True)
    ed.add_argument("--prompt-file")
    ed.add_argument("--plan-file", help="apply an edit plan (JSON) without the AI")

    sv = sub.add_parser("serve", help="run the dashboard")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8770)

    a = p.parse_args(argv)
    os.environ.setdefault("CLIPPER_DATA", str(a.data))  # where the running-cost log lives
    if a.cmd == "make" and not 1 <= a.clips <= 20:
        p.error("--clips must be 1..20")
    return {"init": cmd_init, "make": cmd_make, "posted": cmd_posted, "serve": cmd_serve, "live": cmd_live,
            "bench": cmd_bench, "edit": cmd_edit}[a.cmd](a)


def cmd_edit(a) -> int:
    from .edit import run_edit
    prompt = Path(a.prompt_file).read_text(encoding="utf-8") if a.prompt_file else ""
    plan = json.loads(Path(a.plan_file).read_text(encoding="utf-8")) if a.plan_file else None
    if not prompt.strip() and plan is None:
        raise SystemExit("Describe the edit (--prompt-file) or pass --plan-file")
    from . import usage
    usage.project.set(a.campaign)
    run_edit(Path(a.data), a.campaign, a.run, a.clip, prompt=prompt, plan=plan, log=log)
    return 0


def cmd_bench(a) -> int:
    from .transcribe import benchmark
    src = Path(a.input)
    if not src.is_file():
        raise SystemExit(f"Not found: {src}")
    log(f"transcribing the first {a.seconds:.0f}s of {src.name} with each engine...")
    for r in benchmark(src, Path(a.data) / "clipper_work", a.seconds):
        if "error" in r:
            log(f"{r['engine']:>6} {r['model']:<24} failed: {r['error']}")
            continue
        verdict = "keeps up with a live stream" if r["hours_per_hour_of_stream"] < 0.6 else \
                  "tight for 24/7 live" if r["hours_per_hour_of_stream"] < 0.9 else "too slow for 24/7 live"
        log(f"{r['engine']:>6} {r['model']:<24} {r['x_realtime']:>6}x real time  "
            f"({r['hours_per_hour_of_stream'] * 60:.0f} min per hour of stream) - {verdict}; {r['words']} words")
    return 0


def cmd_live(a) -> int:
    """Run one live watch in the foreground (the dashboard runs them in the background)."""
    import subprocess
    from .live import LiveWatch
    data = Path(a.data)
    campaigns.load(Path(a.campaigns or data / "campaigns.json"), a.campaign)  # fail early on a bad id
    results: dict[str, str] = {}

    def submit(spec: dict) -> str:
        jid = f"cli-{len(results) + 1}"
        cmd = [sys.executable, "-m", "clipper", "--data", str(data), "make", "--campaign", spec["campaign"],
               "--input", spec["input_path"], "--clips", str(spec["clips_per_window"]),
               "--skip-before", str(spec["skip_before"]), "--source-started-at", spec["source_started_at"], "--cleanup"]
        log(f"{spec['label']}: making clips")
        results[jid] = "done" if subprocess.run(cmd).returncode == 0 else "failed"
        return jid

    w = LiveWatch(data, {"id": "cli-" + a.campaign, "campaign": a.campaign, "url": a.url, "clips_per_window": a.clips,
                         "window_minutes": a.window_minutes, "quality": a.quality, "keep_hours": a.keep_hours},
                  submit, lambda jid: results.get(jid, "running"))
    w.start()
    log(f"watching {a.url} - Ctrl+C to stop")
    try:
        while True:
            time.sleep(30)
            i = w.info()
            log(f"{i['state']}: {i['message']} segments={i['segments']} backlog={i['backlog_minutes']}min")
    except KeyboardInterrupt:
        w.stop()
        w.window_tick(flush=True)
    return 0


def cmd_serve(a) -> int:
    from .dashboard import serve
    serve(Path(a.data), a.host, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
