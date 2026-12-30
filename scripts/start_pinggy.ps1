# Detached pinggy.io SSH tunnel to the local GiftFlip webapp (HTTPS URL).
param([string]$Target = "127.0.0.1:8787", [string]$Log = "data\pinggy.log")
$root = Split-Path $PSScriptRoot -Parent
$out = Join-Path $root $Log
$err = Join-Path $root ($Log -replace '\.log$', '.err.log')
$a = @("-p", "443", "-R0:$Target", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=NUL",
       "-o", "ServerAliveInterval=30", "a.pinggy.io")
$p = Start-Process -FilePath "ssh" -ArgumentList $a -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
Write-Output ("pinggy ssh pid " + $p.Id)
