# How to use Clip Agent

Clip Agent turns live streams and video links into vertical, captioned clips, helps you pick the good ones, and posts them. Everything runs on your PC in Docker; the dashboard is at http://127.0.0.1:8770.

> Updated with every new feature. The newest changes are under **What's new** at the bottom.

## Start, stop and update

Run these in PowerShell from the project folder:

- `.\clip.cmd -Dashboard` starts the dashboard, or restarts it. **After an update to the app, restart it** so new features turn on. A restart stops any clip job in progress, so do it between live windows.
- `.\clip.cmd -StopDashboard` stops it.
- `.\clip.cmd -Update` gets the newest YouTube downloader (yt-dlp). Run it when YouTube links or live recordings start failing.
- `.\clip.cmd -SetKey` saves an API key (hidden as you type, kept in `.env`):
  - `-SetKey` (Anthropic) turns on the AI director: moment picks, titles, framing, trend research.
  - `-SetKey -Provider groq` fast, cheap cloud transcription (about $0.04 per hour of audio).
  - `-SetKey -Provider tiktok` your TikTok app keys for free TikTok drafts.
  - `-SetKey -Provider uploadpost` Upload-Post, for posting to Instagram, Facebook, YouTube and X.
- Never share `.env` or `data\youtube_cookies.txt`: they hold your keys and sign-ins.

## Projects (Campaigns & content)

A project is one show or creator you clip, with its rules.

1. Open **Campaigns & content** and paste a link to the show or creator under **Start from a link**. The AI looks it up and fills in the name, content type, language, niche and guidance.
2. Check **Content type** (podcast, reality, IRL, gaming…). It decides how moments are picked and how clips are framed.
3. Set **Shortest / Longest (seconds)**. TikTok Creator Rewards only pays for videos over 1 minute.
4. Set **Posting rights**: *Confirmed* only when you have permission or joined the campaign (Content Rewards campaigns normally allow it). Auto-posting checks this unless you switch the check off in Settings.
5. Pick the platforms the campaign allows (for example, La Casa de Alofoke: no YouTube).
6. Optional: **Pays per 1,000 views**, **Marketplace fee** and **Max payout per clip** feed the earnings estimates.

**What's hot.** Each project has a trend brief: who people are talking about online, rising topics and what's getting views in the niche. It refreshes every 6 hours (if one fails, it tries again after 2 hours) and steers which moments get picked (clips that match get a 🔥). Add your own notes to it from the project. Projects whose live watch you stopped stop refreshing, unless you've made clips for them by hand in the last 3 days.

## Make clips from a video or link

1. Open **Make clips**, pick the project, and paste a link (YouTube, Twitch VOD…) or pick a file from `data\campaign_sources`.
2. **Clips**: how many to make. The AI director makes fewer if the video doesn't have that many good moments; it never pads with weak ones.
3. **Layout**:
   - **Auto** (recommended): the AI looks at each shot, finds faces and the face cam, and picks crop, stack, split or fit per shot. Every clip is checked before it reaches Review & post (see *Framing check*).
   - **Fit**: the whole frame, letterboxed. **Crop**: fills the screen. **Split**: a face cam box on top, gameplay below. **Stack**: two parts of the frame on top of each other.
4. **Transcription**: Groq cloud (fast) or this PC (free, slower).
5. Press **Make clips**. Progress shows under **Jobs**; clips land in **Review & post**.

## Live streams

**Add a stream.** On **Live streams**, paste the link: a YouTube channel's live page (`https://www.youtube.com/@channel/live`) or a Twitch channel. Prefer the channel's `/live` link over a single video link: it follows the show when they start a new broadcast.

