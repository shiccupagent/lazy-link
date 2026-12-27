<#
test-runner-hold.ps1 - checks runner.ps1's holds (pcjob pause, the graphics memory check) on the PC, with a fake
nvidia-smi answer and a fake warm server: no GPU job, no job queue, nothing of the real runner touched. The functions
and settings come from runner.ps1 itself (its syntax tree), so this tests the code the runner runs. It first prints
what the real nvidia-smi says through the runner's own reader.
  powershell -NoProfile -ExecutionPolicy Bypass -File test-runner-hold.ps1 [-Runner runner.ps1]
Exit 0 = every check passed.
#>
param([string]$Runner)
$ErrorActionPreference = 'Stop'
if (-not $Runner) { $Runner = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'runner.ps1' }
$t = $null; $e = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$t, [ref]$e)
if ($e) { throw "runner.ps1 does not parse: $($e[0].Message)" }
$text = Get-Content $Runner -Raw
$Root = Join-Path $env:TEMP ("holdtest-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
New-Item -ItemType Directory -Force $Root | Out-Null
$Suffix = ''; $Lane = ''; $script:Warm = $null; $Jobs = Join-Path $Root 'jobs'
$Tar = "$env:WINDIR\System32\tar.exe"
# the settings block between "# ---- holds ----" and the first hold function
$a = $text.IndexOf('# ---- holds ----'); $b = $text.IndexOf('function Get-PausedUntil')
if ($a -lt 0 -or $b -lt $a) { throw 'runner.ps1 has no holds block' }
Invoke-Expression $text.Substring($a, $b - $a)
foreach ($f in 'Get-PausedUntil', 'Get-GpuMemory', 'Get-JobVram', 'Clear-WarmMemory', 'Get-GpuHold', 'Get-JobFile', 'Get-JobText', 'Get-JobKind', 'Read-JobKind', 'Get-RunningJob', 'Set-Beside', 'Get-BesideHold', 'Get-Hold', 'Set-Hold') {
    $fa = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $f }, $true)
    if (-not $fa) { throw "runner.ps1 has no function $f" }
    Invoke-Expression $fa.Extent.Text
}
$script:Logged = @()
function Write-Log($msg) { $script:Logged += $msg }
$real = Get-GpuMemory
"real nvidia-smi ($Smi): " + $(if ($real) { '{0:N1} of {1:N1} GB in use' -f $real.used, $real.total } else { 'no numbers' })

# fakes: the card, the warm server's free call, stopping it, and no waiting
$script:Mem = $null; $script:AfterFree = $null; $script:AfterStop = $null; $script:SmiCalls = 0
$script:Posted = @(); $script:Stopped = @()
function Get-GpuMemory { $script:SmiCalls++; return $script:Mem }
function Invoke-WebRequest { param($Uri, $Method, $Body, $ContentType, [switch]$UseBasicParsing, $TimeoutSec)
    $script:Posted += "$Method $Uri $Body"; if ($script:AfterFree) { $script:Mem = $script:AfterFree } }
function Stop-Warm($why) { $script:Stopped += $why; $script:Warm = $null; if ($script:AfterStop) { $script:Mem = $script:AfterStop } }
function Start-Sleep { }
function Card($used) { return @{ total = 24.0; used = [double]$used } }
function Job($name, $json) {
    $d = Join-Path $Root "jobs\$name"; New-Item -ItemType Directory -Force $d | Out-Null
    Set-Content (Join-Path $d 'job.json') $json
    return Get-Item $d
}
function FakeWarm($spec) { $script:Warm = @{ name = 'comfy'; spec = $spec; url = 'http://127.0.0.1:8188' } }
function Reset { $script:Warm = $null; $script:AfterFree = $null; $script:AfterStop = $null; $script:Posted = @()
                 $script:Stopped = @(); $script:SmiCalls = 0; $script:GpuFor = $null; $script:GpuNext = [datetime]::MinValue }
$fails = 0
function Check($what, $ok) { if ($ok) { "PASS $what" } else { "FAIL $what"; $script:fails++ } }

