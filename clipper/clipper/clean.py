"""Keep on-screen text clean: titles, burned-in captions, text overlays and post captions.

Swear words get a star in place of a vowel (SHIT -> SH*T, BITCH -> B*TCH), the way clip pages write them,
so the meaning stays but text scanners and advertisers see a clean frame. Slurs are masked harder.
The audio is never touched. English and Spanish (incl. Dominican) are covered.
A project can opt out with `allow_profanity: true`.
"""
from __future__ import annotations

import re

# stems: the word may continue (fuck -> fucking, fucked, motherfucker)
SWEARS = [
    "fuck", "motherfuck", "dickhead", "shit", "bullshit", "bitch", "asshole", "dick", "pussy", "cunt", "bastard",
    "whore", "slut", "hoe", "hoes", "goddamn", "damn", "cock", "twat", "wanker", "prick", "jackass", "dumbass",
    "puta", "puto", "mierda", "coño", "cono", "cabron", "cabrón", "verga", "carajo", "pendejo", "pendeja",
    "mamaguevo", "mamagüevo", "maldito", "maldita", "culo", "chingar", "chinga", "joder", "hijueputa",
    "singar", "singao", "toto", "mmg", "cuero", "ass",
]
# whole-word only (short or ambiguous stems)
WHOLE = {"ass", "asses", "hoe", "hoes", "dick", "cock", "toto", "cuero", "culo", "mmg", "damn", "puto", "puta", "prick", "chinga"}
SLURS = ["nigga", "nigger", "faggot", "fag", "retard", "maricon", "maricón", "marica", "tranny"]

VOWELS = "aeiouáéíóúAEIOUÁÉÍÓÚ"


STEMS = sorted({w.lower() for w in SWEARS}, key=len, reverse=True)


def _star_vowel(word: str) -> str:
    """Star the first vowel inside the swear itself: motherfucker -> motherf*cker, BITCH -> B*TCH."""
    low = word.lower()
    hits = [(low.find(st), len(st)) for st in STEMS if st in low]
    start = max(hits)[0] if hits else 0  # the swear inside a compound: motherFUCKer, bullSHIT, dumbASS
    for i in range(start if start > 0 else 1, len(word)):
        if word[i] in VOWELS:
            return word[:i] + "*" + word[i + 1:]
    return word[0] + "*" * (len(word) - 1)


def _build():
    parts = []
    for w in SWEARS:
        esc = re.escape(w)
        # whole word for short/ambiguous ones; otherwise the word may continue (fucking, shitty) but must START
        # with the swear, so place names like Scunthorpe or words like assassin stay untouched
        parts.append(rf"\b{esc}\b" if w in WHOLE else rf"\b{esc}\w*")
    swear = re.compile("|".join(sorted(parts, key=len, reverse=True)), re.I)
    slur = re.compile("|".join(rf"\b{re.escape(w)}\w*" for w in SLURS), re.I)
    return swear, slur


SWEAR_RE, SLUR_RE = _build()


def mask(text: str) -> str:
    if not text:
        return text
    text = SLUR_RE.sub(lambda m: m.group(0)[0] + "*" * (len(m.group(0)) - 1), text)
    return SWEAR_RE.sub(lambda m: _star_vowel(m.group(0)), text)


def is_clean(text: str) -> bool:
    return mask(text) == text
