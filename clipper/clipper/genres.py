"""Content types: what a great clip looks like in each kind of show.

A campaign picks one (`content_type`). Its guidance goes to the AI director, its keywords
boost the heuristic scorer, and its lengths/layout are offered as defaults in the campaign form.
Shows, podcasts and IRL default to the Auto layout: the AI director frames every camera angle.
A campaign's own `clip_guidance` and `keywords` override / extend the preset.
"""
from __future__ import annotations

PRESETS = {
    "reality": {
        "label": "Reality show / live house",
        "min_seconds": 61, "max_seconds": 90, "layout": "auto",
        "guidance": "Arguments and confrontations from the first line, alliances and betrayals said out loud, "
                    "nominations and eliminations, someone getting called out, funny chaos in the house, "
                    "big emotional reactions. Start right before the first sharp line; end on the reaction or comeback.",
        "keywords": ["nomination", "eliminated", "traitor", "liar", "fake", "respect", "out of the house",
                     "nominado", "eliminado", "traicion", "mentirosa", "mentiroso", "falso", "respeto", "fuera de la casa"],
    },
    "dating": {
        "label": "Dating show / social experiment",
        "min_seconds": 20, "max_seconds": 75, "layout": "auto",
        "guidance": "Brutal or funny rejections where the reason is said out loud (a balloon pop, an 'I'm out'); "
                    "red-flag answers to the classic questions (job, money, kids, age, height, exes, body count); "
                    "the moment one answer flips the whole room; clapbacks between contestants; matches and standoffs; "
                    "the host's reaction. Start right before the question or the reveal so it makes sense with no context; "
                    "end on the pop, the reaction, or the comeback. Intros or dance entrances only when the crowd reacts hard.",
        "keywords": ["pop", "popped", "balloon", "red flag", "deal breaker", "single", "match", "i'm out", "next",
                     "how old", "how tall", "kids", "what do you do", "for a living", "ex", "ghosted", "toxic",
                     "body count", "rent", "salary", "bandera roja", "soltera", "soltero", "hijos", "cuantos anos"],
    },
    "podcast": {
        "label": "Podcast / interview",
        "min_seconds": 30, "max_seconds": 90, "layout": "auto",
        "guidance": "Hot takes stated in the first sentence, stories with a clear punchline, disagreements between hosts, "
                    "surprising facts or numbers, advice that lands in one line, guests revealing something personal. "
                    "Cut the setup down; open on the claim and end on the punchline or the laugh.",
        "keywords": ["the truth is", "nobody talks about", "unpopular opinion", "here's the thing", "i disagree",
                     "the real reason", "i lost", "i made", "million", "la verdad", "nadie habla", "opinion"],
    },
    "irl": {
        "label": "IRL / Just Chatting stream",
        "min_seconds": 20, "max_seconds": 75, "layout": "auto",
        "guidance": "Unscripted moments: run-ins with strangers, security or police, awkward or wholesome encounters, "
                    "pranks and bits with the crew, reactions to chat, donations or calls said out loud, the streamer's biggest "
                    "laughs and freak-outs. Start right before the encounter or the line that sets it up so it makes sense "
                    "without context; end on the reaction or the punchline."
                    " Skip stretches where the streamer is away (BRB or break screens) and moments carried by a donation video, text-to-speech message, alert or a clip someone else made: the streamer's own reaction is the clip.",
        "keywords": ["chat", "no way", "bro", "bruh", "yo", "security", "police", "donation", "subs", "let's go",
                     "what are you doing", "on stream", "live right now", "hermano", "mano", "en vivo"],
    },
    "gaming": {
        "label": "Gaming / streamer",
        "min_seconds": 15, "max_seconds": 60, "layout": "auto",
        "guidance": "Clutch plays, unbelievable fails, rage and pure reactions, funny chat interactions, "
                    "first-time reactions to a reveal. Open on the action or the scream; end right after the payoff."
                    " Skip stretches where the streamer is away (BRB or break screens) and moments carried by a donation video, text-to-speech message, alert or a clip someone else made: the streamer's own reaction is the clip.",
        "keywords": ["clutch", "no way", "let's go", "gg", "bro", "chat", "rage", "first try", "impossible"],
    },
    "sports": {
        "label": "Sports / reactions",
        "min_seconds": 15, "max_seconds": 60, "layout": "fit",
        "guidance": "The play and the instant reaction, heated debates, bold predictions, trash talk, "
                    "press-conference soundbites. Open on the play or the boldest line.",
        "keywords": ["goal", "touchdown", "dunk", "foul", "referee", "goat", "overrated", "trade", "gol", "arbitro"],
    },
    "comedy": {
        "label": "Comedy / stand-up / sketch",
        "min_seconds": 20, "max_seconds": 75, "layout": "auto",
        "guidance": "One complete bit: a fast setup and the punchline, ideally with the audience laugh. "
                    "Never cut before the laugh; keep crowd-work exchanges whole.",
        "keywords": ["the thing about", "you ever", "my mom", "my wife", "sir", "front row", "where you from"],
    },
    "other": {
        "label": "Other / general",
        "min_seconds": 18, "max_seconds": 60, "layout": "fit",
        "guidance": "",
        "keywords": [],
    },
}


def resolve(campaign: dict) -> tuple[str, str, list[str]]:
    """(label, guidance, keywords) for a campaign.
    Guidance: what the AI researched about this show (ai_profile), else the content type's preset,
    plus the user's own extra instructions, which win when they disagree."""
    p = PRESETS.get(campaign.get("content_type") or "", PRESETS["other"])
    ai = campaign.get("ai_profile") or {}
    base = (ai.get("guidance") or "").strip() or p["guidance"]
    own_text = (campaign.get("clip_guidance") or "").strip()
    if own_text and base:
        guidance = f"{base}\nThe user's own instructions (these win): {own_text}"
    else:
        guidance = own_text or base
    own = campaign.get("keywords") or []
    if isinstance(own, str):
        own = own.split(",")
    keywords = []
    for k in [*own, *(ai.get("keywords") or []), *p["keywords"]]:
        k = str(k).strip().lower()
        if k and k not in keywords:
            keywords.append(k)
    label = p["label"] if campaign.get("content_type") in PRESETS else ""
    return label, guidance, keywords


def transcribe_prompt(campaign: dict) -> str | None:
    """Names and slang for the transcriber: the user's list plus what the AI found."""
    parts = [campaign.get("transcribe_prompt") or "", (campaign.get("ai_profile") or {}).get("names") or ""]
    text = ", ".join(x.strip(" ,") for x in parts if x.strip(" ,"))
    return text[:800] or None
