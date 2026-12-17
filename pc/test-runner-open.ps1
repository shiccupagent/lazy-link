<#
test-runner-open.ps1 - checks runner.ps1's open-job list (Get-OpenJobs: ended folders, those with a status.json, are
remembered and skipped) on the PC, in a temp folder of fake jobs; nothing of the real runner or queue is touched. The
function comes from runner.ps1 itself (its syntax tree), so this tests the code the runner runs. With -Jobs DIR it also
times the old full pass against the new one on that folder (read only).
  powershell -NoProfile -ExecutionPolicy Bypass -File test-runner-open.ps1 [-Runner runner.ps1] [-Jobs D:\render\jobs]
Exit 0 = every check passed.
#>
param([string]$Runner, [string]$Jobs)
$ErrorActionPreference = 'Stop'
if (-not $Runner) { $Runner = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'runner.ps1' }
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$t, [ref]$e)
if ($e) { throw "runner.ps1 does not parse: $($e[0].Message)" }
"runner.ps1 parses"
$text = Get-Content $Runner -Raw
$a = $text.IndexOf('$script:Ended = New-Object'); $b = $text.IndexOf('function Skip-Cancelled')
if ($a -lt 0 -or $b -lt $a) { throw 'Get-OpenJobs block not found in runner.ps1' }
$fails = 0
function Check($what, $ok) { if ($ok) { "ok   $what" } else { "FAIL $what"; $script:fails++ } }

$RealJobs = $Jobs
$Jobs = Join-Path $env:TEMP ("opentest-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
New-Item -ItemType Directory -Force $Jobs | Out-Null
try {
    . ([scriptblock]::Create($text.Substring($a, $b - $a)))
    1..300 | ForEach-Object { $d = New-Item -ItemType Directory (Join-Path $Jobs ("ended-{0:D3}" -f $_)); Set-Content (Join-Path $d 'status.json') '{"state":"done"}' }
    $q = New-Item -ItemType Directory (Join-Path $Jobs 'queued'); Set-Content (Join-Path $q 'ready') ''
    New-Item -ItemType Directory (Join-Path $Jobs 'unsent') | Out-Null
    $c = New-Item -ItemType Directory (Join-Path $Jobs 'cancelled'); Set-Content (Join-Path $c 'ready') ''; Set-Content (Join-Path $c 'cancel') ''
    $o = Get-OpenJobs
    Check 'open = the three not ended' ((@($o.Name) | Sort-Object) -join ',' -eq 'cancelled,queued,unsent')
    Check 'ended names remembered' ($script:Ended.Count -eq 300)
    Check 'returns DirectoryInfo (FullName, Name, CreationTime)' ($o[0].FullName -and $o[0].Name -and $o[0].CreationTime)
    Set-Content (Join-Path $q 'status.json') '{"state":"running"}'
    $o = Get-OpenJobs
    Check 'a job that starts drops out' (-not (@($o.Name) -contains 'queued') -and $script:Ended.Contains('queued'))
    $n = New-Item -ItemType Directory (Join-Path $Jobs 'new'); Set-Content (Join-Path $n 'ready') ''
    Check 'a new job shows up' (@((Get-OpenJobs).Name) -contains 'new')
    $script:EndedSince = (Get-Date).AddMinutes(-11); Remove-Item -Recurse -Force (Join-Path $Jobs 'queued')
    New-Item -ItemType Directory (Join-Path $Jobs 'queued') | Out-Null; Set-Content (Join-Path $Jobs 'queued\ready') ''
    Check 'after 10 min a removed and re-sent name is seen again' (@((Get-OpenJobs).Name) -contains 'queued')
    Remove-Item -Recurse -Force $Jobs; New-Item -ItemType Directory $Jobs | Out-Null
    Check 'an empty jobs folder gives an empty list' ((Get-OpenJobs).Count -eq 0)
    # the main loop's pick still works on the list: oldest ready, 'first' first
    $x = New-Item -ItemType Directory (Join-Path $Jobs 'a'); Set-Content (Join-Path $x 'ready') ''; Start-Sleep -Milliseconds 50
    $y = New-Item -ItemType Directory (Join-Path $Jobs 'b'); Set-Content (Join-Path $y 'ready') ''; Set-Content (Join-Path $y 'first') ''
    $o = Get-OpenJobs   # as the runner does: the list in a variable, then piped
    $next = $o | Where-Object { (Test-Path (Join-Path $_.FullName 'ready')) -and -not (Test-Path (Join-Path $_.FullName 'status.json')) } |
        Sort-Object @{ Expression = { -not (Test-Path (Join-Path $_.FullName 'first')) } }, CreationTime | Select-Object -First 1
    Check "pick: 'first' wins" ($next.Name -eq 'b')
} finally { Remove-Item -Recurse -Force $Jobs -ErrorAction SilentlyContinue }

if ($RealJobs) {
    $Jobs = $RealJobs; $script:Ended.Clear(); $script:EndedSince = Get-Date
    $old = { foreach ($d in Get-ChildItem $Jobs -Directory) { [void]((Test-Path (Join-Path $d.FullName 'lane')) -and (Test-Path (Join-Path $d.FullName 'ready')) -and
             (Test-Path (Join-Path $d.FullName 'cancel'))); [void](Test-Path (Join-Path $d.FullName 'status.json')) }
             Get-ChildItem $Jobs -Directory | Where-Object { (Test-Path (Join-Path $_.FullName 'ready')) -and -not (Test-Path (Join-Path $_.FullName 'status.json')) } | Out-Null }
    $new = { $o = Get-OpenJobs; foreach ($d in $o) { [void](Test-Path (Join-Path $d.FullName 'ready')) }
             $o | Where-Object { (Test-Path (Join-Path $_.FullName 'ready')) -and -not (Test-Path (Join-Path $_.FullName 'status.json')) } | Out-Null }
    & $new | Out-Null   # the first pass learns the ended names
    $cpu0 = (Get-Process -Id $PID).TotalProcessorTime.TotalMilliseconds; $w = [Diagnostics.Stopwatch]::StartNew(); 1..10 | ForEach-Object { & $old }
    $oldMs = $w.Elapsed.TotalMilliseconds / 10; $oldCpu = ((Get-Process -Id $PID).TotalProcessorTime.TotalMilliseconds - $cpu0) / 10
    $cpu0 = (Get-Process -Id $PID).TotalProcessorTime.TotalMilliseconds; $w = [Diagnostics.Stopwatch]::StartNew(); 1..10 | ForEach-Object { & $new }
    $newMs = $w.Elapsed.TotalMilliseconds / 10; $newCpu = ((Get-Process -Id $PID).TotalProcessorTime.TotalMilliseconds - $cpu0) / 10
    "folders {0}; one loop's folder passes: old {1:N0} ms ({2:N0} ms cpu), new {3:N1} ms ({4:N1} ms cpu)" -f @([IO.Directory]::GetDirectories($Jobs)).Count, $oldMs, $oldCpu, $newMs, $newCpu
}
if ($fails) { "$fails check(s) failed"; exit 1 }
"all checks passed"
