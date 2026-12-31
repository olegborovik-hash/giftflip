# Starts the detached runner supervisor (scripts\supervisor.ps1): keeps the paper runner alive
# until -Until (HH:mm), restarting it with the remaining minutes if the process dies.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_supervisor.ps1 -Until 12:00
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
$out = Join-Path $root "data\supervisor.out.log"
$err = Join-Path $root "data\supervisor.err.log"
$scriptPath = Join-Path $PSScriptRoot "supervisor.ps1"
$argList = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$scriptPath`"",
    "-Db", $Db, "-Log", $Log, "-Capitals", $Capitals, "-WebappPort", "$WebappPort",
    "-Until", "`"$Until`"", "-CheckSec", "$CheckSec", "-Interval", "$Interval"
)
$p = Start-Process -FilePath "powershell.exe" -ArgumentList $argList -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("supervisor pid " + $p.Id + " until=" + $Until + " db=" + $Db)
