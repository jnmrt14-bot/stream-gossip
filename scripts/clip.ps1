<#
Clip Agent v2 - one command to turn a campaign video into post-ready vertical clips.

  .\scripts\clip.ps1 -Setup                                   # first time: build image + create data\campaigns.json
  .\scripts\clip.ps1 -Campaign example-gta6 -File "C:\path\video.mp4"
  .\scripts\clip.ps1 -Campaign example-gta6 -Url "https://www.youtube.com/watch?v=..."
  .\scripts\clip.ps1 -Campaign example-gta6 -File video.mp4 -Layout split -Cam "0.0,0.56,0.37,0.44"
  .\scripts\clip.ps1 -Test                                    # run the unit tests in the container
  .\scripts\clip.ps1 -Update                                  # newest yt-dlp + Deno (fixes YouTube "format not available"), restarts the dashboard
  .\scripts\clip.ps1 -Dashboard                               # start the dashboard at http://127.0.0.1:8770
  .\scripts\clip.ps1 -StopDashboard
  .\scripts\clip.ps1 -Watchdog                                # phone alert if the dashboard goes down (Windows task, every 5 min)
  .\scripts\clip.ps1 -StopWatchdog
  .\scripts\clip.ps1 -SetKey                                  # turn on the AI director (key typed hidden, saved to .env)
  .\scripts\clip.ps1 -SetKey -Provider openai -Model gpt-4.1-mini
  .\scripts\clip.ps1 -SetKey -Provider groq                    # fast cloud transcription (Groq, ~$0.04 per audio hour)
  .\scripts\clip.ps1 -SetKey -Provider uploadpost              # auto-posting to TikTok / Instagram through Upload-Post
  .\scripts\clip.ps1 -SetKey -Provider tiktok                  # free TikTok drafts: your TikTok app's client key + secret
  .\scripts\clip.ps1 -Bench -File "C:\path\video.mp4"         # how fast is transcription on this PC (and Groq)?

