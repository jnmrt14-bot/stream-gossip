"use strict";
/* Clip Agent dashboard v2 — vanilla JS, no build step. Reads /api/state, writes via POST /api/*. */

const ICON = {
  howto: '<circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
  overview: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  make: '<circle cx="6" cy="6" r="3"/><path d="M8.12 8.12 12 12"/><path d="M20 4 8.12 15.88"/><circle cx="6" cy="18" r="3"/><path d="M14.8 14.8 20 20"/>',
  review: '<path d="m3 17 2 2 4-4"/><path d="m3 7 2 2 4-4"/><path d="M13 6h8"/><path d="M13 12h8"/><path d="M13 18h8"/>',
  posts: '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>',
  campaigns: '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><path d="M4 22v-7"/>',
  queue: '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M3 10h18"/><path d="m9 16 2 2 4-4"/>',
  brand: '<circle cx="13.5" cy="6.5" r=".5"/><circle cx="17.5" cy="10.5" r=".5"/><circle cx="8.5" cy="7.5" r=".5"/><circle cx="6.5" cy="12.5" r=".5"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.9 0 1.6-.7 1.6-1.7 0-.4-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1a1.6 1.6 0 0 1 1.6-1.7h2c3 0 5.5-2.5 5.5-5.5C22 6 17.5 2 12 2z"/>',
  settings: '<path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/>',
  live: '<path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9"/><path d="M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5"/><circle cx="12" cy="12" r="2"/><path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5"/><path d="M19.1 4.9C23 8.8 23 15.1 19.1 19"/>',
};
const PAGES = [
  { id: "overview", label: "Overview" },
  { id: "make", label: "Make clips" },
  { id: "live", label: "Live streams" },
  { id: "review", label: "Review & post" },
  { id: "queue", label: "Publishing queue" },
  { id: "posts", label: "Posts & earnings" },
  { id: "campaigns", label: "Campaigns & content" },
  { id: "brand", label: "Brand kit" },
  { id: "settings", label: "Settings" },
  { id: "howto", label: "How to" },
];
const NICHES = ["reality", "gaming", "podcast", "irl", "sports", "music", "comedy", "news", "streamer", "lifestyle"];
// layouts work for any video: gaming, podcasts, IRL, shows
const LAYOUTS = [["auto", "Auto (AI frames every shot)"], ["fit", "Fit (whole frame, blurred background)"], ["crop", "Crop (fill the screen, one person)"],
                 ["split", "Split (face cam on top, gameplay below)"], ["stack", "Stack (left person on top, right below)"]];
const LAYOUT_HINT = "Auto (recommended for everything): the AI looks at every shot. Face cam over gameplay → split with the face cam on top (it finds the box), one person → crop, two people → stack, wide shots → whole frame. The others use one framing for the whole clip; Split with no face-cam box typed in uses Auto.";
const PLATFORMS = { tiktok: "TikTok", youtube_shorts: "YouTube Shorts", instagram_reels: "Instagram Reels", facebook_reels: "Facebook Reels", x: "X" };
const LIVE_TONE = { recording: "ok", resolving: "info", waiting: "warn", reconnecting: "warn", error: "crit", stopped: "idle", starting: "info" };
const LIVE_LABEL = { recording: "Recording", resolving: "Connecting", waiting: "Waiting for the stream", reconnecting: "Reconnecting", error: "Error", stopped: "Stopped", starting: "Starting" };
const STATUS_LABEL = { needs_review: "Needs review", approved: "Approved", posted: "Posted", rejected: "Rejected" };

let S = null;              // last /api/state
const ui = { reviewTab: "needs_review", reviewCampaign: "all", reviewPage: 0, srcMode: "folder", make: {}, live: {},
  recs: {}, recsSig: "", recsAt: 0, pub: {}, queueTab: "planned", queueProfile: "all", queuePlatform: "all", editProfile: null,
  editDraft: {}, editOpen: {}, brandEdit: null, brandDraft: null };

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + (Number(n) || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num = (n) => (Number(n) || 0).toLocaleString();
const when = (iso) => {
  if (!iso) return "—";
  const d = new Date(/^\d{8}T/.test(iso) ? iso.replace(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/, "$1-$2-$3T$4:$5:$6Z") : iso);
  return isNaN(d) ? esc(iso) : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
};

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (err ? " err" : "");
  clearTimeout(t._h);
  t._h = setTimeout(() => (t.className = "toast"), 2600);
}

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Clipper": "1" }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

/* ---------- time helpers for the queue */
const pad = (n) => String(n).padStart(2, "0");
const localInput = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
function slotLabel(iso) {
  if (!iso) return "—";
  const d = new Date(iso), t = new Date(), tm = new Date(Date.now() + 864e5);
  const hm = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return dayKey(d) === dayKey(t) ? `Today ${hm}` : dayKey(d) === dayKey(tm) ? `Tomorrow ${hm}` : when(iso);
}
function dueLabel(iso) {
  const mins = Math.round((new Date(iso) - Date.now()) / 60000);
  if (mins < -5) return { tone: "warn", text: `Overdue ${mins > -90 ? -mins + " min" : Math.round(-mins / 60) + " h"}` };
  if (mins <= 5) return { tone: "ok", text: "Due now" };
  return { tone: "idle", text: mins < 90 ? `In ${mins} min` : `In ${Math.round(mins / 60)} h` };
}
const profileById = () => Object.fromEntries((S.profiles || []).map((p) => [p.id, p]));
const profileName = (id) => { const p = profileById()[id]; return p ? `${PLATFORMS[p.platform]} · ${p.handle}` : ""; };
const chipHtml = (c) => `<span class="chip ${c.tone === "ok" ? "ok" : c.tone === "warn" ? "warn" : ""}">${esc(c.text)}</span>`;

/* ---------- derived data */
function allClips() {
  const out = [];
  for (const r of S.runs) for (const c of r.clips || []) out.push({ ...c, campaign: r.campaign, run: r.run, source: r.source, selector: r.selector, created_at: r.created_at, platforms: r.platforms });
  return out;
}
const campaignById = () => Object.fromEntries(S.campaigns.map((c) => [c.id, c]));
function estimateFor(post) {
  const c = campaignById()[post.campaign] || {};
  const views = /^\d+$/.test(post.views || "") ? +post.views : 0;
  let gross = (views / 1000) * (+c.cpm_usd || 0);
  if (c.max_payout_per_clip_usd) gross = Math.min(gross, +c.max_payout_per_clip_usd);
  return post.approved === "no" ? 0 : gross * (1 - (c.fee_pct ?? 10) / 100);
}

/* ---------- shared components (ported from the Lovable console) */
const svg = (name) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
const header = (kicker, title, right = "") => `<header class="page-header"><div><div class="label-caps">${esc(kicker)}</div><h1>${esc(title)}</h1></div>${right ? `<div class="row" style="flex:none">${right}</div>` : ""}</header>`;
const panel = (title, body, actions = "", cls = "") => `<section class="panel ${cls}">${title ? `<div class="head"><h2>${title}</h2>${actions}</div>` : ""}<div class="body">${body}</div></section>`;
const kpi = (label, value, sub = "", tone = "") => `<div class="kpi"><div class="label-caps" style="display:flex;justify-content:space-between">${esc(label)}${tone ? `<span class="dot ${tone}"></span>` : ""}</div><div class="v">${value}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`;
const alertRow = (sev, title, detail) => `<div class="alert ${sev}" role="${sev === "crit" ? "alert" : "status"}"><div><span class="sev">${{ crit: "CRITICAL", warn: "WARNING", info: "NOTICE" }[sev]}</span><span class="t">${title}</span><div class="d">${detail}</div></div></div>`;
const empty = (title, hint) => `<div class="empty"><b>${esc(title)}</b><span>${hint}</span></div>`;
const dot = (tone, label, pulse = false) => `<span class="dot ${tone}${pulse ? " pulse" : ""}">${esc(label)}</span>`;

/* ---------- shell */
function renderNav(page) {
  const clips = allClips();
  const counts = { review: clips.filter((c) => (c.status || "needs_review") === "needs_review").length,
                   make: S.jobs.filter((j) => j.status === "running" || j.status === "queued").length,
                   live: (S.live || []).filter((w) => w.state === "recording").length,
                   queue: (S.queue || []).filter((q) => q.status === "planned" && new Date(q.scheduled_at) - Date.now() < 36e5).length };
  $("#nav").innerHTML = `<div class="group label-caps">Console</div><ul>${PAGES.map((p) =>
    `<li><a href="#/${p.id}" class="${p.id === page ? "active" : ""}">${svg(p.id)}<span>${p.label}</span>${counts[p.id] ? `<span class="count">${counts[p.id]}</span>` : ""}</a></li>`).join("")}</ul>`;
  $("#foot").innerHTML = `Data: <span class="mono">${esc(S.data_dir)}</span><br>AI director: ${S.director ? esc(S.director.model) : "off (no API key)"}<br>Transcription: ${S.transcriber.engine === "local" ? "this PC (" + esc(S.transcriber.model) + ")" : "Groq cloud"}`;
  const running = S.jobs.find((j) => j.status === "running");
  $("#topline").textContent = running ? `Making clips for ${running.campaign}…` : `${S.campaigns.length} campaigns · ${clips.length} clips · ${S.posts.length} posts`;
}

/* ---------- pages */
function pageOverview() {
  const clips = allClips();
  const by = (s) => clips.filter((c) => (c.status || "needs_review") === s).length;
  const e = S.earnings;
  const alerts = [];
  if (!S.campaigns.length) alerts.push(alertRow("crit", "No campaigns yet", `Add the campaigns you joined on the <a href="#/campaigns">Campaigns</a> page. Clips are made per campaign.`));
  else if (S.campaigns.some((c) => /^example/i.test(c.id))) alerts.push(alertRow("warn", "Example campaign still in the list", `Replace <span class="mono">example-gta6</span> with a real campaign's id, rate, tags and rules on the <a href="#/campaigns">Campaigns</a> page.`));
  const overdue = (S.queue || []).filter((q) => q.status === "planned" && new Date(q.scheduled_at) < Date.now());
  if (overdue.length) alerts.push(alertRow("warn", `${overdue.length} planned posts are due`, `Open the <a href="#/queue">Publishing queue</a>, post them on the right profile, then paste each link.`));
  if (S.alerts && !S.alerts.ready && (S.live || []).length) alerts.push(alertRow("info", "Get errors on your phone", `Set up <a href="#/settings">Settings → Phone alerts</a> (free, 2 minutes) so a stopped recording or failed job doesn't go unnoticed.`));
  if (S.campaigns.length && !(S.profiles || []).length) alerts.push(alertRow("info", "No posting profiles yet", `Add your accounts (several per platform, tagged by niche) in <a href="#/settings">Settings</a>. Then every clip gets profile recommendations.`));
  const noNiche = S.campaigns.filter((c) => !c.niche && !/^example/i.test(c.id));
  if ((S.profiles || []).length && noNiche.length) alerts.push(alertRow("info", `${noNiche.length} campaigns have no niche`, `Set one in <a href="#/settings">Settings → Campaign targeting</a> so clips go to profiles in that niche.`));
  if (by("approved")) alerts.push(alertRow("info", `${by("approved")} approved clips not posted yet`, `Pick profiles in <b>Publish to</b> on <a href="#/review">Review &amp; post</a>, then post them from the <a href="#/queue">Publishing queue</a>.`));
  if (S.transcriber.engine === "local" && (S.live || []).some((w) => w.state !== "stopped"))
    alerts.push(alertRow("warn", "Live stream is transcribed on your CPU", `It may fall behind on a 24/7 stream. If it does, it switches to the faster model automatically. To stay live with better accuracy, add a Groq key: <span class="mono">.\\clip.cmd -SetKey -Provider groq</span> (about $0.04 per hour of audio).`));
  if (!S.director) alerts.push(alertRow("info", "AI director is off", `Run <span class="mono">.\\scripts\\clip.ps1 -SetKey</span> in PowerShell and paste your Anthropic (or OpenAI) API key when asked. It's saved to <span class="mono">.env</span>, and the dashboard restarts with the director on.`));
  else if (S.director.last_test && !S.director.last_test.ok) alerts.push(alertRow("warn", "AI director test failed", `${esc(S.director.last_test.error)}. Clips will fall back to the standard picks until this is fixed.`));
  for (const [site, label] of [["youtube", "YouTube"], ["twitch", "Twitch"]]) {
    const ck = (S.cookies || {})[site] || {};
    if (ck.misnamed) alerts.push(alertRow("warn", `${label} cookies file has the wrong name`, `Rename <span class="mono">data\\${esc(ck.misnamed)}</span> to <span class="mono">${site}_cookies.txt</span> (Windows may be hiding a second .txt).`));
    else if (ck.present && ck.expired) alerts.push(alertRow("crit", `${label} cookies have expired`, `${label} streams will start failing. Export fresh cookies and save over <span class="mono">data\\${site}_cookies.txt</span>.`));
    else if (ck.present && ck.days_left != null && ck.days_left < 7) alerts.push(alertRow("warn", `${label} cookies expire in ${Math.max(1, Math.round(ck.days_left))} days`, `Export fresh ones before then and save over <span class="mono">data\\${site}_cookies.txt</span>.`));
    else if (ck.present && !ck.signed_in) alerts.push(alertRow("info", `${label} cookies file has no sign-in`, `It was exported while signed out, so it won't help. Sign in first, then export again.`));
  }
  const noRights = S.campaigns.filter((c) => c.rights !== "confirmed" && !/^example/i.test(c.id) && allClips().some((x) => x.campaign === c.id));
  if (noRights.length && !(S.autopost && S.autopost.rights_check === "off")) alerts.push(alertRow("warn", `Posting rights not confirmed for ${noRights.length} projects`, `${noRights.map((c) => esc(c.name || c.id)).join(", ")}. Set it under <a href="#/campaigns">Campaigns &amp; content</a> once you have permission or joined a campaign.`));
  const noLink = S.posts.filter((p) => !p.post_url).length;
  const missingViews = S.posts.filter((p) => p.post_url && p.views === "").length;
  if (noLink) alerts.push(alertRow("info", `${noLink === 1 ? "1 post has" : noLink + " posts have"} no link yet, so views can't be read`, `TikTok sends a draft's link once the post is public (checked every 30 min). Or paste it on <a href="#/posts">Posts &amp; earnings</a> (TikTok: Share → Copy link).`));
  if (missingViews) alerts.push(alertRow("info", `${missingViews === 1 ? "1 post's" : missingViews + " posts'"} views not read yet`, `Views are read from each post's link once a day; fill in any it can't read on <a href="#/posts">Posts &amp; earnings</a>.`));

  const runs = S.runs.slice(0, 8).map((r) => {
    const st = (s) => (r.clips || []).filter((c) => (c.status || "needs_review") === s).length;
    return `<tr><td class="mono small muted">${when(r.created_at)}</td><td>${esc(r.campaign)}</td><td class="small">${esc(r.source)}</td>
      <td class="mono">${(r.clips || []).length}</td><td class="small muted">${esc(r.selector)}</td>
      <td class="small">${st("needs_review") ? dot("warn", st("needs_review") + " to review") : ""} ${st("approved") ? dot("ok", st("approved") + " approved") : ""} ${st("posted") ? dot("info", st("posted") + " posted") : ""}</td>
      <td class="r"><a href="#/review" data-goto-campaign="${esc(r.campaign)}">Review →</a></td></tr>`;
  }).join("");
  const jobs = S.jobs.slice(0, 3).map(jobRow).join("");

  return header("Console · Overview", "Today", `<a class="btn primary" href="#/make">Make clips</a>`) +
    (alerts.length ? `<div class="alerts">${alerts.join("")}</div>` : "") +
    `<div class="kpis">${kpi("Awaiting review", by("needs_review"), "clips", by("needs_review") ? "warn" : "")}
      ${kpi("Approved to post", by("approved"), "ready", by("approved") ? "ok" : "")}
      ${kpi("Posted", S.posts.length, `${by("posted")} clips`)}
      ${kpi("Views tracked", num(e.views), "from posts.csv")}
      ${kpi("Est. earnings", money(e.estimate), "after fees · estimate")}
      ${kpi("Paid out", money(e.paid), "logged payouts", e.paid ? "ok" : "")}
      ${S.costs ? costKpi() : ""}</div>` +
    (S.director ? directorPanel() : "") +
    ((S.live || []).some((w) => w.config.active !== false && w.state !== "stopped") ? panel("Live streams", (S.live || []).filter((w) => w.state !== "stopped").map((w) =>
      `<div class="row" style="justify-content:space-between"><div>${dot(LIVE_TONE[w.state] || "idle", LIVE_LABEL[w.state] || w.state, w.state === "recording")} <b style="margin-left:6px">${esc(w.config.name || w.config.campaign)}</b> <span class="small muted">${esc(w.message)}</span></div>
       <span class="small muted mono" style="flex:none">${w.windows_total} windows · ${w.backlog_minutes} min waiting · ${w.disk_gb} GB</span></div>`).join(""), `<a class="small" href="#/live">Open →</a>`) : "") +
    panel("Recent clip runs", runs ? `<div class="table-wrap"><table><thead><tr><th>Made</th><th>Campaign</th><th>Source</th><th>Clips</th><th>Picked by</th><th>Status</th><th></th></tr></thead><tbody>${runs}</tbody></table></div>`
      : empty("No clips yet", `Drop a campaign video into <span class="mono">data\\campaign_sources</span> and start on <a href="#/make">Make clips</a>.`)) +
    (jobs ? panel("Jobs", jobs, `<a class="small" href="#/make">All jobs →</a>`) : "") +
    `<p class="hint">Scores rank detected signals (hook, loudness, payoff, phrases, pace). They don't predict views. Earnings are estimates from your logged views and each campaign's rate until payouts are logged.</p>`;
}

function transcribeOptions() {
  const cpu = [["small", "This PC · balanced (small)"], ["base", "This PC · fast (base)"], ["medium", "This PC · accurate (medium)"]];
  return S.transcriber.cloud_ready ? [["cloud", "Groq cloud · fastest, most accurate"], ...cpu] : cpu;
}
const transcribeDefault = () => (S.transcriber.cloud_ready ? "cloud" : "small");

function directorPanel() {
  const d = S.director, t = d.last_test;
  const state = ui.testing ? dot("info", "Testing…", true) : !t ? dot("idle", "Key found · not tested yet") : t.ok ? dot("ok", `Connected · tested ${when(t.at)}`) : dot("crit", "Last test failed");
  const body = `<div class="row" style="justify-content:space-between;align-items:flex-start">
      <dl class="kv" style="flex:1"><div><dt>Provider</dt><dd>${d.provider === "anthropic" ? "Anthropic (Claude)" : "OpenAI"}</dd></div>
        <div><dt>Model</dt><dd class="mono">${esc(d.model)}</dd></div>
        <div><dt>Fast model</dt><dd class="mono">${esc(d.fast_model || d.model)}</dd></div>
        <div><dt>Status</dt><dd>${state}</dd></div>
        <div><dt>Used for</dt><dd class="small"><b>Model:</b> picks the moments from the whole transcript, writes hooks and captions, researches projects, trend briefs and edit plans. <b>Fast model:</b> the small image jobs on every clip: framing each shot and the layout check.</dd></div></dl>
      <button class="btn" id="director-test" style="flex:none" ${ui.testing ? "disabled" : ""}>Test connection</button></div>
    ${t && !t.ok ? `<p class="small" style="color:var(--destructive);margin:12px 0 0">${esc(t.error)}</p>` : ""}
    <p class="hint" style="margin:12px 0 0">Set them in <span class="mono">.env</span>: <span class="mono">CLIPPER_LLM_MODEL</span> (e.g. <span class="mono">claude-sonnet-5-5</span> for stronger picks) and <span class="mono">CLIPPER_FAST_MODEL</span> (Haiku unless you set it), then restart the dashboard. Most of the cost of a run is the one request that reads the transcript, plus two small requests per clip on the fast model; Test sends a few words.</p>`;
  return panel("AI director", body, "");
}

function jobRow(j) {
  const tone = { queued: "idle", running: "info", done: "ok", failed: "crit" }[j.status];
  const last = (j.log || []).slice(-1)[0] || "";
  return `<div class="job"><div class="row" style="justify-content:space-between"><div style="flex:1;min-width:0">
      <div>${dot(tone, j.status, j.status === "running")} <b style="margin-left:6px">${esc(j.campaign)}</b> <span class="small muted">· ${esc(j.label)}</span></div>
      <div class="small muted mono" style="margin-top:2px">${j.status === "queued" ? "waiting for the current job" : esc(last)}</div></div>
      <span class="small muted mono" style="flex:none">${when(j.started_at || j.queued_at)}</span></div>
      ${j.status === "running" || j.status === "failed" ? `<pre class="log">${esc((j.log || []).join("\n"))}</pre>` : ""}</div>`;
}

function campSummary(c) {
  if (!c) return "";
  const ct = (S.content_types || {})[c.content_type];
  return `<span class="hint">${esc([ct ? ct.label : "No content type", `${c.min_seconds ?? "?"}–${c.max_seconds ?? "?"} s`, c.layout || "fit",
    (c.platforms || []).map((p) => PLATFORMS[p] || p).join(", ")].join(" · "))}${!ct ? ` · <a href="#/campaigns" data-camp-edit="${esc(c.id)}">set a content type</a> so the AI knows what to look for` : ""}</span>
    <div class="hint">${trendLine(c)}</div>`;
}

/* ---------- What's hot: trend brief per project */
function trendLine(c) {
  const T = (S.trends || {})[c.id] || {}, b = T.brief;
  if (T.running) return `${dot("info", "Searching what's hot…", true)}`;
  if (!b) return `No trend brief yet: <a href="#/campaigns" data-trend-open="${esc(c.id)}">get one</a> so the AI picks moments about what people are talking about.`;
  return `Trend brief from ${when(b.updated_at)}: ${plural((b.topics || []).length, "hot topic", "hot topics")}, ${plural((b.people || []).length, "person", "people")}. Moments about them get priority.`;
}
/* ---------- Running cost (AI and cloud transcription, estimated from list prices) */
function usd(v) { return v == null ? "—" : v < 0.01 && v > 0 ? "<$0.01" : "$" + Number(v).toFixed(2); }
// the AI cost tile: click to cycle through periods (remembered in this browser)
const COST_PERIODS = [["today", "Today"], ["week", "Last 7 days"], ["month", "This month"], ["year", "This year"], ["all", "All time"]];
function costPeriod() {
  try { const p = localStorage.getItem("costPeriod"); if (COST_PERIODS.some(([k]) => k === p)) return p; } catch (e) { /* private mode */ }
  return "today";
}
function costKpi() {
  // same look as the other tiles; clicking it shows the next period
  const c = S.costs, cur = costPeriod(), i = COST_PERIODS.findIndex(([k]) => k === cur);
  const label = COST_PERIODS[i][1], next = COST_PERIODS[(i + 1) % COST_PERIODS.length][1];
  const n = (c.requests || {})[cur] || 0;
  return `<div class="kpi kpi-cycle" id="cost-kpi" role="button" tabindex="0" title="AI cost (estimate). Click for ${esc(next.toLowerCase())}">
    <div class="label-caps">AI cost · ${esc(label)}</div><div class="v">${usd(c[cur])}</div><div class="s">${plural(n, "request", "requests")}</div></div>`;
}
function cycleCost() {
  const i = COST_PERIODS.findIndex(([k]) => k === costPeriod());
  try { localStorage.setItem("costPeriod", COST_PERIODS[(i + 1) % COST_PERIODS.length][0]); } catch (e) { /* not kept */ }
  render.force = true; render();
}
document.addEventListener("click", (ev) => { if (ev.target.closest("#cost-kpi")) cycleCost(); });
document.addEventListener("keydown", (ev) => { if ((ev.key === "Enter" || ev.key === " ") && ev.target.id === "cost-kpi") { ev.preventDefault(); cycleCost(); } });

