"""Find the moments worth posting across the WHOLE video.

The old pipeline judged 90-second windows in isolation and scored them by how
similar the transcript was to a few example sentences. This module looks at the
entire recording at once and scores every sentence-aligned window on the things
that actually make a short stop the scroll:

  hook      - does the first ~3 seconds grab attention (question, exclamation,
              "you", numbers, strong words, loud start)?
  energy    - is the voice/audio louder than this streamer's own baseline?
  payoff    - does the loudest moment land late (build-up -> reaction)?
  signals   - surprise / humor / conflict / story / gameplay-chaos phrases
  pace      - enough words per second, no dead air
  ending    - does it end on a finished sentence?

Scores are a ranking signal, not a virality prediction. Tune the weights from
your real view counts once clips are posted (see README).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np

SIGNALS = {
    "surprise": ["no way", "what the", "oh my god", "omg", "insane", "crazy", "unbelievable", "wow",
                 "holy", "are you serious", "you're kidding", "bro what", "wait what", "how did",
                 "did you see", "look at this", "i can't believe", "that's impossible", "no no no",
                 # Spanish / Dominican
                 "no puede ser", "dios mio", "ay dios", "que es eso", "mira eso", "tu ta loco", "tu estas loco",
                 "que lo que", "diablo", "en serio", "de verdad", "increible", "que locura", "no lo puedo creer",
                 "como asi", "ave maria", "wepa", "tremendo", "mano mira"],
    "humor": ["haha", "lmao", "lol", "hilarious", "dying", "i'm crying", "so funny", "bro",
              "why would you", "what are you doing", "stop", "jajaja", "jaja", "jajajaja", "que risa",
              "me muero", "me mori", "que gracioso", "que comico", "tu ere un payaso", "que vaina", "que cosa"],
    "conflict": ["shut up", "you're wrong", "that's not true", "liar", "fight", "beef", "hate",
                 "worst", "trash", "overrated", "disagree", "how dare", "get out", "ratio",
                 "callate", "mentira", "embuste", "mentiroso", "mentirosa", "sal de aqui", "respeta",
                 "falta de respeto", "no me hables", "pelea", "pelear", "a mi no", "conmigo no", "tu no sabes",
                 "eso es falso", "deja la", "que te pasa", "hipocrita", "fake"],
    "story": ["so basically", "story time", "true story", "one time", "back when", "you won't believe",
              "let me tell you", "i swear", "the craziest", "never told",
              "te voy a contar", "una vez", "te lo juro", "lo juro", "nunca le he dicho", "la verdad es que",
              "yo te digo", "cuando yo era", "escuchen esto", "sabes lo que paso"],
    "drama": ["nominated", "eliminated", "betrayed", "jealous", "kiss", "cheating",
              "nominado", "nominada", "nominacion", "eliminado", "eliminada", "expulsado", "expulsada",
              "traicion", "me traicionaste", "traidor", "traidora", "celos", "celosa", "celoso", "chisme",
              "se besaron", "un beso", "novio", "novia", "infiel", "votacion", "salvado", "salvada",
              "llorando", "lloro", "estoy llorando"],
    "chaos": ["chase", "police", "cops", "escape", "crash", "explode", "explosion", "killed", "dead",
              "run", "heist", "wanted", "glitch", "bug", "jump", "flip", "wasted", "boom", "shoot",
              "corre", "corran", "policia", "choque", "se cayo", "se rompio", "agarralo", "sueltalo"],
}
HOOK_WORDS = ["you", "never", "always", "nobody", "everyone", "best", "worst", "first", "last",
              "secret", "why", "how", "what", "watch", "wait", "look", "this is", "biggest",
              "tu", "usted", "nunca", "siempre", "nadie", "todos", "mejor", "peor", "primero", "ultimo",
              "secreto", "por que", "mira", "miren", "espera", "oye", "escucha", "esto es"]
CATEGORY_HOOKS = {
    "surprise": "HE DID NOT SEE THIS COMING",
    "humor": "I CAN'T STOP LAUGHING",
    "conflict": "THIS GOT HEATED FAST",
    "story": "WAIT FOR THE ENDING",
    "drama": "THE DRAMA IS REAL",
    "chaos": "THIS WENT WRONG SO FAST",
    "reaction": "HIS REACTION THOUGH",
    "moment": "WATCH TILL THE END",
}
CATEGORY_HOOKS_ES = {
    "surprise": "NADIE SE LO ESPERABA",
    "humor": "NO PARO DE REÍR",
    "conflict": "ESTO SE PUSO FEO",
    "story": "ESPERA EL FINAL",
    "drama": "SE ARMÓ EL LÍO",
    "chaos": "TODO SE SALIÓ DE CONTROL",
    "reaction": "MIRA SU REACCIÓN",
    "moment": "MIRA HASTA EL FINAL",
}
WEIGHTS = {"hook": 0.24, "energy": 0.22, "payoff": 0.14, "signals": 0.18, "pace": 0.12, "ending": 0.10}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode("ascii")
    return " " + re.sub(r"[^a-z0-9' ]+", " ", text).strip() + " "


def phrase_hits(norm: str, phrases: list[str]) -> int:
    return sum(norm.count(" " + p + " ") for p in phrases)


@dataclass
class Candidate:
    start: float
    end: float
    text: str
    words: list[dict]
    score: float = 0.0
    parts: dict = field(default_factory=dict)
    category: str = "moment"
    hook: str = ""
    reason: str = ""
    caption: str = ""

    @property
    def duration(self) -> float:
        return self.end - self.start

    def as_dict(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3),
                "duration": round(self.duration, 3), "score": round(self.score, 1),
                "parts": {k: round(v, 3) for k, v in self.parts.items()},
                "category": self.category, "hook": self.hook, "reason": self.reason,
                "caption": self.caption,
                "transcript": self.text}


def _window_energy(env: np.ndarray, hop: float, start: float, end: float) -> np.ndarray:
    a, b = int(start / hop), max(int(start / hop) + 1, int(end / hop))
    return env[a:b] if len(env) else np.zeros(0)


def score_window(c: Candidate, env: np.ndarray, hop: float, target: tuple[float, float],
                 extra: list[str] | None = None) -> None:
    """extra: campaign keywords (normalized), scored as their own "keyword" signal."""
    signals_map = {**SIGNALS, "keyword": extra} if extra else SIGNALS
    norm = normalize(c.text)
    first_words = [w for w in c.words if w["s"] < c.start + 3.0]
    hook_text = " ".join(w["w"] for w in first_words)
    hook_norm = normalize(hook_text)

    # --- hook: first 3 seconds
    hook = 0.0
    if "?" in hook_text or "!" in hook_text:
        hook += 0.3
    hook += min(0.4, 0.2 * phrase_hits(hook_norm, HOOK_WORDS))
    hook += min(0.4, 0.25 * sum(phrase_hits(hook_norm, p) for p in signals_map.values()))
    if re.search(r"\d", hook_text):
        hook += 0.15
    seg = _window_energy(env, hop, c.start, min(c.end, c.start + 3.0))
    if len(seg):
        hook += float(np.clip(np.max(seg) / 6.0, 0, 0.3))
    hook = min(1.0, hook)

    # --- energy + payoff
    seg = _window_energy(env, hop, c.start, c.end)
    if len(seg) >= 4:
        top = np.sort(seg)[-max(1, len(seg) // 10):]
        energy = float(np.clip(np.mean(top) / 4.0, 0, 1))
        peak_at = int(np.argmax(seg)) / len(seg)
        payoff = float(np.clip((peak_at - 0.25) / 0.5, 0, 1)) * energy
    else:
        energy = payoff = 0.0

    # --- semantic signals
    hits = {name: phrase_hits(norm, phrases) for name, phrases in signals_map.items()}
    total_hits = sum(hits.values())
    # density, so padding a good moment with dull talk lowers its score
    per_30s = total_hits * 30.0 / max(1.0, c.duration)
    signals = min(1.0, per_30s / 5.0 + 0.1 * text_punct(c.text))
    if total_hits:
        c.category = max(hits, key=hits.get)
    elif energy > 0.6:
        c.category = "reaction"

    # --- pace / dead air
    wps = len(c.words) / max(1.0, c.duration)
    pace = float(np.clip((wps - 0.8) / 1.7, 0, 1))
    gaps = [b["s"] - a["e"] for a, b in zip(c.words, c.words[1:])]
    if gaps and max(gaps) > 4.0:
        pace *= 0.5

    # --- clean ending
    ending = 1.0 if re.search(r"[.!?]['\"]?\s*$", c.text.strip()) else 0.4

    c.parts = {"hook": hook, "energy": energy, "payoff": payoff, "signals": signals,
               "pace": pace, "ending": ending}
    base = sum(WEIGHTS[k] * v for k, v in c.parts.items())
    lo, hi = target
    length_fit = 1.0 if lo <= c.duration <= hi else 0.85
    # dull tail: last 30% has no signal phrases, no !/? and no loud moment -> viewers swipe away
    tail_words = [w for w in c.words if w["s"] >= c.start + 0.7 * c.duration]
    tail_text = " ".join(w["w"] for w in tail_words)
    tail_env = _window_energy(env, hop, c.start + 0.7 * c.duration, c.end)
    tail_alive = (sum(phrase_hits(normalize(tail_text), p) for p in signals_map.values()) > 0
                  or "!" in tail_text or "?" in tail_text
                  or (len(tail_env) and float(np.max(tail_env)) > 1.5))
    c.parts["tail"] = 1.0 if tail_alive else 0.0
    c.score = 100 * base * length_fit * (1.0 if tail_alive else 0.85)
    c.reason = ", ".join(f"{k} {v:.2f}" for k, v in c.parts.items())


def text_punct(text: str) -> float:
    return min(1.0, (text.count("!") + text.count("?")) / 3.0)


def default_hook(c: Candidate, lang: str = "en") -> str:
    """A short, editable on-screen title. The LLM director writes better ones."""
    first = re.split(r"(?<=[.!?])\s+", c.text.strip())[0]
    words = first.split()
    if ("?" in first or "!" in first) and 2 <= len(words) <= 8:
        return first.upper()
    table = CATEGORY_HOOKS_ES if (lang or "").startswith("es") else CATEGORY_HOOKS
    return table.get(c.category, table["moment"])


def build_candidates(transcript: dict, env: np.ndarray, hop: float, duration: float,
                     min_len: float = 18, max_len: float = 58,
                     target: tuple[float, float] = (25, 45), keywords: list[str] | None = None) -> list[Candidate]:
    extra = [normalize(k).strip() for k in (keywords or []) if normalize(k).strip()] or None
    segs = [s for s in transcript.get("segments", []) if s.get("words")]
    out: list[Candidate] = []
    for i, first in enumerate(segs):
        lead = 0.25
        start = max(0.0, first["start"] - lead)
        words: list[dict] = []
        texts: list[str] = []
        for j in range(i, len(segs)):
            s = segs[j]
            end = min(duration, s["end"] + 0.6)
            if end - start > max_len:
                break
            words += s["words"]
            texts.append(s["text"])
            if end - start >= min_len:
                c = Candidate(start, end, " ".join(texts), list(words))
                score_window(c, env, hop, target, extra)
                out.append(c)
    return out


def pick(cands: list[Candidate], n: int, max_overlap: float = 0.25, lang: str = "en") -> list[Candidate]:
    chosen: list[Candidate] = []
    for c in sorted(cands, key=lambda x: -x.score):
        clash = False
        for o in chosen:
            inter = max(0.0, min(c.end, o.end) - max(c.start, o.start))
            if inter / min(c.duration, o.duration) > max_overlap:
                clash = True
                break
        if not clash:
            chosen.append(c)
        if len(chosen) >= n:
            break
    for c in chosen:
        if not c.hook:
            c.hook = default_hook(c, lang)
    return chosen
