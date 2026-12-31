# Supervisor: keeps the GiftFlip paper runner alive until -Until (HH:mm).
# Whenever no python process runs `giftflip.runner`, it starts scripts\start_night_run.ps1
# with the remaining minutes. Paper mode only: NO real trades.
param(
    [string]$Db = "data\giftflip_bot_day.db",
    [string]$Log = "data\day_run.log",
    [string]$Capitals = "86",
    [int]$WebappPort = 0,
    [string]$Until = "12:00",
    [int]$CheckSec = 30,
    [int]$Interval = 4
)
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$supLog = Join-Path $root "data\supervisor.log"
function Log([string]$m) {
    $line = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " " + $m
    Add-Content -Path $supLog -Value $line -Encoding UTF8
}
$now = Get-Date
if ($Until -match '^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$') {
    $target = [datetime]::ParseExact($Until, "yyyy-MM-dd HH:mm", $null)
} else {
    $target = [datetime]::ParseExact(((Get-Date).ToString("yyyy-MM-dd") + " " + $Until), "yyyy-MM-dd HH:mm", $null)
    if ($target -le $now) { $target = $target.AddDays(1) }
}
Log ("supervisor started: until " + $target.ToString("yyyy-MM-dd HH:mm") + " db=" + $Db + " caps=" + $Capitals + " interval=" + $Interval)
while ($true) {
    $now = Get-Date
    if ($now -ge $target) { Log "until reached, supervisor stop"; break }
    $running = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'giftflip\.runner' }
    if (-not $running) {
        $mins = [math]::Max(1, [int][math]::Ceiling(($target - $now).TotalMinutes))
        Log ("runner not found: starting for " + $mins + " min")
        try {
            & (Join-Path $PSScriptRoot "start_night_run.ps1") -Minutes $mins -Db $Db -Log $Log -Capitals $Capitals -WebappPort $WebappPort -Interval $Interval | ForEach-Object { Log $_ }
        } catch {
            Log ("start failed: " + $_)
        }
    }
    Start-Sleep -Seconds $CheckSec
}
