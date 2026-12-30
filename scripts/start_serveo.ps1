# Detached serveo.net SSH tunnel to the local GiftFlip webapp (HTTPS URL).
param([string]$Target = "127.0.0.1:8787", [string]$Log = "data\serveo.log")
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $root $Log
$err = Join-Path $root ($Log -replace '\.log$', '.err.log')
$a = @("-T", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=NUL",
       "-o", "ServerAliveInterval=30", "-R", "80:$Target", "serveo.net")
$p = Start-Process -FilePath "ssh" -ArgumentList $a -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("serveo ssh pid " + $p.Id)
