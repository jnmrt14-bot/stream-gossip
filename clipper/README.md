# Clip Agent v2 — campaign clipper

Turns a long video you have permission to clip (a campaign's source video, a VOD,
a YouTube link from a creator's brief) into post-ready vertical clips:

1. **Transcribes the whole video** with word timestamps (Whisper `small`, cached).
2. **Finds the best moments across the entire video**, not 30-second chunks. It scores
   every sentence-aligned window on hook, loudness against the streamer's own baseline,
   build-up to payoff, surprise/humor/conflict/story/chaos phrases, pace, and a clean ending.
3. Optional **AI director** (Claude or OpenAI) re-ranks the shortlist and writes the hook
   and post caption.
4. **Renders 1080×1920** from the original file: blurred-background fit, crop, or
   facecam-on-top split, with a hook title and word-by-word captions burned in. H.264 High,
   constant frame rate, faststart, −14 LUFS audio.
5. Writes `clips.json` and a **`review.html`** page: watch each clip, copy its caption
   (campaign tags included), post it.

It runs in its own container and doesn't start, stop or change any of the old services.

## First-time setup (PowerShell, in the project folder)

Windows blocks `.ps1` scripts by default, so use the `clip.cmd` launcher. It takes the same
options and runs `scripts\clip.ps1` with a one-time bypass, without changing your system's policy.

```powershell
Set-Location "$HOME\Projects\gta6-clip-agent-day1"
.\clip.cmd -Setup      # builds the image (~3-5 min once), creates data\campaigns.json
.\clip.cmd -Test       # optional: unit tests
```

Everywhere below, `.\scripts\clip.ps1` and `.\clip.cmd` are interchangeable.

Edit `data\campaigns.json`. Add one entry per campaign you join: id, creator handle,
CPM, platforms, required @mentions and #hashtags, min/max length, and paste the brief's
rules into `rules`.

## Making clips

```powershell
# a file you downloaded from the campaign's source folder/link
.\scripts\clip.ps1 -Campaign example-gta6 -File "$HOME\Downloads\stream.mp4"

# a link (yt-dlp inside the container; for YouTube you may need to download on Windows instead)
.\scripts\clip.ps1 -Campaign example-gta6 -Url "https://www.youtube.com/watch?v=..."

# streamer with a facecam: facecam on top, gameplay below
.\scripts\clip.ps1 -Campaign example-gta6 -File stream.mp4 -Layout split -Cam "0.0,0.56,0.37,0.44"
```

`-Cam` is the facecam box as fractions of the source frame: `x,y,width,height`.
`0.0,0.56,0.37,0.44` means it starts at the left edge, 56% of the way down, and covers
37% of the width and 44% of the height. Pause the video, estimate, and adjust after one test.

Output goes to `data\campaign_clips\<campaign>\<video>-<time>\` and `review.html` opens automatically.

**Speed:** Transcription on CPU takes roughly 10–30 minutes per hour of video with `small`.
It only happens once per video. Re-running to get more clips or another layout reuses the
transcript. For faster drafts, use `-WhisperModel base`; for better captions on clean audio,
use `-WhisperModel medium`.

## Dashboard

```powershell
.\scripts\clip.ps1 -Dashboard        # http://127.0.0.1:8770 (keeps running; -StopDashboard to stop)
```

The dashboard has five pages, built on the Lovable design:

- **Overview:** what needs attention, plus clips to review, approved, posted, views, estimated and paid earnings.
- **Make clips:** pick a campaign and a video from `data\campaign_sources` (or paste a link),
  choose the layout and facecam box, and start. Jobs run one at a time and show a live log.
- **Review & post:** play each 9:16 clip, edit and copy its caption, then approve or reject it. After
  posting, use **Mark posted** with the link.
- **Posts & earnings:** type in views, campaign approval and payouts. Estimates update from each
  campaign's rate, cap and fee.
- **Campaigns:** view the campaign cards and edit `data\campaigns.json` with validation.

It reads and writes only the clipper's files (`campaigns.json`, `campaign_clips\`, `posts.csv`) and
runs nothing on any platform. It replaces the old dashboard on port 8766, which you can stop.

## Live streams (YouTube Live and others)

On the dashboard, open **Live streams**, pick a campaign, paste the channel's `/live` link, and
press **Start watching**. From then on it runs this loop:

1. It records the stream at 720p (or 480/1080p) in 10-minute pieces, copying the video without re-encoding.
   It reconnects when the stream drops, waits when the channel isn't live yet, and picks back up
   by itself after the dashboard restarts.
2. Every 60 minutes of footage it makes clips from that hour. Each hour starts 5 minutes early,
   so a moment that crosses the boundary isn't cut in half. Moments already handled in the
   previous hour are skipped.
3. Footage older than the keep time (6 hours by default) is deleted after it has been clipped.
   At 720p that's about 1–1.5 GB per hour. Clips you made are never deleted.

The clips land in **Review & post** like any other, marked with the time they aired. If
transcription can't keep up (more than 2 hours waiting), switch to the `base` model or clip
every 90 minutes, or better, add a Groq key (see Transcription below). The card warns you if footage
had to be skipped.

Command-line equivalent (runs in the foreground until Ctrl+C):

```powershell
docker compose -f compose.clipper.yaml run --rm clipper live --campaign alofoke-3 --url https://www.youtube.com/@alofokeradioshow/live
```

If YouTube asks for sign-in, export your YouTube cookies to `data\youtube_cookies.txt`
(Netscape format, using a cookies.txt browser extension). Recording then uses them.

### La Casa de Alofoke 3

The `alofoke-3` campaign is set up for the show (Nov 23, 2026, 9 pm DR time, to Jan 2, 2027,
live 24/7 on the Alofoke Radio Show channel). Alofoke Media Group allows clipping and monetizing it
on **TikTok, Instagram, Facebook and X**, but **not YouTube**, where the channel has exclusive
distribution. The dashboard won't let you log an Alofoke clip as posted to YouTube Shorts. Clips
are 61–90 s because TikTok's Creator Rewards only pays for videos over 1 minute. Captions and
hooks are in Spanish, and the AI director writes in the speakers' own Dominican Spanish.

## Transcription: your CPU or Groq (recommended for live)

Without a key, speech-to-text runs on your CPU with Whisper `small`. That's fine for single videos,
but a 24/7 live stream needs it to keep up with real time. With a free or paid **Groq** key it runs
in the cloud on `whisper-large-v3-turbo`: about 200x real time, more accurate (especially for
Spanish slang and names), and roughly $0.04 per hour of audio. Groq's free tier covers 2 hours of
audio every hour, so one live stream fits.

```powershell
.\clip.cmd -SetKey -Provider groq                       # key from console.groq.com/keys
.\clip.cmd -Bench -File "$HOME\Downloads\any-video.mp4"  # measure: this PC (base, small) vs Groq
```

How it behaves:
- With a key, Groq is used automatically, and the CPU is the fallback if a request fails.
  Only the audio is sent, in 10-minute pieces.
- **Make clips** has a Transcription choice per job (Groq or a CPU model).
- On the CPU, a live watch that falls more than an hour behind switches itself to the faster
  `base` model until it catches up.
- To force one engine, set `CLIPPER_TRANSCRIBE=local`, `groq` or `openai` in `.env`. `openai`
  uses OpenAI's `whisper-1` at about 9x Groq's price.
- A campaign's `transcribe_prompt` gives Whisper names and slang to spell right. The Alofoke
  campaign has one.
- On the CPU, `CLIPPER_BEAM=1` in `.env` roughly doubles speed for a small accuracy cost.

Your Radeon GPU isn't used. The CPU engine needs an Nvidia GPU for acceleration, and AMD support
would mean a separately built whisper.cpp (Vulkan) running on Windows itself.

## AI director (recommended)

Turn it on once:

```powershell
.\scripts\clip.ps1 -SetKey                                   # Anthropic (Claude) key, hidden input
.\scripts\clip.ps1 -SetKey -Provider openai                  # or an OpenAI key
.\scripts\clip.ps1 -SetKey -Model claude-sonnet-5-5          # stronger model (more cost per run)
```

The key is typed into your own PowerShell window, hidden, and saved to `.env`. `.env` is
git-ignored, so don't commit or share it. If the dashboard is running, it restarts with the
director on. On **Overview → AI director**, press **Test connection** to confirm the key and model
work. That sends a few tokens.

For each video, the director gets the full transcript, the campaign's rules and the top 20
heuristic picks. It chooses the best moments and writes each on-screen hook and post caption.
If it returns fewer clips than you asked for, the rest come from the heuristic picks. If the
call fails (bad key, no credit, offline), the job keeps going with heuristic picks and says why
in the log. Each run's `clips.json` records which model picked its clips. Use `-Director off`
(or the dropdown on Make clips) to skip it for one job.

Defaults are `claude-haiku-5-5` for Anthropic and `gpt-4.1-mini` for OpenAI. Override with
`CLIPPER_LLM_MODEL` in `.env`.

## After posting

```powershell
docker compose -f compose.clipper.yaml run --rm clipper posted --campaign example-gta6 --clip 87364667d3 --platform tiktok --url https://www.tiktok.com/...
```

This appends to `data\campaign_clips\posts.csv`. Fill in views and payouts as the campaign
approves them. Once there are 30+ posts, compare the `parts` scores in each `clips.json`
against views and adjust `WEIGHTS` in `clipper\moments.py`.

## Not done yet

- **Auto-posting.** TikTok keeps posts from unaudited API apps private, so post manually for
  now (or use an already-audited scheduler).
- **Facecam auto-detection.** Pass `-Cam`.
- **Visual-only moments** with no speech, like a silent crash. Selection relies on speech and audio.
