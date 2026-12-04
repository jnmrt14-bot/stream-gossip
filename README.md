# Clip Agent

**An AI pipeline that watches long videos and live streams, finds the moments worth sharing, and renders captioned vertical clips for TikTok, Instagram Reels and YouTube Shorts.**

Paste a YouTube link or point it at a live stream on YouTube or Twitch. Clip Agent transcribes the audio, scores every stretch of the stream for "would this stop someone scrolling?", lets an LLM director pick and trim the best moments, and renders 1080x1920 clips with a hook title and word-by-word captions. A local dashboard handles review, AI-assisted edits and a posting schedule across several social accounts.

<!-- Add a 10–20 second GIF here: a stream going in, a finished clip coming out. -->
<!-- ![Demo](docs/demo.gif) -->

<!-- Add 2–3 dashboard screenshots: Make clips, Review & post, Publishing queue. -->
<!-- ![Review & post](docs/review.png) -->

---

## How it works

```mermaid
flowchart LR
    A["Source: YouTube link or live stream (YouTube / Twitch)"] --> B["Research: web search + video metadata"]
    A --> C["Transcription: Groq Whisper, local fallback"]
    C --> D["Moment scoring: keywords EN/ES + audio spikes"]
    B --> E["AI director (Claude): picks, trims, titles"]
    D --> E
    E --> F["Render 1080x1920: hook, word-by-word captions, branding"]
    F --> G["Review & edit with AI"]
    G --> H["Publishing planner: profiles, caps, time slots"]
```

1. **Research.** Before the first job, the director looks up the source with Claude's web search tool (up to 5 searches) plus yt-dlp metadata. It stores a profile of the show: content type, language, niche, names to help transcription, hashtags and cautions.
2. **Transcription.** Audio is cut into 10-minute FLAC pieces with 2 s overlap and sent to Whisper with word-level timestamps. Failed requests are retried, and the job falls back to local transcription if the cloud fails.
3. **Moment scoring.** Every window is scored on signal words (English and Spanish, including Dominican slang) and on the 25 loudest audio spikes. Spikes catch laughs, screams and pops that a transcript can't show. The best 30 windows go to the director.
4. **AI director.** An LLM reads the full transcript with the shortlist and picks the clips. It can also choose a moment outside the shortlist, which gets snapped to transcript line boundaries. Overlapping picks are removed.
5. **Render.** Clips are rendered in vertical 9:16 with a hook title, word-by-word captions and an optional brand template (watermark, follow prompt, outro card). Gaming streams can use a split layout with the facecam on top.
6. **Review & publish.** In the dashboard you approve, reject or edit each clip and queue it to the best-matching account and time slot.

## Engineering highlights

- **Transcription engine picked by benchmark.** I measured each engine on my own hardware (results below). Groq became the default because it was the most accurate on Spanish and leaves the CPU free for rendering, and local faster-whisper is the fallback. If a live watch falls more than an hour behind on CPU, it switches to a smaller model to catch up.
- **Plain-language editing.** "Cut the first 3 seconds and put 'NO WAY' on her face" becomes a structured edit plan: trim, title, layout, captions, overlays. The clip is re-rendered as a new version with undo. To place text on a person, 1–2 frames go to a vision model and the overlay moves between the two points.
- **Live capture that keeps running.** It watches several YouTube or Twitch streams at once, and a fair job queue keeps one busy project from starving the others. Pending jobs are saved to disk and resume after a restart.
- **A scheduler that holds its limits.** Each account has posting hours, a daily cap, a minimum gap between posts and a warm-up period for new accounts. Destinations are ranked by platform rules, language, niche and expected views. The server re-checks every slot when it books it, so two clips queued at once can't break a cap.
- **Rights built in.** Each project records whether you have permission to post its footage. The UI warns on anything unconfirmed, and campaign rules can block a platform outright (for example, a show that allows reposting everywhere except YouTube).
- **Upkeep.** An hourly job deletes rejected and stale clips, refreshes public view counts once a day, and warns when login cookies are about to expire.
- **Clean on-screen text.** Profanity is masked in titles, captions and overlays, while the audio is left untouched. Each project can turn this off.

### Transcription benchmark (5 min of English speech; Ryzen 7 7800X3D)

| Engine | Speed vs. real time | Time per hour of stream |
|---|---|---|
| faster-whisper `base` (CPU) | 28.8x | ~2.1 min |
| faster-whisper `small` (CPU) | 23.3x | ~2.6 min |
| faster-whisper `medium` (CPU) | 4.5x | ~13.3 min |
| Groq `whisper-large-v3-turbo` (incl. upload) | 20.9x | ~2.9 min |

## Tech stack

| Area | Tools |
|---|---|
| Language | Python |
| AI | Claude API (director, research with web search, vision for edits), Whisper via Groq or OpenAI, faster-whisper locally |
| Media | FFmpeg, yt-dlp |
| Infrastructure | Docker Compose, PowerShell launcher |
| Interface | Local web dashboard (9 pages) |
| Quality | 183 automated tests |

## Getting started

Requirements: Windows with Docker Desktop, plus an Anthropic API key. A Groq API key is optional and recommended.

```powershell
.\clip.cmd -Setup                      # build the image and create data folders
.\clip.cmd -SetKey                     # store your Anthropic key
.\clip.cmd -SetKey -Provider groq      # optional: faster, more accurate transcription
.\clip.cmd -Dashboard                  # open http://127.0.0.1:8770
.\clip.cmd -Test                       # run the test suite
.\clip.cmd -Bench -File <video>        # benchmark transcription engines on your machine
```

Main settings (environment variables):

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | AI director, research and edits |
| `GROQ_API_KEY` / `OPENAI_API_KEY` | Cloud transcription |
| `CLIPPER_TRANSCRIBE` | `auto` (default), `groq`, `openai` or `local` |
| `CLIPPER_BEAM` | Beam size for local transcription |
| `CLIPPER_EDIT_FOOTAGE_DAYS` | How long live clips keep source footage for later edits (default 3) |

Keys, cookies, footage and everything in `data/` are git-ignored and never leave your machine.

## Responsible use

Clip Agent is built to clip footage you have permission to use: your own streams, clipping campaigns that supply source footage, or shows that publicly allow reposting. No third-party footage is included in this repository.

## Roadmap

- **Auto-posting.** Posting is manual today, with the queue doing the planning. TikTok's API only allows private posts from unaudited apps, so auto-posting waits on platform API approval.
- **GPU transcription on AMD.** faster-whisper can't use AMD GPUs, so local transcription runs on CPU for now.
- **Learning from results.** Feed per-clip view counts back into moment scoring.

## About

Built by **Juan Moreta**. [One line on what you're looking for, e.g. "Looking for software engineering roles in AI and media tooling."]

[LinkedIn](https://www.linkedin.com/in/juanmoreta/) · [Email](mailto:jnmrt14@gmail.com)