- **Clip every**: how often the newest footage becomes a batch of clips (30 to 90 minutes).
- **Clips per window**: the most clips per batch (fewer if there isn't enough worth clipping; countdowns and breaks make none).
- **Keep footage**: how long raw recording is kept on disk.
- **Check picture & sound** grabs a frame and measures the audio, to confirm it's really recording.
- **Edit** changes all of this; a new link or quality restarts the recording (a few seconds are missed).

### Watch and Clip now

1. Press **▶ Watch** on a recording stream. It plays the recording a few seconds behind live, so what you see is what gets clipped.
2. Pick the length under **Clip the last** (30 s to 2 min).
3. Press **✂ Clip now**, or the **C** key while watching. It clips up to the moment you're watching, plus 2 seconds for the reaction. Without the player open it takes the newest footage.

Clip now skips ahead of the regular jobs, gets an AI title and caption, and usually reaches **Review & post** within a couple of minutes. An alert tells you when it's ready. Later batches skip that moment, so you don't get it twice.

### Auto-clip

Clips on its own when something happens. Switch it on with **Auto-clip off/on** on the stream's card; settings are in **Edit → Auto-clip**.

- **Chat spikes**: follows the YouTube or Twitch chat and clips when the last 20 seconds have at least 3 times the usual messages with lots of laughing or shock, or 5 times the usual whatever they say. Super Chats don't count (some shows use them for votes). It listens for 5 minutes before judging.
- **Trigger words & hot topics**: your **trigger words** (for example `pelea, beso, eliminado, lloró, se fue`) clip as soon as one is said. Names and topics from the trend brief count only when the room is also loud or the chat busy. This transcribes the stream every 30 seconds (about $1 a day per stream on Groq).
- **Loud moments**: 3+ seconds much louder than usual while people talk (loud music alone doesn't count).
- Limits: **Max per hour** (default 4), at least 2.5 minutes between auto clips, never the same moment twice.

The card shows what it's listening to (for example `chat ✓ · words ✓ · 1/4 this hour`). Auto clips land in Review & post with the reason, for example *Auto-clipped: chat spike: 84 messages in 20 s*.

## Review & post

- Tabs: **Needs review**, **Approved**, **Posted**, **Rejected**, **All**.
- **Approve** puts the clip straight into the posting queue for its best-matching profile at that profile's next free time slot (switch this off in Settings). The message says where and when. Live moments that would post more than 24 hours after airing aren't queued; you can still add them by hand.
- **Reject** deletes the clip after a day and takes it out of the queue. Moving an approved clip back to review also takes it out of the queue.
- **Publish to** (on approved clips) shows every profile, why it fits, its next slot and expected earnings; add the clip to a profile's queue from there.
- **Edit with AI**: describe a change ("start 3 seconds earlier", "make the title shorter", "zoom on the guest") and it re-renders. Earlier versions are kept.
  - Each clip keeps **a minute of footage before it and 30 seconds after**, so "start earlier" can reach back up to a minute (clips made before Nov 28: 15 seconds). It's kept for 3 days.
  - For requests about something you see ("start when he throws the bottle", "include when she walks in"), the AI looks at frames of that footage to find the moment, and reads what's said around the clip. If it can't see it, it tells you instead of guessing.
- Edit the **caption** in the box under the clip; it saves when you click away.
- **Framing check** chips: *ok*, *fixed* (the AI reframed it after spotting a problem), *fallback* (shown whole, letterboxed), *unchecked*.
- Playing one clip pauses any other.

## Publishing queue

- The tabs at the top split the queue by platform: **All platforms**, **TikTok**, **Instagram Reels**, **Facebook Reels** and any other platform you have a profile on. The number on each tab is how many posts are still to go out there.
- Under them, **Planned** shows what goes out and when; **Posted**; **Skipped**. If a platform has more than one profile, pick one from the menu at the top right.
- **Send now** posts a planned clip right away instead of at its slot (it ignores the daily limit, so use it sparingly during warm-up). If it can't go out automatically, it says why.
- **Posted as story**: you put it on your story instead. It moves to Posted with a *Story* label, isn't tracked for views or earnings, and frees the slot. **Undo** puts it back.
- **Copy caption**, **Download**, **Open TikTok/Instagram…** for posting by hand, then paste the post link and **Mark posted**.
- **Skip** takes it out; **Put back in queue** restores a skipped one.

## Auto-posting and TikTok

**Free TikTok drafts** (no paid plan):

1. Set up once: your own TikTok developer app (steps in **Settings → Free TikTok drafts**), then `.\clip.cmd -SetKey -Provider tiktok`.
2. In **Settings**, **Edit** the TikTok profile and press **Connect TikTok** while signed in to that account in this browser. Do this on the PC: it doesn't work from your phone.
3. Switch auto-posting on in **Review & post**. Each clip goes to that account's TikTok inbox at its time slot.
4. **Post it from the TikTok mobile app** (not the website): **Inbox → System notifications →** tap the message, paste the caption, press **Post**. You get an alert when a draft is waiting.
5. TikTok sends the post's link once it's public; the app then reads its views. Or paste the link on **Posts & earnings** (in TikTok: **Share → Copy link**).

**Instagram, Facebook and X** go through Upload-Post:

1. Sign up at app.upload-post.com (free plan: 10 uploads a month, 2 profiles, no card; TikTok isn't on the free plan, so keep TikTok on the free drafts above).
2. In Upload-Post, **User Management → create a profile** named after your brand (for example `colmadoclips`) and connect that brand's Instagram and Facebook in it.
3. **API Keys → create a key**, then on the PC run `.\clip.cmd -SetKey -Provider uploadpost` and paste it (hidden as you type; the dashboard restarts by itself).
4. In **Settings → Posting profiles**, **Edit** each Instagram and Facebook profile and type the Upload-Post profile name under **Upload-Post profile (for auto-posting)**.
5. **Settings → Auto-posting → Test connection** should list the profile and its accounts.

Each clip posted to one platform uses one upload, so a clip to Instagram and Facebook uses two.

**Rules auto-posting follows**: only projects with posting rights confirmed (or set **Posting rights check** to *Off* in Settings → Auto-posting), only profiles with **Auto-post to this account** ticked, posting hours, posts per day, the gap between posts, and the warm-up. After 3 failed posts in a row it switches itself off and alerts you.

## Profiles and warm-up

- Add each account in **Settings → Posting profiles**: platform, handle, niches (matched to the project's niche), language.
- **Warming up** is for new accounts: 1 post a day for the first 14 days (both editable in Settings → Posting defaults). Then it posts at the normal daily limit. To restart a warm-up, set the profile to Active, save, then back to Warming up and save.
- Recommended for new accounts: 1 a day in week 1, up to 2 a day in week 2, then build up slowly. Spend a few minutes a day scrolling and commenting in the niche on that account.

## Posts & earnings

- Every post with its views, the campaign's approval, and payout. Views are read from each post's link once a day (**Refresh views** for now).
- A post without a link shows a **Paste link** box: paste it and its views are read right away.
- Earnings estimate = views ÷ 1,000 × the project's rate, less the marketplace fee, capped at the max payout per clip.

## Alerts

**In the dashboard**: problems and events appear as a small stack at the top of every page, with a count in the tab title. Click one to open the page it's about; ✕ dismisses it.

**On your phone** (free):

1. Install **ntfy** (iPhone or Android).
2. In **Settings → Phone alerts**, copy the topic, and subscribe to it in ntfy.
3. Tick **Send alerts**, save, then **Send test alert**.

You get alerts when a live recording has been down for 10 minutes (and when it's back), a clip job fails, a post fails or auto-posting switches itself off, a TikTok draft is waiting, YouTube cookies are expiring, or the disk is nearly full. Each problem alerts once, not on every retry.

**If the whole dashboard is down** (Docker Desktop closed, Windows restarted), the dashboard can't alert you itself. The **watchdog** can: run `.\clip.cmd -Watchdog` once. It sends a test alert, then checks every 5 minutes. After 10 minutes with no answer you get "Clip Agent is down" with what to do, a reminder every 3 hours, and "back up" when it answers again. It uses the same ntfy topic, works while you're signed in to Windows, and costs nothing. Turn it off with `.\clip.cmd -StopWatchdog`.

## Running cost and AI models

- The **AI cost** tile on the Overview shows what the AI has cost; click it to cycle today, this week, this month, this year and all time.
- In `.env`: `CLIPPER_LLM_MODEL` is the model that picks moments, researches and writes titles (for example `claude-sonnet-5-5`; `claude-opus-5-5` for stronger picks at about twice the price). `CLIPPER_FAST_MODEL` does the quick checks (framing, the framing check). Restart the dashboard after changing them.

## Open the dashboard on your phone

The dashboard only accepts connections from the PC and has no password, so use **Tailscale** (free, private to your devices):

1. Install Tailscale on the PC and on your phone, signed in with the same account.
2. On the PC run `tailscale serve --bg 8770`. It prints an address like `https://your-pc.tailxxxx.ts.net`.
3. Open that address on your phone (with Tailscale on) and add it to your home screen.

The PC must be on with the dashboard running. Connect TikTok accounts from the PC.

## Fixing common problems

- **The dashboard doesn't open, or everything stopped** (no recording, no clips): Docker Desktop probably closed or Windows restarted. Open Docker Desktop, then run `.\clip.cmd -Dashboard`. To make it come back on its own after a reboot, turn on **Start Docker Desktop when you sign in** in Docker Desktop's settings. The dashboard then restarts by itself. Turn on the **watchdog** (see Alerts) to get a phone alert when this happens.
- **A YouTube live recording stopped** ("no recordable format", "no video formats found"): usually a YouTube change. Run `.\clip.cmd -Update`. Make sure the watch uses the channel's `/live` link.
- **YouTube says sign in / 403 errors**: export fresh cookies to `data\youtube_cookies.txt` (from a private window signed in to YouTube, then close that window).
- **A new feature or button doesn't work**: restart the dashboard (`.\clip.cmd -Dashboard`).
- **No clips from a window**: the AI found nothing worth clipping (a countdown, a break, music). That's on purpose.
- **Clips framed wrong**: use layout **Auto**, or **Edit with AI** on the clip ("show both faces", "zoom on the speaker").
- **The TikTok draft isn't in Drafts**: it's in the mobile app's **Inbox → System notifications**, not Drafts or the website.
- **A post shows no views**: it has no link yet. Wait for TikTok to send it, or paste it on Posts & earnings.

## What's new

- **Nov 30**: The **Publishing queue** has a tab for each platform (TikTok, Instagram, Facebook…), each showing how many posts are still to go out.
- **Nov 28 (evening)**: **Watchdog**: a phone alert when the whole dashboard is down (`.\clip.cmd -Watchdog`). The La Casa de Alofoke 3 trend brief works again. A failed brief waits 2 hours before trying again, and stopped watches no longer refresh briefs, so less AI money is spent.
- **Nov 28**: **Edit with AI** can see the video: it looks at frames to find on-screen moments, and each clip keeps a minute of footage before it (was 15 s). **How to** page (this one). **Auto-clip** for live streams: chat spikes, trigger words and hot topics, loud moments. **Watch** a live stream in the dashboard and **Clip now** (shortcut C).
- **Nov 26**: **Phone alerts** and the alert overlay. **Send now** and **Posted as story** in the queue. **Publish to** only on approved clips. Playing one clip pauses the others. Missing TikTok post links are fetched automatically, or paste them. YouTube live recordings survive YouTube's player change.
- **Nov 25**: Approving a clip queues it. Profile edits save again.
- **Earlier**: No clips of countdowns or dead air. Warm-up restart. Separate fast AI model and the AI cost tile. Trend briefs (*What's hot*). Framing check and Auto layout. Free TikTok drafts.
