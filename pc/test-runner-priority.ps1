<#
test-runner-priority.ps1 - checks runner.ps1's Above Normal CPU priority on the PC, with small sleeping processes in a job
object of its own: no GPU, no job queue, nothing of the real runner touched. The code comes from runner.ps1 itself (its
syntax tree), so this tests what the runner runs.
  powershell -NoProfile -ExecutionPolicy Bypass -File test-runner-priority.ps1 [-Runner runner.ps1]
Exit 0 = every check passed. Run it as the job account (over ssh), whose rights are the ones that matter.
#>
param([string]$Runner)
$ErrorActionPreference = 'Stop'
if (-not $Runner) { $Runner = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'runner.ps1' }
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$t, [ref]$e)
if ($e) { throw "runner.ps1 does not parse: $($e[0].Message) (line $($e[0].Extent.StartLineNumber))" }
$addType = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Add-Type' }, $true)
Invoke-Expression $addType.Extent.Text
foreach ($f in 'Get-JobPriority', 'Get-RaiseError', 'Reset-WarmPriority', 'Step-Priority') {
    $fa = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $f }, $true)
    if (-not $fa) { throw "runner.ps1 has no function $f" }
    Invoke-Expression $fa.Extent.Text
}
$Dir = Join-Path $env:TEMP ("priotest-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
New-Item -ItemType Directory -Force $Dir | Out-Null
$script:Logged = @(); $script:Saved = 0
function Write-Log($msg) { $script:Logged += $msg }
function Set-Status($d, $s) { $script:Saved++ }
$fails = 0
function Check($what, $ok) { if ($ok) { "PASS $what" } else { "FAIL $what"; $script:fails++ } }
function PrioOf($id) { try { return [string](Get-Process -Id $id).PriorityClass } catch { return 'gone' } }
$Ps = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
$Lane = ''; $script:Warm = $null; $job = [IntPtr]::Zero; $serverJob = [IntPtr]::Zero; $outside = $null
try {
    # a parent that starts one ordinary child, and one that lowers itself on purpose
    $kids = Join-Path $Dir 'kids.txt'
    $ps1 = Join-Path $Dir 'parent.ps1'
    @"
`$a = Start-Process '$Ps' -ArgumentList '-NoProfile', '-Command', 'Start-Sleep 60' -WindowStyle Hidden -PassThru
`$b = Start-Process '$Ps' -ArgumentList '-NoProfile', '-Command', 'Start-Sleep 60' -WindowStyle Hidden -PassThru
`$b.PriorityClass = 'BelowNormal'
Set-Content '$kids.new' "`$(`$a.Id) `$(`$b.Id)"
Move-Item '$kids.new' '$kids'
Start-Sleep 60
"@ | Set-Content $ps1
    $p = Start-Process $Ps -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$ps1`"" -WindowStyle Hidden -PassThru
    $job = [LazyLink.Native]::NewKillOnCloseJob()
    [LazyLink.Native]::Assign($job, $p.Handle)
    $p.PriorityClass = 'Normal'      # as under the runner, which runs at Normal
    $outside = Start-Process $Ps -ArgumentList '-NoProfile', '-Command', 'Start-Sleep 60' -WindowStyle Hidden -PassThru
    $outside.PriorityClass = 'Normal'
    $server = Start-Process $Ps -ArgumentList '-NoProfile', '-Command', 'Start-Sleep 60' -WindowStyle Hidden -PassThru
    $serverJob = [LazyLink.Native]::NewKillOnCloseJob()
    [LazyLink.Native]::Assign($serverJob, $server.Handle)
    $server.PriorityClass = 'Normal'

    $st = @{ priority = 'above normal' }
    Step-Priority 'j1' $Dir $st $job
    Check "the job's own process is raised ($(PrioOf $p.Id))" ((PrioOf $p.Id) -eq 'AboveNormal')
    for ($i = 0; $i -lt 60 -and -not (Test-Path $kids); $i++) { Start-Sleep -Milliseconds 500 }
    $a, $b = (Get-Content $kids).Split(' ')
    "     a child before the next look: $(PrioOf $a) (Windows starts it at Normal)"
    $script:Warm = @{ name = 'selftest'; job = $serverJob }
    Step-Priority 'j1' $Dir $st $job
    Check "a child it started later is raised ($(PrioOf $a))" ((PrioOf $a) -eq 'AboveNormal')
    Check "one that lowered itself keeps its choice ($(PrioOf $b))" ((PrioOf $b) -eq 'BelowNormal')
    Check "the warm server is raised with the job ($(PrioOf $server.Id))" ((PrioOf $server.Id) -eq 'AboveNormal')
    Check "a process outside the job is left alone ($(PrioOf $outside.Id))" ((PrioOf $outside.Id) -eq 'Normal')
    Check 'status still says above normal, nothing logged' ($st.priority -eq 'above normal' -and $script:Logged.Count -eq 0)
    Reset-WarmPriority
    Check "the warm server goes back for a normal job ($(PrioOf $server.Id))" ((PrioOf $server.Id) -eq 'Normal')

    # a failure (a handle that is no job object): no throw, said once in the status and the log
    $script:Warm = $null
    Step-Priority 'j2' $Dir $st ([IntPtr]12345677)
    Step-Priority 'j2' $Dir $st ([IntPtr]12345677)
    Check "a failure is said once: $($st.priority)" ($st.priority -like 'normal: could not raise*' -and $script:Logged.Count -eq 1 -and $script:Saved -eq 1)

    # who gets it
    function Json($text) { Set-Content (Join-Path $Dir 'job.json') $text; return (Get-JobPriority $Dir) }
    Check 'job.json above' ((Json '{"timeout_s": 60, "priority": "above"}') -eq 'above')
    Check 'job.json without it (a job sent by an older pcjob)' ((Json '{"timeout_s": 60}') -eq 'normal')
    Check 'job.json with an unknown word, or broken' ((Json '{"priority": "realtime"}') -eq 'normal' -and (Json '{') -eq 'normal')
    $Lane = 'test'
    Check 'a lane job never' ((Json '{"priority": "above"}') -eq 'normal')
} finally {
    foreach ($j in $job, $serverJob) { if ($j -ne [IntPtr]::Zero) { [void][LazyLink.Native]::Kill($j); [void][LazyLink.Native]::CloseHandle($j) } }
    if ($outside) { Stop-Process -Id $outside.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item $Dir -Recurse -Force -ErrorAction SilentlyContinue
}
if ($fails) { "$fails check(s) failed"; exit 1 }
'all priority checks passed'
exit 0
