param(
    [string]$StartAt = "2027-01-02T01:54:00",
    [string]$Until = "2027-01-02T10:00:00",
    [double]$Budget = 17.0,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$log = Join-Path $root "data\live_launcher.log"
function Write-Log([string]$m) {
    Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $m)
}
$target = [datetime]::ParseExact($StartAt, "yyyy-MM-ddTHH:mm:ss", $null)
Write-Log "launcher pid=$PID started target=$StartAt until=$Until budget=$Budget dryRun=$DryRun"
while ((Get-Date) -lt $target) {
    $left = ($target - (Get-Date)).TotalSeconds
    if ($left -gt 30) { Start-Sleep -Seconds 30 }
    elseif ($left -gt 0) { Start-Sleep -Milliseconds ([int][Math]::Max(200, $left * 1000)) }
}
$py = (Get-Command python).Source
$state = Join-Path $root "data\live_campaign.json"
if ((-not $DryRun) -and (Test-Path $state)) {
    Write-Log "state $state already exists; not starting a duplicate campaign"
    exit 0
}
if ($DryRun) {
    $out = Join-Path $root "data\_launch_test.log"
    $err = Join-Path $root "data\_launch_test.err.log"
    $stateArg = Join-Path $root "data\_launch_test_state.json"
    $journalArg = Join-Path $root "data\_launch_test_journal.jsonl"
    $a = @("-m","giftflip.live_campaign","--cycles","1","--no-notify","--poll","0.1",
           "--state",$stateArg,"--journal",$journalArg,"--not-before",$StartAt,"--until",$Until,
           "--budget",$Budget)
} else {
    $out = Join-Path $root "data\live_run.log"
    $err = Join-Path $root "data\live_run.err.log"
    $a = @("-m","giftflip.live_campaign","--live","--confirm","--budget",$Budget,
           "--until",$Until,"--not-before",$StartAt,"--poll","20","--rps","1","--max-active-offers","3")
}
$quoted = $a | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
$p = Start-Process -FilePath $py -ArgumentList $quoted -WorkingDirectory $root `
    -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
Write-Log "started pid=$($p.Id) args=$($a -join ' ')"
