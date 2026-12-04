"""Word-level transcription, cached next to the source. Two engines:

  cloud  Groq's whisper-large-v3-turbo (GROQ_API_KEY), ~200x faster than real time and more
         accurate than the local models. Used automatically when the key is set. The audio is
         sent to Groq in 10-minute FLAC pieces; nothing else leaves the PC.
         (CLIPPER_TRANSCRIBE=openai uses OpenAI's whisper-1 instead; it costs ~9x more.)
  local  faster-whisper on the CPU (`small` by default). Used when there's no key, or as the
         fallback if the cloud call fails.

CLIPPER_TRANSCRIBE = auto (default) | groq | openai | local
The result is cached, so re-running the selector or re-rendering costs nothing.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from .media import MediaError, extract_wav, load_wav, probe, run

CHUNK_SECONDS = 600
USER_AGENT = "clip-agent/2.0 (+local)"
CHUNK_OVERLAP = 2.0
CLOUD = {
    "groq": {"url": "https://api.groq.com/openai/v1/audio/transcriptions", "key": "GROQ_API_KEY",
             "model": "whisper-large-v3-turbo", "env_url": "CLIPPER_GROQ_URL"},
    "openai": {"url": "https://api.openai.com/v1/audio/transcriptions", "key": "OPENAI_API_KEY",
               "model": "whisper-1", "env_url": "CLIPPER_OPENAI_STT_URL"},
}


def log(msg: str) -> None:
    print(f"[clipper] {msg}", flush=True)


def engine() -> tuple[str, str]:
    """(engine, model) that transcribe() will use first."""
    choice = os.environ.get("CLIPPER_TRANSCRIBE", "auto").strip().lower()
    if choice in CLOUD and os.environ.get(CLOUD[choice]["key"], "").strip():
        return choice, CLOUD[choice]["model"]
    if choice == "auto" and os.environ.get("GROQ_API_KEY", "").strip():
        return "groq", CLOUD["groq"]["model"]
    return "local", os.environ.get("CLIPPER_WHISPER_MODEL", "small")


def cache_path(work_dir: Path, source: Path, model: str) -> Path:
    return work_dir / f"{source.stem}.{model}.transcript.json"


def load_transcript(path: Path) -> dict:
    """Load a transcript. Segments without word timings (e.g. the old pipeline's
    reports) get evenly spread word times so they can still be captioned."""
    data = json.loads(path.read_text(encoding="utf-8"))
    segs = data.get("segments") or data.get("transcript_segments")
    if not isinstance(segs, list):
        raise ValueError(f"{path} is not a transcript file")
    fixed = []
    for s in segs:
        start, end, text = float(s["start"]), float(s["end"]), str(s.get("text", "")).strip()
        words = s.get("words")
        if not words:
            tokens = text.split()
            step = (end - start) / max(1, len(tokens))
            words = [{"w": t, "s": round(start + i * step, 3), "e": round(start + (i + 1) * step, 3), "p": 0.5}
                     for i, t in enumerate(tokens)]
        if words:
            fixed.append({"start": start, "end": end, "text": text, "words": words})
    data["segments"] = fixed
    return data


def transcribe(source: Path, work_dir: Path, model: str | None = None,
               language: str | None = None, prompt: str | None = None) -> dict:
    """Uses the configured engine; `model` is the local model used without a cloud key or as the fallback."""
    work_dir.mkdir(parents=True, exist_ok=True)
    eng, eng_model = engine()
    if eng != "local":
        cached = cache_path(work_dir, source, f"{eng}-{eng_model}")
        if cached.is_file():
            return load_transcript(cached)
        try:
            t0 = time.time()
            data = transcribe_cloud(source, work_dir, eng, language, prompt)
            log(f"{eng} {eng_model}: {len(data['segments'])} segments in {time.time() - t0:.0f}s")
            cached.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            return data
        except CloudError as exc:
            log(f"cloud transcription failed ({exc}); falling back to the local CPU model")
    return transcribe_local(source, work_dir, model or os.environ.get("CLIPPER_WHISPER_MODEL", "small"), language)


# ---------------------------------------------------------------- local (CPU)
def transcribe_local(source: Path, work_dir: Path, model: str, language: str | None) -> dict:
    cached = cache_path(work_dir, source, model)
    if cached.is_file():
        return load_transcript(cached)
    try:
        from faster_whisper import WhisperModel  # heavy import, only when needed
    except ModuleNotFoundError:
        raise SystemExit("Whisper isn't installed here. Run the clipper through Docker "
                         "(.\\clip.cmd -Setup, then .\\clip.cmd -Dashboard).") from None

    wav = extract_wav(source, work_dir / f"{source.stem}.16k.wav")
    audio = load_wav(wav)
    threads = int(os.environ.get("CLIPPER_THREADS", "8"))
    beam = int(os.environ.get("CLIPPER_BEAM", "5"))  # 1 = greedy, roughly 2x faster, slightly less accurate
    whisper = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads,
                           download_root=os.environ.get("CLIPPER_MODEL_DIR", "/data/models"))
    pieces, info = whisper.transcribe(audio, beam_size=beam, vad_filter=True, word_timestamps=True,
                                      condition_on_previous_text=False, language=language)
    segments = []
    for piece in pieces:
        if piece.no_speech_prob is not None and piece.no_speech_prob > 0.8:
            continue
        if piece.avg_logprob is not None and piece.avg_logprob < -1.2:
            continue
        words = [{"w": w.word.strip(), "s": round(float(w.start), 3), "e": round(float(w.end), 3),
                  "p": round(float(w.probability), 3)} for w in (piece.words or []) if w.word.strip()]
        if not words:
            continue
        segments.append({"start": words[0]["s"], "end": words[-1]["e"],
                         "text": piece.text.strip(), "words": words})
    data = {"source": source.name, "model": model, "engine": "local",
            "language": getattr(info, "language", None), "segments": segments}
    cached.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


# ---------------------------------------------------------------- cloud
class CloudError(RuntimeError):
    pass


def _multipart(fields: list[tuple[str, str]], file_field: str, filename: str, payload: bytes) -> tuple[bytes, str]:
    boundary = "clipper" + uuid.uuid4().hex
    out = []
    for name, value in fields:
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
               f'Content-Type: audio/flac\r\n\r\n'.encode() + payload + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def _post_audio(eng: str, payload: bytes, language: str | None, prompt: str | None) -> dict:
    cfg = CLOUD[eng]
    fields = [("model", cfg["model"]), ("response_format", "verbose_json"), ("temperature", "0"),
              ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
    if language:
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt[:800]))
    body, ctype = _multipart(fields, "file", "audio.flac", payload)
    url = os.environ.get(cfg["env_url"], cfg["url"])
    for attempt in range(5):
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": "Bearer " + os.environ[cfg["key"]].strip(), "Content-Type": ctype,
            "User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode(errors="replace")
            try:
                detail = json.loads(raw).get("error", {}).get("message", "")
            except Exception:  # e.g. an HTML block page from a firewall
                detail = " ".join(re.sub(r"<[^>]+>", " ", raw).split())[:160]
            if exc.code in (429, 500, 502, 503, 504) and attempt < 4:
                wait = float(exc.headers.get("retry-after") or 0) or min(60, 5 * 2 ** attempt)
                log(f"{eng} busy (HTTP {exc.code}); retrying in {wait:.0f}s")
                time.sleep(wait)
                continue
            hint = {401: "API key rejected", 413: "audio piece too large", 400: "bad request",
                    403: "refused (key without audio access, blocked region/network, or a firewall block)"}.get(exc.code, "")
            raise CloudError(f"HTTP {exc.code}" + (f" {hint}" if hint else "") + (f": {detail}" if detail else "")) from None
        except urllib.error.URLError as exc:
            if attempt < 4:
                time.sleep(5 * (attempt + 1))
                continue
            raise CloudError(f"can't reach {eng} ({exc.reason})") from None
    raise CloudError("gave up after retries")


def transcribe_cloud(source: Path, work_dir: Path, eng: str, language: str | None, prompt: str | None) -> dict:
    duration = probe(source)["duration"]
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp = work_dir / f".{source.stem}.chunk.flac"
    segments: list[dict] = []
    detected = None
    start = 0.0
    try:
        while start < duration - 0.5:
            cut0 = max(0.0, start - (CHUNK_OVERLAP if start > 0 else 0.0))
            cut1 = min(duration, start + CHUNK_SECONDS)
            try:
                run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{cut0:.3f}",
                     "-t", f"{cut1 - cut0:.3f}", "-i", str(source), "-vn", "-ac", "1", "-ar", "16000",
                     "-c:a", "flac", str(tmp)], timeout=600)
            except MediaError as exc:
                raise CloudError(f"couldn't extract audio: {exc}") from None
            data = _post_audio(eng, tmp.read_bytes(), language, prompt)
            detected = detected or data.get("language")
            words = [{"w": str(w.get("word", "")).strip(), "s": round(cut0 + float(w["start"]), 3),
                      "e": round(cut0 + float(w["end"]), 3), "p": 0.9} for w in data.get("words") or []
                     if str(w.get("word", "")).strip()]
            # drop words from the overlap that the previous piece already covered
            words = [w for w in words if w["s"] >= start - 0.05 or cut0 == 0]
            for seg in data.get("segments") or []:
                s0, s1 = cut0 + float(seg["start"]), cut0 + float(seg["end"])
                if s1 <= start and cut0 > 0:
                    continue
                if seg.get("no_speech_prob", 0) > 0.8 or seg.get("avg_logprob", 0) < -1.2:
                    continue
                inside = [w for w in words if s0 - 0.3 <= w["s"] < s1 + 0.3 and not w.get("_used")]
                for w in inside:
                    w["_used"] = True
                if not inside:
                    continue
                segments.append({"start": inside[0]["s"], "end": inside[-1]["e"], "text": str(seg.get("text", "")).strip(),
                                 "words": [{k: v for k, v in w.items() if k != "_used"} for w in inside]})
            start = cut1
    finally:
        tmp.unlink(missing_ok=True)
    lang = (detected or language or "")
    lang = {"spanish": "es", "english": "en", "portuguese": "pt", "french": "fr"}.get(lang.lower(), lang[:2].lower() or None)
    from . import usage
    rate = usage.TRANSCRIBE_PER_HOUR.get(eng)
    usage.record("transcription", f"{eng} {CLOUD[eng]['model']}", seconds=duration,
                 cost=round(duration / 3600 * rate, 6) if rate is not None else None)
    return {"source": source.name, "model": CLOUD[eng]["model"], "engine": eng, "language": lang, "segments": segments}


# ---------------------------------------------------------------- benchmark
def benchmark(source: Path, work_dir: Path, seconds: float = 300) -> list[dict]:
    """Transcribe the first `seconds` with each available engine and report speed vs real time."""
    work_dir.mkdir(parents=True, exist_ok=True)
    clip = work_dir / f"bench-{source.stem}.mp4"
    run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-t", str(seconds), "-i", str(source),
         "-vn", "-c:a", "aac", "-b:a", "128k", str(clip)], timeout=600)
    length = probe_audio_len(clip)
    results = []
    plans = [("local", m) for m in ("base", "small", "medium")]
    eng, _ = engine()
    if eng != "local":
        plans.append((eng, CLOUD[eng]["model"]))
    for kind, model in plans:
        t0 = time.time()
        try:
            if kind == "local":
                for f in work_dir.glob(f"{clip.stem}.{model}.transcript.json"):
                    f.unlink()
                d = transcribe_local(clip, work_dir, model, None)
            else:
                d = transcribe_cloud(clip, work_dir, kind, None, None)
            took = time.time() - t0
            results.append({"engine": kind, "model": model, "seconds": round(took, 1),
                            "x_realtime": round(length / took, 1) if took else None,
                            "hours_per_hour_of_stream": round(took / length, 2) if length else None,
                            "words": sum(len(s["words"]) for s in d["segments"]), "language": d.get("language")})
        except (SystemExit, CloudError, Exception) as exc:  # report, don't stop the benchmark
            results.append({"engine": kind, "model": model, "error": str(exc)[:200]})
    clip.unlink(missing_ok=True)
    return results


def probe_audio_len(path: Path) -> float:
    try:
        return probe(path)["duration"]
    except MediaError:
        return 0.0


# Whisper "hears" these in music, countdowns and silence: subtitle credits and sign-offs from its training
# data. A segment made only of them is dropped before anything reads the transcript.
HALLUCINATIONS = [
    "sous-titrage société radio-canada", "sous-titrage st' 501", "sous-titres réalisés par", "amara.org",
    "subtítulos realizados por la comunidad", "subtitulado por", "subtítulos por", "subtítulos en español",
    "gracias por ver el video", "gracias por ver", "suscríbete al canal", "suscríbete", "no olvides suscribirte",
    "thanks for watching", "thank you for watching", "please subscribe", "transcribed by", "subtitles by",
    "ご視聴ありがとうございました", "продолжение следует",
]
_JUNK_WORDS = {"sous", "titrage", "soci", "société", "societe", "radio", "canada", "st", "501", "amara", "org"}


def drop_hallucinations(transcript: dict) -> tuple[dict, int]:
    """(transcript without hallucinated segments, how many were dropped)."""
    import re
    kept, dropped = [], 0
    for seg in transcript.get("segments", []):
        text = str(seg.get("text") or "").lower()
        rest = text
        for h in HALLUCINATIONS:
            rest = rest.replace(h, " ")
        words = re.findall(r"[\w']+", rest)
        real = [w for w in words if w not in _JUNK_WORDS and not w.isdigit()]
        if len(real) < 2 and len(re.findall(r"[\w']+", text)) > len(real):  # was only junk
            dropped += 1
            continue
        if re.fullmatch(r"[\s♪♫.,!?-]*", text):  # music notes or punctuation only
            dropped += 1
            continue
        kept.append(seg)
    return {**transcript, "segments": kept}, dropped