function checkChip(c) {
  // the layout check that runs on every Auto clip before it gets here
  const k = c.check && c.check.status;
  if (k === "ok") return `<span class="chip ok" title="Framing checked by the AI before it reached you">✓ framing</span>`;
  if (k === "fixed") return `<span class="chip ok" title="${esc("Fixed before you saw it: " + (c.check.notes || ""))}">✓ framing fixed</span>`;
  if (k === "fallback") return `<span class="chip warn" title="${esc(c.check.notes || "")}">⚠ full frame</span>`;
  return "";
}
function heat(n) { return "●".repeat(n) + "○".repeat(5 - n); }
function trendPanel(c) {
  const T = (S.trends || {})[c.id] || {}, b = T.brief;
  const rivals = T.rivals || [], suggested = ((b || {}).rivals_suggested || []).filter((r) => !rivals.includes(r));
  const head = `<div class="row" style="justify-content:space-between"><span class="small">${T.running ? dot("info", "Searching the web and scanning views… about a minute", true)
      : b ? `Updated ${when(b.updated_at)}${b.web_search ? " · with web search" : ""} · refreshes every 6 h while the project is active` : "No brief yet"}</span>
    <button class="btn sm ${b ? "" : "primary"}" data-trend-refresh="${esc(c.id)}" ${T.running ? "disabled" : ""}>${b ? "Refresh" : "Get trend brief"}</button></div>
    ${T.error ? `<div class="small" style="color:var(--destructive)">${esc(T.error)}</div>` : ""}`;
  const body = !b ? `<p class="hint" style="margin:0">Searches news and fan chatter about this show, and checks which recent videos about it got the most views. Moment picking, titles and live clipping then lean on it.</p>` : `
    ${b.summary ? `<p class="small" style="margin:0">${esc(b.summary)}</p>` : ""}
    ${(b.topics || []).length ? `<div class="f"><span class="label-caps">Hot topics</span>${b.topics.map((t) => `<div class="small"><span class="mono warn-t" title="heat ${t.heat}/5">${heat(t.heat)}</span> <b>${esc(t.name)}</b> <span class="muted">${esc(t.why || "")}</span></div>`).join("")}</div>` : ""}
    ${(b.people || []).length ? `<div class="f"><span class="label-caps">Being talked about</span><div class="small">${b.people.map((x) => `<span class="chip" title="${esc(x.why || "")}">${esc(x.name)}${(x.aka || []).length ? ` <span class="muted">· ${esc(x.aka.join(", "))}</span>` : ""}</span>`).join(" ")}</div></div>` : ""}
    ${(b.upcoming || []).length ? `<div class="f"><span class="label-caps">Coming up</span>${b.upcoming.map((u) => `<div class="small"><b>${esc(u.when || "soon")}</b> · ${esc(u.what)}</div>`).join("")}</div>` : ""}
    ${(b.working || []).length ? `<div class="f"><span class="label-caps">What's getting views</span>${b.working.map((w) => `<div class="small">• ${esc(w)}</div>`).join("")}</div>` : ""}
    ${(b.phrases || []).length ? `<div class="f"><span class="label-caps">Phrases people repeat</span><div class="small muted">${esc(b.phrases.join(" · "))}</div></div>` : ""}
    ${(T.top || []).length ? `<details><summary class="small">Most-viewed recent videos (${T.top.length})</summary>${T.top.map((v) => `<div class="small"><span class="mono">${v.views != null ? num(v.views) : "?"}</span> · ${v.url ? `<a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.title)}</a>` : esc(v.title)} <span class="muted">${esc(v.channel || "")}</span></div>`).join("")}</details>` : ""}
    ${(b.sources || []).length ? `<div class="small muted">Sources: ${b.sources.map((x) => `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title || new URL(x.url).hostname)}</a>`).join(" · ")}</div>` : ""}`;
  const rivalsHtml = `<div class="f"><span class="label-caps">Rival clip accounts watched</span>
    <div class="small">${rivals.length ? rivals.map((r) => `<span class="chip">${esc(r)} <a href="#" data-trend-rival-del="${esc(c.id)}|${esc(r)}" aria-label="Stop watching ${esc(r)}">×</a></span>`).join(" ") : `<span class="muted">None yet.</span>`}</div>
    ${suggested.length ? `<div class="small">Suggested: ${suggested.map((r) => `<a href="#" class="chip" data-trend-rival-add="${esc(c.id)}|${esc(r)}">+ ${esc(r)}</a>`).join(" ")}</div>` : ""}
    <span class="hint">Their recent videos and views feed "What's getting views". YouTube handles work best; TikTok is best-effort.</span></div>`;
  const notes = `<label class="f"><span>Your notes (these count more than what the AI found)</span><textarea data-trend-notes="${esc(c.id)}" rows="2" placeholder="e.g. Vitaly and La Insuperable beef is the big one this week; skip anything about the old season">${esc(T.notes || "")}</textarea></label>
    <div class="row" style="justify-content:flex-end"><button class="btn sm" data-trend-save="${esc(c.id)}">Save notes</button></div>`;
  return `<details class="trend" ${ui.trendOpen === c.id ? "open" : ""} data-trend="${esc(c.id)}"><summary><b>What's hot</b> <span class="small muted">${b ? `· ${plural((b.topics || []).length, "topic", "topics")} · ${when(b.updated_at)}` : "· not yet"}</span></summary>
    <div class="form" style="margin-top:10px">${head}${body}${rivalsHtml}${notes}</div></details>`;
}

function pageMake() {
  const m = ui.make;
  if (!S.campaigns.length) return header("Console · Make clips", "Make clips") + empty("Create a campaign or content project first", `It tells the clipper the length, layout, hashtags and what a great clip looks like. <a href="#/campaigns" data-camp-new="content">Create one →</a>`);
  const camp = m.campaign && S.campaigns.find((c) => c.id === m.campaign) ? m.campaign : S.campaigns[0].id;
  const layout = m.layout ?? "";
  const srcOpts = S.sources.map((s) => `<option value="${esc(s.rel)}" ${m.source === s.rel ? "selected" : ""}>${esc(s.rel)} · ${s.mb} MB</option>`).join("");
  const form = `<form class="form" id="make-form">
    <div class="f"><div class="row" style="justify-content:space-between"><span class="label-caps" style="flex:none">Campaign or content project</span>
        <span class="row small" style="flex:none;gap:12px"><a href="#/campaigns" data-camp-edit="${esc(camp)}">Edit details</a><a href="#/campaigns" data-camp-new="content">+ New</a></span></div>
      <select name="campaign" aria-label="Campaign or content project">${S.campaigns.map((c) => `<option value="${esc(c.id)}" ${c.id === camp ? "selected" : ""}>${esc(c.name || c.id)}${c.kind === "content" ? " · my content" : ""}</option>`).join("")}</select>
      ${campSummary(S.campaigns.find((c) => c.id === camp))}</div>
    <div class="f"><span class="label-caps">Source video</span>
      <div class="seg" role="tablist"><button type="button" data-src="folder" class="${ui.srcMode === "folder" ? "sel" : ""}">From folder</button><button type="button" data-src="link" class="${ui.srcMode === "link" ? "sel" : ""}">From link</button></div></div>
    ${ui.srcMode === "folder"
      ? (S.sources.length ? `<select name="source" aria-label="Source video">${srcOpts}</select>` : `<div class="hint">No videos yet. Copy campaign videos into <span class="mono">data\\campaign_sources</span> (any subfolder), then reload.</div>`)
      : `<input name="url" placeholder="https://… (campaign source link)" value="${esc(m.url || "")}" aria-label="Source link"><div class="hint">Use links the campaign gave you. Some YouTube links need downloading on Windows first.</div>`}
    <div class="row">
      <label class="f"><span>Clips</span><input name="clips" type="number" min="1" max="20" value="${esc(m.clips || 5)}"></label>
      <label class="f"><span>Layout</span><select name="layout">
        ${[["", "Project default"], ...LAYOUTS].map(([v, l]) => `<option value="${v}" ${layout === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
    </div>
    <div class="hint" style="margin-top:-6px">${LAYOUT_HINT}</div>
    ${layout === "split" ? `<label class="f"><span>Face cam box (x, y, width, height as 0–1)</span><input name="cam" placeholder="0.0,0.56,0.37,0.44" value="${esc(m.cam || "")}"><span class="hint">Where the face cam sits in the source frame. Left edge = 0, right edge = 1. Without it, clips use Fit.</span></label>` : ""}
    ${layout === "split" || layout === "crop" ? `<label class="f"><span>Crop position · ${esc(m.crop_x ?? 0.5)}</span><input name="crop_x" type="range" min="0" max="1" step="0.05" value="${esc(m.crop_x ?? 0.5)}"><span class="hint">Which part of the wide frame to keep: 0 = left edge, 1 = right edge. Center it on the person or the action.</span></label>` : ""}
    <div class="row">
      <label class="f"><span>AI director</span><select name="director">${[["auto", S.director ? `On · ${S.director.model}` : "Off (no API key)"], ["off", "Off for this job"]].map(([v, l]) => `<option value="${v}" ${m.director === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label class="f"><span>Branding</span><select name="template">${templateOptions(m.template, "Project default")}</select></label>
    </div>
    <div class="row">
      <label class="f"><span>Transcription</span><select name="whisper_model">${transcribeOptions().map(([v, l]) => `<option value="${v}" ${(m.whisper_model || transcribeDefault()) === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
    </div>
    <button class="btn primary" type="submit" ${ui.srcMode === "folder" && !S.sources.length ? "disabled" : ""}>Make clips</button>
    <div class="hint">${S.transcriber.cloud_ready ? "Groq transcribes an hour of video in under a minute (about $0.04 per hour of audio)." : "On your CPU, transcription takes roughly 10–30 min per hour of video. A Groq key makes it under a minute: <span class=mono>.\\clip.cmd -SetKey -Provider groq</span>."} It runs once per video; re-runs reuse it. Jobs run one at a time.</div>
  </form>`;
  const jobs = S.jobs.length ? S.jobs.map(jobRow).join("") : empty("No jobs yet", "Jobs you start here show progress and the log.");
  return header("Console · Make clips", "Make clips") + `<div class="make">${panel("New job", form)}${panel("Jobs", jobs)}</div>`;
}

function pageReview() {
  const clips = allClips();
  const tabs = ["needs_review", "approved", "posted", "rejected", "all"];
  const inCamp = clips.filter((c) => ui.reviewCampaign === "all" || c.campaign === ui.reviewCampaign);
  const count = (t) => t === "all" ? inCamp.length : inCamp.filter((c) => (c.status || "needs_review") === t).length;
  const rows = inCamp.filter((c) => ui.reviewTab === "all" || (c.status || "needs_review") === ui.reviewTab)
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || "") || b.score - a.score);
  const PAGE = 12, pages = Math.max(1, Math.ceil(rows.length / PAGE));
  ui.reviewPage = Math.min(ui.reviewPage, pages - 1);
  const shown = rows.slice(ui.reviewPage * PAGE, ui.reviewPage * PAGE + PAGE);
  const camps = [...new Set(clips.map((c) => c.campaign))];
  const right = `<select id="rv-camp" aria-label="Campaign" style="width:auto"><option value="all">All campaigns</option>${camps.map((c) => `<option ${ui.reviewCampaign === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
  const tabBar = `<div class="tabs" role="tablist">${tabs.map((t) => `<button role="tab" data-tab="${t}" class="${ui.reviewTab === t ? "sel" : ""}">${t === "all" ? "All" : STATUS_LABEL[t]}<span class="n">${count(t)}</span></button>`).join("")}</div>`;
  const body = shown.length ? `<div class="cards">${shown.map(card).join("")}</div>
    <div class="pager"><span>${rows.length} clips · page ${ui.reviewPage + 1} of ${pages}</span><div class="row" style="flex:none">
      <button class="btn sm" data-page="-1" ${ui.reviewPage === 0 ? "disabled" : ""}>Previous</button><button class="btn sm" data-page="1" ${ui.reviewPage >= pages - 1 ? "disabled" : ""}>Next</button></div></div>`
    : empty(ui.reviewTab === "needs_review" ? "Nothing waiting for review" : "No clips here", `Make clips on <a href="#/make">Make clips</a>, or pick another tab.`);
  return header("Console · Review", "Review & post", right) + autopostBar() + tabBar + body +
    `<p class="hint">Approve what follows the campaign brief. Under <b>Publish to</b>, keep the recommended profiles (★) or swap them, then <b>Add to queue</b>. Post from the <a href="#/queue">Publishing queue</a>. Nothing is uploaded from here.</p>`;
}

function card(c) {
  const st = c.status || "needs_review";
  const base = `/media/${encodeURIComponent(c.campaign)}/${encodeURIComponent(c.run)}/`;
  const key = `data-c="${esc(c.campaign)}" data-r="${esc(c.run)}" data-id="${esc(c.id)}"`;
  const posted = (c.posted_to || []).map((p) => p.story || !p.url
    ? `<span class="small">${esc(PLATFORMS[p.platform] || p.platform)}${p.handle ? " " + esc(p.handle) : ""}${p.story ? " · story" : ""}</span>`
    : `<a class="small" href="${esc(p.url)}" target="_blank" rel="noopener">${esc(PLATFORMS[p.platform] || p.platform)}${p.handle ? " " + esc(p.handle) : ""} ↗</a>`).join(" · ");
  const camp = campaignById()[c.campaign] || {};
  const plats = (camp.platforms && camp.platforms.length ? camp.platforms : Object.keys(PLATFORMS));
  const postOpts = plats.map((p) => (S.profiles || []).filter((x) => x.platform === p).map((x) => `<option value="${esc(p)}|${esc(x.id)}">${esc(PLATFORMS[p])} · ${esc(x.handle)}</option>`).join("")
    + `<option value="${esc(p)}|">${esc(PLATFORMS[p] || p)} · no profile</option>`).join("");
  const k = `${c.campaign}/${c.run}/${c.id}`;
  return `<article class="card" ${key}>
    <video src="${base}${encodeURIComponent(c.file)}" poster="${base}${encodeURIComponent(c.thumbnail || "")}" controls preload="none" playsinline></video>
    <div class="m">
      <div class="meta"><span class="score ${c.score < 50 ? "lo" : ""}">${Math.round(c.score)}</span><span class="chip">${esc(c.category)}</span>${(c.trending || []).length ? `<span class="chip hot" title="Mentions what people are talking about right now">🔥 ${esc(c.trending.slice(0, 2).join(", "))}</span>` : ""}${checkChip(c)}
        <span class="small muted mono">${Math.round(c.duration)}s</span><span class="spacer" style="flex:1"></span><span class="status-tag ${st}">${STATUS_LABEL[st]}</span></div>
      <h3>${esc(c.hook)}</h3>
      ${c.check && c.check.status === "fallback" ? `<div class="small warn-t">Layout check: couldn't frame this one automatically, so it shows the whole frame. ${esc(c.check.notes || "")}</div>` : ""}
      <div class="small muted">${esc(c.campaign)} · ${c.aired_at ? "aired " + when(c.aired_at) : esc(c.source) + " · " + Number(c.start).toFixed(1) + "–" + Number(c.end).toFixed(1) + "s"}</div>
      <textarea data-caption aria-label="Post caption">${esc(c.post_caption)}</textarea>
      <details><summary>Transcript &amp; why it was picked</summary><p>${esc(c.transcript)}</p><p class="muted">${esc(c.reason)}</p></details>
      ${posted ? `<div>${posted}</div>` : ""}
      ${st === "approved" ? `<section class="pub" data-k="${esc(k)}" aria-label="Publish to">${pubPanel(k)}</section>` : ""}
      ${st !== "rejected" ? editBox(c, k) : ""}
      <div class="acts">
        <button class="btn sm ok ${st === "approved" ? "on" : ""}" data-status="approved">Approve</button>
        <button class="btn sm no ${st === "rejected" ? "on" : ""}" data-status="rejected">Reject</button>
        <button class="btn sm" data-copy>Copy caption</button>
        <a class="btn sm ghost" href="${base}${encodeURIComponent(c.file)}" download>Download</a>
        <button class="btn sm ghost" data-open-post>Log a post</button>
      </div>
      <div class="postform">
        <span class="hint">Posted it outside the queue? Log it here.</span>
        <select data-platform aria-label="Profile">${postOpts}</select>
        <input data-url placeholder="Post link (https://…)" aria-label="Post link">
        <div class="row"><button class="btn sm primary" data-save-post>Save post</button><button class="btn sm ghost" data-open-post>Cancel</button></div>
      </div>
    </div></article>`;
}

/* ---------- Auto-posting */
// how a profile's posts go out: "tiktok" = free drafts to its TikTok inbox, "uploadpost", or "" (not linked)
function autoRoute(p) {
  if (!p || !S.autopost) return "";
  if (p.platform === "tiktok" && S.tiktok && S.tiktok.configured && S.tiktok.accounts[p.id]) return "tiktok";
  return p.upload_post_user && S.autopost.key ? "uploadpost" : "";
}
function autopostBar() {
  const a = S.autopost;
  if (!a) return "";
  const on = a.enabled;
  let line;
  if (!a.ready) line = `Set up a way to post first: free TikTok drafts (<span class="mono">.\\clip.cmd -SetKey -Provider tiktok</span>) and/or Upload-Post (<span class="mono">.\\clip.cmd -SetKey -Provider uploadpost</span>). Steps in <a href="#/settings">Settings</a>.`;
  else if (a.paused_reason) line = `<span class="warn-t">${esc(a.paused_reason)}</span>`;
  else if (!a.linked_profiles) line = `Connect your profiles in <a href="#/settings">Settings</a> first (Connect TikTok, or an Upload-Post profile name).`;
  else if (on) line = `Queued clips go out at their scheduled time. ${plural(a.will_post, "post", "posts")} ready${a.held ? `, ${a.held} held back (see the <a href="#/queue">queue</a>)` : ""}${a.posting ? `, ${a.posting} uploading` : ""}${a.failed ? `, <span class="warn-t">${a.failed} failed</span>` : ""}.`;
  else line = `Off: you post from the <a href="#/queue">Publishing queue</a> yourself. ${a.will_post ? `${plural(a.will_post, "queued post is", "queued posts are")} ready to go automatically.` : ""}`;
  const inbox = a.inbox ? `<div class="small"><a href="#/queue"><b>${plural(a.inbox, "TikTok draft is", "TikTok drafts are")} waiting in your inbox</b></a>: open TikTok, paste the caption, press Post.</div>` : "";
  return `<div class="autopost ${on ? "on" : ""}"><label class="switch"><input type="checkbox" id="autopost-toggle" ${on ? "checked" : ""} ${a.ready ? "" : "disabled"}><span></span></label>
    <div><b>Auto-posting ${on ? "on" : "off"}</b><div class="small muted">${line}</div>${inbox}
    ${on ? `<div class="small muted">${a.rights_check === "off" ? "Every project (rights check off)" : a.rights_check === "tolerated" ? "Projects with rights confirmed or tolerated" : "Only projects with posting rights confirmed"}, and only connected profiles. Connected TikTok accounts get drafts in their inbox; you press Post. It switches itself off after 3 failed posts in a row.</div>` : ""}</div></div>`;
}

/* ---------- Edit with AI (per clip card) */
const EDIT_EXAMPLES = ['Put "RED FLAG" on her face when she says it', "Start 2 seconds later", 'Change the title to "SHE SAID WHAT?"', "Remove the title", "Add a big WAIT FOR IT at the top for the first 3 seconds"];
function editBox(c, k) {
  const jobs = S.jobs.filter((j) => j.clip === k);
  const active = jobs.find((j) => j.status === "queued" || j.status === "running");
  const failed = !active && jobs[0] && jobs[0].status === "failed" ? jobs[0] : null;
  const log = (c.edit_log || []).slice(-3).reverse();
  const open = ui.editOpen[k] || active || failed;
  return `<details class="edit" data-k="${esc(k)}" ${open ? "open" : ""}><summary>Edit with AI${(c.versions || []).length ? ` · v${(c.versions || []).length + 1}` : ""}</summary>
    ${active ? `<div class="small" style="margin-top:8px">${dot("info", active.status === "running" ? "Editing and re-rendering…" : "Waiting for the current job…", true)}
        <div class="muted mono" style="margin-top:4px">${esc((active.log || []).slice(-1)[0] || "")}</div></div>`
      : `<textarea data-edit-prompt rows="3" aria-label="Describe the edit" placeholder="Describe the change, e.g. ${esc(EDIT_EXAMPLES[0])}">${esc(ui.editDraft[k] || "")}</textarea>
        <div class="chips">${EDIT_EXAMPLES.slice(1, 4).map((x) => `<button type="button" class="chip btnchip" data-edit-example="${esc(x)}">${esc(x)}</button>`).join("")}</div>
        <div class="row"><button class="btn sm primary" data-edit-apply ${S.director ? "" : "disabled"}>Apply edit</button>
          ${(c.versions || []).length ? `<button class="btn sm ghost" data-edit-undo>Undo last edit</button>` : ""}</div>
        ${S.director ? "" : `<div class="hint">Needs the AI director: add an Anthropic key with <span class="mono">.\\clip.cmd -SetKey</span>.</div>`}`}
    ${failed ? `<div class="small" style="color:var(--destructive)">Last edit failed: ${esc((failed.log || []).filter((l) => l.trim()).slice(-1)[0] || "see Make clips → Jobs")}</div>` : ""}
    ${log.map((e) => `<div class="small editlog ${e.undone ? "undone" : ""}"><span class="mono muted">v${e.version}</span> ${esc(e.summary)}${(e.notes || []).length ? `<div class="warn-t">${esc(e.notes.join(" · "))}</div>` : ""}</div>`).join("")}
  </details>`;
}

/* ---------- Publish to (per clip card) */
function pubState(k) {
  return (ui.pub[k] = ui.pub[k] || { on: {}, choice: {} });
}
function pubPanel(k) {
  const rec = ui.recs[k];
  if (!(S.profiles || []).length) return `<div class="pub-head"><b>Publish to</b></div><div class="hint">Add your posting profiles in <a href="#/settings">Settings</a> to get recommendations here.</div>`;
  if (!rec) return `<div class="pub-head"><b>Publish to</b></div><div class="hint">Finding the best profiles…</div>`;
  const st = pubState(k);
  const rows = [], blocked = [], missing = [];
  for (const pl of rec.platforms) {
    if (!pl.allowed) { blocked.push(`${esc(pl.label)}${pl.reason.includes("exclusive") ? " (exclusive to the show's channel)" : ""}`); continue; }
    if (!pl.options.length) { missing.push(esc(pl.label)); continue; }
    const done = pl.options.find((o) => o.queued);
    if (done) {
      const q = done.queued;
      rows.push(`<div class="pub-row done"><span class="ic">${q.status === "posted" ? "✓" : "•"}</span><div class="who"><div>${esc(pl.label)} · <span class="mono">${esc(done.handle)}</span></div>
        <div class="small muted">${q.status === "posted" ? `Posted ${q.post_url ? `<a href="${esc(q.post_url)}" target="_blank" rel="noopener">open ↗</a>` : ""}` : `Queued for ${esc(slotLabel(q.scheduled_at))} · <a href="#/queue">queue →</a>`}</div></div></div>`);
      continue;
    }
    const usable = pl.options.filter((o) => !o.blocked);
    if (!usable.length) {
      rows.push(`<div class="pub-row off"><span class="ic">–</span><div class="who"><div>${esc(pl.label)}</div><div class="small muted">${esc(pl.options[0].blocked)}</div></div></div>`);
      continue;
    }
    const pick = usable.find((o) => o.profile_id === st.choice[pl.platform]) || usable.find((o) => o.recommended) || usable[0];
    const on = st.on[pl.platform] ?? pick.selected;
    st.on[pl.platform] = on; st.choice[pl.platform] = pick.profile_id;
    const who = usable.length > 1
      ? `<select data-pub-profile="${esc(pl.platform)}" aria-label="${esc(pl.label)} profile">${usable.map((o) => `<option value="${esc(o.profile_id)}" ${o.profile_id === pick.profile_id ? "selected" : ""}>${esc(o.handle)}${o.recommended ? " ★" : ""}</option>`).join("")}</select>`
      : `<span class="mono">${esc(pick.handle)}</span>`;
    const pp = profileById()[pick.profile_id] || {};
    const route = S.autopost && S.autopost.enabled && pp.autopost !== false ? autoRoute(pp) : "";
    const chips = [...(route ? [{ tone: "ok", text: route === "tiktok" ? "Auto: TikTok draft" : "Auto-posts" }] : []), ...(pick.recommended ? [] : [{ tone: "", text: "Alternative" }]), ...pick.chips].map(chipHtml).join("");
    const warns = pick.warnings.map((w) => `<div class="small warn-t">${esc(w)}</div>`).join("");
    const money2 = pick.estimate_usd != null ? ` · est. ${money(pick.estimate_usd)}` : "";
    rows.push(`<label class="pub-row"><input type="checkbox" data-pub-on="${esc(pl.platform)}" ${on ? "checked" : ""}>
      <div class="who"><div>${esc(pl.label)} · ${who}</div>${chips ? `<div class="chips">${chips}</div>` : ""}${warns}
      <div class="small muted">${esc(slotLabel(pick.scheduled_at))} · ${pick.today} of ${pick.cap} today${money2}</div></div></label>`);
  }
  const n = Object.entries(st.on).filter(([pl, v]) => v && rec.platforms.find((x) => x.platform === pl && x.options.some((o) => !o.blocked && !o.queued))).length;
  const pcamp = campaignById()[k.split("/")[0]] || {};
  const rightsNote = pcamp.rights === "confirmed" || (S.autopost && S.autopost.rights_check === "off") ? "" : `<div class="small warn-t">${pcamp.rights === "tolerated" ? "Rights: tolerated, not guaranteed." : "Posting rights not confirmed for this project."} ${esc(pcamp.rights_note || "")} <a href="#/campaigns" data-camp-edit="${esc(pcamp.id || "")}">Review</a></div>`;
  const notes = rightsNote + rec.notes.map((x) => `<div class="small ${x.tone === "warn" ? "warn-t" : "ok-t"}">${esc(x.text)}</div>`).join("");
  return `<div class="pub-head"><b>Publish to</b><span class="small muted">${esc([rec.niche, (rec.language || "").toUpperCase()].filter(Boolean).join(" · "))}</span></div>${notes}
    ${rows.join("") || `<div class="hint">No profiles for this campaign's platforms yet.</div>`}
    ${blocked.length ? `<div class="small muted pub-block">Not allowed: ${blocked.join(", ")}</div>` : ""}
    ${missing.length ? `<div class="small muted">No profile on ${missing.join(", ")} · <a href="#/settings">add</a></div>` : ""}
    ${rows.some((r) => r.includes("data-pub-on")) ? `<button class="btn sm primary" data-pub-add ${n ? "" : "disabled"}>Add ${n || ""} to queue</button>` : ""}`;
}
function fillPub() {
  document.querySelectorAll(".pub[data-k]").forEach((el) => { el.innerHTML = pubPanel(el.dataset.k); });
}
async function loadRecs(force = false) {
  const keys = [...document.querySelectorAll(".pub[data-k]")].map((el) => el.dataset.k);
  if (!keys.length || !(S.profiles || []).length) return;
  const sig = keys.join(",") + JSON.stringify([(S.queue || []).map((q) => q.id + q.status + q.scheduled_at), S.profiles, S.publishing, S.campaigns.map((c) => [c.niche, c.platform_cpm])]);
  if (!force && sig === ui.recsSig && Date.now() - ui.recsAt < 60000) return fillPub();
  ui.recsSig = sig; ui.recsAt = Date.now();
  try {
    const recs = await api("/api/publish/recommend", { clips: keys.map((k) => { const [campaign, run, id] = k.split("/"); return { campaign, run, id }; }) });
    Object.assign(ui.recs, recs);
    fillPub();
  } catch (e) { toast(e.message, true); }
}

function pagePosts() {
  const e = S.earnings;
  const cmap = campaignById();
  const per = Object.entries(e.per_campaign).map(([id, v]) => `<tr><td>${esc(cmap[id]?.name || id)}</td><td class="mono r">${money(cmap[id]?.cpm_usd || 0)}</td>
    <td class="mono r">${v.posts}</td><td class="mono r">${num(v.views)}</td><td class="mono r">${money(v.estimate)}</td><td class="mono r">${money(v.paid)}</td></tr>`).join("");
  const rows = [...S.posts].reverse().map((p) => `<tr data-row="${p.row}" data-clip="${esc(p.clip_id)}">
    <td class="mono small muted">${when(p.posted_at)}</td><td>${esc(p.campaign)}</td><td class="mono small">${esc(p.clip_id)}</td>
    <td>${esc(PLATFORMS[p.platform] || p.platform)}${p.profile_id && profileById()[p.profile_id] ? `<div class="small muted mono">${esc(profileById()[p.profile_id].handle)}</div>` : ""}</td><td>${p.post_url ? `<a href="${esc(p.post_url)}" target="_blank" rel="noopener">Open ↗</a>` : `<input data-f="post_url" type="url" placeholder="Paste link" aria-label="Post link" style="min-width:150px">`}</td>
    <td style="width:120px"><input data-f="views" inputmode="numeric" value="${esc(p.views)}" placeholder="0" aria-label="Views"></td>
    <td style="width:120px"><select data-f="approved" aria-label="Approved by campaign">${["", "pending", "yes", "no"].map((v) => `<option value="${v}" ${p.approved === v ? "selected" : ""}>${v || "—"}</option>`).join("")}</select></td>
    <td style="width:120px"><input data-f="payout_usd" inputmode="decimal" value="${esc(p.payout_usd)}" placeholder="0.00" aria-label="Payout USD"></td>
    <td class="mono r">${money(estimateFor(p))}</td></tr>`).join("");
  const byProf = {};
  for (const p of S.posts) {
    const k = p.profile_id || "";
    const b = (byProf[k] = byProf[k] || { posts: 0, views: 0, withViews: 0, est: 0, platform: p.platform });
    b.posts++; if (/^\d+$/.test(p.views || "")) { b.views += +p.views; b.withViews++; } b.est += estimateFor(p);
  }
  const profRows = Object.entries(byProf).sort((a, b) => b[1].views - a[1].views).map(([id, b]) => `<tr><td>${id && profileById()[id] ? `${esc(PLATFORMS[profileById()[id].platform])} · <span class="mono">${esc(profileById()[id].handle)}</span>` : `<span class="muted">No profile · ${esc(PLATFORMS[b.platform] || b.platform)}</span>`}</td>
    <td class="mono r">${b.posts}</td><td class="mono r">${num(b.views)}</td><td class="mono r">${b.withViews ? num(Math.round(b.views / b.withViews)) : "—"}</td><td class="mono r">${money(b.est)}</td></tr>`).join("");
  const lv = (S.upkeep || {}).views;
  const viewsBtn = `<span class="small muted" style="flex:none">${lv ? `Views checked ${when(lv.at)} · ${lv.updated} updated${lv.no_count ? ` · ${lv.no_count} without a public count` : ""}` : "Views are read from each post's link once a day"}</span><button class="btn" id="views-refresh" ${S.posts.length ? "" : "disabled"}>Refresh views now</button>`;
  return header("Console · Posts & earnings", "Posts & earnings", viewsBtn) +
    `<div class="kpis" style="grid-template-columns:repeat(4,minmax(0,1fr))">${kpi("Posts", S.posts.length)}${kpi("Views", num(e.views))}${kpi("Est. earnings", money(e.estimate), "views ÷ 1,000 × CPM, less fee")}${kpi("Paid out", money(e.paid), "", e.paid ? "ok" : "")}</div>` +
    panel("By campaign", per ? `<div class="table-wrap"><table><thead><tr><th>Campaign</th><th class="r">CPM</th><th class="r">Posts</th><th class="r">Views</th><th class="r">Estimate</th><th class="r">Paid</th></tr></thead><tbody>${per}</tbody></table></div>` : empty("No posts yet", "Posts appear after you use Mark posted on a clip.")) +
    (profRows ? panel("By profile", `<div class="table-wrap"><table><thead><tr><th>Profile</th><th class="r">Posts</th><th class="r">Views</th><th class="r">Avg views</th><th class="r">Estimate</th></tr></thead><tbody>${profRows}</tbody></table></div>`) : "") +
    panel("Every post", rows ? `<div class="table-wrap"><table><thead><tr><th>Posted</th><th>Campaign</th><th>Clip</th><th>Platform · profile</th><th>Link</th><th>Views</th><th>Approved</th><th>Payout $</th><th class="r">Estimate</th></tr></thead><tbody>${rows}</tbody></table></div>` : empty("No posts yet", `Mark clips as posted on <a href="#/review">Review &amp; post</a>.`)) +
    `<p class="hint">Edits save when you leave a cell, straight to <span class="mono">data\\campaign_clips\\posts.csv</span>. Fee defaults to 10% (Content Rewards); set <span class="mono">fee_pct</span> per campaign to change it.</p>`;
}

function pageQueue() {
  const Q = S.queue || [];
  const tabs = [["planned", "Planned"], ["posted", "Posted"], ["skipped", "Skipped"]];
  const inTab = (q, t) => q.status === t || (t === "planned" && ["posting", "failed", "inbox"].includes(q.status)) || (t === "posted" && q.status === "story");
  // platform tabs: every platform you have a profile on or something queued for; the count is what's still to post
  const plOf = (q) => q.platform || (profileById()[q.profile_id] || {}).platform;
  const pls = Object.keys(PLATFORMS).filter((pl) => (S.profiles || []).some((p) => p.platform === pl) || Q.some((q) => plOf(q) === pl));
  if (ui.queuePlatform !== "all" && !pls.includes(ui.queuePlatform)) ui.queuePlatform = "all";
  const inPl = Q.filter((q) => ui.queuePlatform === "all" || plOf(q) === ui.queuePlatform);
  const profs = [...new Set(inPl.map((q) => q.profile_id))];
  if (ui.queueProfile !== "all" && !profs.includes(ui.queueProfile)) ui.queueProfile = "all";
  const inProf = inPl.filter((q) => ui.queueProfile === "all" || q.profile_id === ui.queueProfile);
  const rows = inProf.filter((q) => inTab(q, ui.queueTab))
    .sort((a, b) => ui.queueTab === "planned" ? a.scheduled_at.localeCompare(b.scheduled_at) : (b.posted_at || b.scheduled_at || "").localeCompare(a.posted_at || a.scheduled_at || ""));
  const right = profs.length > 1 ? `<select id="q-prof" aria-label="Profile" style="width:auto"><option value="all">All profiles</option>${profs.map((id) => `<option value="${esc(id)}" ${ui.queueProfile === id ? "selected" : ""}>${esc(profileName(id) || id)}</option>`).join("")}</select>` : "";
  const todo = (list) => list.filter((q) => inTab(q, "planned")).length;
  const plBar = `<div class="tabs" role="tablist" aria-label="Platform">${[["all", "All platforms"], ...pls.map((pl) => [pl, PLATFORMS[pl]])].map(([pl, l]) =>
    `<button role="tab" data-qpl="${pl}" class="${ui.queuePlatform === pl ? "sel" : ""}" title="Posts still to go out">${esc(l)}<span class="n">${todo(pl === "all" ? Q : Q.filter((q) => plOf(q) === pl))}</span></button>`).join("")}</div>`;
  const tabBar = plBar + `<div class="row" style="margin:12px 0"><div class="seg" role="tablist" aria-label="Status">${tabs.map(([t, l]) => `<button role="tab" data-qtab="${t}" class="${ui.queueTab === t ? "sel" : ""}">${l} <span class="mono small">${inProf.filter((q) => inTab(q, t)).length}</span></button>`).join("")}</div></div>`;
  let lastDay = "", body = "";
  for (const q of rows.slice(0, 200)) {
    const d = new Date(["posted", "story"].includes(q.status) ? q.posted_at || q.scheduled_at : q.scheduled_at);
    const dk = dayKey(d);
    if (ui.queueTab === "planned" && dk !== lastDay) {
      lastDay = dk;
      const label = slotLabel(d.toISOString()).replace(/ \d.*$/, "");
      body += `<div class="daysep label-caps">${esc(/Today|Tomorrow/.test(label) ? label : d.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" }))}</div>`;
    }
    body += queueItem(q);
  }
  const empties = { planned: empty("Nothing planned", `Tick profiles under <b>Publish to</b> on <a href="#/review">Review &amp; post</a> and click <b>Add to queue</b>.`),
                    posted: empty("Nothing posted from the queue yet", "Posts you mark here show up in Posts & earnings too."), skipped: empty("Nothing skipped", "") };
  return header("Console · Publishing queue", "Publishing queue", right) + tabBar + (body ? `<div class="qlist">${body}</div>` : empties[ui.queueTab]) +
    `<p class="hint">${S.autopost && S.autopost.enabled ? "Auto-posting is on: connected profiles post by themselves (TikTok drafts wait in the app's inbox for you to press Post)." : "Auto-posting is off."} For anything else, open the app signed in as the profile shown, upload the clip with the caption, then paste the post link. Times are in your browser's time zone.</p>`;
}

function queueItem(q) {
  const base = `/media/${encodeURIComponent(q.campaign)}/${encodeURIComponent(q.run)}/`;
  const cl = allClips().find((x) => x.campaign === q.campaign && x.run === q.run && x.id === q.clip_id);
  if (cl) q = { ...q, file: cl.file, thumbnail: cl.thumbnail };  // edits replace the file
  const p = profileById()[q.profile_id];
  const due = q.status === "planned" ? dueLabel(q.scheduled_at) : null;
  const autoNote = q.status === "posting" ? `<div class="small">${dot("info", q.via === "tiktok" ? "Sending to the TikTok inbox…" : "Uploading through Upload-Post…", true)}</div>`
    : q.status === "inbox" ? `<div class="small">${dot("warn", `In the TikTok inbox of ${q.handle}`)} <span class="muted">· sent ${when(q.inbox_at)}. Open TikTok on that account, tap the notification, paste the caption, press Post.</span></div>`
    : q.status === "failed" ? `<div class="small" style="color:var(--destructive)">Auto-post failed: ${esc(q.error || "unknown error")}</div>`
    : q.status === "planned" && q.auto_hold && S.autopost && S.autopost.enabled ? `<div class="small warn-t">Not auto-posting: ${esc(q.auto_hold)}</div>`
    : q.note ? `<div class="small muted">${esc(q.note)}</div>` : "";
  const camp = campaignById()[q.campaign] || {};
  const timeCell = ["posting", "failed", "inbox"].includes(q.status) ? `<span class="small muted">was due ${when(q.scheduled_at)}</span>` : q.status === "planned"
    ? `<input type="datetime-local" data-q-time value="${localInput(q.scheduled_at)}" aria-label="Scheduled time">${dot(due.tone, due.text)}`
    : `<span class="small muted">${q.status === "posted" ? "Posted " + when(q.posted_at) : q.status === "story" ? "Story · " + when(q.posted_at) : "Skipped · was " + when(q.scheduled_at)}</span>`;
  const acts = q.status === "failed"
    ? `<button class="btn sm primary" data-q-retry>Try again</button><button class="btn sm" data-q-copy-ro>Copy caption</button>
       ${q.file ? `<a class="btn sm" href="${base}${encodeURIComponent(q.file)}" download>Download</a>` : ""}<span class="spacer" style="flex:1"></span><button class="btn sm ghost" data-q-story title="You posted it as a story instead: not tracked for views or earnings">Posted as story</button><button class="btn sm ghost" data-q-skip>Skip</button>`
    : q.status === "posting" ? ""
    : q.status === "inbox"
    ? `<button class="btn sm primary" data-q-copy-ro>Copy caption</button>
       ${q.file ? `<a class="btn sm" href="${base}${encodeURIComponent(q.file)}" download>Download</a>` : ""}
       <span class="spacer" style="flex:1"></span><button class="btn sm ghost" data-q-story title="You posted it as a story instead: not tracked for views or earnings">Posted as story</button><button class="btn sm ghost" data-q-retry>Send again</button><button class="btn sm ghost" data-q-skip>Skip</button>
     </div><div class="row qpost"><input data-q-url placeholder="Post link (optional; found automatically when TikTok shares it)" aria-label="Post link"><button class="btn sm primary" data-q-posted>I posted it</button>`
    : q.status === "planned"
    ? `${S.autopost && S.autopost.enabled ? `<button class="btn sm primary" data-q-send-now title="Post it now instead of at its time slot">Send now</button>` : ""}
       <button class="btn sm" data-q-copy>Copy caption</button>
       ${q.file ? `<a class="btn sm" href="${base}${encodeURIComponent(q.file)}" download>Download</a>` : ""}
       <a class="btn sm ghost" href="${esc(S.upload_links[q.platform] || "#")}" target="_blank" rel="noopener">Open ${esc(PLATFORMS[q.platform])} ↗</a>
       <span class="spacer" style="flex:1"></span>
       <button class="btn sm ghost" data-q-story title="You posted it as a story instead: not tracked for views or earnings">Posted as story</button>
       <button class="btn sm ghost" data-q-skip>Skip</button>
     </div><div class="row qpost"><input data-q-url placeholder="Post link after you upload (https://…)" aria-label="Post link"><button class="btn sm primary" data-q-posted>Mark posted</button>`
    : q.status === "posted"
      ? `${q.post_url ? `<a class="btn sm" href="${esc(q.post_url)}" target="_blank" rel="noopener">Open post ↗</a>` : ""}`
    : q.status === "story"
      ? `<span class="chip">Story</span><span class="small muted">Not tracked for views or earnings</span><span class="spacer" style="flex:1"></span><button class="btn sm ghost" data-q-unstory>Undo</button>`
      : `<button class="btn sm" data-q-restore>Put back in queue</button><button class="btn sm ghost no" data-q-remove>Remove</button>`;
  return `<article class="qitem ${due && due.tone === "warn" ? "late" : ""}" data-q="${esc(q.id)}">
    ${q.thumbnail ? `<img src="${base}${encodeURIComponent(q.thumbnail)}" alt="" loading="lazy">` : `<div class="noimg"></div>`}
    <div class="qbody">
      <div class="row qtop"><div style="flex:1;min-width:0"><b>${esc(PLATFORMS[q.platform])}</b> · <span class="mono">${esc(q.handle)}</span>${p && p.status === "paused" ? ` ${dot("warn", "paused")}` : ""}
        <div class="small muted">${esc(camp.name || q.campaign)} · ${Math.round(q.duration || 0)}s${q.aired_at ? " · aired " + when(q.aired_at) : ""}</div></div>
        <div class="qtime">${timeCell}</div></div>
      <div class="qhook">${esc(q.hook || q.clip_id)}</div>${autoNote}
      ${q.status === "planned" ? `<textarea data-q-caption aria-label="Caption for ${esc(q.handle)}">${esc(q.caption)}</textarea>` : `<div class="small muted qcap">${esc(q.caption)}</div>`}
      <div class="row qacts">${acts}</div>
    </div></article>`;
}

function profileForm(pr) {
  const v = pr || { platform: "tiktok", status: "active", niches: [], campaigns: [] };
  const opt = (pairs, cur) => pairs.map(([a, b]) => `<option value="${esc(a)}" ${String(cur ?? "") === String(a) ? "selected" : ""}>${esc(b)}</option>`).join("");
  const D = S.publishing;
  return `<form class="form" id="profile-form">${pr ? `<input type="hidden" name="id" value="${esc(pr.id)}">` : ""}
    <div class="row">
      <label class="f"><span>Platform</span><select name="platform">${opt(Object.entries(PLATFORMS), v.platform)}</select></label>
      <label class="f"><span>Handle</span><input name="handle" value="${esc(v.handle || "")}" placeholder="@alofoke.clips" required></label>
    </div>
    <div class="row">
      <label class="f"><span>Niches</span><input name="niches" list="niche-list" value="${esc((v.niches || []).join(", "))}" placeholder="reality, rd"><span class="hint">Comma separated. Matches a campaign's niche.</span></label>
      <label class="f"><span>Language</span><select name="language">${opt([["", "Any"], ["es", "Spanish"], ["en", "English"], ["pt", "Portuguese"]], v.language)}</select></label>
    </div>
    <div class="row">
      <label class="f"><span>Status</span><select name="status">${opt([["active", "Active"], ["warming", "Warming up (new account)"], ["paused", "Paused"]], v.status)}</select></label>
      <label class="f"><span>Posts per day</span><input name="daily_cap" type="number" min="0" max="50" value="${esc(v.daily_cap ?? "")}" placeholder="Default ${esc(D.daily_cap[v.platform] ?? 3)}"></label>
      <label class="f"><span>Gap (min)</span><input name="min_gap_minutes" type="number" min="0" max="1440" value="${esc(v.min_gap_minutes ?? "")}" placeholder="Default ${esc(D.min_gap_minutes)}"></label>
    </div>
    <div class="f"><span class="label-caps">Only for these campaigns (optional)</span><div class="row checks">${S.campaigns.map((c) => `<label class="chk"><input type="checkbox" name="campaigns" value="${esc(c.id)}" ${(v.campaigns || []).includes(c.id.toLowerCase().replace(/[^a-z0-9]+/g, "-")) ? "checked" : ""}> ${esc(c.name || c.id)}</label>`).join("")}</div>
      <span class="hint">Leave all unticked to let the niche decide. Tick to use this profile only for those campaigns.</span></div>
    <label class="f"><span>Extra hashtags for this profile</span><input name="extra_hashtags" value="${esc(v.extra_hashtags || "")}" placeholder="#rd #realityshow"><span class="hint">Added to every caption queued for this profile.</span></label>
    ${v.platform === "tiktok" ? tiktokConnect(pr) : ""}
    <div class="row">
      <label class="f"><span>Upload-Post profile (for auto-posting)</span><input name="upload_post_user" value="${esc(v.upload_post_user || "")}" placeholder="the profile name you created in Upload-Post, e.g. colmadoclips"></label>
      <label class="chk" style="flex:none;align-self:flex-end;margin-bottom:8px"><input type="checkbox" name="autopost" value="on" ${v.autopost === false ? "" : "checked"}> Auto-post to this account</label>
    </div>
    <label class="f"><span>Notes</span><input name="notes" value="${esc(v.notes || "")}" placeholder="Phone 2, linked to Content Rewards"></label>
    <div class="row" style="justify-content:space-between"><div class="row" style="flex:none">${pr ? `<button class="btn sm no" type="button" data-prof-del="${esc(pr.id)}">Delete</button>` : ""}</div>
      <div class="row" style="flex:none"><button class="btn" type="button" data-prof-cancel>Cancel</button><button class="btn primary" type="submit">${pr ? "Save profile" : "Add profile"}</button></div></div>
  </form>`;
}

function tiktokConnect(pr) {
  // free route: your own TikTok developer app sends drafts to this account's inbox
  const T = S.tiktok || { configured: false, accounts: {} };
  const acc = pr && T.accounts[pr.id];
  let inner;
  if (!T.configured) inner = `<span class="small muted">Free TikTok drafts need your TikTok app keys: see <b>Free TikTok drafts</b> below.</span>`;
  else if (!pr) inner = `<span class="small muted">Add the profile first, then connect its TikTok account.</span>`;
  else if (acc) inner = `<span class="small" style="flex:1">${dot("ok", `Connected${acc.name ? " as " + esc(acc.name) : ""}`)} <span class="muted">· drafts go to this account's TikTok inbox${acc.reconnect_by ? " · reconnect by " + esc(new Date(acc.reconnect_by).toLocaleDateString()) : ""}</span></span><button type="button" class="btn sm ghost" data-tt-disconnect="${esc(pr.id)}">Disconnect</button>`;
  else inner = `<span class="small" style="flex:1">Sign in to TikTok as <b>${esc(pr.handle)}</b> in this browser first, then connect. <span class="muted">Free: clips arrive as drafts you post from the app.</span></span><button type="button" class="btn sm primary" data-tt-connect="${esc(pr.id)}">Connect TikTok</button>`;
  return `<div class="f"><span class="label-caps">TikTok account (free drafts)</span><div class="row">${inner}</div></div>`;
}

function alertsSettings() {
  const A = S.alerts || { enabled: false, topic: "", sent: [], open: [] };
  const topic = A.topic || A.suggested_topic || "";
  const sent = (A.sent || []).slice(0, 5).map((x) => `<li class="small">${x.ok ? dot("ok", "") : dot("crit", "")} <b>${esc(x.title)}</b> <span class="muted">· ${esc(when(x.at))}${x.ok ? "" : " · not delivered: " + esc(x.error || "")}</span></li>`).join("");
  const open = (A.open || []).map((x) => `<li class="small">${dot("warn", "")} ${esc(x.title)} <span class="muted">· since ${esc(when(x.since))}</span></li>`).join("");
  return `<form class="form" id="alerts-form">
    <p class="small" style="margin:0">Get a push on your phone when something needs you: a live recording stops for 10+ minutes (and again when it's back), a clip job fails, a post fails or auto-posting switches itself off, a TikTok draft lands in your inbox, YouTube cookies expire, the disk is almost full.</p>
    <ol class="small steps" style="margin:0">
      <li>Install <b>ntfy</b> on your phone (free, no account): <a href="https://apps.apple.com/app/ntfy/id1625396347" target="_blank" rel="noopener">iPhone</a> · <a href="https://play.google.com/store/apps/details?id=io.heckel.ntfy" target="_blank" rel="noopener">Android</a>.</li>
      <li>In ntfy tap <b>+</b>, and subscribe to the topic below (keep the server as ntfy.sh). Allow notifications.</li>
      <li>Tick <b>Send alerts</b>, save, then <b>Send test alert</b>.</li>
    </ol>
    <div class="row">
      <label class="f"><span>Topic (your private channel name: keep it secret)</span><input name="topic" class="mono" value="${esc(topic)}" minlength="8" maxlength="64" pattern="[A-Za-z0-9_\-]+" required></label>
      <label class="chk" style="flex:none;align-self:flex-end;margin-bottom:8px"><input type="checkbox" name="enabled" ${A.enabled ? "checked" : ""}> Send alerts</label>
    </div>
    <div class="row" style="justify-content:space-between"><span class="small">${A.ready ? dot("ok", "Alerts on") : dot("warn", "Alerts off")}</span>
      <div class="row" style="flex:none"><button type="button" class="btn" id="alerts-test" ${A.topic ? "" : "disabled"}>Send test alert</button><button class="btn primary" type="submit">Save</button></div></div>
    ${open ? `<div class="f"><span class="label-caps">Open problems</span><ul style="margin:4px 0 0;padding-left:0;list-style:none">${open}</ul></div>` : ""}
    ${sent ? `<div class="f"><span class="label-caps">Recent alerts</span><ul style="margin:4px 0 0;padding-left:0;list-style:none">${sent}</ul></div>` : ""}
  </form>`;
}

function tiktokSettings() {
  const T = S.tiktok || { configured: false, accounts: {} };
  const n = Object.keys(T.accounts || {}).length;
  return `<div class="form">
    <p class="small" style="margin:0">Free, no paid plan: your own TikTok developer app sends each clip to the account's TikTok inbox at its scheduled time. You get a notification, paste the caption and press Post (about 20 seconds). TikTok allows 5 drafts waiting per account at a time.</p>
    <div class="row"><span class="small" style="flex:1">${T.configured ? dot("ok", "TikTok app keys saved") : dot("warn", "No TikTok app keys yet")} <span class="muted">· ${plural(n, "account", "accounts")} connected</span></span></div>
    ${T.configured ? `<p class="hint" style="margin:0">Connect each TikTok profile: <b>Edit</b> it above, then <b>Connect TikTok</b>. Sign in to the right TikTok account in this browser first.</p>` : `<ol class="small steps" style="margin:0;padding-left:18px;line-height:1.6">
      <li>Go to <a href="https://developers.tiktok.com/apps" target="_blank" rel="noopener">developers.tiktok.com</a>, sign in and <b>Connect an app</b> (any name, e.g. Colmado Clipper).</li>
      <li>Open <b>Sandbox</b> and create one. Add products <b>Login Kit</b> and <b>Content Posting API</b> (leave Direct Post off).</li>
      <li>In Login Kit, tick <b>Desktop</b> and add both redirect URIs: <span class="mono">http://127.0.0.1:8770/tiktok/callback/</span> and <span class="mono">http://localhost:8770/tiktok/callback/</span></li>
      <li>Check scopes <span class="mono">user.info.basic</span> and <span class="mono">video.upload</span> are listed.</li>
      <li>Under <b>Target users</b>, add both of your TikTok accounts.</li>
      <li>Copy the sandbox <b>Client key</b> and <b>Client secret</b>, then run <span class="mono">.\\clip.cmd -SetKey -Provider tiktok</span>.</li>
    </ol>`}
  </div>`;
}

function autopostSettings() {
  const a = S.autopost || {};
  const t = ui.apTest;
  return `<form class="form" id="autopost-form">
    <p class="small" style="margin:0"><b>Instagram, Facebook, YouTube and X</b> go through <a href="https://www.upload-post.com" target="_blank" rel="noopener">Upload-Post</a> (free plan: 10 uploads a month in total; TikTok there needs the Basic plan). In Upload-Post, create one profile per brand (for example <b>colmadoclips</b> and your English page) and connect its accounts there. Then type that profile name on each of your posting profiles above.</p>
    <div class="row">
      <span class="small" style="flex:1">${a.key ? dot("ok", "API key saved") : dot("warn", "No API key yet")} <span class="muted">· ${plural(a.linked_profiles || 0, "profile", "profiles")} linked</span></span>
      <button type="button" class="btn sm" id="autopost-test" ${a.key ? "" : "disabled"}>Test connection</button>
    </div>
    ${!a.key ? `<p class="hint" style="margin:0">Get the key at upload-post.com → API keys, then run <span class="mono">.\\clip.cmd -SetKey -Provider uploadpost</span>. The free plan has no TikTok; TikTok needs the Basic plan.</p>` : ""}
    ${t ? (t.error ? `<p class="small" style="color:var(--destructive);margin:0">${esc(t.error)}</p>` : `<div class="small">${dot("ok", `Connected${t.plan ? " · plan " + esc(t.plan) : ""}`)}<div class="muted" style="margin-top:4px">${t.profiles.length ? t.profiles.map((p) => `<b>${esc(p.name)}</b>${p.platforms.length ? " (" + esc(p.platforms.join(", ")) + ")" : ""}`).join(" · ") : "No Upload-Post profiles yet: create one and connect your accounts."}</div></div>`) : ""}
    <div class="row">
      <label class="f"><span>TikTok through Upload-Post (paid plan)</span><select name="tiktok_mode"><option value="direct" ${a.tiktok_mode !== "drafts" ? "selected" : ""}>Post publicly right away</option><option value="drafts" ${a.tiktok_mode === "drafts" ? "selected" : ""}>Send to TikTok drafts (you press Post in the app)</option></select></label>
    </div>
    <label class="f"><span>Posting rights check</span><select name="rights_check">${[["confirmed", "Only projects with rights confirmed"], ["tolerated", "Confirmed and tolerated projects"], ["off", "Off: auto-post every project"]].map(([v, l]) => `<option value="${v}" ${(a.rights_check || "confirmed") === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="hint">With it off, nothing checks whether a campaign allows clipping; that's on you. TikTok drafts still wait for you to press Post.</span></label>
    <div class="row" style="justify-content:space-between"><span class="hint">Switch auto-posting on or off on <a href="#/review">Review &amp; post</a>.</span><button class="btn primary" type="submit">Save</button></div>
  </form>`;
}

function pageSettings() {
  const P = S.profiles || [], D = S.publishing, R = S.publishing_defaults, stats = S.profile_stats || {};
  const allNiches = [...new Set([...NICHES, ...P.flatMap((p) => p.niches || []), ...S.campaigns.map((c) => c.niche).filter(Boolean)])];
  const datalist = `<datalist id="niche-list">${allNiches.map((n) => `<option value="${esc(n)}">`).join("")}</datalist>`;
  const nowD = new Date();
  const groups = Object.keys(PLATFORMS).map((pl) => {
    const list = P.filter((p) => p.platform === pl);
    if (!list.length) return "";
    return `<tr class="grp"><td colspan="8">${esc(PLATFORMS[pl])} <span class="muted small">· ${list.length}</span></td></tr>` + list.map((p) => {
      const st = stats[p.id] || {};
      let status = { active: dot("ok", "Active"), paused: dot("idle", "Paused"), warming: "" }[p.status];
      if (p.status === "warming") {
        const day = Math.floor((nowD - new Date(p.started_at)) / 864e5) + 1;
        status = day > D.warmup_days ? dot("ok", "Active (warm-up done)") : dot("warn", `Warming · day ${day} of ${D.warmup_days}`);
      }
      const cap = p.daily_cap ?? (p.status === "warming" ? D.warmup_daily_cap : D.daily_cap[pl]);
      const rt = autoRoute(p);
      return `<tr><td class="mono">${esc(p.handle)}${rt ? `<div class="small muted">${p.autopost === false ? "auto-post off" : rt === "tiktok" ? "auto · TikTok drafts" : "auto · " + esc(p.upload_post_user)}</div>` : ""}</td><td class="small">${(p.niches || []).map((n) => `<span class="chip">${esc(n)}</span>`).join(" ") || "—"}${(p.campaigns || []).length ? `<div class="small muted">only: ${esc(p.campaigns.join(", "))}</div>` : ""}</td>
        <td class="mono small">${esc((p.language || "any").toUpperCase())}</td><td>${status}</td>
        <td class="mono r">${esc(cap)}${p.daily_cap == null ? '<span class="muted">*</span>' : ""}</td><td class="mono r">${esc(p.min_gap_minutes ?? D.min_gap_minutes)}${p.min_gap_minutes == null ? '<span class="muted">*</span>' : ""}</td>
        <td class="mono r">${st.posts || 0}${st.avg_views != null ? ` <span class="muted">· ${num(st.avg_views)} avg</span>` : ""}</td>
        <td class="r"><button class="btn sm" data-prof-edit="${esc(p.id)}">Edit</button></td></tr>`;
    }).join("");
  }).join("");
  const editing = ui.editProfile === "new" ? null : P.find((p) => p.id === ui.editProfile);
  const formPanel = ui.editProfile ? panel(editing ? `Edit ${esc(editing.handle)}` : "Add a profile", profileForm(editing)) : "";
  const profiles = panel(`Posting profiles <span class="chip">${P.length}</span>`,
    (P.length ? `<div class="table-wrap"><table><thead><tr><th>Handle</th><th>Niches</th><th>Lang</th><th>Status</th><th class="r">Posts/day</th><th class="r">Gap min</th><th class="r">Posts</th><th></th></tr></thead><tbody>${groups}</tbody></table></div>
      <p class="hint" style="margin:10px 0 0">* uses the default below. Add as many profiles per platform as you run, one per niche or audience.</p>`
      : empty("No profiles yet", "Add each account you post from: platform, handle, niche and language. Several per platform is fine.")),
    `<button class="btn sm primary" data-prof-edit="new">Add profile</button>`);

  const targeting = S.campaigns.map((c) => {
    const pls = c.platforms && c.platforms.length ? c.platforms : Object.keys(PLATFORMS);
    const match = P.filter((p) => pls.includes(p.platform) && (!c.niche || !(p.niches || []).length || p.niches.includes(c.niche))).length;
    return `<form class="target" data-target="${esc(c.id)}"><div class="tname"><b>${esc(c.name || c.id)}</b><div class="small muted">${pls.map((x) => esc(PLATFORMS[x] || x)).join(", ")}${c.language ? " · " + esc(c.language.toUpperCase()) : ""}</div>
        <div class="small ${match ? "muted" : "warn-t"}">${match} matching profiles</div></div>
      <label class="f"><span>Niche</span><input name="niche" list="niche-list" value="${esc(c.niche || "")}" placeholder="e.g. reality"></label>
      <div class="f"><span class="label-caps">Rate per 1K views by platform (optional)</span><div class="row">${pls.map((x) => `<input name="cpm_${esc(x)}" inputmode="decimal" value="${esc((c.platform_cpm || {})[x] ?? "")}" placeholder="${esc(PLATFORMS[x])} · ${money(c.cpm_usd || 0)}" aria-label="${esc(PLATFORMS[x])} rate">`).join("")}</div></div>
      <button class="btn sm" type="submit">Save</button></form>`;
  }).join("");

  const rec = (k, unit = "") => `<span class="hint">Recommended: ${esc(R[k])}${unit}</span>`;
  const hours = Array.from({ length: 25 }, (_, h) => [h, h === 0 ? "12 am" : h === 24 ? "Midnight" : h < 12 ? `${h} am` : h === 12 ? "12 pm" : `${h - 12} pm`]);
  const hsel = (name, cur, from, to) => `<select name="${name}">${hours.slice(from, to).map(([v, l]) => `<option value="${v}" ${+cur === v ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const defaults = `<form class="form" id="settings-form">
    <div class="row">
      <label class="f"><span>Time zone</span><input name="timezone" value="${esc(D.timezone)}"><span class="hint">Used for posting hours and daily caps. Recommended: ${esc(R.timezone)}</span></label>
      <label class="f"><span>First post</span>${hsel("posting_start_hour", D.posting_start_hour, 0, 24)}<span class="hint">Recommended: 8 am</span></label>
      <label class="f"><span>Last post before</span>${hsel("posting_end_hour", D.posting_end_hour, 1, 25)}<span class="hint">Recommended: midnight</span></label>
    </div>
    <div class="f"><span class="label-caps">Posts per day, per profile</span><div class="caps">${Object.entries(PLATFORMS).map(([k, l]) => `<label class="f"><span>${esc(l)}</span><input name="cap_${k}" type="number" min="0" max="50" value="${esc(D.daily_cap[k])}"><span class="hint">Rec. ${esc(R.daily_cap[k])}</span></label>`).join("")}</div>
      <span class="hint">Steady beats bursts. More than this per account tends to lower reach per post.</span></div>
    <div class="row">
      <label class="f"><span>Gap between posts (min)</span><input name="min_gap_minutes" type="number" min="0" max="1440" value="${esc(D.min_gap_minutes)}">${rec("min_gap_minutes", " min")}</label>
      <label class="f"><span>Warm-up days</span><input name="warmup_days" type="number" min="0" max="90" value="${esc(D.warmup_days)}">${rec("warmup_days")}</label>
      <label class="f"><span>Warm-up posts per day</span><input name="warmup_daily_cap" type="number" min="1" max="20" value="${esc(D.warmup_daily_cap)}">${rec("warmup_daily_cap")}</label>
    </div>
    <div class="row">
      <label class="f"><span>Live clips fresh for (hours)</span><input name="fresh_hours" type="number" min="1" max="168" value="${esc(D.fresh_hours)}">${rec("fresh_hours", " h")}</label>
      <label class="f"><span>TikTok Rewards minimum (s)</span><input name="tiktok_rewards_min_seconds" type="number" min="0" max="600" value="${esc(D.tiktok_rewards_min_seconds)}">${rec("tiktok_rewards_min_seconds", " s")}</label>
      <label class="f"><span>Posts before a profile's own stats count</span><input name="min_posts_for_stats" type="number" min="1" max="50" value="${esc(D.min_posts_for_stats)}">${rec("min_posts_for_stats")}</label>
    </div>
    <div class="f"><span class="label-caps">Housekeeping</span><div class="row">
      <label class="f"><span>Delete rejected clips after (days)</span><input name="delete_rejected_days" type="number" min="0" max="365" value="${esc(D.delete_rejected_days)}">${rec("delete_rejected_days")}</label>
      <label class="f"><span>Delete never-posted clips after (days)</span><input name="delete_unposted_days" type="number" min="0" max="365" value="${esc(D.delete_unposted_days)}">${rec("delete_unposted_days")}</label></div>
      <span class="hint">0 keeps them forever. Posted clips and clips with a planned post are never deleted.</span></div>
    <label class="chk"><input type="checkbox" name="track_views" ${D.track_views ? "checked" : ""}> Read each post's public view count once a day <span class="hint">(recommended: on)</span></label>
    <label class="chk"><input type="checkbox" name="queue_on_approve" ${D.queue_on_approve !== false ? "checked" : ""}> Approving a clip adds it to the queue <span class="hint">(for its recommended profiles, at their next free slot. Live moments that would post more than ${esc(2 * D.fresh_hours)} h after airing aren't queued.)</span></label>
    <label class="chk"><input type="checkbox" name="one_profile_per_platform" ${D.one_profile_per_platform ? "checked" : ""}> Only one profile per platform for each clip <span class="hint">(recommended: on. The same video on two TikTok accounts gets flagged as duplicate content.)</span></label>
    <div class="row" style="justify-content:space-between"><span class="hint">Saved to <span class="mono">data\\settings.json</span>.</span>
      <div class="row" style="flex:none"><button class="btn" type="button" id="settings-reset">Reset to recommended</button><button class="btn primary" type="submit">Save defaults</button></div></div>
  </form>`;

  const how = `<ol class="how">
    <li><b>Campaign rules first.</b> Platforms the campaign doesn't allow are never offered (Alofoke: no YouTube).</li>
    <li><b>Niche and language.</b> Profiles tagged with the campaign's niche and the clip's language rank first. Others show as alternatives with a warning.</li>
    <li><b>Expected value.</b> The profile's average views (after ${esc(D.min_posts_for_stats)} posts with views) times the campaign's rate for that platform.</li>
    <li><b>Cadence.</b> Next free slot inside posting hours, under the daily cap and at least the gap after that profile's last post. New accounts warm up gently.</li>
    <li><b>One per platform.</b> A clip goes to at most one TikTok, one Instagram, and so on. Use a different clip for your other profiles.</li>
    <li><b>Freshness.</b> Live moments are flagged once they're older than ${esc(D.fresh_hours)} h.</li></ol>`;

  return header("Console · Settings", "Settings") + datalist + formPanel + profiles +
    panel("Campaign targeting", targeting ? `<div class="targets">${targeting}</div>` : empty("No campaigns yet", `<a href="#/campaigns">Add one →</a>`)) +
    panel("Phone alerts", alertsSettings()) +
    panel("Free TikTok drafts", tiktokSettings()) +
    panel("Auto-posting", autopostSettings()) +
    `<div class="two">${panel("Posting defaults", defaults)}${panel("How recommendations work", how)}</div>`;
}

const RIGHTS = { confirmed: "Confirmed: I have permission or joined its campaign", tolerated: "Tolerated: allowed by a public policy, not guaranteed", unconfirmed: "Not confirmed yet" };
const kindLabel = (c) => (c.kind === "content" ? "My content" : "Campaign");

function campaignForm(c) {
  const isNew = !c;
  const CT = S.content_types || {};
  const preset = CT[(c && c.content_type) || ""] || null;
  const v = c || { kind: ui.newKind || "campaign", platforms: ["tiktok", "instagram_reels", "youtube_shorts"], min_seconds: 18, max_seconds: 60, layout: "fit", fee_pct: 10, cpm_usd: "" };
  const opt = (pairs, cur) => pairs.map(([a, b]) => `<option value="${esc(a)}" ${String(cur ?? "") === String(a) ? "selected" : ""}>${esc(b)}</option>`).join("");
  const list = (x) => (Array.isArray(x) ? x.join(" ") : x || "");
  const allNiches = [...new Set([...NICHES, ...(S.profiles || []).flatMap((p) => p.niches || []), ...S.campaigns.map((x) => x.niche).filter(Boolean)])];
  return `<form class="form campform ${v.kind === "content" ? "own" : ""}" id="campaign-form" data-preset="${esc((c && c.content_type) || "")}">
    ${c ? `<input type="hidden" name="original_id" value="${esc(c.id)}">` : ""}
    <datalist id="niche-list2">${allNiches.map((n) => `<option value="${esc(n)}">`).join("")}</datalist>
    <div class="seg" role="radiogroup" aria-label="Kind">
      <label class="segopt"><input type="radio" name="kind" value="campaign" ${v.kind !== "content" ? "checked" : ""}> Paid clipping campaign</label>
      <label class="segopt"><input type="radio" name="kind" value="content" ${v.kind === "content" ? "checked" : ""}> My own content (no campaign)</label>
    </div>
    ${isNew ? `<div class="quick"><label class="f"><span>Start from a link — the AI fills in the rest</span>
      <div class="row"><input name="quick_link" placeholder="A YouTube, Twitch or TikTok link to the show, an episode or the channel"><button type="button" class="btn primary" id="camp-quick" style="flex:none" ${S.director ? "" : "disabled title='Needs an Anthropic API key'"}>Fill in with AI</button></div>
      <span class="hint">It looks the show up and fills the name, creator, content type, niche, language, clip length, layout, hashtags and what to look for. You review it, then Create.</span></label></div>` : ""}
    <p class="hint own-only">For clipping a show or creator onto your own pages. Nothing to log for payouts beyond each platform's own program. Make sure you're allowed to repost the source.</p>

    <fieldset><legend>Basics</legend>
      <div class="row">
        <label class="f"><span>Name</span><input name="name" value="${esc(v.name || "")}" placeholder="${v.kind === "content" ? "Pop the Balloon clips" : "Campaign name"}" required></label>
        <label class="f"><span>Content type</span><select name="content_type"><option value="">Choose…</option>${Object.entries(CT).map(([k, x]) => `<option value="${esc(k)}" ${v.content_type === k ? "selected" : ""}>${esc(x.label)}</option>`).join("")}</select>
          <span class="hint">Tells the AI what a great clip looks like and fills in good defaults below.</span></label>
      </div>
      <div class="row">
        <label class="f"><span>Niche</span><input name="niche" list="niche-list2" value="${esc(v.niche || "")}" placeholder="dating"><span class="hint">Matches your posting profiles.</span></label>
        <label class="f"><span>Language</span><select name="language">${opt([["", "Detect automatically"], ["en", "English"], ["es", "Spanish"], ["pt", "Portuguese"], ["fr", "French"]], v.language)}</select></label>
        <label class="f"><span>Creator / show handle</span><input name="creator" value="${esc(v.creator || "")}" placeholder="@showhost"></label>
      </div>
    </fieldset>

    <fieldset class="paid-only"><legend>Campaign &amp; pay</legend>
      <div class="row">
        <label class="f"><span>Marketplace</span><input name="marketplace" list="mkts" value="${esc(v.marketplace || "")}" placeholder="Content Rewards"><datalist id="mkts"><option value="Content Rewards"><option value="Whop"><option value="Vyro"><option value="Direct deal"></datalist></label>
        <label class="f"><span>Campaign page</span><input name="campaign_url" value="${esc(v.campaign_url || "")}" placeholder="https://…"></label>
      </div>
      <div class="row">
        <label class="f"><span>Pays per 1,000 views ($)</span><input name="cpm_usd" inputmode="decimal" value="${esc(v.cpm_usd ?? "")}" placeholder="1.00"></label>
        <label class="f"><span>Marketplace fee (%)</span><input name="fee_pct" inputmode="decimal" value="${esc(v.fee_pct ?? 10)}"></label>
        <label class="f"><span>Max payout per clip ($)</span><input name="max_payout_per_clip_usd" inputmode="decimal" value="${esc(v.max_payout_per_clip_usd ?? "")}" placeholder="No cap"></label>
      </div>
    </fieldset>

    <fieldset><legend>Where it can be posted</legend>
      <div class="row checks">${Object.entries(PLATFORMS).map(([k, l]) => `<label class="chk"><input type="checkbox" name="platforms" value="${k}" ${(v.platforms || []).includes(k) ? "checked" : ""}> ${esc(l)}</label>`).join("")}</div>
      <span class="hint">Only tick what you're allowed to post to. Unticked platforms are blocked everywhere in the app.</span>
      <div class="row">
        <label class="f"><span>Posting rights</span><select name="rights">${opt(Object.entries(RIGHTS), v.rights || "unconfirmed")}</select></label>
        <label class="f" style="flex:2"><span>Where the permission comes from</span><input name="rights_note" value="${esc(v.rights_note || "")}" placeholder="Campaign link, public statement, or what's still to check"></label>
      </div>
      <span class="hint">Until this is confirmed, clips show a reminder before you queue them. Posting other people's footage without permission risks takedowns and strikes on your pages.</span>
    </fieldset>

    <fieldset><legend>Clips</legend>
      <div class="row">
        <label class="f"><span>Shortest (seconds)</span><input name="min_seconds" type="number" min="5" max="600" value="${esc(v.min_seconds ?? 18)}"></label>
        <label class="f"><span>Longest (seconds)</span><input name="max_seconds" type="number" min="10" max="600" value="${esc(v.max_seconds ?? 60)}"></label>
        <label class="f"><span>Default layout</span><select name="layout">${opt(LAYOUTS, v.layout)}</select></label>
        <label class="f"><span>Branding</span><select name="template_id">${templateOptions(v.template_id, "Brand kit default")}</select></label>
      </div>
      <span class="hint">TikTok's Creator Rewards only pays for videos over 1 minute, so use 61 s or more if that's your goal.</span>
    </fieldset>

    <fieldset><legend>Captions</legend>
      <div class="row">
        <label class="f paid-only"><span>Must mention</span><input name="required_mentions" value="${esc(list(v.required_mentions))}" placeholder="@creator"></label>
        <label class="f paid-only"><span>Must use hashtags</span><input name="required_hashtags" value="${esc(list(v.required_hashtags))}" placeholder="#ad"></label>
        <label class="f"><span>Hashtags to add</span><input name="extra_hashtags" value="${esc(list(v.extra_hashtags))}" placeholder="#poptheballoon #dating #fyp"></label>
      </div>
      <label class="chk"><input type="checkbox" name="allow_profanity" ${v.allow_profanity ? "checked" : ""}> Allow swear words in titles, captions and post text</label>
      <span class="hint">Off (recommended): they're shown as SH*T, B*TCH so TikTok's text checks and advertisers see clean text. The audio is never changed.</span>
    </fieldset>

    <fieldset><legend>AI director</legend>
      <div class="row" style="justify-content:space-between;align-items:flex-start">
        <p class="hint" style="margin:0;flex:1">The AI researches the show itself: its format, host and cast names, the moments fans share, the words said right before them and the hashtags clip pages use. It does this automatically before the first job, or press the button to do it now (a few web searches, about 5¢).</p>
        <button type="button" class="btn" id="camp-research" ${S.director ? "" : "disabled title='Needs an Anthropic API key'"}>${v.ai_profile ? "Research again" : "Research with AI"}</button></div>
      <input type="hidden" name="ai_profile" value="${esc(v.ai_profile ? JSON.stringify(v.ai_profile) : "")}">
      <div id="ai-profile">${aiProfileCard(v.ai_profile)}</div>
      <details class="own" ${v.clip_guidance || (v.keywords || []).length || v.transcribe_prompt ? "open" : ""}><summary>Your own additions (optional)</summary>
        <div class="form" style="margin-top:10px">
          <label class="f"><span>Extra instructions (these win over the AI's)</span><textarea name="clip_guidance" rows="3" placeholder="e.g. Only rejections, skip the dance intros">${esc(v.clip_guidance || "")}</textarea></label>
          <label class="f"><span>Extra words that signal a good moment</span><input name="keywords" value="${esc((v.keywords || []).join(", "))}" placeholder="comma separated"></label>
          <label class="f"><span>Extra names and slang for transcription</span><input name="transcribe_prompt" value="${esc(v.transcribe_prompt || "")}" placeholder="comma separated"></label>
        </div></details>
      <label class="f"><span>${v.kind === "content" ? "Notes and rules" : "Campaign brief and rules"}</span><textarea name="rules" rows="3" placeholder="Banned content, watermark and disclosure rules, anything that gets clips rejected.">${esc(v.rules || "")}</textarea></label>
    </fieldset>

    <fieldset><legend>Sources</legend>
      <label class="f"><span>Source links (one per line)</span><textarea name="source_links" rows="2" placeholder="https://www.youtube.com/watch?v=…">${esc((v.source_links || []).join("\n"))}</textarea></label>
      <label class="f"><span>Live stream link (optional)</span><input name="live_url" value="${esc(v.live_url || "")}" placeholder="https://www.youtube.com/@channel/live"></label>
    </fieldset>

    <div class="row" style="justify-content:space-between">
      <div class="row" style="flex:none">${c ? `<button class="btn sm no" type="button" data-camp-delete="${esc(c.id)}">Delete</button>` : ""}<span class="hint" id="campform-msg"></span></div>
      <div class="row" style="flex:none"><button class="btn" type="button" data-camp-cancel>Cancel</button><button class="btn primary" type="submit">${isNew ? "Create" : "Save changes"}</button></div>
    </div>
  </form>`;
}

function templateOptions(cur, defaultLabel) {
  const B = S.brand || { templates: [] }, def = B.templates.find((t) => t.id === B.default);
  return [["", `${defaultLabel}${def ? " (" + def.name + ")" : " (none yet)"}`], ["none", "No branding"], ...B.templates.map((t) => [t.id, t.name])]
    .map(([a, b]) => `<option value="${esc(a)}" ${String(cur ?? "") === a ? "selected" : ""}>${esc(b)}</option>`).join("");
}

function aiProfileCard(p) {
  if (!p) return `<div class="aiprof empty-ai small muted">${S.director ? "Not researched yet. It happens automatically before the first job, or press Research with AI." : "Add an Anthropic API key (<span class='mono'>.\\clip.cmd -SetKey</span>) and the AI will research each project itself."}</div>`;
  const CT = S.content_types || {};
  return `<div class="aiprof">
    <div class="small muted">${esc((CT[p.content_type] || {}).label || "")}${p.language ? " · " + esc(p.language.toUpperCase()) : ""}${p.niche ? " · niche " + esc(p.niche) : ""}</div>
    ${p.summary ? `<p style="margin:4px 0 8px">${esc(p.summary)}</p>` : ""}
    ${p.guidance ? `<div class="label-caps">What it looks for</div><p class="small" style="margin:2px 0 8px">${esc(p.guidance)}</p>` : ""}
    ${(p.keywords || []).length ? `<div class="label-caps">Signal words</div><div class="chips" style="margin:4px 0 8px">${p.keywords.slice(0, 24).map((k) => `<span class="chip">${esc(k)}</span>`).join(" ")}</div>` : ""}
    ${p.names ? `<div class="label-caps">Names for transcription</div><p class="small" style="margin:2px 0 8px">${esc(p.names)}</p>` : ""}
    ${(p.hashtags || []).length ? `<div class="label-caps">Hashtags clip pages use</div><div class="row" style="margin:4px 0 8px"><span class="small" style="flex:1">${esc(p.hashtags.join(" "))}</span><button type="button" class="btn sm" data-ai-tags style="flex:none">Add to captions</button></div>` : ""}
    ${p.cautions ? `<p class="small warn-t" style="margin:0 0 8px">${esc(p.cautions)}</p>` : ""}
    <div class="small muted">Researched ${when(p.at)}${p.auto ? " automatically" : ""} · ${p.searches || 0} web searches · ${esc(p.model || "")}</div></div>`;
}

/* ---------- Brand kit */
const WM_POS = { "top-left": "Top left (recommended)", "top-right": "Top right", "top-center": "Top centre", "middle-left": "Middle left", "bottom-left": "Bottom left" };
const POS_XY = { "top-left": [48, 210, "l"], "top-right": [1032, 210, "r"], "top-center": [540, 210, "c"], "middle-left": [48, 860, "l"], "bottom-left": [48, 1380, "l"] };
const HL = { yellow: "#ffe500", green: "#70e060", cyan: "#40e0f0", pink: "#ff69b4", orange: "#ff8c00", white: "#ffffff" };
const HOOKS = { light: ["#111", "#fff"], dark: ["#fff", "#111"], yellow: ["#111", "#ffe500"] };

function brandPreview(t) {
  const sc = 0.2, B = S.brand || { assets: [] };
  const asset = (id) => B.assets.find((a) => a.id === id);
  const wm = t.watermark || {}, [x, y, al] = POS_XY[wm.position] || POS_XY["top-left"];
  let mark = "";
  if (wm.type === "image" && asset(wm.asset_id)) {
    const w = 1080 * (wm.size_pct || 16) / 100 * sc;
    const left = al === "r" ? 1080 * sc - w - 48 * sc : al === "c" ? (1080 * sc - w) / 2 : x * sc;
    mark = `<img src="/brand/${esc(asset(wm.asset_id).file)}" alt="" style="position:absolute;left:${left}px;top:${y * sc}px;width:${w}px;opacity:${wm.opacity}">`;
  } else if (wm.type === "text" && wm.text) {
    const fs = (28 + (wm.size_pct || 16) * 1.6) * sc;
    const pos = al === "r" ? `right:${48 * sc}px` : al === "c" ? "left:0;right:0;text-align:center" : `left:${x * sc}px`;
    mark = `<div style="position:absolute;${pos};top:${y * sc}px;font:700 ${fs}px var(--sans);color:#fff;opacity:${wm.opacity};text-shadow:0 0 2px #000">${esc(wm.text)}</div>`;
  }
  const [hf, hb] = HOOKS[t.hook_style] || HOOKS.light;
  const et = t.end_text || {}, ou = t.outro || {};
  const frame = `<div class="pv">
      <div class="pv-video"></div>
      <div class="pv-hook" style="color:${hf};background:${hb}">YOUR TITLE HERE</div>
      <div class="pv-cap">THE <span style="color:${HL[t.highlight] || HL.yellow}">WORD</span> NOW</div>
      ${et.enabled && et.text ? `<div class="pv-end">${esc(et.text.toUpperCase())}<small>last ${esc(et.seconds)} s</small></div>` : ""}
      ${mark}
      <div class="pv-ui pv-ui-r" title="TikTok / Reels buttons">♥<br>💬<br>↗</div><div class="pv-ui pv-ui-b">@handle · caption · sound</div>
    </div>`;
  const outro = ou.enabled ? `<div class="pv" style="background:${esc(ou.background || "#000")}">
      ${ou.asset_id && asset(ou.asset_id) ? `<img src="/brand/${esc(asset(ou.asset_id).file)}" alt="" style="position:absolute;inset:0;margin:auto;max-width:100%;max-height:60%">` : ""}
      ${ou.text ? `<div class="pv-out" style="top:${ou.asset_id ? 70 : 45}%">${esc(ou.text.toUpperCase())}</div>` : ""}
      <div class="pv-tag">outro · ${esc(ou.seconds)} s</div></div>` : "";
  return `<div class="row" style="align-items:flex-start;gap:14px">${frame}${outro}</div>
    <p class="hint" style="margin:10px 0 0">Shaded areas are covered by the TikTok / Reels buttons and caption. Keep the watermark out of them.</p>`;
}

function brandFormValues(f) {
  const v = (n) => (f.elements[n] ? f.elements[n].value : "");
  const c = (n) => !!(f.elements[n] && f.elements[n].checked);
  return { id: v("id"), name: v("name"), make_default: c("make_default"),
    watermark: { type: v("wm_type"), asset_id: v("wm_asset"), text: v("wm_text"), position: v("wm_position"), size_pct: +v("wm_size"), opacity: +v("wm_opacity") },
    end_text: { enabled: c("et_enabled"), text: v("et_text"), seconds: +v("et_seconds") },
    outro: { enabled: c("ou_enabled"), seconds: +v("ou_seconds"), asset_id: v("ou_asset"), text: v("ou_text"), background: v("ou_bg") },
    highlight: v("highlight"), hook_style: v("hook_style"), language: v("language") };
}
function brandPreviewFromForm() {
  const f = $("#brand-form");
  if (!f) return;
  ui.brandDraft = brandFormValues(f);
  $("#brand-preview").innerHTML = brandPreview(ui.brandDraft);
  f.querySelectorAll("[data-show]").forEach((el) => { el.hidden = !el.dataset.show.split(" ").some((cond) => {
    const [n, val] = cond.split("="); const e = f.elements[n]; return e && (e.type === "checkbox" ? String(e.checked) === val : e.value === val); }); });
  const sz = f.elements.wm_size, op = f.elements.wm_opacity;
  if (sz) $("#wm-size-v").textContent = sz.value + "%";
  if (op) $("#wm-op-v").textContent = Math.round(op.value * 100) + "%";
}

function brandForm(t) {
  const B = S.brand, imgs = B.assets;
  const opt = (pairs, cur) => pairs.map(([a, b]) => `<option value="${esc(a)}" ${String(cur ?? "") === String(a) ? "selected" : ""}>${esc(b)}</option>`).join("");
  const imgOpts = (cur, blank) => opt([["", blank], ...imgs.map((a) => [a.id, a.name])], cur);
  const handle = ((S.profiles || [])[0] || {}).handle || "@yourhandle";
  const rec = S.brand_recommended;
  const v = ui.brandDraft || t || JSON.parse(JSON.stringify(rec).replaceAll("@yourhandle", handle).replace('"Recommended"', `"${handle.replace("@", "")} brand"`));
  return `<form class="form" id="brand-form">${t ? `<input type="hidden" name="id" value="${esc(t.id)}">` : ""}
    <label class="f"><span>Template name</span><input name="name" value="${esc(v.name)}" required></label>
    <fieldset><legend>Watermark</legend>
      <div class="row">
        <label class="f"><span>Type</span><select name="wm_type">${opt([["text", "Text (your @handle)"], ["image", "Image (logo)"], ["none", "None"]], v.watermark.type)}</select></label>
        <label class="f" data-show="wm_type=text"><span>Text</span><input name="wm_text" value="${esc(v.watermark.text)}" placeholder="@colamdoclips"></label>
        <label class="f" data-show="wm_type=image"><span>Image</span><select name="wm_asset">${imgOpts(v.watermark.asset_id, imgs.length ? "Pick an image" : "Upload one on the left first")}</select></label>
      </div>
      <div class="row" data-show="wm_type=text wm_type=image">
        <label class="f"><span>Position</span><select name="wm_position">${opt(Object.entries(WM_POS), v.watermark.position)}</select></label>
        <label class="f"><span>Size · <b id="wm-size-v">${esc(v.watermark.size_pct)}%</b></span><input type="range" name="wm_size" min="6" max="40" value="${esc(v.watermark.size_pct)}"></label>
        <label class="f"><span>Opacity · <b id="wm-op-v">${Math.round(v.watermark.opacity * 100)}%</b></span><input type="range" name="wm_opacity" min="0.2" max="1" step="0.05" value="${esc(v.watermark.opacity)}"></label>
      </div>
    </fieldset>
    <fieldset><legend>Follow prompt over the last seconds</legend>
      <label class="chk"><input type="checkbox" name="et_enabled" ${v.end_text.enabled ? "checked" : ""}> Show a follow prompt at the end of the clip (recommended)</label>
      <div class="row" data-show="et_enabled=true">
        <label class="f"><span>Text</span><input name="et_text" value="${esc(v.end_text.text)}" placeholder="Follow @colamdoclips for more"></label>
        <label class="f" style="max-width:140px"><span>Seconds</span><input name="et_seconds" type="number" min="1" max="8" step="0.5" value="${esc(v.end_text.seconds)}"></label>
      </div>
    </fieldset>
    <fieldset><legend>Outro card after the clip</legend>
      <label class="chk"><input type="checkbox" name="ou_enabled" ${v.outro.enabled ? "checked" : ""}> Add an end card that promotes the page</label>
      <div data-show="ou_enabled=true" class="form">
        <div class="row">
          <label class="f"><span>Image (optional)</span><select name="ou_asset">${imgOpts(v.outro.asset_id, "Text only")}</select></label>
          <label class="f"><span>Text</span><input name="ou_text" value="${esc(v.outro.text)}" placeholder="Follow for part 2"></label>
        </div>
        <div class="row">
          <label class="f"><span>Seconds</span><input name="ou_seconds" type="number" min="0.5" max="5" step="0.5" value="${esc(v.outro.seconds)}"></label>
          <label class="f"><span>Background</span><input name="ou_bg" type="color" value="${esc(v.outro.background)}"></label>
        </div>
        <span class="hint">Keep it to 1–1.5 s. People who swipe away during an end card count as not finishing the video.</span>
      </div>
    </fieldset>
    <fieldset><legend>Colours</legend>
      <div class="row">
        <label class="f"><span>Caption highlight</span><select name="highlight">${opt(Object.keys(HL).map((k) => [k, k[0].toUpperCase() + k.slice(1)]), v.highlight)}</select></label>
        <label class="f"><span>Title style</span><select name="hook_style">${opt([["light", "Dark text on white"], ["dark", "White text on black"], ["yellow", "Dark text on yellow"]], v.hook_style)}</select></label>
      </div>
    </fieldset>
    <label class="f"><span>Use automatically for</span><select name="language">${opt([["", "Any project (when it's the default)"], ["es", "Spanish projects"], ["en", "English projects"]], v.language || "")}</select>
      <span class="hint">With one template per language, Spanish clips get one handle and English clips the other, without picking per project.</span></label>
    <label class="chk"><input type="checkbox" name="make_default" ${!t || B.default === t.id ? "checked" : ""}> Use for every project that doesn't pick its own</label>
    <div class="row" style="justify-content:space-between"><div class="row" style="flex:none">${t ? `<button type="button" class="btn sm no" data-tpl-del="${esc(t.id)}">Delete</button>` : ""}</div>
      <div class="row" style="flex:none"><button type="button" class="btn" data-tpl-cancel>Cancel</button><button class="btn primary" type="submit">${t ? "Save template" : "Create template"}</button></div></div>
    <p class="hint" style="margin:0">Applies to clips made from now on. To brand a clip you already made, open <b>Edit with AI</b> on its card and ask to use this template.</p>
  </form>`;
}

function pageBrand() {
  const B = S.brand || { assets: [], templates: [], default: null };
  const assets = `<label class="btn sm primary upload">Upload image<input type="file" id="brand-upload" accept="image/png,image/jpeg,image/webp" hidden></label>
    <div class="assets">${B.assets.map((a) => `<figure><img src="/brand/${esc(a.file)}" alt=""><figcaption><span class="small">${esc(a.name)}</span>
      <span class="small muted mono">${a.width ? a.width + "×" + a.height : ""}</span><button class="btn sm ghost no" data-asset-del="${esc(a.id)}">Remove</button></figcaption></figure>`).join("") || `<p class="hint" style="margin:0">Upload your logo (a PNG with a transparent background works best) or an end-card image (1080×1920).</p>`}</div>`;
  const editing = ui.brandEdit === "new" ? null : B.templates.find((t) => t.id === ui.brandEdit);
  const list = B.templates.map((t) => `<div class="tpl"><div style="flex:1;min-width:0"><b>${esc(t.name)}</b> ${B.default === t.id ? '<span class="chip ok">default</span>' : ""}
      <div class="small muted">${[t.watermark.type === "none" ? "no watermark" : t.watermark.type === "text" ? "watermark " + t.watermark.text : "logo watermark",
        t.end_text.enabled ? "follow prompt " + t.end_text.seconds + " s" : "", t.outro.enabled ? "outro " + t.outro.seconds + " s" : ""].filter(Boolean).map(esc).join(" · ")}</div></div>
      <div class="row" style="flex:none">${B.default !== t.id ? `<button class="btn sm ghost" data-tpl-default="${esc(t.id)}">Make default</button>` : ""}<button class="btn sm" data-tpl-edit="${esc(t.id)}">Edit</button></div></div>`).join("");
  const draft = ui.brandEdit ? (ui.brandDraft || editing || null) : (B.templates.find((t) => t.id === B.default) || null);
  const tips = `<ul class="how">
    <li><b>Watermark your @handle, small.</b> About 14–18% of the width at 60–75% opacity, top left. The right side and the bottom are covered by the app's buttons and caption.</li>
    <li><b>Never another app's watermark.</b> Reels and Shorts push down videos with a TikTok logo, so export clean files (this app does).</li>
    <li><b>Prefer a follow prompt to an outro card.</b> Text over the last 3 seconds keeps people watching to the end. If you use an outro, keep it to 1–1.5 s.</li>
    <li><b>Check each campaign brief.</b> Some paid campaigns don't allow watermarks or end cards; pick <i>No branding</i> on those projects.</li>
    <li><b>One look per page.</b> The same colours and handle on every clip make people recognise your page in the feed.</li></ul>`;
  return header("Console · Brand kit", "Brand kit", `<button class="btn primary" data-tpl-edit="new">New template</button>`) +
    `<div class="brand-grid"><div class="grid">${panel("Images", assets)}
      ${ui.brandEdit ? panel(editing ? `Edit ${esc(editing.name)}` : "New template", brandForm(editing)) : panel("Templates", list || empty("No templates yet", "Create one: watermark, follow prompt, outro and colours. It's added to clips as they're rendered."))}
      ${panel("Recommendations", tips)}</div>
      ${panel("Preview", `<div id="brand-preview">${draft ? brandPreview(draft) : `<p class="hint">Create a template to see it here.</p>`}</div>`, "", "sticky")}</div>`;
}

function pageCampaigns() {
  const editing = ui.editCampaign && ui.editCampaign !== "new" ? S.campaigns.find((c) => c.id === ui.editCampaign) : null;
  const form = ui.editCampaign ? panel(editing ? `Edit ${esc(editing.name || editing.id)}` : "New", campaignForm(editing)) : "";
  const CT = S.content_types || {};
  const cards = S.campaigns.map((c) => panel(`${esc(c.name || c.id)} <span class="chip">${esc(kindLabel(c))}</span>`,
    `<dl class="kv"><div><dt>Content</dt><dd>${esc((CT[c.content_type] || {}).label || "—")}</dd></div><div><dt>${c.kind === "content" ? "Niche" : "Rate"}</dt><dd class="mono">${c.kind === "content" ? esc(c.niche || "—") : money(c.cpm_usd || 0) + " / 1K views"}</dd></div>
      <div><dt>Platforms</dt><dd>${(c.platforms || []).map((p) => esc(PLATFORMS[p] || p)).join(", ") || "—"}</dd></div><div><dt>Length</dt><dd class="mono">${esc(c.min_seconds ?? "?")}–${esc(c.max_seconds ?? "?")}s</dd></div>
      <div><dt>Hashtags</dt><dd class="small">${esc([...(c.required_mentions || []), ...(c.required_hashtags || []), ...(c.extra_hashtags || [])].join(" ") || "—")}</dd></div><div><dt>Layout</dt><dd>${esc(c.layout || "fit")}</dd></div></dl>
      ${c.rules ? `<p class="small muted clamp" style="margin:12px 0 0">${esc(c.rules)}</p>` : ""}
      ${/^example/i.test(c.id) ? "" : trendPanel(c)}
      <div class="row" style="margin-top:12px;justify-content:space-between"><div class="row" style="flex:none">
        ${c.campaign_url ? `<a class="small" href="${esc(c.campaign_url)}" target="_blank" rel="noopener">Campaign page ↗</a>` : ""}
        ${c.live_url ? `<a class="small" href="#/live" data-live-campaign="${esc(c.id)}">Watch live →</a>` : ""}</div>
        <div class="row" style="flex:none"><a class="btn sm" href="#/make" data-make-campaign="${esc(c.id)}">Make clips</a><button class="btn sm" data-camp-edit="${esc(c.id)}">Edit</button><button class="btn sm ghost no" data-camp-delete="${esc(c.id)}">Delete</button></div></div>`)).join("");
  const editor = `<form class="form" id="camp-form"><textarea class="code" name="text" spellcheck="false" aria-label="campaigns.json">${esc(S.campaigns_text)}</textarea>
    <div class="row" style="justify-content:space-between"><span class="hint" id="camp-msg">Saved to <span class="mono">data\\campaigns.json</span>. Each entry needs a unique <span class="mono">id</span>.</span>
    <div class="row" style="flex:none"><button class="btn" type="button" id="camp-add">Add template</button><button class="btn primary" type="submit">Save file</button></div></div></form>`;
  const right = `<button class="btn" data-camp-new="content">New content project</button><button class="btn primary" data-camp-new="campaign">New campaign</button>`;
  return header("Console · Campaigns & content", "Campaigns & content", right) + form +
    (S.campaigns.length ? `<div class="camp-cards">${cards}</div>` : empty("Nothing here yet", "Create a paid campaign, or a content project for clipping onto your own pages.")) +
    `<details class="advanced"><summary>Advanced: edit the raw file</summary>${panel("", editor)}</details>`;
}

function pageLive() {
  const m = ui.live;
  if (!S.campaigns.length) return header("Console · Live streams", "Live streams") + empty("Add a campaign first", `<a href="#/campaigns">Add one →</a>`);
  const camp = S.campaigns.find((c) => c.id === m.campaign) || S.campaigns.find((c) => c.live_url) || S.campaigns[0];
  const url = m.url ?? camp.live_url ?? "";
  const layout = m.layout ?? "";
  const opt = (name, pairs, cur) => `<select name="${name}">${pairs.map(([v, l]) => `<option value="${v}" ${String(cur) === String(v) ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const blocked = camp.platforms && !camp.platforms.includes("youtube_shorts") ? `<div class="hint" style="color:var(--warning)">Clips from this campaign can't go to YouTube. Allowed: ${(camp.platforms || []).map((p) => esc(PLATFORMS[p] || p)).join(", ")}.</div>` : "";
  const form = `<form class="form" id="live-form">
    <label class="f"><span>Campaign</span><select name="campaign">${S.campaigns.map((c) => `<option value="${esc(c.id)}" ${c.id === camp.id ? "selected" : ""}>${esc(c.name || c.id)}</option>`).join("")}</select></label>
    ${blocked}
    <label class="f"><span>Live links or channels (one per line)</span><textarea name="url" rows="3" placeholder="https://www.youtube.com/@channel/live&#10;https://www.twitch.tv/popout/channel/player">${esc(url)}</textarea><span class="hint">YouTube: a channel's <span class="mono">/live</span> link keeps working when the stream restarts. Twitch: paste the channel, or the pop-out player link (<span class="mono">twitch.tv/popout/…</span>); it records the stream itself, not your screen.</span></label>
    <label class="f"><span>Name</span><input name="name" value="${esc(m.name ?? camp.name ?? "")}" placeholder="Shown in the dashboard"><span class="hint">With several links, each watch is named after its channel.</span></label>
    <div class="row">
      <label class="f"><span>Quality</span>${opt("quality", [[480, "480p"], [720, "720p (recommended)"], [1080, "1080p"]], m.quality ?? 720)}</label>
      <label class="f"><span>Clip every</span>${opt("window_minutes", [[30, "30 min"], [60, "60 min"], [90, "90 min"]], m.window_minutes ?? 60)}</label>
    </div>
    <div class="row">
      <label class="f"><span>Clips per window</span><input name="clips_per_window" type="number" min="1" max="20" value="${esc(m.clips_per_window ?? 5)}"></label>
      <label class="f"><span>Keep footage</span>${opt("keep_hours", [[3, "3 hours"], [6, "6 hours"], [12, "12 hours"], [24, "24 hours"]], m.keep_hours ?? 6)}</label>
    </div>
    <div class="row">
      <label class="f"><span>Layout</span>${opt("layout", [["", "Project default"], ...LAYOUTS], layout)}</label>
      <label class="f"><span>Language</span>${opt("language", [["", camp.language ? `Campaign (${camp.language})` : "Detect"], ["es", "Spanish"], ["en", "English"]], m.language ?? "")}</label>
    </div>
    ${layout === "split" ? `<label class="f"><span>Face cam box (x, y, width, height as 0–1)</span><input name="cam" value="${esc(m.cam || "")}" placeholder="0.0,0.56,0.37,0.44"></label>` : ""}
    <button class="btn primary" type="submit">Start watching</button>
    <div class="hint">You can watch several streams at once. Each one uses about 3 Mbps of download and 1–1.5 GB of disk per hour at 720p, and clip jobs from all streams take turns in one queue (with Groq, roughly 4–6 streams keep up).</div>
    <div class="hint">Recording runs inside the dashboard and picks back up by itself after a restart. At 720p it uses about 1–1.5 GB of disk per hour, and footage is deleted after the keep time. Clips you make are never deleted.</div>
  </form>`;
  const watches = (S.live || []).map(liveCard).join("") || empty("Nothing being watched", "Start a watch on the left. It waits on its own if the channel isn't live yet.");
  return header("Console · Live streams", "Live streams") + `<div class="make">${panel("Watch a live stream", form)}<div class="grid">${watches}</div></div>`;
}

function channelName(url) {
  const m = String(url).match(/twitch\.tv\/(?:popout\/)?([A-Za-z0-9_]+)/i) || String(url).match(/[?&]channel=([A-Za-z0-9_]+)/i)
    || String(url).match(/youtube\.com\/(@[\w.-]+)/i);
  return m ? m[1] : String(url).replace(/^https?:\/\/(www\.)?/, "").slice(0, 40);
}

const LAYOUT_NAME = { "": "project's layout", auto: "Auto (AI framing)", fit: "Fit", crop: "Crop", split: "Split (face cam on top)", stack: "Stack (two people)" };
function liveSummary(c) {
  const camp = S.campaigns.find((x) => x.id === c.campaign);
  return [camp ? camp.name || camp.id : c.campaign, LAYOUT_NAME[c.layout || ""] + (c.layout === "split" && c.cam ? ` · cam ${c.cam}` : ""),
    `${c.clips_per_window ?? 5} clips every ${c.window_minutes ?? 60} min`, `${c.quality ?? 720}p`, `keeps ${c.keep_hours ?? 6} h of footage`].join(" · ");
}

function liveEditForm(w) {
  const c = { ...w.config, ...(ui.liveDraft || {}) };  // keep what you typed when the form redraws
  const opt = (pairs, cur) => pairs.map(([a, b]) => `<option value="${esc(a)}" ${String(cur ?? "") === String(a) ? "selected" : ""}>${esc(b)}</option>`).join("");
  const layout = c.layout || "";
  const cam = c.cam || "0,0.6,0.25,0.3";
  const [cx, cy, cw, ch] = cam.split(",").map(Number);
  const frame = (ui.liveChecks || {})[w.id];
  return `<form class="form liveedit" id="live-edit-form" data-id="${esc(w.id)}" style="margin-top:12px">
    <div class="row">
      <label class="f"><span>Project</span><select name="campaign">${opt(S.campaigns.map((x) => [x.id, x.name || x.id]), c.campaign)}</select></label>
      <label class="f"><span>Name</span><input name="name" value="${esc(c.name || "")}"></label>
    </div>
    <div class="row">
      <label class="f"><span>Layout</span><select name="layout">${opt([["", "Project's layout"], ...LAYOUTS], layout)}</select></label>
      <label class="f"><span>Clips per window</span><input name="clips_per_window" type="number" min="1" max="20" value="${esc(c.clips_per_window ?? 5)}"></label>
      <label class="f"><span>Clip every</span><select name="window_minutes">${opt([[30, "30 min"], [60, "60 min"], [90, "90 min"]], c.window_minutes ?? 60)}</select></label>
    </div>
    ${layout === "split" ? `<div class="f"><span class="label-caps">Face cam box: drag over the camera on the frame</span>
      <div class="campick" id="campick">${frame && frame.frame ? `<img src="/live-check/${esc(w.id)}.jpg?t=${encodeURIComponent(frame.at)}" alt="Latest frame" draggable="false">` : `<div class="hint" style="padding:30px">Loading the latest frame…</div>`}
        <div class="cambox" style="left:${cx * 100}%;top:${cy * 100}%;width:${cw * 100}%;height:${ch * 100}%"></div></div>
      <input name="cam" value="${esc(cam)}" aria-label="Facecam box x,y,w,h"><span class="hint">x, y, width, height as fractions of the frame. The top of each clip shows this box.</span></div>` : ""}
    ${layout === "split" || layout === "crop" ? `<label class="f"><span>Crop position · ${esc(c.crop_x ?? 0.5)}</span><input name="crop_x" type="range" min="0" max="1" step="0.05" value="${esc(c.crop_x ?? 0.5)}"><span class="hint">0 keeps the left side of the gameplay, 1 the right.</span></label>` : ""}
    <div class="row">
      <label class="f"><span>Language</span><select name="language">${opt([["", "Project / detect"], ["en", "English"], ["es", "Spanish"]], c.language)}</select></label>
      <label class="f"><span>Keep footage</span><select name="keep_hours">${opt([[3, "3 hours"], [6, "6 hours"], [12, "12 hours"], [24, "24 hours"]], c.keep_hours ?? 6)}</select></label>
      <label class="f"><span>Quality</span><select name="quality">${opt([[480, "480p"], [720, "720p"], [1080, "1080p"]], c.quality ?? 720)}</select></label>
    </div>
    <div class="f"><span class="label-caps">Auto-clip</span>
      <div class="row checks">
        <label class="chk"><input type="checkbox" name="auto_clip" ${c.auto_clip ? "checked" : ""}> On</label>
        <label class="chk"><input type="checkbox" name="auto_chat" ${c.auto_chat !== false ? "checked" : ""}> Chat spikes</label>
        <label class="chk"><input type="checkbox" name="auto_words" ${c.auto_words !== false ? "checked" : ""}> Trigger words &amp; hot topics</label>
        <label class="chk"><input type="checkbox" name="auto_loud" ${c.auto_loud !== false ? "checked" : ""}> Loud moments</label>
      </div>
      <div class="row">
        <label class="f" style="flex:3"><span>Trigger words (clip as soon as one is said)</span><input name="trigger_words" value="${esc(c.trigger_words || "")}" placeholder="${(c.language || (campaignById()[c.campaign] || {}).language) === "en" ? "fight, kiss, eliminated, crying, walked out" : "pelea, beso, eliminado, lloró, se fue, expulsado"}"></label>
        <label class="f"><span>Clip length</span><select name="auto_seconds">${opt(CLIP_LENGTHS.map((n) => [n, n < 60 ? n + " s" : n % 60 ? (n / 60).toFixed(1) + " min" : n / 60 + " min"]), c.auto_seconds ?? 60)}</select></label>
        <label class="f"><span>Max per hour</span><select name="auto_max_per_hour">${opt([2, 4, 6, 10].map((n) => [n, String(n)]), c.auto_max_per_hour ?? 4)}</select></label>
      </div>
      <span class="hint">Names and topics from the project's trend brief also count, but only when the room gets loud or the chat gets busy. Listening for words transcribes the stream every 30 s (about $1 a day per stream on Groq). Auto clips land in Review & post with the reason.</span></div>
    <label class="f"><span>Live link</span><input name="url" value="${esc(c.url)}"></label>
    <div class="row" style="justify-content:space-between"><span class="hint">Changes apply from the next batch of clips. A new link or quality restarts the recording (a few seconds are missed).</span>
      <div class="row" style="flex:none"><button type="button" class="btn" data-live-edit-cancel>Cancel</button><button class="btn primary" type="submit">Save</button></div></div>
  </form>`;
}

function liveCheck(id) {
  const r = (ui.liveChecks || {})[id];
  if (!r) return "";
  const close = `<button class="btn sm ghost closeck" data-check-close="${esc(id)}" aria-label="Close the check">Close</button>`;
  if (r.error) return `<div class="errline"><p class="small">${esc(r.error)}</p>${close}</div>`;
  const audio = !r.has_audio ? dot("crit", "No audio track")
    : r.audio_ok ? dot("ok", `Sound OK · average ${r.mean_db} dB, peaks ${r.peak_db} dB`)
    : dot("crit", `Silent (${r.mean_db ?? "-inf"} dB): the stream may be muted or on a break`);
  const video = r.width ? dot("ok", `Picture OK · ${r.width}×${r.height} ${r.fps || ""}fps`) : dot("crit", "No picture found");
  const fresh = r.growing ? dot("ok", `Still recording · last data ${Math.round(r.seconds_since_write)} s ago`) : dot("warn", `No new data for ${Math.round(r.seconds_since_write)} s`);
  return `<div class="livecheck">${r.frame ? `<img src="/live-check/${esc(id)}.jpg?t=${encodeURIComponent(r.at)}" alt="Latest frame of the recording">` : ""}
    <div class="form" style="gap:6px;flex:1;min-width:200px">${video}${audio}${fresh}<span class="small muted">From ${esc(r.file)}, about 10 s before the newest footage · checked ${when(r.at)}</span></div>${close}</div>`;
}

/* ---------- How to: clipper/web/howto.md, rendered here (update it with every new feature) */
function mdInline(t) {
  return esc(t)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+|#\/[a-z]+)\)/g, '<a href="$2"$3>$1</a>'.replace("$3", ""))
    .replace(/(^|\s)(https?:\/\/[^\s<]+[^\s<.,)])/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
}
function mdRender(src) {
  const sections = [];
  let cur = { id: "top", title: "", html: [] }, list = null;
  const close = () => { if (list) { cur.html.push(`</${list}>`); list = null; } };
  for (const raw of src.split(/\r?\n/)) {
    const line = raw.replace(/\s+$/, "");
    let m;
    if ((m = line.match(/^(#{1,3}) (.*)$/))) {
      close();
      if (m[1] === "##") {
        sections.push(cur);
        const id = m[2].toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
        cur = { id, title: m[2], html: [`<h2 id="h-${id}">${mdInline(m[2])}</h2>`] };
      } else cur.html.push(m[1] === "#" ? "" : `<h3>${mdInline(m[2])}</h3>`);
    } else if ((m = line.match(/^(\s*)(?:[-*]|(\d+)\.) (.*)$/))) {
      const kind = m[2] ? "ol" : "ul", nested = m[1].length >= 2;
      if (nested && list) { cur.html.push(`<div class="md-sub">• ${mdInline(m[3])}</div>`); continue; }
      if (list !== kind) { close(); cur.html.push(`<${kind}>`); list = kind; }
      cur.html.push(`<li>${mdInline(m[3])}</li>`);
    } else if ((m = line.match(/^> (.*)$/))) {
      close(); cur.html.push(`<p class="md-tip">${mdInline(m[1])}</p>`);
    } else if (line.trim()) {
      close(); cur.html.push(`<p>${mdInline(line)}</p>`);
    } else close();
  }
  close(); sections.push(cur);
  return sections;
}
function pageHowto() {
  if (ui.howto === undefined) {
    ui.howto = null;
    fetch("/static/howto.md", { cache: "no-store" }).then((r) => r.ok ? r.text() : Promise.reject(new Error("HTTP " + r.status)))
      .then((t) => { ui.howto = mdRender(t); }).catch((e) => { ui.howto = e; })
      .finally(() => { render.force = render.hard = true; render(); });
  }
  if (!ui.howto) return header("Help", "How to") + panel("", `<p class="muted">Loading…</p>`);
  if (ui.howto instanceof Error) return header("Help", "How to") + panel("", empty("Couldn't load the guide", esc(ui.howto.message)));
  const q = (ui.howtoQ || "").trim().toLowerCase();
  const secs = ui.howto.filter((x) => x.title && (!q || (x.title + " " + x.html.join(" ").replace(/<[^>]+>/g, " ")).toLowerCase().includes(q)));
  const intro = ui.howto[0].html.join("");
  const toc = ui.howto.filter((x) => x.title).map((x) => `<a href="#/howto" data-howto-jump="${esc(x.id)}">${esc(x.title)}</a>`).join("");
  return header("Help", "How to", `<input type="search" id="howto-q" placeholder="Search the guide" value="${esc(ui.howtoQ || "")}" aria-label="Search the guide" style="width:220px">`) +
    `<div class="howto"><nav class="howto-toc" aria-label="Sections">${toc}</nav><article class="howto-body">${q ? "" : intro}
      ${secs.length ? secs.map((x) => `<section class="panel"><div class="body md">${x.html.join("")}</div></section>`).join("") : empty("Nothing found", "Try another word.")}</article></div>`;
}

/* ---------- live viewer + Clip now */
const CLIP_LENGTHS = [30, 45, 60, 90, 120];
const lv = { el: null, wid: null, from: 0, fails: 0 };
function clipLen() {
  let n = 60;
  try { n = +localStorage.getItem("clipLen") || 60; } catch (e) { /* private mode */ }
  return CLIP_LENGTHS.includes(n) ? n : 60;
}
function autoLine(w) {
  const a = w.auto || {}, c = w.config;
  if (!c.auto_clip) return "";
  const bits = [];
  if (c.auto_chat) bits.push(`chat ${a.chat === "listening" ? "✓" : esc(a.chat || "starting")}`);
  if (c.auto_words) bits.push(`words ${a.words === "listening" ? "✓" : esc(a.words || "starting")}`);
  if (c.auto_loud) bits.push("loudness ✓");
  return `<span class="small muted" title="${a.last ? esc("Last: " + a.last.reason) : ""}">${bits.join(" · ")} · ${a.made_last_hour || 0}/${esc(c.auto_max_per_hour)} this hour</span>`;
}
function clipBar(w) {
  const watching = ui.liveWatch === w.id;
  const recent = (w.ondemand || []).map((o) => `<span class="small">${dot({ queued: "idle", running: "info", done: "ok", failed: "crit" }[o.status] || "ok", "", o.status === "running")}${esc(new Date(o.end).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" }))} · ${Math.round(o.seconds)} s${o.auto ? ` · <span title="${esc(o.reason || "")}">auto</span>` : ""}${o.status === "done" ? ` · <a href="#/review">ready</a>` : o.status === "failed" ? " · failed" : " · making…"}</span>`).join("");
  return `<div class="clipbar">
      <button class="btn sm" data-live-watch="${esc(w.id)}">${watching ? "Hide stream" : "▶ Watch"}</button>
      <span class="small muted">Clip the last</span>
      <select data-clip-len aria-label="Clip length" style="width:auto">${CLIP_LENGTHS.map((n) => `<option value="${n}" ${n === clipLen() ? "selected" : ""}>${n < 60 ? n + " s" : n % 60 ? (n / 60).toFixed(1) + " min" : n / 60 + " min"}</option>`).join("")}</select>
      <button class="btn sm primary" data-clip-now="${esc(w.id)}" title="${watching ? "Clips what you just watched (shortcut: C)" : "Clips the newest recorded footage"}">✂ Clip now</button>
      <span class="spacer" style="flex:1"></span>
      ${autoLine(w)}
      <button class="btn sm ${w.config.auto_clip ? "on ok" : ""}" data-auto-toggle="${esc(w.id)}" aria-pressed="${w.config.auto_clip ? "true" : "false"}" title="Clip on its own when the chat spikes, a trigger word is said or the room gets loud. Settings: Edit">Auto-clip ${w.config.auto_clip ? "on" : "off"}</button>
    </div>
    ${watching ? `<div class="lv-wrap"><div id="lv-slot" data-w="${esc(w.id)}"></div><p class="hint" style="margin:6px 0 0">The recording, a few seconds behind live. Clip now takes what you just watched, up to where you are.</p></div>` : ""}
    ${recent ? `<div class="row" style="gap:12px;margin-top:6px;flex-wrap:wrap"><span class="small muted">Clip now:</span>${recent}</div>` : ""}`;
}
async function startViewer(wid) {
  const r = await api("/api/live/watch", { id: wid, back: 8 });
  if (!lv.el) {
    lv.el = document.createElement("video");
    lv.el.id = "lv-player"; lv.el.controls = true; lv.el.playsInline = true; lv.el.preload = "auto";
    const again = () => { if (ui.liveWatch && lv.fails < 5) { lv.fails++; setTimeout(() => ui.liveWatch && startViewer(ui.liveWatch).catch(() => {}), 1500); } };
    lv.el.addEventListener("ended", again);
    lv.el.addEventListener("error", again);
    lv.el.addEventListener("playing", () => { lv.fails = 0; });
  }
  lv.wid = wid; lv.from = Date.parse(r.from);
  lv.el.src = r.url;
  mountViewer();
  lv.el.play().catch(() => { lv.el.muted = true; lv.el.play().catch(() => {}); });
}
function mountViewer() {
  const slot = document.getElementById("lv-slot");
  if (slot && lv.el && slot.dataset.w === lv.wid && lv.el.parentNode !== slot) slot.appendChild(lv.el);
}
function stopViewer() {
  if (lv.el) { lv.el.pause(); lv.el.removeAttribute("src"); lv.el.load(); lv.el.remove(); }
  lv.wid = null; ui.liveWatch = null;
}
function viewerMoment() {
  return lv.el && lv.wid && lv.from && lv.el.currentTime > 0 ? new Date(lv.from + lv.el.currentTime * 1000).toISOString() : null;
}

function liveCard(w) {
  const c = w.config, active = w.state !== "stopped";
  const rows = (w.windows || []).map((x) => `<tr><td class="mono small">${when(x.start)} → ${when(x.end)}</td><td class="mono small r">${x.minutes} min</td>
    <td>${dot({ queued: "idle", running: "info", done: "ok", failed: "crit" }[x.status] || "idle", x.status, x.status === "running")}</td></tr>`).join("");
  const body = `<div class="row" style="justify-content:space-between;align-items:flex-start"><div style="flex:1;min-width:0">
      <div>${dot(LIVE_TONE[w.state] || "idle", LIVE_LABEL[w.state] || w.state, w.state === "recording")} <span class="small muted" style="margin-left:6px">${esc(w.message)}</span></div>
      <div class="small muted mono" style="margin-top:4px;word-break:break-all">${esc(c.url)}</div></div>
      <div class="row" style="flex:none">${active ? `<button class="btn sm" data-live-check="${esc(w.id)}" ${ui.checking === w.id ? "disabled" : ""}>${ui.checking === w.id ? "Checking…" : "Check picture & sound"}</button><button class="btn sm" data-live-edit="${esc(w.id)}">Edit</button><button class="btn sm no" data-live-stop="${esc(w.id)}">Stop</button><button class="btn sm ghost no" data-live-delete="${esc(w.id)}">Delete</button>` : `<button class="btn sm" data-live-edit="${esc(w.id)}">Edit</button><button class="btn sm" data-live-resume="${esc(w.id)}">Resume</button><button class="btn sm ghost no" data-live-delete="${esc(w.id)}">Delete</button>`}</div></div>
    ${ui.liveEdit === w.id ? liveEditForm(w) : `<div class="small muted" style="margin-top:8px">${esc(liveSummary(c))}</div>`}
    ${liveCheck(w.id)}
    ${w.state === "recording" ? clipBar(w) : (ui.liveWatch === w.id ? (stopViewer(), "") : "")}
    <dl class="kv" style="grid-template-columns:repeat(4,1fr);margin-top:14px">
      <div><dt>Windows made</dt><dd class="mono">${w.windows_total}</dd></div><div><dt>Waiting</dt><dd class="mono">${w.backlog_minutes} min</dd></div>
      <div><dt>Segments</dt><dd class="mono">${w.segments}</dd></div><div><dt>Disk</dt><dd class="mono">${w.disk_gb} GB</dd></div></dl>
    ${w.last_error ? `<div class="errline"><p class="small">${esc(w.last_error)}</p><button class="btn sm ghost" data-live-clear="${esc(w.id)}" title="Hide this error (it stays in the watch log)">Clear</button></div>` : ""}
    ${w.skipped_segments ? `<p class="small" style="color:var(--warning);margin:8px 0 0">${w.skipped_segments} segments were skipped because processing fell behind. Use a smaller transcription model or longer windows.</p>` : ""}
    ${rows ? `<div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Footage</th><th class="r">Length</th><th>Clips job</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<p class="hint" style="margin:12px 0 0">The first clips come after ${esc(c.window_minutes || 60)} minutes of footage.</p>`}`;
  return panel(`${esc(c.name || c.campaign)} <span class="chip">${esc(c.campaign)}</span>`, body);
}

const TEMPLATE = { id: "new-campaign", name: "New campaign", marketplace: "contentrewards", campaign_url: "", creator: "@handle", cpm_usd: 1.0,
  fee_pct: 10, max_payout_per_clip_usd: null, platforms: ["tiktok", "youtube_shorts", "instagram_reels"], source_links: [],
  required_mentions: ["@handle"], required_hashtags: [], extra_hashtags: ["#fyp"], min_seconds: 15, max_seconds: 60, layout: "fit",
  language: "", live_url: "",
  rules: "Paste the brief: banned content, watermark and disclosure rules." };

/* ---------- render + events */
function page() { return (location.hash.match(/^#\/(\w+)/) || [, "overview"])[1]; }

function render() {
  if (!S) return;
  const p = PAGES.some((x) => x.id === page()) ? page() : "overview";
  const active = document.activeElement;
  if (active && active.closest && active.closest("#main") && /INPUT|TEXTAREA|SELECT/.test(active.tagName) && !render.force) return; // don't clobber typing
  const forced = render.force;
  render.force = false;
  renderNav(p);
  if (!forced && document.querySelector("#campaign-form, #profile-form, #brand-form, #live-edit-form")) return; // an open form keeps what you typed
  const playing = [...document.querySelectorAll("video")].some((v) => !v.paused);
  if (playing && p === "review" && !render.hard) return; // don't stop a playing clip on refresh
  render.hard = false;
  $("#main").innerHTML = { overview: pageOverview, make: pageMake, live: pageLive, review: pageReview, queue: pageQueue,
    posts: pagePosts, campaigns: pageCampaigns, settings: pageSettings, brand: pageBrand, howto: pageHowto }[p]();
  if (p === "live") mountViewer(); else if (lv.wid) stopViewer();  // the player survives refreshes, not leaving the page
  document.title = `${PAGES.find((x) => x.id === p).label} · Clip Agent`;
  if (S && S.alerts) { const n = alertItems().length; if (n) document.title = `(${n}) ` + document.title; }
  if (p === "review") loadRecs();
  if (p === "brand") brandPreviewFromForm();
}

/* ---------- alert overlay: problems and events at the top of every page (phone alerts are separate) */
const ALERT_ICON = { problem: "crit", fixed: "ok", event: "warn", info: "info" };
function alertLink(key) {
  const k = String(key || "");
  if (k.startsWith("live:")) return "#/live";
  if (k.startsWith("job:")) return "#/make";
  if (k.startsWith("clipnow:")) return "#/review";
  if (k.startsWith("post:") || k.startsWith("inbox:") || k.startsWith("autopost")) return "#/queue";
  return "#/settings";
}
function alertMemory() {
  let m = null;
  try { m = JSON.parse(localStorage.getItem("alertsSeen") || "null"); } catch (e) { /* private mode */ }
  if (!m || typeof m !== "object") m = { ids: [], problems: {}, since: new Date(Date.now() - 12 * 3600e3).toISOString() };
  m.ids = m.ids || []; m.problems = m.problems || {};
  return m;
}
function saveAlertMemory(m) {
  m.ids = m.ids.slice(-150);
  try { localStorage.setItem("alertsSeen", JSON.stringify(m)); } catch (e) { /* not kept */ }
}
function alertItems() {
  const A = S && S.alerts;
  if (!A) return [];
  const m = alertMemory(), since = Date.parse(m.since) || 0;
  const problems = (A.open || []).filter((o) => o.notified && m.problems[o.key] !== o.since)
    .map((o) => ({ id: "p:" + o.key, kind: "problem", key: o.key, title: o.title, message: o.message, at: o.since, sticky: true }));
  const events = (A.feed || []).filter((f) => Date.parse(f.at) > since && !m.ids.includes(f.id)
    && f.kind !== "problem");  // problems show from the open list above, until fixed (then a "fixed" item shows)
  return [...problems, ...events];
}
function drawAlerts() {
  let el = $("#alert-overlay");
  if (!el) {
    el = document.createElement("div");
    el.id = "alert-overlay"; el.setAttribute("role", "status"); el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
  }
  const items = alertItems(), shown = items.slice(0, 3);
  el.innerHTML = shown.map((x) => `<div class="alert-pop ${x.kind}">
      <span class="dot ${ALERT_ICON[x.kind] || "warn"}"></span>
      <a class="alert-body" href="${alertLink(x.key)}" data-alert-go="${esc(x.id)}"><b>${esc(x.title)}</b>${x.message ? `<span class="small muted">${esc(String(x.message).split("\n").pop().slice(0, 140))}</span>` : ""}
        <span class="small muted">${x.sticky ? "Since " : ""}${esc(when(x.at))}</span></a>
      <button class="btn sm ghost" data-alert-dismiss="${esc(x.id)}" aria-label="Dismiss" title="${x.sticky ? "Hide until it happens again" : "Dismiss"}">✕</button>
    </div>`).join("") + (items.length > 1 ? `<div class="alert-more"><span class="small muted">${items.length > 3 ? `+${items.length - 3} more · ` : ""}</span><button class="btn sm ghost" data-alert-dismiss="all">Dismiss all</button></div>` : "");
  const base = document.title.replace(/^\(\d+\) /, "");
  document.title = (items.length ? `(${items.length}) ` : "") + base;
}
function dismissAlert(id) {
  const m = alertMemory(), A = S.alerts || {};
  const forget = (x) => { if (x.sticky) m.problems[x.key] = x.at; else m.ids.push(x.id); };
  if (id === "all") { alertItems().forEach(forget); m.since = new Date().toISOString(); }
  else { const x = alertItems().find((i) => i.id === id); if (x) forget(x); }
  for (const k of Object.keys(m.problems)) if (!(A.open || []).some((o) => o.key === k)) delete m.problems[k];  // fixed: forget it
  saveAlertMemory(m);
  drawAlerts();
}

async function refresh(force = false) {
  try {
    S = await api("/api/state");
    if (force) render.force = render.hard = true;
    render();
    drawAlerts();
  } catch (e) {
    $("#topline").textContent = "Can't reach the dashboard server: " + e.message;
  }
}

function readMakeForm(form) {
  const fd = new FormData(form);
  for (const [k, v] of fd.entries()) ui.make[k] = v;
}

document.addEventListener("click", async (ev) => {
  if (ev.target.closest("[data-modal-close]")) { ui.modal = null; return drawModal(); }
  const ok = ev.target.closest("[data-modal-ok]");
  if (ok && ui.modal) {
    ok.disabled = true; ok.textContent = "Working…";
    try { await ui.modal.onOk(); ui.modal = null; drawModal(); }
    catch (e) { ok.disabled = false; ok.textContent = ui.modal.ok; toast(e.message, true); }
    return;
  }
  const t = ev.target.closest("button, a");
  if (!t) return;
  if (t.dataset.alertDismiss) return dismissAlert(t.dataset.alertDismiss);
  if (t.dataset.howtoJump) {
    ev.preventDefault();
    if (ui.howtoQ) { ui.howtoQ = ""; render.force = render.hard = true; render(); }
    const h = document.getElementById("h-" + t.dataset.howtoJump);
    if (h) h.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (t.dataset.liveWatch) {
    const wid = t.dataset.liveWatch;
    if (ui.liveWatch === wid) { stopViewer(); render.force = true; return render(); }
    if (lv.wid) stopViewer();
    ui.liveWatch = wid; lv.fails = 0; render.force = true; render();
    try { await startViewer(wid); } catch (e) { stopViewer(); render.force = true; render(); toast(e.message, true); }
    return;
  }
  if (t.dataset.autoToggle) {
    const w = (S.live || []).find((x) => x.id === t.dataset.autoToggle);
    try {
      await api("/api/live/update", { id: t.dataset.autoToggle, auto_clip: !(w && w.config.auto_clip) });
      toast(w && w.config.auto_clip ? "Auto-clip off" : "Auto-clip on · it starts judging the chat after 5 minutes of listening");
    } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.clipNow) {
    const wid = t.dataset.clipNow, sel = t.closest(".clipbar").querySelector("[data-clip-len]"), seconds = +sel.value;
    try { localStorage.setItem("clipLen", String(seconds)); } catch (e) { /* not kept */ }
    const at = lv.wid === wid ? viewerMoment() : null;
    t.disabled = true; t.textContent = "Clipping…";
    try {
      const r = await api("/api/live/clip-now", { id: wid, seconds, ...(at ? { at } : {}) });
      toast(`Clipping ${Math.round(r.seconds)} s${at ? " up to where you are" : ""} · in Review & post in a couple of minutes`);
    } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.alertGo && !t.dataset.alertGo.startsWith("p:")) dismissAlert(t.dataset.alertGo);  // opened it: seen
  if (t.id === "menu") { $("#side").classList.toggle("open"); return; }
  if (t.dataset.liveCampaign) { ui.live = { campaign: t.dataset.liveCampaign }; }
  if (t.dataset.liveEdit) {
    const id = t.dataset.liveEdit;
    ui.liveEdit = id; ui.liveDraft = null; render.force = render.hard = true; render();
    ui.liveChecks = ui.liveChecks || {};
    try { ui.liveChecks[id] = await api("/api/live/check", { id }); } catch (e) { /* no footage yet: the box can still be typed */ }
    if (ui.liveEdit === id) { readLiveDraft(); render.force = render.hard = true; render(); }
    return;
  }
  if ("liveEditCancel" in t.dataset) { ui.liveEdit = null; ui.liveDraft = null; render.force = render.hard = true; return render(); }
  if (t.id === "alerts-test") {
    t.disabled = true; t.textContent = "Sending…";
    try { await api("/api/alerts/test", {}); toast("Test alert sent. Check your phone."); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.id === "autopost-test") {
    t.disabled = true; t.textContent = "Testing…";
    try { ui.apTest = await api("/api/autopost/test", {}); } catch (e) { ui.apTest = { error: e.message }; }
    render.force = render.hard = true; return render();
  }
  if (t.id === "views-refresh") {
    try { const r = await api("/api/posts/refresh-views", {}); toast(r.started ? "Checking views… this takes a minute" : "Already checking"); setTimeout(() => refresh(true), 20000); }
    catch (e) { toast(e.message, true); }
    return;
  }
  if (t.dataset.checkClose) { delete (ui.liveChecks || {})[t.dataset.checkClose]; render.force = render.hard = true; return render(); }
  if (t.dataset.liveClear) {
    try { await api("/api/live/clear-error", { id: t.dataset.liveClear }); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.liveCheck) {
    const id = t.dataset.liveCheck;
    ui.checking = id; render.force = render.hard = true; render();
    ui.liveChecks = ui.liveChecks || {};
    try { ui.liveChecks[id] = await api("/api/live/check", { id }); } catch (e) { ui.liveChecks[id] = { error: e.message }; }
    ui.checking = null; render.force = render.hard = true; return render();
  }
  if (t.dataset.liveStop || t.dataset.liveResume) {
    try { await api(t.dataset.liveStop ? "/api/live/stop" : "/api/live/resume", { id: t.dataset.liveStop || t.dataset.liveResume }); toast(t.dataset.liveStop ? "Stopped. The last footage is still being clipped." : "Watching again"); }
    catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.id === "director-test") {
    ui.testing = true; render.force = render.hard = true; render();
    try { const r = await api("/api/director/test", {}); toast(r.ok ? `AI director connected (${r.model})` : `Test failed: ${r.error}`, !r.ok); }
    catch (e) { toast(e.message, true); }
    ui.testing = false; return refresh(true);
  }
  if (t.closest("#nav")) $("#side").classList.remove("open");
  if (t.id === "camp-research" || t.id === "camp-quick") {
    const f = $("#campaign-form");
    if (t.id === "camp-quick") {
      const link = f.elements.quick_link.value.trim();
      if (!/^https?:\/\//.test(link)) return toast("Paste a link that starts with https://", true);
      const live = /\/live\/?$|twitch\.tv\/(?!videos)/i.test(link);
      if (live && !f.elements.live_url.value) f.elements.live_url.value = link;
      else if (!f.elements.source_links.value.includes(link)) f.elements.source_links.value = (f.elements.source_links.value.trim() + "\n" + link).trim();
    }
    const body = Object.fromEntries(new FormData(f).entries());
    const label = t.textContent;
    t.disabled = true; t.textContent = "Researching… (up to a minute)";
    try {
      const prof = await api("/api/campaign/research", body);
      f.elements.ai_profile.value = JSON.stringify(prof);
      $("#ai-profile").innerHTML = aiProfileCard(prof);
      const fill = (n, v) => { if (v && f.elements[n] && !f.elements[n].value) f.elements[n].value = v; };
      fill("name", prof.name);
      fill("creator", prof.creator);
      if (!f.elements.content_type.value && prof.content_type) { f.elements.content_type.value = prof.content_type; applyPreset(f, prof.content_type); }
      if (!f.elements.language.value && prof.language && [...f.elements.language.options].some((o) => o.value === prof.language)) f.elements.language.value = prof.language;
      if (prof.niche && (!f.elements.niche.value || f.elements.niche.value === f.elements.content_type.value)) f.elements.niche.value = prof.niche;
      fill("extra_hashtags", (prof.hashtags || []).join(" "));
      $("#campform-msg").textContent = "Filled in by the AI. Check the platforms you're allowed to post to, then " + (f.elements.original_id ? "Save." : "Create.");
      toast(`Researched with ${prof.searches || 0} web searches`);
      if (prof.cautions) setTimeout(() => toast(prof.cautions, true), 2700);
    } catch (e) { toast(e.message, true); }
    t.disabled = false; t.textContent = t.id === "camp-quick" ? label : label.replace("with AI", "again");
    return;
  }
  if ("aiTags" in t.dataset) {
    const f = $("#campaign-form"), prof = JSON.parse(f.elements.ai_profile.value || "{}");
    const cur = f.elements.extra_hashtags.value.split(/[\s,]+/).filter(Boolean);
    f.elements.extra_hashtags.value = [...new Set([...cur, ...(prof.hashtags || [])])].join(" ");
    return toast("Hashtags added. Save to keep them.");
  }
  if (t.dataset.tplEdit) { ui.brandEdit = t.dataset.tplEdit; ui.brandDraft = null; render.force = render.hard = true; render(); brandPreviewFromForm(); return; }
  if ("tplCancel" in t.dataset) { ui.brandEdit = null; ui.brandDraft = null; render.force = render.hard = true; return render(); }
  if (t.dataset.tplDefault || t.dataset.tplDel || t.dataset.assetDel) {
    if ((t.dataset.tplDel || t.dataset.assetDel) && !confirmInline(t, "Sure?")) return;
    try {
      if (t.dataset.tplDefault) await api("/api/brand/default", { id: t.dataset.tplDefault });
      if (t.dataset.tplDel) { await api("/api/brand/template/delete", { id: t.dataset.tplDel }); ui.brandEdit = null; }
      if (t.dataset.assetDel) await api("/api/brand/asset/delete", { id: t.dataset.assetDel });
      toast("Saved");
    } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.campDelete) { return askDeleteCampaign(t.dataset.campDelete); }
  if (t.dataset.liveDelete) { return askDeleteLive(t.dataset.liveDelete); }
  if (t.dataset.campNew) { ui.editCampaign = "new"; ui.newKind = t.dataset.campNew; render.force = render.hard = true; if (page() === "campaigns") { render(); window.scrollTo(0, 0); } return; }
  if (t.dataset.campEdit) { ui.editCampaign = t.dataset.campEdit; render.force = render.hard = true; if (page() === "campaigns") { render(); window.scrollTo(0, 0); } return; }
  if ("campCancel" in t.dataset) { ui.editCampaign = null; render.force = render.hard = true; return render(); }
  if (t.dataset.makeCampaign) { ui.make = { ...ui.make, campaign: t.dataset.makeCampaign }; }
  if (t.dataset.qtab) { ui.queueTab = t.dataset.qtab; render.force = render.hard = true; return render(); }
  if (t.dataset.qpl) { ui.queuePlatform = t.dataset.qpl; ui.queueProfile = "all"; render.force = render.hard = true; return render(); }
  if (t.dataset.profEdit) { ui.editProfile = t.dataset.profEdit; render.force = render.hard = true; render(); return window.scrollTo(0, 0); }
  if ("profCancel" in t.dataset) { ui.editProfile = null; render.force = render.hard = true; return render(); }
  if (t.dataset.profDel) {
    if (!confirmInline(t, "Delete profile?")) return;
    try { await api("/api/profiles/delete", { id: t.dataset.profDel }); ui.editProfile = null; toast("Profile deleted"); }
    catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.id === "settings-reset") {
    if (!confirmInline(t, "Reset all defaults?")) return;
    try { await api("/api/settings", { reset: true }); toast("Defaults reset to the recommended values"); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if ("pubAdd" in t.dataset) {
    const k = t.closest(".pub").dataset.k, [campaign, run, id] = k.split("/"), st = pubState(k);
    const rec = ui.recs[k];
    const picks = Object.entries(st.on).filter(([, on]) => on).map(([pl]) => {
      const o = rec.platforms.find((x) => x.platform === pl).options.find((x) => x.profile_id === st.choice[pl]);
      return o && !o.blocked && !o.queued ? { profile_id: o.profile_id, scheduled_at: o.scheduled_at } : null;  // caption = clip caption + profile hashtags
    }).filter(Boolean);
    t.disabled = true;
    try {
      const r = await api("/api/queue/add", { campaign, run, id, picks });
      toast(`Queued for ${r.added.map((q) => q.handle).join(", ")}`);
      delete ui.pub[k];
    } catch (e) { toast(e.message, true); t.disabled = false; }
    ui.recsSig = "";
    return refresh(true);
  }
  if (t.dataset.trendOpen) { ui.trendOpen = t.dataset.trendOpen; }
  if (t.dataset.trendRefresh) {
    ui.trendOpen = t.dataset.trendRefresh;
    try { await api("/api/trends/refresh", { campaign: t.dataset.trendRefresh }); toast("Searching what's hot… about a minute"); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.trendSave) {
    const cid = t.dataset.trendSave;
    try { await api("/api/trends/save", { campaign: cid, notes: $(`[data-trend-notes="${cid}"]`).value }); toast("Notes saved"); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.trendRivalAdd || t.dataset.trendRivalDel) {
    ev.preventDefault();
    const [cid, handle] = (t.dataset.trendRivalAdd || t.dataset.trendRivalDel).split("|");
    ui.trendOpen = cid;
    const cur = ((S.trends || {})[cid] || {}).rivals || [];
    const next = t.dataset.trendRivalAdd ? [...cur, handle] : cur.filter((r) => r !== handle);
    try { await api("/api/trends/save", { campaign: cid, rivals: next }); toast(t.dataset.trendRivalAdd ? `Watching ${handle}` : `Stopped watching ${handle}`); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.ttConnect) {
    try { const r = await api("/api/tiktok/connect", { profile_id: t.dataset.ttConnect }); window.location.href = r.url; }
    catch (e) { toast(e.message, true); }
    return;
  }
  if (t.dataset.ttDisconnect) {
    if (!confirmInline(t, "Disconnect?")) return;
    try { await api("/api/tiktok/disconnect", { profile_id: t.dataset.ttDisconnect }); toast("TikTok disconnected"); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  const qEl = t.closest(".qitem");
  if (qEl && ("qRetry" in t.dataset || "qCopyRo" in t.dataset)) {
    const q = (S.queue || []).find((x) => x.id === qEl.dataset.q);
    if ("qCopyRo" in t.dataset) { await navigator.clipboard.writeText(q ? q.caption : ""); t.textContent = "Copied"; return; }
    try { await api("/api/queue/retry", { id: qEl.dataset.q }); toast("Back in the queue"); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (qEl) {
    const qid = qEl.dataset.q, q = (S.queue || []).find((x) => x.id === qid);
    try {
      if ("qCopy" in t.dataset) { await navigator.clipboard.writeText($("[data-q-caption]", qEl).value); t.textContent = "Copied"; return; }
      if ("qSkip" in t.dataset) { await api("/api/queue/update", { id: qid, status: "skipped" }); toast("Skipped"); }
      if ("qSendNow" in t.dataset) {
        t.disabled = true; t.textContent = "Sending…";
        await api("/api/queue/send-now", { id: qid });
        toast(q && q.platform === "tiktok" ? "Sending now · it lands in the TikTok inbox in a minute" : "Sending now");
        setTimeout(() => refresh(true), 4000);
      }
      if ("qStory" in t.dataset) { await api("/api/queue/story", { id: qid }); toast("Marked as a story · moved to Posted"); }
      if ("qUnstory" in t.dataset) { await api("/api/queue/story", { id: qid, undo: true }); toast("Back where it was"); }
      if ("qRestore" in t.dataset) { await api("/api/queue/update", { id: qid, status: "planned" }); toast("Back in the queue"); }
      if ("qRemove" in t.dataset) { if (!confirmInline(t, "Remove?")) return; await api("/api/queue/remove", { id: qid }); toast("Removed"); }
      if ("qPosted" in t.dataset) { await api("/api/queue/posted", { id: qid, url: $("[data-q-url]", qEl).value.trim() }); toast(`Logged ${q ? q.handle : ""} post`); }
    } catch (e) { return toast(e.message, true); }
    return refresh(true);
  }
  if (t.dataset.gotoCampaign) { ui.reviewCampaign = t.dataset.gotoCampaign; ui.reviewTab = "all"; }
  if (t.dataset.src) { readMakeForm($("#make-form")); ui.srcMode = t.dataset.src; render.force = true; return render(); }
  if (t.dataset.tab) { ui.reviewTab = t.dataset.tab; ui.reviewPage = 0; render.force = render.hard = true; return render(); }
  if (t.dataset.page) { ui.reviewPage += +t.dataset.page; render.force = render.hard = true; render(); return window.scrollTo(0, 0); }
  const cardEl = t.closest(".card");
  if (cardEl) {
    const key = { campaign: cardEl.dataset.c, run: cardEl.dataset.r, id: cardEl.dataset.id };
    try {
      if (t.dataset.status) {
        const cur = allClips().find((c) => c.id === key.id && c.run === key.run);
        const next = cur && cur.status === t.dataset.status ? "needs_review" : t.dataset.status;
        const r = await api("/api/clip/status", { ...key, status: next });
        const aq = r.auto_queue;
        if (aq && aq.added.length) toast(`Approved · queued for ${aq.added.map((q) => `${q.handle} ${slotLabel(q.scheduled_at)}`).join(", ")}`
                                         + (aq.why ? ` · not queued: ${aq.why}` : ""));
        else if (aq && aq.why) toast(`Approved · not queued: ${aq.why}`, true);
        else toast(next === "needs_review" ? "Moved back to review" : STATUS_LABEL[next]);
        return refresh(true);
      }
      if ("editApply" in t.dataset) {
        const k = `${key.campaign}/${key.run}/${key.id}`, prompt = ($("[data-edit-prompt]", cardEl) || {}).value || "";
        await api("/api/clip/edit", { ...key, prompt });
        delete ui.editDraft[k]; ui.editOpen[k] = true;
        toast("Editing… the new version replaces this one when it's ready");
        return refresh(true);
      }
      if ("editUndo" in t.dataset) { await api("/api/clip/undo", key); toast("Back to the previous version"); return refresh(true); }
      if (t.dataset.editExample) {
        const ta = $("[data-edit-prompt]", cardEl), k = `${key.campaign}/${key.run}/${key.id}`;
        ta.value = (ta.value.trim() ? ta.value.trim() + ". " : "") + t.dataset.editExample;
        ui.editDraft[k] = ta.value; ta.focus(); return;
      }
      if ("copy" in t.dataset) { await navigator.clipboard.writeText($("[data-caption]", cardEl).value); t.textContent = "Copied"; return; }
      if ("openPost" in t.dataset) { cardEl.classList.toggle("posting"); $("[data-url]", cardEl).focus(); return; }
      if ("savePost" in t.dataset) {
        const [platform, profile_id] = $("[data-platform]", cardEl).value.split("|");
        await api("/api/posted", { ...key, platform, profile_id, url: $("[data-url]", cardEl).value });
        toast("Post logged");
        return refresh(true);
      }
    } catch (e) { return toast(e.message, true); }
  }
  if (t.id === "camp-add") {
    const ta = $("#camp-form textarea");
    try {
      const data = JSON.parse(ta.value || '{"campaigns":[]}');
      data.campaigns = data.campaigns || [];
      let id = "new-campaign", n = 2;
      while (data.campaigns.some((c) => c.id === id)) id = `new-campaign-${n++}`;
      data.campaigns.push({ ...TEMPLATE, id });
      ta.value = JSON.stringify(data, null, 2);
      $("#camp-msg").textContent = "Template added at the end. Fill it in, then Save.";
    } catch (e) { $("#camp-msg").textContent = "Fix the JSON first: " + e.message; }
  }
});

function applyPreset(f, key) {
  // fill length/layout/niche from the content type, unless you already changed them from the previous preset
  const CT = S.content_types || {}, prevKey = f.dataset.preset, prev = CT[prevKey] || null, next = CT[key];
  f.dataset.preset = key;
  if (!next) return;
  const isNew = !f.elements.original_id;
  const set = (name, val, prevVal) => {
    const el = f.elements[name];
    if (el && (el.value === "" || (prev && String(el.value) === String(prevVal)) || (!prev && isNew && name !== "niche"))) el.value = val;
  };
  set("min_seconds", next.min_seconds, prev && prev.min_seconds);
  set("max_seconds", next.max_seconds, prev && prev.max_seconds);
  set("layout", next.layout, prev && prev.layout);
  if (key !== "other") set("niche", key, prevKey);
  f.elements.clip_guidance.placeholder = next.guidance || "Describe the moments you want.";
  f.elements.keywords.placeholder = next.keywords.slice(0, 8).join(", ") || "pop, red flag, i'm out";
  $("#campform-msg").textContent = `Applied ${next.label} defaults. Adjust anything below.`;
}

function readLiveDraft() {
  const f = $("#live-edit-form");
  if (f) ui.liveDraft = Object.fromEntries(new FormData(f).entries());
}
function moveCamBox(v) {
  const b = $("#campick .cambox"), [x, y, w, h] = String(v).split(",").map(Number);
  if (b && [x, y, w, h].every((n) => n >= 0 && n <= 1)) Object.assign(b.style, { left: x * 100 + "%", top: y * 100 + "%", width: w * 100 + "%", height: h * 100 + "%" });
}
// drag a rectangle on the frame to set the face cam box
document.addEventListener("pointerdown", (ev) => {
  const pick = ev.target.closest && ev.target.closest("#campick");
  if (!pick || !pick.querySelector("img")) return;
  ev.preventDefault();
  const r = pick.getBoundingClientRect(), clamp = (n) => Math.min(1, Math.max(0, n));
  const x0 = clamp((ev.clientX - r.left) / r.width), y0 = clamp((ev.clientY - r.top) / r.height);
  const move = (e) => {
    const x1 = clamp((e.clientX - r.left) / r.width), y1 = clamp((e.clientY - r.top) / r.height);
    const v = [Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0)].map((n) => n.toFixed(3)).join(",");
    const inp = $("#live-edit-form [name=cam]");
    if (inp) inp.value = v;
    moveCamBox(v);
  };
  const up = () => { document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up); readLiveDraft(); };
  document.addEventListener("pointermove", move);
  document.addEventListener("pointerup", up);
});

/* ---------- confirmation box (no browser dialogs) */
function drawModal() {
  let el = document.getElementById("modal");
  if (!el) { document.body.insertAdjacentHTML("beforeend", '<div id="modal"></div>'); el = document.getElementById("modal"); }
  const m = ui.modal;
  el.className = m ? "modal open" : "modal";
  el.innerHTML = m ? `<div class="modal-back" data-modal-close></div>
    <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="modal-title"><h2 id="modal-title">${esc(m.title)}</h2>${m.body}
      <div class="row" style="justify-content:flex-end;margin-top:18px"><button class="btn" data-modal-close>Cancel</button>
      <button class="btn danger" data-modal-ok>${esc(m.ok)}</button></div></div>` : "";
  if (m) el.querySelector("[data-modal-close].btn").focus();
}
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

async function askDeleteCampaign(id) {
  let i;
  try { i = (await api("/api/campaign/delete", { id })).confirm; } catch (e) { return toast(e.message, true); }
  const rec = i.watches.filter((w) => w.state !== "stopped");
  const items = [];
  if (rec.length) items.push(`<li class="warn-t"><b>Stops ${plural(rec.length, "live stream that's running", "live streams that are running")}:</b> ${rec.map((w) => esc(w.name)).join(", ")}. Their raw footage is deleted.</li>`);
  if (i.watches.length > rec.length) items.push(`<li>Removes ${plural(i.watches.length - rec.length, "stopped live stream", "stopped live streams")} and its footage.</li>`);
  if (i.jobs.length) items.push(`<li class="warn-t"><b>Cancels ${plural(i.jobs.length, "clip job", "clip jobs")}</b> (${i.jobs.filter((j) => j.status === "running").length} running now): ${i.jobs.map((j) => esc(j.label)).join(" · ")}</li>`);
  if (i.planned_posts) items.push(`<li>Takes ${plural(i.planned_posts, "planned post", "planned posts")} out of the publishing queue.</li>`);
  items.push(`<li>Keeps your posts and earnings history.</li>`);
  const files = i.clips || i.clips_gb || i.sources_gb;
  const body = `<p class="small" style="margin:0 0 8px">This removes the project${rec.length || i.jobs.length ? " and stops what's running for it" : ""}:</p><ul class="impact">${items.join("")}</ul>
    ${files ? `<label class="chk" style="margin-top:10px"><input type="checkbox" id="del-files"> Also delete its ${plural(i.clips, "clip", "clips")} and downloaded videos from disk (${(i.clips_gb + i.sources_gb).toFixed(2)} GB)</label>` : ""}
    <p class="hint" style="margin:10px 0 0">This can't be undone.</p>`;
  ui.modal = { title: `Delete “${i.name}”?`, body, ok: rec.length || i.jobs.length ? "Stop and delete" : "Delete",
    onOk: async () => {
      const r = await api("/api/campaign/delete", { id, force: true, delete_files: !!($("#del-files") || {}).checked });
      ui.editCampaign = null;
      toast(`Deleted ${i.name}` + (r.cancelled_jobs ? ` · ${plural(r.cancelled_jobs, "job", "jobs")} cancelled` : ""));
      await refresh(true);
    } };
  drawModal();
}

async function askDeleteLive(id) {
  let i;
  try { i = (await api("/api/live/delete", { id })).confirm; } catch (e) { return toast(e.message, true); }
  const items = [];
  if (i.state !== "stopped") items.push(`<li class="warn-t"><b>It's ${esc(i.state === "recording" ? "recording" : "running")} now.</b> Recording stops.</li>`);
  if (i.jobs.length) items.push(`<li class="warn-t"><b>Cancels ${plural(i.jobs.length, "clip job", "clip jobs")}</b> for its footage (${i.jobs.filter((j) => j.status === "running").length} running now).</li>`);
  items.push(`<li>Deletes ${i.footage_gb} GB of raw footage.</li>`, `<li>Keeps the clips already made.</li>`);
  ui.modal = { title: `Delete live stream “${i.name}”?`, body: `<ul class="impact">${items.join("")}</ul><p class="hint" style="margin:10px 0 0">This can't be undone.</p>`,
    ok: i.state !== "stopped" || i.jobs.length ? "Stop and delete" : "Delete",
    onOk: async () => { await api("/api/live/delete", { id, force: true }); toast(`Deleted ${i.name}`); await refresh(true); } };
  drawModal();
}

document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && ui.modal) { ui.modal = null; drawModal(); } });

function confirmAutopost() {
  // switching it on publishes to your accounts without asking each time, so say what will happen first
  const a = S.autopost || {};
  ui.modal = { title: "Turn on auto-posting?", ok: "Turn on",
    body: `<ul class="impact"><li>Queued clips are published to your linked accounts at their scheduled times, without asking each time.</li>
      <li>Right now that's <b>${plural(a.will_post || 0, "post", "posts")}</b>${a.held ? `; ${a.held} more stay held back (see the queue for why)` : ""}.</li>
      <li>TikTok accounts connected for free drafts get each clip in their TikTok inbox; you paste the caption and press Post.${a.key ? ` Through Upload-Post, TikTok is ${a.tiktok_mode === "drafts" ? "sent to drafts" : "posted publicly"}.` : ""}</li>
      <li>You can switch it off here at any time; uploads already sent can't be pulled back from here.</li></ul>`,
    onOk: async () => { const r = await api("/api/autopost", { enabled: true }); toast(r.enabled ? "Auto-posting is on" : "Not switched on"); await refresh(true); } };
  drawModal();
  return false;  // the box does the switching
}

function confirmInline(btn, question) {
  // two-step confirm without a browser dialog: first click arms the button for 4 s
  if (btn.dataset.armed) return true;
  const label = btn.textContent;
  btn.dataset.armed = "1"; btn.textContent = question;
  setTimeout(() => { delete btn.dataset.armed; btn.textContent = label; }, 4000);
  return false;
}

document.addEventListener("change", async (ev) => {
  const el = ev.target;
  if (el.id === "autopost-toggle") {
    if (el.checked && !confirmAutopost()) { el.checked = false; return; }
    try { const r = await api("/api/autopost", { enabled: el.checked }); toast(r.enabled ? "Auto-posting is on" : "Auto-posting is off"); }
    catch (e) { el.checked = !el.checked; toast(e.message, true); }
    return refresh(true);
  }
  if (el.dataset.pubOn || el.dataset.pubProfile) {
    const k = el.closest(".pub").dataset.k, st = pubState(k);
    if (el.dataset.pubOn) st.on[el.dataset.pubOn] = el.checked;
    else { st.choice[el.dataset.pubProfile] = el.value; st.on[el.dataset.pubProfile] = true; }
    el.closest(".pub").innerHTML = pubPanel(k);
    return;
  }
  if (el.id === "brand-upload" && el.files[0]) {
    const file = el.files[0];
    if (file.size > 8 * 1024 * 1024) return toast("Images must be under 8 MB", true);
    const data = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = rej; r.readAsDataURL(file); });
    try { await api("/api/brand/upload", { name: file.name, data }); toast(`Uploaded ${file.name}`); } catch (e) { toast(e.message, true); }
    return refresh(true);
  }
  if (el.closest("#brand-form")) { brandPreviewFromForm(); return; }
  if (el.closest("#campaign-form")) {
    const f = el.closest("#campaign-form");
    if (el.name === "kind") f.classList.toggle("own", el.value === "content");
    if (el.name === "content_type") applyPreset(f, el.value);
    return;
  }
  if (el.id === "q-prof") { ui.queueProfile = el.value; render.force = render.hard = true; return render(); }
  if (el.matches("[data-q-time], [data-q-caption]")) {
    const qid = el.closest(".qitem").dataset.q;
    try {
      if (el.matches("[data-q-time]")) {
        const d = new Date(el.value);
        if (isNaN(d)) throw new Error("Pick a date and time");
        await api("/api/queue/update", { id: qid, scheduled_at: d.toISOString() }); toast("Rescheduled");
        el.blur(); return refresh(true);
      }
      await api("/api/queue/update", { id: qid, caption: el.value }); toast("Caption saved");
    } catch (e) { toast(e.message, true); }
    return;
  }
  if (el.id === "rv-camp") { ui.reviewCampaign = el.value; ui.reviewPage = 0; render.force = render.hard = true; return render(); }
  if (el.closest("#live-edit-form")) {
    readLiveDraft();
    if (el.name === "layout") { render.force = render.hard = true; render(); }
    if (el.name === "cam") moveCamBox(el.value);
    return;
  }
  if (el.closest("#live-form")) {
    const fd = new FormData(el.closest("#live-form"));
    for (const [k, v] of fd.entries()) ui.live[k] = v;
    if (el.name === "campaign") { const c = S.campaigns.find((x) => x.id === el.value) || {}; ui.live = { campaign: el.value, url: c.live_url || "", name: c.name || "" }; }
    if (el.name === "campaign" || el.name === "layout") { render.force = true; render(); }
    return;
  }
  if (el.closest("#make-form")) {
    readMakeForm(el.closest("#make-form"));
    if (el.name === "layout" || el.name === "crop_x" || el.name === "campaign") { render.force = true; render(); }
    return;
  }
  if (el.matches("[data-caption]")) {
    const c = el.closest(".card");
    try { await api("/api/clip/caption", { campaign: c.dataset.c, run: c.dataset.r, id: c.dataset.id, post_caption: el.value }); toast("Caption saved"); }
    catch (e) { toast(e.message, true); }
    return;
  }
  const tr = el.closest("tr[data-row]");
  if (tr && el.dataset.f) {
    try {
      await api("/api/posts/update", { row: +tr.dataset.row, clip_id: tr.dataset.clip, [el.dataset.f]: el.value });
      toast("Saved");
      refresh(true);
    } catch (e) { toast(e.message, true); }
  }
});

document.addEventListener("toggle", (ev) => {
  const d = ev.target;
  if (d.matches && d.matches("details.edit")) ui.editOpen[d.dataset.k] = d.open;
}, true);

document.addEventListener("input", (ev) => {
  if (ev.target.matches("[data-edit-prompt]")) { ui.editDraft[ev.target.closest("details.edit").dataset.k] = ev.target.value; return; }
  if (ev.target.closest("#brand-form")) { brandPreviewFromForm(); }
  if (ev.target.name === "crop_x") { const s = ev.target.closest("label").querySelector("span"); s.textContent = `Crop position · ${ev.target.value}`; }
});

document.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  // getAttribute, not form.id: a field named "id" (the hidden id in the profile and brand forms) replaces form.id
  const fid = form.getAttribute("id");
  try {
    if (fid === "make-form") {
      readMakeForm(form);
      const spec = { ...ui.make };
      if (ui.srcMode === "folder") delete spec.url; else delete spec.source;
      if (!spec.whisper_model) spec.whisper_model = transcribeDefault();
      if (spec.whisper_model === "cloud") { spec.engine = "groq"; delete spec.whisper_model; }
      const job = await api("/api/jobs", spec);
      toast(`Job queued for ${job.campaign}`);
      return refresh(true);
    }
    if (fid === "live-edit-form") {
      const body = Object.fromEntries(new FormData(form).entries());
      for (const k of ["auto_clip", "auto_chat", "auto_words", "auto_loud"]) if (form[k]) body[k] = form[k].checked;
      const w = await api("/api/live/update", { id: form.dataset.id, ...body });
      toast(`Saved ${w.config.name || "watch"}` + (w.state === "resolving" || w.state === "starting" ? " · recording restarted" : " · applies from the next clips"));
      ui.liveEdit = null; ui.liveDraft = null;
      return refresh(true);
    }
    if (fid === "live-form") {
      const fd = new FormData(form);
      for (const [k, v] of fd.entries()) ui.live[k] = v;
      const links = String(ui.live.url || "").split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
      if (!links.length) throw new Error("Paste at least one live link");
      const started = [], failed = [];
      for (const url of links) {
        const name = links.length > 1 ? channelName(url) : ui.live.name;
        try { const w = await api("/api/live/start", { ...ui.live, url, name }); started.push(w.config.name || w.config.campaign); }
        catch (e) { failed.push(`${channelName(url)}: ${e.message}`); }
      }
      if (started.length) toast(`Watching ${started.join(", ")}` + (failed.length ? ` · ${failed.length} failed` : ""), !!failed.length);
      if (failed.length) setTimeout(() => toast(failed.join(" · "), true), started.length ? 2700 : 0);
      if (started.length) ui.live = { campaign: ui.live.campaign };
      return refresh(true);
    }
    if (fid === "brand-form") {
      const t = await api("/api/brand/template/save", brandFormValues(form));
      toast(`Saved ${t.name}`); ui.brandEdit = null; ui.brandDraft = null;
      return refresh(true);
    }
    if (fid === "campaign-form") {
      const fd = new FormData(form), body = Object.fromEntries(fd.entries());
      body.platforms = fd.getAll("platforms");
      const c = await api("/api/campaign/save", body);
      toast(`Saved ${c.name}`);
      ui.editCampaign = null; ui.make = { ...ui.make, campaign: c.id };
      return refresh(true);
    }
    if (fid === "profile-form") {
      const fd = new FormData(form), body = Object.fromEntries(fd.entries());
      body.campaigns = fd.getAll("campaigns");
      body.autopost = form.autopost ? form.autopost.checked : true;
      const p = await api("/api/profiles/save", body);
      toast(`Saved ${p.handle}`);
      ui.editProfile = null;
      return refresh(true);
    }
    if (fid === "alerts-form") {
      await api("/api/alerts", { topic: form.topic.value.trim(), enabled: form.enabled.checked });
      toast(form.enabled.checked ? "Alerts on. Send a test to check your phone." : "Alerts saved (off)");
      return refresh(true);
    }
    if (fid === "autopost-form") {
      await api("/api/autopost", { tiktok_mode: form.tiktok_mode.value, rights_check: form.rights_check.value });
      toast("Auto-posting settings saved");
      return refresh(true);
    }
    if (fid === "settings-form") {
      const fd = new FormData(form), body = { daily_cap: {} };
      for (const [k, v] of fd.entries()) { if (k.startsWith("cap_")) body.daily_cap[k.slice(4)] = v; else body[k] = v; }
      body.one_profile_per_platform = form.one_profile_per_platform.checked;
      body.track_views = form.track_views.checked;
      body.queue_on_approve = form.queue_on_approve.checked;
      await api("/api/settings", body);
      toast("Defaults saved");
      return refresh(true);
    }
    if (form.dataset.target) {
      const fd = new FormData(form), platform_cpm = {};
      for (const [k, v] of fd.entries()) if (k.startsWith("cpm_")) platform_cpm[k.slice(4)] = v;
      await api("/api/campaign/targeting", { id: form.dataset.target, niche: fd.get("niche"), platform_cpm });
      toast("Campaign targeting saved");
      return refresh(true);
    }
    if (fid === "camp-form") {
      const text = form.text.value;
      try { JSON.parse(text); } catch (e) { $("#camp-msg").textContent = "Not valid JSON: " + e.message; return; }
      await api("/api/campaigns", { text });
      toast("Campaigns saved");
      return refresh(true);
    }
  } catch (e) {
    if (fid === "camp-form") $("#camp-msg").textContent = e.message;
    toast(e.message, true);
  }
});

window.addEventListener("hashchange", () => { render.force = render.hard = true; render(); $("#main").focus({ preventScroll: true }); window.scrollTo(0, 0); });
setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }, 1000);
(function loop() {
  const busy = S && S.jobs.some((j) => j.status === "running" || j.status === "queued");
  setTimeout(() => refresh().then(loop), busy ? 3000 : 15000);
})();
refresh(true);

// How to: search as you type
document.addEventListener("input", (ev) => {
  if (ev.target.id !== "howto-q") return;
  ui.howtoQ = ev.target.value;
  const pos = ev.target.selectionStart;
  render.force = render.hard = true; render();
  const el = document.getElementById("howto-q");
  if (el) { el.focus(); el.setSelectionRange(pos, pos); }
});

// C while watching a live stream = Clip now
document.addEventListener("keydown", (ev) => {
  if (!lv.wid || ev.key.toLowerCase() !== "c" || ev.ctrlKey || ev.metaKey || ev.altKey) return;
  if (ev.target.closest && ev.target.closest("input, textarea, select, [contenteditable]")) return;
  const b = document.querySelector(`[data-clip-now="${lv.wid}"]`);
  if (b && !b.disabled) { ev.preventDefault(); b.click(); }
});

// one clip plays at a time: starting a video pauses any other that's playing
document.addEventListener("play", (ev) => {
  if (!(ev.target instanceof HTMLMediaElement)) return;
  document.querySelectorAll("video, audio").forEach((m) => { if (m !== ev.target && !m.paused) m.pause(); });
}, true);

// keep a project's "What's hot" open across page refreshes
document.addEventListener("toggle", (ev) => {
  const d = ev.target;
  if (d.classList && d.classList.contains("trend")) ui.trendOpen = d.open ? d.dataset.trend : (ui.trendOpen === d.dataset.trend ? null : ui.trendOpen);
}, true);
