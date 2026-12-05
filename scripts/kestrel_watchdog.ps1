# Kestrel watchdog. Checks the local web server every minute and restarts Kestrel
# with start_kestrel.bat after three failed checks in a row. It also logs when the
# connection watch has stopped updating its heartbeat. Log: data\watchdog.log
$ProjectDir = Split-Path -Parent $PSScriptRoot
$HealthUrl = "http://127.0.0.1:8000/api/live/health"
$HeartbeatFile = Join-Path $ProjectDir "data\heartbeat.json"
$LogFile = Join-Path $ProjectDir "data\watchdog.log"
$Failures = 0

$EnvFile = Join-Path $ProjectDir ".env"
$LastAlertAt = @{}

function Get-EnvValue($key) {
    # Reads a setting from .env, so the Telegram token is never stored in this script
    if (-not (Test-Path $EnvFile)) { return $null }
    foreach ($line in Get-Content $EnvFile) {
        if ($line -match "^\s*$key\s*=\s*(.*?)\s*$") { return $Matches[1].Trim('"').Trim("'") }
    }
    return $null
}

function Send-WatchdogAlert($text) {
    # Same alert at most once every 30 minutes
    $key = $text.Substring(0, [Math]::Min(40, $text.Length))
    if ($LastAlertAt.ContainsKey($key) -and ((Get-Date) - $LastAlertAt[$key]).TotalMinutes -lt 30) { return }
    $token = Get-EnvValue "TELEGRAM_BOT_TOKEN"
    $chat = Get-EnvValue "TELEGRAM_CHAT_ID"
    if (-not $token -or -not $chat) { return }
    try {
        Invoke-RestMethod -Uri "https://api.telegram.org/bot$token/sendMessage" -Method Post `
            -Body @{ chat_id = $chat; text = "Kestrel watchdog: $text" } -TimeoutSec 10 | Out-Null
        $LastAlertAt[$key] = Get-Date
    } catch {
        # Logged without the error text, which could contain the request URL
        Add-Content -Path $LogFile -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  Telegram alert could not be sent (no internet or bot error)"
    }
}

function Write-Log {
    param([string]$msg, [switch]$Alert)
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $msg" | Add-Content -Path $LogFile
    if ($Alert) { Send-WatchdogAlert $msg }
}

$LastPrune = [datetime]::MinValue

function Prune-Log {
    # Keep 30 days of watchdog entries. Lines without a readable date are kept.
    if (-not (Test-Path $LogFile)) { return }
    $cutoff = (Get-Date).AddDays(-30)
    $keep = foreach ($line in Get-Content $LogFile) {
        $when = [datetime]::MinValue
        $ok = $line.Length -ge 19 -and [datetime]::TryParseExact($line.Substring(0, 19), 'yyyy-MM-dd HH:mm:ss',
            [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$when)
        if (-not ($ok -and $when -lt $cutoff)) { $line }
    }
    $keep | Set-Content -Path $LogFile
}

$LastDaily = [datetime]::MinValue

# Backups go to D:\ZerodhaTrading\backups\<date>, 14 days kept
$BackupRoot = Join-Path (Split-Path -Parent $ProjectDir) "backups"
$LastBackup = [datetime]::MinValue
$LastUpdate = [datetime]::MinValue
$BackupFiles = @('journal.db', 'journal.db-wal', 'journal.db-shm', 'kite_token.json', 'risk_override.json',
                 'trading_lock.json', 'risk_events.log', 'iv_history.json', 'telegram_log.jsonl')

function Backup-Data {
    # Copies the trading database, settings and .env into a dated folder. Old folders are removed.
    $dest = Join-Path $BackupRoot (Get-Date -Format 'yyyy-MM-dd')
    try {
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        foreach ($f in $BackupFiles) {
            $src = Join-Path $ProjectDir "data\$f"
            if (Test-Path $src) { Copy-Item $src -Destination $dest -Force }
        }
        $snap = Join-Path $ProjectDir "data\oi_snapshots"
        if (Test-Path $snap) { Copy-Item $snap -Destination $dest -Recurse -Force }
        $envFile = Join-Path $ProjectDir ".env"
        if (Test-Path $envFile) { Copy-Item $envFile -Destination $dest -Force }
        $cutoff = (Get-Date).AddDays(-14).ToString('yyyy-MM-dd')
        Get-ChildItem $BackupRoot -Directory |
            Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}$' -and $_.Name -lt $cutoff } |
            Remove-Item -Recurse -Force
        Write-Log "Backup saved to $dest"
    } catch {
        Write-Log "Backup failed: $($_.Exception.Message)" -Alert
    }
}

function Send-DailyCheck {
    # Once a morning: is Kestrel running, and is it connected to Kite?
    try {
        $h = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 5
        if ($h.status -eq 'online') {
            $text = "Daily check: Kestrel is running and connected to Kite."
        } else {
            $text = "Daily check: Kestrel is running but not connected to Kite since $($h.since). It keeps retrying."
        }
    } catch {
        $text = "Daily check: Kestrel is not answering on the dashboard. The watchdog will restart it."
    }
    Write-Log $text -Alert
}

Prune-Log

while ($true) {
    if ((Get-Date).Date -ne $LastPrune) { Prune-Log; $LastPrune = (Get-Date).Date }
    $now = Get-Date
    if ($now.Hour -eq 8 -and $now.Minute -ge 45 -and $LastDaily -ne $now.Date) {
        $LastDaily = $now.Date
        Send-DailyCheck
    }
    if ($now.DayOfWeek -ne 'Saturday' -and $now.DayOfWeek -ne 'Sunday' -and $now.Hour -eq 19 -and $now.Minute -ge 45 -and $LastUpdate -ne $now.Date) {
        $LastUpdate = $now.Date
        try {
            Start-Process -FilePath "python" -ArgumentList "scripts\daily_update.py" -WorkingDirectory $ProjectDir -WindowStyle Hidden
            Write-Log "Evening data update started (log: data\daily_update.log)"
        } catch {
            Write-Log "Evening data update could not start: $($_.Exception.Message)" -Alert
        }
    }
    if ($now.Hour -eq 20 -and $now.Minute -lt 15 -and $LastBackup -ne $now.Date) {
        $LastBackup = $now.Date
        Backup-Data
    }
    try {
        Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 5 | Out-Null
        if ($Failures -gt 0) { Write-Log "Kestrel answering again after $Failures failed check(s)" }
        $Failures = 0
    } catch {
        $Failures++
        Write-Log "Health check failed ($Failures): $($_.Exception.Message)"
        if ($Failures -ge 3) {
            Write-Log "Restarting Kestrel with start_kestrel.bat" -Alert
            Start-Process -FilePath (Join-Path $ProjectDir "start_kestrel.bat") -WorkingDirectory $ProjectDir
            $Failures = 0
            Start-Sleep -Seconds 60
        }
    }
    try {
        if (Test-Path $HeartbeatFile) {
            $hb = Get-Content $HeartbeatFile -Raw | ConvertFrom-Json
            $age = (Get-Date) - [datetime]$hb.at
            if ($age.TotalMinutes -gt 5) {
                Write-Log ("Connection watch has not updated for {0:N0} min" -f $age.TotalMinutes) -Alert
            }
        }
    } catch {
        Write-Log "Could not read heartbeat: $($_.Exception.Message)"
    }
    Start-Sleep -Seconds 60
}
