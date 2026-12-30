# Starts a cloudflared quick tunnel to the local GiftFlip webapp (HTTPS URL for Telegram Mini App).
param(
    [string]$Port = "8787",
    [string]$Log = "data\cloudflared.log"
)
$root = Split-Path $PSScriptRoot -Parent
$exe = Join-Path $root "tools\cloudflared.exe"
$out = Join-Path $root $Log
$err = Join-Path $root ($Log -replace '\.log$', '.err.log')
$p = Start-Process -FilePath $exe -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$Port", "--no-autoupdate") `
    -WorkingDirectory $root -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("cloudflared pid " + $p.Id)
