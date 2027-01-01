# Starts a detached overnight paper-monitoring run (NO real trades).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_night_run.ps1 [-Minutes 660] [-Db data\giftflip_bot_night.db]
param(
    [int]$Minutes = 660,
    [string]$Db = "data\giftflip_bot_night.db",
    [string]$Log = "data\night_run.log",
    [string]$Capitals = "50",
    [int]$WebappPort = 8787,
    [int]$Interval = 4,
    [int]$NotifyInterval = 120,
    [double]$MaxHoldHours = 12,
    [int]$HighTicketSlots = 4,
    [double]$MaxCollectionFloor = 80
)
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = (Get-Command python).Source
$argList = @(
    "-m", "giftflip.runner",
    "--minutes", "$Minutes",
    "--interval", "$Interval",
    "--notify-interval", "$NotifyInterval",
    "--collections", "12",
    "--digest-min", "60",
    "--min-profit", "1.0",
    "--min-sales", "150",
    "--min-turnover", "0.10",
    "--pairs-sample", "2",
    "--pairs-pool", "8",
    "--pair-ttl", "900",
    "--max-gap-ratio", "1.5",
    "--max-exit-to-vwap", "1.5",
    "--max-hold-hours", "$MaxHoldHours",
    "--high-ticket-slots", "$HighTicketSlots",
    "--high-ticket-min-floor", "12.0",
    "--max-collection-floor", "$MaxCollectionFloor",
    "--capitals", $Capitals,
    "--webapp-port", "$WebappPort",
    "--db", $Db
)
$out = Join-Path $root $Log
$err = Join-Path $root ($Log -replace '\.log$', '.err.log')
$p = Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("started pid " + $p.Id + " minutes=" + $Minutes + " db=" + $Db + " log=" + $Log)