Works in Windows PowerShell 5.1. Only needs Docker Desktop running.
#>
param(
    [switch]$Setup,
    [switch]$Update,
    [switch]$Test,
    [switch]$Dashboard,
    [switch]$StopDashboard,
    [switch]$Watchdog,
    [switch]$StopWatchdog,
    [switch]$SetKey,
    [ValidateSet("anthropic", "openai", "groq", "uploadpost", "tiktok")][string]$Provider = "anthropic",
    [switch]$Bench,
    [int]$Seconds = 300,
    [string]$Model = "",
    [string]$Campaign,
    [string]$File,
    [string]$Url,
    [int]$Clips = 5,
    [ValidateSet("", "fit", "crop", "split")][string]$Layout = "",
    [string]$Cam = "",
    [double]$CropX = 0.5,
    [ValidateSet("auto", "on", "off")][string]$Director = "auto",
    [string]$WhisperModel = "small",
    [string]$Language = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$compose = @("compose", "-f", "compose.clipper.yaml")

if ($Setup) {
    & docker @compose build
    if ($LASTEXITCODE -ne 0) { throw "Image build failed" }
    & docker @compose run --rm clipper init
    Write-Host "Edit data\campaigns.json with the campaigns you joined, then run with -Campaign." -ForegroundColor Cyan
    exit 0
}
function Set-EnvValue([string]$Path, [string]$Name, [string]$Value) {
    $lines = @()
    if (Test-Path -LiteralPath $Path) { $lines = @(Get-Content -LiteralPath $Path -Encoding UTF8) }
    $found = $false
    $out = foreach ($l in $lines) {
        if ($l -match ("^\s*" + [regex]::Escape($Name) + "\s*=")) { $found = $true; if ($Value -ne "") { "$Name=$Value" } }
        else { $l }
    }
    if (-not $found -and $Value -ne "") { $out = @($out) + "$Name=$Value" }
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($Path, [string[]]@($out), $utf8)
}

function Read-Secret([string]$Prompt) {
    $secure = Read-Host -AsSecureString $Prompt
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

if ($SetKey -and $Provider -eq "tiktok") {
    # two values from developers.tiktok.com -> your app -> Sandbox -> Credentials
    $envPath = Join-Path $root ".env"
    $ck = Read-Secret "Paste your TikTok app's Client key, then press Enter"
    $cs = Read-Secret "Paste your TikTok app's Client secret, then press Enter"
    if ($ck.Length -lt 10 -or $ck -match "\s" -or $cs.Length -lt 16 -or $cs -match "\s") { throw "Those don't look like TikTok app keys. Nothing was saved." }
    Set-EnvValue $envPath "TIKTOK_CLIENT_KEY" $ck
    Set-EnvValue $envPath "TIKTOK_CLIENT_SECRET" $cs
    $ck = $null; $cs = $null
    Write-Host "Saved to .env (not shown). .env is git-ignored; never commit or share it." -ForegroundColor Green
    $running = & docker @compose ps -q dashboard 2>$null
    if ($running) {
        & docker @compose up -d --force-recreate dashboard | Out-Null
        Write-Host "Dashboard restarted. Open http://127.0.0.1:8770 -> Settings -> edit a TikTok profile -> Connect TikTok." -ForegroundColor Green
    } else {
        Write-Host "Start the dashboard with: .\scripts\clip.ps1 -Dashboard" -ForegroundColor Cyan
    }
    exit 0
}

if ($SetKey) {
    $envPath = Join-Path $root ".env"
    $label = switch ($Provider) {
        "anthropic" { "Anthropic API key (starts with sk-ant-)" }
        "openai"    { "OpenAI API key (starts with sk-)" }
        "groq"      { "Groq API key (starts with gsk_, from console.groq.com/keys)" }
        "uploadpost" { "Upload-Post API key (upload-post.com -> API keys)" }
    }
    $secure = Read-Host -AsSecureString "Paste your $label, then press Enter"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if ($key.Length -lt 20 -or $key -match "\s") { throw "That doesn't look like an API key. Nothing was saved." }
    if ($Provider -eq "groq") {
        Set-EnvValue $envPath "GROQ_API_KEY" $key           # transcription only; the AI director key is untouched
    } elseif ($Provider -eq "uploadpost") {
        Set-EnvValue $envPath "UPLOAD_POST_API_KEY" $key    # auto-posting; switch it on in Review & post
    } elseif ($Provider -eq "anthropic") {
        Set-EnvValue $envPath "ANTHROPIC_API_KEY" $key
        Set-EnvValue $envPath "OPENAI_API_KEY" ""          # one director provider at a time, so it's clear which is used
        Set-EnvValue $envPath "CLIPPER_LLM_MODEL" $Model    # empty = provider default
    } else {
        Set-EnvValue $envPath "OPENAI_API_KEY" $key
        Set-EnvValue $envPath "ANTHROPIC_API_KEY" ""
        Set-EnvValue $envPath "CLIPPER_LLM_MODEL" $Model
    }
    $key = $null
    Write-Host "Saved to .env (key not shown). .env is git-ignored; never commit or share it." -ForegroundColor Green
    $running = & docker @compose ps -q dashboard 2>$null
    if ($running) {
        & docker @compose up -d --force-recreate dashboard | Out-Null
        Write-Host "Dashboard restarted with the new key. Open http://127.0.0.1:8770." -ForegroundColor Green
    } else {
        Write-Host "Start the dashboard with: .\scripts\clip.ps1 -Dashboard" -ForegroundColor Cyan
    }
    exit 0
}

if ($Update) {
    Write-Host "Rebuilding the image with the newest yt-dlp and Deno (a few minutes)..." -ForegroundColor Cyan
    & docker @compose build --pull --build-arg ("YTDLP_REFRESH=" + (Get-Date -Format "yyyyMMddHHmm"))
    if ($LASTEXITCODE -ne 0) { throw "Image build failed" }
    & docker @compose up -d --force-recreate dashboard
    if ($LASTEXITCODE -ne 0) { throw "Dashboard failed to start" }
    Write-Host "Installed versions (yt-dlp, then Deno):"
    & docker @compose run --rm --entrypoint sh clipper -c 'yt-dlp --version; deno --version | head -1'
    Write-Host "Updated. The dashboard restarted; live watches pick up again on their own." -ForegroundColor Green
    exit 0
}

if ($Dashboard) {
    & docker @compose up -d --force-recreate dashboard
    if ($LASTEXITCODE -ne 0) { throw "Dashboard failed to start (run -Setup first?)" }
    Start-Sleep -Seconds 2
    Write-Host "Dashboard: http://127.0.0.1:8770" -ForegroundColor Green
    Start-Process "http://127.0.0.1:8770"
    exit 0
}
if ($StopDashboard) {
    & docker @compose stop dashboard
    exit $LASTEXITCODE
}
if ($Watchdog) {
    # a Windows task checks the dashboard every 5 minutes and alerts your phone if it's down (see scripts\watchdog.ps1)
    $vbs = Join-Path $PSScriptRoot "watchdog.vbs"
    $action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument ('"' + $vbs + '"')
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "Clip Agent watchdog" -Action $action -Trigger $trigger -Settings $settings `
        -Description "Alerts your phone (ntfy) when the Clip Agent dashboard stops answering." -Force | Out-Null
    Write-Host "Watchdog on: checks http://127.0.0.1:8770 every 5 minutes while you're signed in to Windows." -ForegroundColor Green
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "watchdog.ps1") -TestAlert
    exit 0
}
if ($StopWatchdog) {
    Unregister-ScheduledTask -TaskName "Clip Agent watchdog" -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Watchdog off." -ForegroundColor Green
    exit 0
}
if ($Test) {
    & docker @compose run --rm --entrypoint python clipper -m unittest discover -s tests -v
    exit $LASTEXITCODE
}
function Get-DataPath([string]$Path, [string]$Sub) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Video not found: $Path  (tip: drag the file from Explorer into this window to paste its full path)"
    }
    $full = (Resolve-Path -LiteralPath $Path).Path
    $dataDir = (Resolve-Path ".\data").Path
    if (-not $full.StartsWith($dataDir, [System.StringComparison]::OrdinalIgnoreCase)) {
        $dest = Join-Path $dataDir ("campaign_sources\" + $Sub)
        New-Item -ItemType Directory -Force $dest | Out-Null
        Copy-Item -LiteralPath $full -Destination $dest -Force
        $full = Join-Path $dest (Split-Path -Leaf $full)
        Write-Host "Copied source into $dest"
    }
    return "/data/" + $full.Substring($dataDir.Length).TrimStart("\").Replace("\", "/")
}

if ($Bench) {
    if (-not $File) { throw "Pass -File <video> to benchmark (a few minutes of speech is enough)." }
    $inside = Get-DataPath $File "bench"
    & docker @compose run --rm clipper bench --input $inside --seconds $Seconds
    exit $LASTEXITCODE
}

if (-not $Campaign) { throw "Pass -Campaign <id> (from data\campaigns.json), or -Setup the first time." }
if (-not $File -and -not $Url) { throw "Pass -File <video> or -Url <link>." }

$args2 = @("run", "--rm", "clipper", "make", "--campaign", $Campaign, "--clips", "$Clips",
           "--director", $Director, "--whisper-model", $WhisperModel, "--crop-x", "$CropX")
if ($Layout) { $args2 += @("--layout", $Layout) }
if ($Cam) { $args2 += @("--cam", $Cam) }
if ($Language) { $args2 += @("--language", $Language) }

if ($Url) {
    $args2 += @("--url", $Url)
} else {
    $args2 += @("--input", (Get-DataPath $File $Campaign))
}

& docker @compose @args2
if ($LASTEXITCODE -ne 0) { throw "Clipper failed (exit $LASTEXITCODE)" }

$latest = Get-ChildItem ".\data\campaign_clips\$Campaign" -Directory |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) {
    $page = Join-Path $latest.FullName "review.html"
    Write-Host "Review page: $page" -ForegroundColor Green
    Start-Process $page
}
