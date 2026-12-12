<#
test-runner-pack.ps1 - checks runner.ps1's Invoke-NativeBeating on the PC: a slow native call keeps the runner's
heartbeat fresh while it runs and returns the tool's exit code, and tar packs a folder whose path has a space in it.
The function comes from runner.ps1 itself (its syntax tree), so this tests the code the runner runs. Nothing of the
real runner is touched: the heartbeat is a temp file.
  powershell -NoProfile -ExecutionPolicy Bypass -File test-runner-pack.ps1 [-Runner runner.ps1]
Exit 0 = every check passed.
#>
param([string]$Runner)
$ErrorActionPreference = 'Stop'
if (-not $Runner) { $Runner = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'runner.ps1' }
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$t, [ref]$e)
if ($e) { throw "runner.ps1 does not parse: $($e[0].Message)" }
$fa = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-NativeBeating' }, $true)
if (-not $fa) { throw 'runner.ps1 has no function Invoke-NativeBeating' }
Invoke-Expression $fa.Extent.Text

$Root = Join-Path $env:TEMP ("packtest " + [guid]::NewGuid().ToString('n').Substring(0, 8))   # a space on purpose
New-Item -ItemType Directory -Force $Root | Out-Null
$Beat = Join-Path $Root 'runner.heartbeat'
$Tar = "$env:WINDIR\System32\tar.exe"
$fails = 0
function Check($ok, $what) { if ($ok) { "ok    $what" } else { "FAIL  $what"; $script:fails++ } }
try {
    # 1. a 7 s native call: the heartbeat is written while it runs, and its exit code comes back
    $script:Beats = 0
    function Set-Content { param($Path, $Value) if ($Path -eq $Beat) { $script:Beats++ } }
    $ps = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
    $rc = Invoke-NativeBeating $ps -NoProfile -Command 'Start-Sleep 7; exit 3'
    Remove-Item Function:\Set-Content
    Check ($rc -eq 3) "exit code comes back (got $rc)"
    Check ($script:Beats -ge 2) "heartbeat written while it runs ($($script:Beats) times in 7 s)"

    # 2. real tar, as the runner calls it: a folder with a space in its path, packed to out.tar
    $out = Join-Path $Root 'out dir'
    New-Item -ItemType Directory -Force (Join-Path $out 'sub') | Out-Null
    'hello' | Out-File -Encoding ascii (Join-Path $out 'sub\a.txt')
    $tarFile = Join-Path $Root 'out.tar'
    $rc = Invoke-NativeBeating $Tar -cf $tarFile -C $out .
    Check ($rc -eq 0) "tar exits 0 (got $rc)"
    $list = & $Tar -tf $tarFile 2>&1 | ForEach-Object { "$_" }
    Check (($list -join ' ') -match 'sub/a\.txt') "out.tar holds sub/a.txt ($($list -join ', '))"

    # 3. a failing tar (missing folder) reports a non-zero exit, as the runner expects
    $rc = Invoke-NativeBeating $Tar -cf (Join-Path $Root 'bad.tar') -C (Join-Path $Root 'no such dir') .
    Check ($rc -ne 0) "tar on a missing folder exits non-zero (got $rc)"
} finally {
    Remove-Item $Root -Recurse -Force -ErrorAction SilentlyContinue
}
if ($fails) { "$fails check(s) failed"; exit 1 }
'all checks passed'
exit 0
