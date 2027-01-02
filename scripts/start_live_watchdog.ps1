$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = (Get-Command python).Source
$out = Join-Path $root "data\live_watch.log"
$err = Join-Path $root "data\live_watch.err.log"
$a = @("-m","giftflip.live_watchdog","--mode","control","--start-at","2027-01-02T01:54:00",
       "--until","2027-01-02T10:00:00","--budget","17")
$q = $a | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
$p = Start-Process -FilePath $py -ArgumentList $q -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
Add-Content -Path (Join-Path $root "data\live_launcher.log") -Value ("{0} watchdog control started pid={1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $p.Id)