try {
    $j = Job 'j1' '{"timeout_s": 600}'
    Reset; $script:Mem = $null
    Check 'no nvidia-smi numbers: the job starts' ($null -eq (Get-GpuHold $j.FullName))
    Check 'and that is logged once' (($script:Logged | Where-Object { $_ -like 'nvidia-smi gave no*' }).Count -eq 1)

    Reset; $script:Mem = Card 19
    $why = Get-GpuHold $j.FullName
    Check "the owner's 19 GB model holds a job that says nothing ($why)" ($why -like '*has 5.0 GB free (19.0 of 24.0 GB*needs 16.0 GB')
    Reset; $script:Mem = Card 2
    Check 'a desktop using 2 GB lets it start' ($null -eq (Get-GpuHold $j.FullName))
    Reset; $script:Mem = Card 24
    Check 'vram_gb 0 starts on a full card' ($null -eq (Get-GpuHold (Job 'j0' '{"timeout_s": 600, "vram_gb": 0}').FullName))
    Reset; $script:Mem = Card 19
    Check 'vram_gb 4 fits in 5 GB free' ($null -eq (Get-GpuHold (Job 'j4' '{"timeout_s": 600, "vram_gb": 4}').FullName))
    Check 'vram_gb 6 does not' ($null -ne (Get-GpuHold (Job 'j6' '{"timeout_s": 600, "vram_gb": 6}').FullName))

    # our own warm ComfyUI holds the card: it lets go of its models, nobody else is there, the job starts, the server stays
    Reset; FakeWarm '{"name":"comfy","free":{"path":"/free","body":{"unload_models":true,"free_memory":true}}}'
    $script:Mem = Card 20; $script:AfterFree = Card 3
    Check 'a warm server full of its own models: freed, not stopped, job starts' (
        ($null -eq (Get-GpuHold $j.FullName)) -and $script:Posted.Count -eq 1 -and $script:Stopped.Count -eq 0 -and $script:Warm)
    Check 'the free call posts its body' ($script:Posted[0] -like 'Post http://127.0.0.1:8188/free *unload_models*')
    # someone else fills the card: freeing is not enough, the server is stopped, the job waits
    Reset; FakeWarm '{"name":"comfy","free":{"path":"/free","body":{}}}'
    $script:Mem = Card 23; $script:AfterFree = Card 20.5; $script:AfterStop = Card 19.5
    $why = Get-GpuHold $j.FullName
    Check "another program's model: warm stopped, job held ($why)" ($why -like '*has 4.5 GB free*' -and $script:Stopped.Count -eq 1 -and -not $script:Warm)
    # a warm server with no free call is stopped before the card is judged
    Reset; FakeWarm '{"name":"other"}'
    $script:Mem = Card 20; $script:AfterStop = Card 2
    Check 'a warm server with no free call is stopped, then the job starts' (($null -eq (Get-GpuHold $j.FullName)) -and $script:Stopped.Count -eq 1)

    # Get-Hold: once a minute per job, pause first, lanes skip the card
    Reset; $script:Mem = Card 19
    $w1 = Get-Hold $j; $w2 = Get-Hold $j
    Check 'held twice in a row, nvidia-smi asked once' ($w1 -and $w2 -eq $w1 -and $script:SmiCalls -eq 1)
    $j2 = Job 'j2' '{"timeout_s": 600}'
    [void](Get-Hold $j2)
    Check 'a different job at the head is looked at again' ($script:SmiCalls -eq 2)
    Set-Content $PauseFile ([DateTimeOffset]::UtcNow.AddMinutes(30).ToUnixTimeSeconds())
    Check 'a pause holds with no job queued' ((Get-Hold $null) -like 'paused until *')
    Check 'a pause comes before the card' ((Get-Hold $j) -like 'paused until *')
    Set-Content $PauseFile ([DateTimeOffset]::UtcNow.AddMinutes(-1).ToUnixTimeSeconds())
    Check 'a passed pause is none' ($null -eq (Get-PausedUntil))
    Set-Content $PauseFile 'soon'
    Check 'an unreadable pause is none' ($null -eq (Get-PausedUntil))
    Remove-Item $PauseFile

    # a pause for one line only
    $soon = [DateTimeOffset]::UtcNow.AddMinutes(30).ToUnixTimeSeconds()
    Check 'the main runner reads pause-until-main' ((Split-Path $LanePauseFile -Leaf) -eq 'pause-until-main')
    Set-Content $LanePauseFile $soon; Reset; $script:Mem = Card 0
    Check 'the main line held alone: its job waits' ((Get-Hold $j) -like 'only the main line is held, until 20* (pcjob pause off --lane main lifts it)')
    Check 'and that is not worded as a pause of every line' ((Get-Hold $j) -notmatch 'paused until|^pause:')
    Set-Content $PauseFile $soon
    Check 'a pause of every line is named first' ((Get-Hold $j) -like 'paused until *')
    Remove-Item $PauseFile
    Check 'lifting that one leaves the line held' ((Get-Hold $j) -like 'only the main line*')
    $mainFile = $LanePauseFile; $Lane = 'test'; $LanePauseFile = Join-Path $Root 'pause-until-test'
    Check 'the test lane goes on beside a held main line' ($null -eq (Get-Hold $j))
    Set-Content $LanePauseFile $soon
    Check 'the test lane can be held alone too' ((Get-Hold $j) -like 'only the test line is held*')
    Remove-Item $LanePauseFile; $Lane = ''; $LanePauseFile = $mainFile
    Set-Content $LanePauseFile ([DateTimeOffset]::UtcNow.AddMinutes(-1).ToUnixTimeSeconds())
    Check 'a passed hold of the line is none' ($null -eq (Get-Hold $j))
    Remove-Item $LanePauseFile

    Reset; $script:Mem = Card 24; $Lane = 'test'
    Check 'a lane runner does not look at the card' (($null -eq (Get-Hold $j)) -and $script:SmiCalls -eq 0)

    # a film render on the main lane: a lane job waits for it, 30 min at most
    function Main($name, $ps1, $state, $to = '') {
        $d = (Job $name '{}').FullName; New-Item -ItemType Directory -Force "$d\work" | Out-Null
        Set-Content "$d\work\job.ps1" $ps1; Set-Content "$d\status.json" ('{"state": "' + $state + '"}'); Set-Content (Get-JobFile $to) $name
    }
    $page = Job 'page' '{}'; Set-Content "$($page.FullName)\ready" ''
    $draw = "'x'`n    & node render.mjs page out 90 30 1920 1080 index.html 2>&1"
    Main 'film1' $draw 'running'
    $why = Get-Hold $page
    Check "a page job waits for a film render ($why)" ($why -like 'a film render runs (film1); page starts after it, or at *')
    (Get-Item "$($page.FullName)\ready").LastWriteTime = (Get-Date).AddMinutes(-31)
    Check 'after 30 minutes it starts beside the render' ($null -eq (Get-Hold $page))
    (Get-Item "$($page.FullName)\ready").LastWriteTime = Get-Date
    Main 'rooms' '& $env:BLENDER -b --factory-startup -P sets.py' 'running'
    Set-Beside
    Check 'and a job sent now is told so (runner.beside)' ((Get-Content $BesideFile) -eq 'film render rooms')
    Check 'Blender counts' ((Get-Hold $page) -like 'a film render runs (rooms)*')
    Main 'voice' '& python.exe -u film_pc.py   # after render.mjs' 'running'
    Check 'a voice job does not' ($null -eq (Get-Hold $page))
    Set-Beside
    Check 'and runner.beside goes' (-not (Test-Path $BesideFile))
    Main 'film2' $draw 'done'
    Check 'a render that ended does not' ($null -eq (Get-Hold $page))
    Set-Content (Get-JobFile '') 'gone'
    Check 'a job folder that is gone does not' ($null -eq (Get-Hold $page))
    Remove-Item (Get-JobFile '')
    Check 'no main-job file: it starts' ($null -eq (Get-Hold $page))
    Main 'film3' $draw 'running'; $Lane = ''; Reset; $script:Mem = Card 2
    Check 'a main job never waits for a render' ($null -eq (Get-Hold $page))

    # a video encode: page checks wait for one on the main lane, and one next on the main lane waits for a page check
    $enc = "`$v = @('-an','-c:v','libx264','-threads','6')`n& `$env:FFMPEG -v error -y -i a.mp4 `$v out.mp4"
    Main 'phone' $enc 'running'; $Lane = 'test'
    Check 'a page job waits for an encode' ((Get-Hold $page) -like 'a video encode runs (phone); page starts after it*')
    Main 'join' '& $env:FFMPEG -f concat -i list.txt -c copy final.mp4' 'running'
    Check 'a join that encodes nothing is no encode' ($null -eq (Get-Hold $page))
    Remove-Item (Get-JobFile ''); $Lane = ''
    function Queued($name, $ps1) {   # as sent: job.ps1 only inside in.tar
        $q = Job $name '{"timeout_s": 600}'; $w = Join-Path $Root "send-$name"; New-Item -ItemType Directory -Force $w | Out-Null
        Set-Content "$w\job.ps1" $ps1; & $Tar -cf "$($q.FullName)\in.tar" -C $w .; Set-Content "$($q.FullName)\ready" ''; return $q
    }
    $q = Queued 'phone2' $enc; $q2 = Queued 'voice2' '& python.exe film_pc.py'
    Check 'an encode with nothing beside it starts' ($null -eq (Get-Hold $q))
    Main 'shelf' '& node check.mjs game' 'running' 'test'
    (Get-Item "$($q.FullName)\ready").LastWriteTime = (Get-Date).AddHours(-3)
    $why = Get-Hold $q
    Check "an encode waits for a page check, however long it queued ($why)" ($why -like 'a page check runs (shelf); phone2 starts after it, or at *')
    Check 'a voice job does not wait for a page check' ($null -eq (Get-Hold $q2))
    Rename-Item "$($q.FullName)\in.tar" 'gone.tar'
    Check 'the script of a held job is read once' ((Get-Hold $q) -like 'a page check runs (shelf)*')
    $HoldSeen['phone2'] = (Get-Date).AddMinutes(-31)
    Check 'after 30 minutes the encode starts' ($null -eq (Get-Hold $q))
    Remove-Item (Get-JobFile 'test')

    # a main job that has just started: its script is still only in in.tar, or not readable at all
    $Lane = 'test'; Set-Content "$($page.FullName)\ready" ''
    $q3 = Queued 'film4' $draw; Set-Content "$($q3.FullName)\status.json" '{"state": "running"}'; Set-Content (Get-JobFile '') 'film4'
    Check 'a render not unpacked yet counts' ((Get-Hold $page) -like 'a film render runs (film4)*')
    Set-Content "$($q2.FullName)\status.json" '{"state": "running"}'; Set-Content (Get-JobFile '') 'voice2'
    Check 'a voice job not unpacked yet does not' ($null -eq (Get-Hold $page))
    Remove-Item "$($q3.FullName)\in.tar"; Set-Content (Get-JobFile '') 'film4'
    Check 'no script to read yet: taken for a render' ((Get-Hold $page) -like 'a film render runs (film4)*')
    $Lane = ''
    $Lane = ''

    # Set-Hold: the file says since when and why; the same reason is not rewritten; none removes it
    $script:Logged = @()
    Set-Hold 'paused until 20:15'; $first = Get-Content $HoldFile -Raw
    Set-Hold 'paused until 20:15'
    Check 'hold file "<since> <why>"' ($first -match '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S* paused until 20:15')
    Check 'the same reason is logged once' ($script:Logged.Count -eq 1)
    Set-Hold 'the graphics card has 1.0 GB free'
    Check 'a new reason keeps the first since' ((Get-Content $HoldFile -Raw).Split(' ')[0] -eq $first.Split(' ')[0])
    Set-Hold $null
    Check 'no hold, no file' (-not (Test-Path $HoldFile))
} finally {
    Remove-Item -Recurse -Force $Root -ErrorAction SilentlyContinue
}
if ($fails) { "$fails check(s) failed"; exit 1 }
'all checks passed'
exit 0
