<#
Dashboard watchdog: run every 5 minutes by a Windows scheduled task (install with .\clip.cmd -Watchdog).
The dashboard's own phone alerts can't fire when the dashboard (or Docker Desktop) is down, so this checks from
outside: two failed checks in a row -> one phone alert through the same ntfy topic as Settings -> Phone alerts,
a reminder every 3 hours while it stays down, and a "back up" message with how long it was down.
State is kept in %LOCALAPPDATA%\ClipAgent\watchdog.json; a log of changes in watchdog.log next to it.
#>
param([string]$Url = "http://127.0.0.1:8770/api/state", [switch]$TestAlert)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $env:LOCALAPPDATA "ClipAgent"
New-Item -ItemType Directory -Force $stateDir | Out-Null
$statePath = Join-Path $stateDir "watchdog.json"
$logPath = Join-Path $stateDir "watchdog.log"

function Write-Log([string]$Msg) { Add-Content -LiteralPath $logPath -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $Msg) -Encoding UTF8 }

function Send-Phone([string]$Title, [string]$Message, [int]$Priority) {
    $alerts = Join-Path $root "data\alerts.json"
    if (-not (Test-Path -LiteralPath $alerts)) { Write-Log "no data\alerts.json: phone alerts not set up"; return $false }
    $cfg = Get-Content -LiteralPath $alerts -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $cfg.topic) { Write-Log "no ntfy topic in Settings -> Phone alerts"; return $false }
    $server = if ($cfg.server) { $cfg.server.TrimEnd("/") } else { "https://ntfy.sh" }
    $body = @{ topic = $cfg.topic; title = $Title; message = $Message; priority = $Priority; tags = @("rotating_light") } | ConvertTo-Json
    try {
        Invoke-RestMethod -Method Post -Uri $server -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ContentType "application/json; charset=utf-8" -TimeoutSec 20 | Out-Null
        return $true
    } catch { Write-Log "couldn't reach ntfy: $($_.Exception.Message)"; return $false }
}

function Format-Span([TimeSpan]$s) {
    if ($s.TotalHours -ge 1) { return "{0} h {1} min" -f [int][Math]::Floor($s.TotalHours), $s.Minutes }
    return "{0} min" -f [int][Math]::Max(1, [Math]::Round($s.TotalMinutes))
}

if ($TestAlert) {
    if (Send-Phone "Clip Agent watchdog test" "The watchdog can reach your phone. You'll get an alert like this if the dashboard stops answering." 3) {
        Write-Host "Test alert sent. Check your phone." -ForegroundColor Green; exit 0
    }
    Write-Host "Couldn't send. See $logPath" -ForegroundColor Yellow; exit 1
}

$state = @{ fails = 0; down_since = ""; alerted_at = "" }
if (Test-Path -LiteralPath $statePath) {
    try { $s = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json; foreach ($k in @("fails", "down_since", "alerted_at")) { if ($null -ne $s.$k) { $state[$k] = $s.$k } } } catch {}
}
$now = Get-Date

$ok = $false
try { $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 20; $ok = ($r.StatusCode -eq 200) } catch {}

if ($ok) {
    if ($state.alerted_at) {
        $span = Format-Span ($now - [datetime]$state.down_since)
        Send-Phone "Clip Agent is back up" "The dashboard answers again (it was down about $span). Check that the live watch is recording." 3 | Out-Null
        Write-Log "back up after $span"
    }
    $state = @{ fails = 0; down_since = ""; alerted_at = "" }
} else {
    $state.fails = [int]$state.fails + 1
    if (-not $state.down_since) { $state.down_since = $now.ToString("o"); Write-Log "no answer from $Url" }
    $due = $state.fails -ge 2 -and (-not $state.alerted_at -or ($now - [datetime]$state.alerted_at).TotalHours -ge 3)
    if ($due) {
        $docker = Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue
        $why = if ($docker) { "Docker Desktop is open, so the dashboard itself stopped. Run .\clip.cmd -Dashboard." }
               else { "Docker Desktop isn't running. Open Docker Desktop; the dashboard starts with it." }
        $span = Format-Span ($now - [datetime]$state.down_since)
        $title = if ($state.alerted_at) { "Clip Agent still down ($span)" } else { "Clip Agent is down" }
        if (Send-Phone $title "The dashboard hasn't answered for $span. Nothing is being recorded or clipped. $why" 5) {
            $state.alerted_at = $now.ToString("o")
            Write-Log "alert sent: $title"
        }
    }
}
$state | ConvertTo-Json | Set-Content -LiteralPath $statePath -Encoding UTF8
