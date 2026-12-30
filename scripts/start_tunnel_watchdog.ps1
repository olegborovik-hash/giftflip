# Starts the detached tunnel watchdog (giftflip.tunnel): keeps serveo ssh alive
# and updates the Telegram bot menu button with the current HTTPS URL.
param([int]$Port = 8787, [string]$Log = "data\tunnel_watch.log")
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = (Get-Command python).Source
$out = Join-Path $root $Log
$err = Join-Path $root ($Log -replace '\.log$', '.err.log')
$p = Start-Process -FilePath $py -ArgumentList @("-m", "giftflip.tunnel", "--port", "$Port") `
    -WorkingDirectory $root -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("tunnel watchdog pid " + $p.Id)
