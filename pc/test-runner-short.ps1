<#
test-runner-short.ps1 - checks which waiting job runner.ps1 starts next (short jobs between the long ones, first and top
marks) and how a job ends that reaches its limit, on the PC, in a temp folder of its own: no GPU, no job queue, nothing of
the real runner touched. The code comes from runner.ps1 itself (its syntax tree), so this tests what the runner runs.
  powershell -NoProfile -ExecutionPolicy Bypass -File test-runner-short.ps1 [-Runner runner.ps1]
Exit 0 = every check passed.
#>
param([string]$Runner)
$ErrorActionPreference = 'Stop'
if (-not $Runner) { $Runner = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'runner.ps1' }
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$t, [ref]$e)
if ($e) { throw "runner.ps1 does not parse: $($e[0].Message) (line $($e[0].Extent.StartLineNumber))" }
$text = Get-Content $Runner -Raw
$a = $text.IndexOf('# ---- short jobs between the long ones ----'); $b = $text.IndexOf('# job.json "timeout_s", or an hour')
if ($a -lt 0 -or $b -lt $a) { throw 'runner.ps1 has no short jobs block' }
Invoke-Expression $text.Substring($a, $b - $a)
$addType = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Add-Type' }, $true)
Invoke-Expression $addType.Extent.Text
foreach ($f in 'Get-JobLimit', 'Test-Short', 'Get-TopMark', 'Select-Next', 'Set-ShortLeft', 'Invoke-Job', 'Invoke-Native') {
    $fa = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $f }, $true)
    if (-not $fa) { throw "runner.ps1 has no function $f" }
    Invoke-Expression $fa.Extent.Text
}
$Dir = Join-Path $env:TEMP ("shorttest-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
New-Item -ItemType Directory -Force $Dir | Out-Null
$Lane = ''; $fails = 0; $script:N = 0
function Check($what, $ok) { if ($ok) { "PASS $what" } else { "FAIL $what"; $script:fails++ } }
# a waiting job, sent one minute after the one before it
function Job($name, $limit, $marks = @()) {
    $d = New-Item -ItemType Directory -Force (Join-Path $Dir $name); $script:N++
    Set-Content (Join-Path $d.FullName 'job.json') $(if ($null -eq $limit) { '{}' } else { "{`"timeout_s`": $limit}" })
    foreach ($m in $marks) { Set-Content (Join-Path $d.FullName $m) x }
    $d.CreationTime = (Get-Date).AddHours(-9).AddMinutes($script:N)
    return Get-Item $d.FullName
}
function Next($jobs) { $j = Select-Next $jobs; if ($j) { return $j.Name } else { return '-' } }
# starts the jobs one after another as the runner's loop does; $secs: how long each takes
function Order($jobs, $secs = @{}) {
    $left = [System.Collections.ArrayList]@($jobs); $names = @()
    while ($left.Count) {
        $j = Select-Next $left; $names += $j.Name; [void]$left.Remove($j)
        $s = if ($secs.ContainsKey($j.Name)) { $secs[$j.Name] } else { Get-JobLimit $j.FullName }
        Set-ShortLeft (Get-JobLimit $j.FullName) $s
    }
    return $names -join ' '
}
function Fresh { $script:ShortLeft = $ShortMax }
try {
    Check 'nothing waits' ((Next @()) -eq '-' -and (Next $null) -eq '-')
    $f1 = Job 'film1' 1800 @('first'); $f2 = Job 'film2' 1800 @('first'); $big = Job 'art' 3600
    $s1 = Job 's1' 300; $s2 = Job 's2' 240; $s3 = Job 's3' 120; $s4 = Job 's4' 600
    $all = $big, $s4, $f2, $s1, $f1, $s3, $s2
    Fresh; Check 'one job waits: it starts' ((Next $big) -eq 'art' -and (Next $s4) -eq 's4')
    Fresh; $o = Order $all
    Check "limits used up in full: 10 min after each long job ($o)" ($o -eq 's1 s2 film1 s3 film2 s4 art')
    Fresh; $o = Order $all @{ s1 = 20; s2 = 20; s3 = 20; s4 = 200 }
    Check "short ones that end early leave room for more ($o)" ($o -eq 's1 s2 s3 film1 s4 film2 art')
    Fresh; Set-ShortLeft 300 300.4
    Check 'the time is rounded up against the short jobs' ($script:ShortLeft -eq 299)
    Set-ShortLeft 600 900
    Check 'and never goes below 0' ($script:ShortLeft -eq 0)
    Check 'none left: the next long job, marked first before the older ones' ((Next $all) -eq 'film1')
    Check 'none left and only short ones wait: the oldest starts' ((Next @($s3, $s1, $s2)) -eq 's1')
    Set-ShortLeft 1800 5
    Check 'a long job gives the 10 minutes back' ($script:ShortLeft -eq 600)
    $s5 = Job 's5' 60 @('first')
    Check 'a short one marked first goes before the older short ones' ((Next ($all + $s5)) -eq 's5')
    $o1 = Job 'odd1' $null; $o2 = Job 'odd2' 0; $o3 = Job 'odd3' 601; $o4 = Job 'odd4' '"x"'
    Fresh; Check 'no limit, 0, 601 s or nonsense is a long job' ((Next @($o1, $o2, $o3, $o4, $s4)) -eq 's4')
    Set-Content (Join-Path $big.FullName 'top') 1000
    Fresh; Check 'the top mark goes before short ones and first marks' ((Next $all) -eq 'art')
    Set-Content (Join-Path $f2.FullName 'top') 2000
    Check 'of two, the one marked last' ((Next $all) -eq 'film2')
    Set-Content (Join-Path $f2.FullName 'top') 'soon'
    Check 'an unreadable top mark is an old one' ((Next $all) -eq 'art')
    Remove-Item (Join-Path $big.FullName 'top'), (Join-Path $f2.FullName 'top')
    $Lane = 'test'
    Fresh; Check 'the test lane keeps its plain order' ((Order @($big, $s2, $s1)) -eq 'art s1 s2')
    $Lane = ''

    # a job that reaches its limit: Invoke-Job itself, with small stand-ins for the runner's other parts
    $Jobs = $Dir; $Tar = "$env:WINDIR\System32\tar.exe"; $Ps = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
    $Beat = Join-Path $Dir 'beat'; $script:Warm = $null; $AWAKE = [uint32]2147483649; $RELEASE = [uint32]2147483648; $Lanes = @{ test = 900 }
    $script:Last = $null; $script:Logged = @()
    function Write-Log($m) { $script:Logged += $m }
    function Set-Status($d, $s) { $script:Last = $s.Clone() }
    function Get-JobPriority { 'normal' }; function Get-JobFile { Join-Path $Dir 'main-job' }
    function Use-Warm { }; function Reset-WarmPriority { }; function Stop-Warm { }; function Skip-Cancelled { }; function Get-OpenJobs { }; function Watch-Lanes { }
    function Invoke-NativeBeating { & $args[0] $args[1..($args.Count - 1)] | Out-Null; return $LASTEXITCODE }
    function Run($name, $limit, $script) {
        $d = Join-Path $Dir $name; $w = Join-Path $Dir "send-$name"; New-Item -ItemType Directory -Force $d, $w | Out-Null
        Set-Content "$w\job.ps1" $script; Set-Content "$d\job.json" "{`"timeout_s`": $limit}"; & $Tar -cf "$d\in.tar" -C $w .
        Invoke-Job $d | Out-Null; return $script:Last
    }
    $r = Run 'slow' 3 'Start-Sleep 60'
    Check "a short job at its limit: timeout, 'too long for short' ($($r.error))" ($r.state -eq 'timeout' -and $r.error -like 'too long for short: it was not done after 3 s.*--timeout 3600)')
    $r = Run 'quick' 30 "'hello'"
    Check 'one that ends in time is done, with no error' ($r.state -eq 'done' -and -not $r.error)
    $r = Run 'broken' 30 'exit 4'
    Check 'one that fails is failed, not too long' ($r.state -eq 'failed' -and $r.exit -eq 4 -and -not $r.error)
    $ShortMax = 2
    $r = Run 'long' 3 'Start-Sleep 60'
    Check 'a long job at its limit says nothing about short' ($r.state -eq 'timeout' -and -not $r.error)
} finally { Remove-Item $Dir -Recurse -Force -ErrorAction SilentlyContinue }
if ($fails) { "$fails check(s) failed"; exit 1 }
'all checks passed'
