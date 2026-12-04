"""FFmpeg/ffprobe helpers: probing, audio extraction, loudness envelope, downloads."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np


class MediaError(RuntimeError):
    pass


def run(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        raise MediaError(f"{cmd[0]} failed: {result.stderr.strip()[-400:]}")
    return result


def probe(path: Path) -> dict:
    """Return duration, video size/fps and whether audio exists."""
    out = run(["ffprobe", "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", str(path)], timeout=60).stdout
    data = json.loads(out)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if video is None and audio is None:
        raise MediaError(f"No video or audio stream in {path.name}")
    video = video or {"width": 0, "height": 0, "avg_frame_rate": "30/1"}  # audio-only file
    num, _, den = str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1").partition("/")
    try:
        fps = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    if not math.isfinite(fps) or fps <= 0:
        fps = 30.0
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or (audio or {}).get("duration") or 0)
    if duration <= 0:
        raise MediaError(f"Could not read duration of {path.name}")
    return {
        "duration": duration,
        "width": int(video["width"]),
        "height": int(video["height"]),
        "fps": round(fps, 3),
        "video_codec": video.get("codec_name"),
        "has_audio": audio is not None,
    }


def extract_wav(src: Path, dest: Path) -> Path:
    """16 kHz mono PCM16 — what Whisper and the energy envelope both want."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest)], timeout=1800)
    return dest


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, 16000):
            raise MediaError("Expected 16 kHz mono PCM16 WAV")
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def energy_envelope(samples: np.ndarray, hop_s: float = 0.5, rate: int = 16000) -> np.ndarray:
    """Loudness per `hop_s` window as a robust z-score (median/MAD), so a loud
    streamer and a quiet one are judged relative to their own baseline."""
    hop = int(rate * hop_s)
    n = len(samples) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = samples[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-10)
    db = 20 * np.log10(rms)
    med = float(np.median(db))
    mad = float(np.median(np.abs(db - med))) or 1.0
    return ((db - med) / (1.4826 * mad)).astype(np.float32)


def download(url: str, dest_dir: Path) -> Path:
    """Fetch a campaign source with yt-dlp. Only use for sources a campaign
    (or the creator) has given you permission to clip."""
    if shutil.which("yt-dlp") is None:
        raise MediaError("yt-dlp is not installed in this image. Download the file on Windows "
                         "into data\\campaign_sources and pass --input instead.")
    dest_dir.mkdir(parents=True, exist_ok=True)
    template = str(dest_dir / "%(extractor)s-%(id)s.%(ext)s")
    probe_live = source_info(url, timeout=60)
    if probe_live.get("is_live"):
        raise MediaError("That link is a live stream that's still going. Add it on the Live streams page instead; "
                         "Make clips would sit recording it until the stream ends.")
    result = run(["yt-dlp", "--no-playlist", "--restrict-filenames", "--match-filter", "!is_live",
                  "-f", "bv*[height<=2160]+ba/b", "--merge-output-format", "mp4",
                  "--print", "after_move:filepath", "-o", template, url], timeout=7200)
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines or not Path(lines[-1]).is_file():
        raise MediaError("yt-dlp finished but no file was found")
    return Path(lines[-1])


def source_info(url: str, timeout: int = 60) -> dict:
    """Title, channel, description and tags of a link, without downloading it (for the AI research step)."""
    if shutil.which("yt-dlp") is None or not url:
        return {}
    import json as _json
    import subprocess as _sp
    try:
        r = _sp.run(["yt-dlp", "--no-warnings", "-J", "--skip-download", "--no-playlist", "--playlist-items", "1",
                     "--flat-playlist", url], capture_output=True, text=True, timeout=timeout)
        d = _json.loads(r.stdout or "{}")
    except Exception:  # metadata is a nice-to-have for research; never let it break the request
        return {}
    if not isinstance(d, dict):
        return {}
    if d.get("_type") == "playlist" and d.get("entries"):
        first = d["entries"][0] if isinstance(d["entries"][0], dict) else {}
        d = {**first, "channel": d.get("channel") or d.get("uploader") or first.get("channel"),
             "playlist_title": d.get("title")}
    keep = {k: d.get(k) for k in ("title", "channel", "uploader", "description", "tags", "duration",
                                   "is_live", "webpage_url", "playlist_title", "categories")}
    if keep.get("description"):
        keep["description"] = keep["description"][:1500]
    return {k: v for k, v in keep.items() if v}
