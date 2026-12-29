<#
runner.ps1 - the PC job runner. setup-pc.ps1 copies it to C:\lazylink\runner\runner.ps1 and runs it
as the hidden 'lazylink' account from the LazyLink\LazyRunner scheduled task, outside any SSH
session, so a dropped link never kills a job.

A job is a folder C:\lazylink\jobs\<id>\ that the Mac fills (mac/pcjob):
  in.tar    the job folder from the Mac; must contain job.ps1
  job.json  {"timeout_s": 3600}
  ready     written last; the runner only picks up folders that have it
The runner unpacks in.tar into work\, runs job.ps1 there (env RENDER_OUT = the out\ folder,
RENDER_ROOT = C:\lazylink, RENDER_JOBS, RENDER_MEDIA, FFMPEG and BLENDER when found), keeps the PC awake while it runs, kills
the whole process tree on timeout or when a 'cancel' file appears, then packs out\ into out.tar.
status.json is the state: queued -> running -> done | failed | timeout | cancelled.
A job cancelled before it starts goes straight from queued to cancelled (seconds 0, empty out.tar).
One job at a time, oldest first, except that a job with a 'first' file (`pcjob run --first`, `pcjob first ID`)
goes ahead of every job without one (oldest first among them), and one with a 'top' file (`pcjob first ID --top`) ahead of
all of them (the one marked last first). When this file changes on disk the runner exits and the task's
loop starts the new copy (that is how `pcjob push-runner` updates it).

Short jobs (main runner): a job whose timeout_s is 600 or less may go before the long ones that wait, marked first or
not: after each long job up to 600 s of them in all, oldest first (first marks before the others), and one starts only
if its limit still fits in what is left of the 600. Then the next long job runs. So a long job loses at most 10 minutes,
and a one-minute job no longer waits behind a day of film renders. A short job that reaches its limit ends as a timeout
whose error says "too long for short": nothing is wrong with the job, send it again with a longer limit.

Lanes: a job folder with a 'lane' file (one word, e.g. test) belongs to that lane's runner, not this one. The main
runner starts one more copy of itself, `runner.ps1 -Lane test`, for short CPU/browser jobs (shelf checks, page
tests), so they run beside a long GPU job instead of waiting behind it. The lane runner has its own log, heartbeat and
lock (runner-test.*), never uses a warm server, caps each job at 15 min, and is a process of its own: a main
runner that restarts never kills its job. It restarts itself on a new runner.ps1 between its jobs, exits when the main
runner's heartbeat is over 5 min old, and the main runner starts it again when its heartbeat goes stale.

Warm server: a job whose in.tar has warm.json (imagegen's ComfyUI jobs) gets ONE long-lived helper process that
the runner owns, in its own kill-on-close job object, so it outlives the job and the next job skips its start:
  {"name", "exe", "cwd", "args": [...], "mkdirs": [...], "url", "health", "idle_s", "max_age_s", ...}
  ({root} in exe/cwd/args/mkdirs = this runner's root; exe and cwd are relative to it)
The job gets env LAZY_WARM = started | reused, LAZY_WARM_URL, LAZY_WARM_PID, LAZY_WARM_LOG (+ LAZY_WARM_LOG.err).
Same warm.json as the server that is up, and it answers: reused. It is stopped before any job without warm.json
or with a different one (Blender, voice, setup ... get the whole GPU), when a job does not end 'done', after
idle_s with no job, after max_age_s, and with the runner (its job object closes). Optional "free": {"path", "body"}
is a POST that makes it let go of its models without stopping (the memory check below uses it).

Holds: the oldest queued job waits, and `pcjob list` says why (runner<-lane>.hold), while
  - C:\lazylink\pause-until holds a time still to come (`pcjob pause HH:MM`; both runners), or
  - pause-until-main or pause-until-<lane> does (`pcjob pause HH:MM --lane main`; only that runner), or
  - (main runner only) the graphics card lacks the free memory the job needs: job.json "vram_gb" (0 = no GPU use),
    else the whole card less 8 GB. Checked again each minute. Windows does not say how much of the card each
    process holds, so a warm server of ours is freed (or stopped) before the card is judged full.
  - (lane runner only) the main runner has a film render or a video encode going, or
  - (main runner only) the job is a video encode and the lane runner has a page check going. Both end after 30 min.
A running job is never stopped by a hold.

Priority: a job whose job.json says "priority": "above" (pcjob asks for it on image, voice and music jobs) runs at Above Normal CPU
priority, with everything it starts and the warm server it uses; every other job runs at Normal, and lane jobs always do.
#>
param([ValidatePattern('^[a-z]{0,12}$')][string]$Lane = '')
$ErrorActionPreference = 'Stop'
# Startup trail (2026-12-12: a restart hung or died before 'runner up' and the task's window is hidden): each start,
# 'up', and any error that stops this script go to runner-start.log in the work folder, kept small. Only an error
# before where.json is read lands in start.log beside this file.
$StartLog = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'start.log'
trap { Add-Content $StartLog ("{0} pid {1} stopped: {2} (line {3})" -f (Get-Date -Format s), $PID, $_, $_.InvocationInfo.ScriptLineNumber); break }
$Root = Split-Path (Split-Path $MyInvocation.MyCommand.Path)
# where.json beside this file: the work folder moved to other drives (2026-12-09, the Kiln's C: is for Windows only).
# {"root": "M:/render", "jobs": "D:/render/jobs", "media": "D:/render/media", "env": {"TEMP": "M:/render/tmp/temp", ...}}
# The scheduled task still starts this copy; the root, jobs and media folders are there, and every job (and the
# lane runner) gets the env values. mac/pcjob's config.json names the same folders (pc_root, pc_jobs, pc_media,
# pc_runner_dir). No junction instead: a process started over ssh refuses one the job account made (WinError 448).
$Where = Join-Path (Split-Path $MyInvocation.MyCommand.Path) 'where.json'
$Jobs = $null; $Media = $null
if (Test-Path $Where) {
    $w = Get-Content $Where -Raw | ConvertFrom-Json
    if ($w.root) { $Root = ([string]$w.root).Replace('/', '\') }
    if ($w.jobs) { $Jobs = ([string]$w.jobs).Replace('/', '\') }
    if ($w.media) { $Media = ([string]$w.media).Replace('/', '\') }
    if ($w.env) {
        foreach ($p in $w.env.PSObject.Properties) {
            $v = ([string]$p.Value).Replace('/', '\')
            if ($p.Name -in 'TEMP', 'TMP') { New-Item -ItemType Directory -Force $v | Out-Null }
            Set-Item "env:$($p.Name)" $v
        }
    }
}
$StartLog = Join-Path $Root "runner-start.log"
if ((Test-Path $StartLog) -and (Get-Item $StartLog).Length -gt 64KB) { Remove-Item $StartLog -Force }
# Minutes since Windows started (the tick count read unsigned; it wraps after 49.7 days, harmless here): a runner that
# starts within 15 min of boot tells its interrupted jobs the PC restarted, not just the runner (2026-12-12).
$UpMin = [math]::Round([BitConverter]::ToUInt32([BitConverter]::GetBytes([Environment]::TickCount), 0) / 60000)
Add-Content $StartLog ("{0} start pid {1} lane '{2}' temp {3}, {4} min after boot" -f (Get-Date -Format s), $PID, $Lane, $env:TEMP, $UpMin)
if (-not $Jobs) { $Jobs = Join-Path $Root 'jobs' }
if (-not $Media) { $Media = Join-Path $Root 'media' }
$env:RENDER_JOBS = $Jobs     # pc/tidy.ps1 and video/pc/fluid_run.py read these two
$env:RENDER_MEDIA = $Media
$Suffix = if ($Lane) { "-$Lane" } else { '' }
$Log = Join-Path $Root "runner$Suffix.log"
$Beat = Join-Path $Root "runner$Suffix.heartbeat"
$MainBeat = Join-Path $Root 'runner.heartbeat'
$Lanes = @{ test = 900 }   # lane -> the most seconds one of its jobs may run
if ($Lane -and -not $Lanes.ContainsKey($Lane)) { throw "no lane '$Lane'" }
$Self = $MyInvocation.MyCommand.Path
$SelfHash = (Get-FileHash $Self).Hash
$script:SelfTime = (Get-Item $Self).LastWriteTimeUtc   # hashed again only when this moves (the loop runs every 2 s)
$Ps = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
$Tar = "$env:WINDIR\System32\tar.exe"

# Tools a job may use, found once at start (lazylink can only use what it can read).
$env:RENDER_ROOT = $Root
$ff = @((Join-Path $Root 'tools\ffmpeg\bin\ffmpeg.exe'), 'C:\Program Files\ffmpeg\bin\ffmpeg.exe', 'C:\Program Files\Kdenlive\bin\ffmpeg.exe') |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $ff) { $ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source }
if ($ff) { $env:FFMPEG = $ff }
$bl = Get-ChildItem 'C:\Program Files\Blender Foundation\Blender *\blender.exe' -ErrorAction SilentlyContinue |
    Sort-Object { [version](($_.Directory.Name -replace '[^0-9.]', '') + '.0') } -Descending | Select-Object -First 1
if ($bl) { $env:BLENDER = $bl.FullName }

# Each job runs inside a Windows job object: TerminateJobObject ends the job and everything
# it started (lazylink may not use taskkill or WMI), and KILL_ON_JOB_CLOSE means a runner that
# dies takes its job with it instead of leaving an orphan holding the GPU.
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
namespace LazyLink {
public static class Native {
    [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int cls, IntPtr info, uint len);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr proc);
    [DllImport("kernel32.dll")] static extern bool TerminateJobObject(IntPtr job, uint code);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
    public static IntPtr NewKillOnCloseJob() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new Exception("CreateJobObject failed " + Marshal.GetLastWin32Error());
        int size = IntPtr.Size == 8 ? 144 : 112;   // JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        IntPtr buf = Marshal.AllocHGlobal(size);
        try {
            for (int i = 0; i < size; i++) Marshal.WriteByte(buf, i, 0);
            Marshal.WriteInt32(buf, 16, 0x2000);    // BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
            if (!SetInformationJobObject(job, 9, buf, (uint)size)) throw new Exception("SetInformationJobObject failed " + Marshal.GetLastWin32Error());
        } finally { Marshal.FreeHGlobal(buf); }
        return job;
    }
    public static void Assign(IntPtr job, IntPtr proc) {
        if (!AssignProcessToJobObject(job, proc)) throw new Exception("AssignProcessToJobObject failed " + Marshal.GetLastWin32Error());
    }
    public static bool Kill(IntPtr job) { return TerminateJobObject(job, 1); }
    public const uint Normal = 0x20, Above = 0x8000;   // NORMAL_ and ABOVE_NORMAL_PRIORITY_CLASS
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool QueryInformationJobObject(IntPtr job, int cls, IntPtr info, uint len, IntPtr ret);
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool IsProcessInJob(IntPtr proc, IntPtr job, out bool yes);
    [DllImport("kernel32.dll", SetLastError = true)] static extern uint GetPriorityClass(IntPtr proc);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetPriorityClass(IntPtr proc, uint cls);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr proc, out uint code);
    // Move every process of a job object that is at priority class 'from' to 'to'; one at any other class chose it and
    // keeps it. Returns { moved, failed, the last failure's Windows error }. The job object's own priority limit is not
    // used: it asks for a privilege this account does not have and should not get (SE_INC_BASE_PRIORITY_NAME).
    public static int[] MovePriority(IntPtr job, uint from, uint to) {
        int moved = 0, failed = 0, err = 0;
        const int max = 2048;
        IntPtr buf = Marshal.AllocHGlobal(8 + max * IntPtr.Size);   // JOBOBJECT_BASIC_PROCESS_ID_LIST
        try {
            Marshal.WriteInt32(buf, 0, 0); Marshal.WriteInt32(buf, 4, 0);
            if (!QueryInformationJobObject(job, 3, buf, (uint)(8 + max * IntPtr.Size), IntPtr.Zero)) {
                err = Marshal.GetLastWin32Error();
                if (err != 234) return new int[] { 0, 1, err };     // 234: more processes than fit; the list holds the first ones
                err = 0;
            }
            int n = Math.Min(Marshal.ReadInt32(buf, 4), max);
            for (int i = 0; i < n; i++) {
                uint pid = (uint)Marshal.ReadIntPtr(buf, 8 + i * IntPtr.Size).ToInt64();
                IntPtr p = OpenProcess(0x1200, false, pid);          // set information + query limited information
                if (p == IntPtr.Zero) {
                    int no = Marshal.GetLastWin32Error();
                    if (no != 87) { failed++; err = no; }            // 87: it ended since the list was made
                    continue;
                }
                try {
                    bool mine;                                       // its number may belong to another process by now
                    if (!IsProcessInJob(p, job, out mine) || !mine || GetPriorityClass(p) != from) continue;
                    if (SetPriorityClass(p, to) && GetPriorityClass(p) == to) { moved++; continue; }
                    int e = Marshal.GetLastWin32Error();
                    uint code;                                       // 259: still running; one that just ended is no failure
                    if (GetExitCodeProcess(p, out code) && code == 259) { failed++; err = e; }
                } finally { CloseHandle(p); }
            }
        } finally { Marshal.FreeHGlobal(buf); }
        return new int[] { moved, failed, err };
    }
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("ntdll.dll")] static extern int NtSetInformationProcess(IntPtr h, int cls, ref int info, int len);
    [DllImport("kernel32.dll")] static extern bool SetProcessInformation(IntPtr h, int cls, ref int info, int len);
    // This runner's own I/O priority (ProcessIoPriority 33: 2 = Normal) and memory priority (ProcessMemoryPriority 0:
    // 5 = Normal); every process it starts inherits them. A standard user may set Normal on itself.
    public static string NormalIoAndMemory() {
        IntPtr me = GetCurrentProcess();
        int io = 2, mem = 5;
        int st = NtSetInformationProcess(me, 33, ref io, 4);
        bool ok = SetProcessInformation(me, 0, ref mem, 4);
        return "io " + (st == 0 ? "Normal" : "failed 0x" + st.ToString("x")) + ", memory " + (ok ? "Normal" : "failed " + Marshal.GetLastWin32Error());
    }
}
}
'@
# The LazyRunner task starts this runner with a scheduled task's default priority, 7: Below Normal CPU, Low I/O and
# Low memory priority. Every job and the warm ComfyUI inherit those. Tests from ssh sessions run at Normal, so the art
# got the leftovers. On 2026-11-21, with 10-12 ssh test jobs running, ComfyUI took 628 s to start (15-55 s normally),
# its picture request timed out, and this loop stalled for minutes. Low reads fell from about 5000/s to 35/s while
# normal-priority writes kept the disk busy. So the runner runs at Normal: its jobs share the PC fairly with the tests.
try { (Get-Process -Id $PID).PriorityClass = 'Normal'; $script:Prio = "cpu Normal, $([LazyLink.Native]::NormalIoAndMemory())" }
catch { $script:Prio = "could not raise: $_" }
$AWAKE = [uint32]2147483649   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
$RELEASE = [uint32]2147483648 # ES_CONTINUOUS
$WarmDir = Join-Path $Root 'warm'
$script:Warm = $null   # @{ name; spec (warm.json text); url; proc; job; started; last; idle_s; max_age_s; log }

# Native tools write warnings to stderr; under 'Stop' PowerShell 5.1 turns those into
# exceptions, so every native call goes through here and is judged by its exit code only.
function Invoke-Native {
    $ErrorActionPreference = 'Continue'
    $exe, $rest = $args
    & $exe @rest 2>&1 | Out-Null
    return $LASTEXITCODE
}
# A native call that can take minutes (packing a big out\ on a slow drive) waits in 2 s steps and keeps this runner's
# heartbeat fresh meanwhile. 2026-12-12: packing a timed-out web-video job's out.tar took about 4 min in one blocking
# call; pcjob called the runner DOWN, and at 5 min the lane runners would have stopped themselves.
function Invoke-NativeBeating {
    $exe, $rest = $args
    $psi = New-Object Diagnostics.ProcessStartInfo $exe
    $psi.Arguments = ($rest | ForEach-Object { $a = [string]$_; if ($a -match '[\s"]' -or $a -eq '') { '"' + $a.TrimEnd('\') + '"' } else { $a } }) -join ' '
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $p = [Diagnostics.Process]::Start($psi)
    $null = $p.Handle   # keeps the exit code readable
    while (-not $p.WaitForExit(2000)) { Set-Content $Beat (Get-Date -Format o) }
    return $p.ExitCode
}
function Write-Log($msg) {
    if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 1MB) { Move-Item $Log "$Log.1" -Force }
    Add-Content $Log ("{0} {1}" -f (Get-Date -Format s), $msg)
}
function Set-Status($dir, $st) {
    $st.updated = Get-Date -Format o
    $tmp = Join-Path $dir 'status.tmp'
    $st | ConvertTo-Json | Set-Content $tmp
    # The Mac reads status.json at any moment (pcjob wait/status/list). While a reader has it open, Windows only
    # marks the old file for deletion, and the move fails with "Cannot create a file when that file already
    # exists"; that once failed a job that never started. The reader lets go within milliseconds: retry.
    for ($i = 0; ; $i++) {
        try { Move-Item $tmp (Join-Path $dir 'status.json') -Force -ErrorAction Stop; return }
        catch { if ($i -ge 50) { throw }; Start-Sleep -Milliseconds 100 }
    }
}
# A job cancelled while it still waits its turn ends here, without unpacking or starting anything, so the Mac
# sees 'cancelled' within seconds instead of 'queued' until the runner reaches it. Runs while another job runs too.
# The lane a job folder belongs to: the one word in its 'lane' file, or '' (this main runner).
function Get-Lane($dir) {
    $f = Join-Path $dir 'lane'
    if (-not (Test-Path $f)) { return '' }
    try { return ([string](Get-Content $f -TotalCount 1)).Trim() } catch { return '?' }
}
# Main runner only: start the lane runners whose heartbeat went stale (missing, or over 30 s old), at most once a
# minute each. Their lock keeps it to one each; one that finds the lock taken exits at once.
$script:LaneStarted = @{}
function Watch-Lanes {
    if ($Lane) { return }
    foreach ($l in $Lanes.Keys) {
        $b = Join-Path $Root "runner-$l.heartbeat"
        $age = if (Test-Path $b) { ((Get-Date) - (Get-Item $b).LastWriteTime).TotalSeconds } else { 1e9 }
        $last = $script:LaneStarted[$l]
        if ($age -lt 30 -or ($last -and ((Get-Date) - $last).TotalSeconds -lt 60)) { continue }
        try {
            Start-Process $Ps -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$Self`"", '-Lane', $l `
                -WorkingDirectory $Root -WindowStyle Hidden | Out-Null
            Write-Log "started the $l lane runner (its heartbeat was $([int][math]::Min($age, 99999)) s old)"
        } catch { Write-Log "could not start the $l lane runner: $_" }
        $script:LaneStarted[$l] = Get-Date
    }
}
# The job folders still open: not yet ended. A folder with a status.json has ended for good (only pcjob prune/rm
# removes it, whole), so its name is remembered and it is never looked at again. 2026-12-17: both passes below ran
# Test-Path on all ~650 folders every 2 s, most of the runners' ~0.26 core all day, and file churn for the virus
# scanner. The memory is cleared every 10 min, so a removed and re-sent name can never be missed for long.
$script:Ended = New-Object 'System.Collections.Generic.HashSet[string]'
$script:EndedSince = Get-Date
function Get-OpenJobs {
    if (((Get-Date) - $script:EndedSince).TotalMinutes -ge 10) { $script:Ended.Clear(); $script:EndedSince = Get-Date }
    $open = New-Object 'System.Collections.Generic.List[System.IO.DirectoryInfo]'
    foreach ($p in [IO.Directory]::EnumerateDirectories($Jobs)) {
        $n = [IO.Path]::GetFileName($p)
        if ($script:Ended.Contains($n)) { continue }
        if ([IO.File]::Exists((Join-Path $p 'status.json'))) { [void]$script:Ended.Add($n); continue }
        $open.Add([IO.DirectoryInfo]::new($p))
    }
    return ,$open
}
function Skip-Cancelled($open) {
    foreach ($d in $open) {
        $dir = $d.FullName
        if ((Get-Lane $dir) -ne $Lane) { continue }
        if (-not ((Test-Path (Join-Path $dir 'ready')) -and (Test-Path (Join-Path $dir 'cancel')) -and
                  -not (Test-Path (Join-Path $dir 'status.json')))) { continue }
        try {
            $out = Join-Path $dir 'out'
            New-Item -ItemType Directory -Force $out | Out-Null
            [void](Invoke-Native $Tar -cf (Join-Path $dir 'out.tar') -C $out .)   # empty, so fetch works as for any ended job
            Set-Status $dir @{ id = $d.Name; state = 'cancelled'; started = $null; timeout_s = $null; pid = $null
                               exit = $null; seconds = 0; ended = (Get-Date -Format o) }
            Write-Log "end $($d.Name) cancelled before it started"
        } catch { Write-Log "could not end cancelled job $($d.Name): $_" }
    }
}
function Stop-Warm($why) {
    $w = $script:Warm
    if (-not $w) { return }
    $script:Warm = $null
    [void][LazyLink.Native]::Kill($w.job)
    try { $w.proc.WaitForExit(15000) | Out-Null } catch {}
    [void][LazyLink.Native]::CloseHandle($w.job)
    Write-Log "warm $($w.name) stopped ($why) after $([math]::Round(((Get-Date) - $w.started).TotalMinutes, 1)) min"
}
function Test-WarmAnswers($w) {
    if ($w.proc.HasExited) { return $false }
    $ProgressPreference = 'SilentlyContinue'
    try { Invoke-WebRequest ($w.url + $w.health) -UseBasicParsing -TimeoutSec 5 | Out-Null; return $true } catch { return $false }
}
function Expand-Root($s) { return ([string]$s).Replace('{root}', $Root).Replace('/', '\') }
function Resolve-Root($s) { $p = Expand-Root $s; if ([IO.Path]::IsPathRooted($p)) { return $p }; return (Join-Path $Root $p) }
# Before a job: reuse, start or stop the warm server, and say which in the job's env. Never fails the job:
# anything wrong here leaves no warm server, and the job starts its own as it always did.
function Use-Warm($work) {
    foreach ($n in 'LAZY_WARM', 'LAZY_WARM_URL', 'LAZY_WARM_PID', 'LAZY_WARM_LOG') { Remove-Item "env:$n" -ErrorAction SilentlyContinue }
    $f = Join-Path $work 'warm.json'
    if (-not (Test-Path $f)) { Stop-Warm 'the next job does not use it'; return }
    try {
        $text = (Get-Content $f -Raw).Trim()
        $spec = $text | ConvertFrom-Json
        $w = $script:Warm
        if ($w -and $w.spec -ne $text) { Stop-Warm 'the next job wants another one' }
        elseif ($w -and -not (Test-WarmAnswers $w)) { Stop-Warm 'it stopped answering' }
        $how = 'reused'
        if (-not $script:Warm) {
            $exe = Resolve-Root $spec.exe
            if (-not (Test-Path $exe)) { throw "no $exe" }
            foreach ($d in @($spec.mkdirs)) { if ($d) { New-Item -ItemType Directory -Force (Expand-Root $d) | Out-Null } }
            New-Item -ItemType Directory -Force $WarmDir | Out-Null
            $wlog = Join-Path $WarmDir "$($spec.name).log"   # not $log: names ignore case, and Write-Log reads $Log
            # Start-Process joins arguments with spaces: quote the ones that have spaces
            $argv = @($spec.args | ForEach-Object { $a = ([string]$_).Replace('{root}', $Root); if ($a -match '\s') { '"' + $a + '"' } else { $a } })
            $p = Start-Process $exe -ArgumentList $argv -WorkingDirectory (Resolve-Root $spec.cwd) -WindowStyle Hidden -PassThru `
                -RedirectStandardOutput $wlog -RedirectStandardError "$wlog.err"
            # Python loads for far longer than this takes, and ComfyUI starts no children, so nothing escapes the job object.
            $job = [LazyLink.Native]::NewKillOnCloseJob()
            [LazyLink.Native]::Assign($job, $p.Handle)
            $script:Warm = @{ name = $spec.name; spec = $text; url = $spec.url; health = $spec.health; proc = $p; job = $job
                              started = Get-Date; last = Get-Date; idle_s = [int]$spec.idle_s; max_age_s = [int]$spec.max_age_s; log = $wlog }
            Write-Log "warm $($spec.name) started (pid $($p.Id))"
            $how = 'started'
        }
        $env:LAZY_WARM = $how; $env:LAZY_WARM_URL = $script:Warm.url
        $env:LAZY_WARM_PID = "$($script:Warm.proc.Id)"; $env:LAZY_WARM_LOG = $script:Warm.log
    } catch {
        Write-Log "warm server not used: $_"
        Stop-Warm 'it could not be used'
        foreach ($n in 'LAZY_WARM', 'LAZY_WARM_URL', 'LAZY_WARM_PID', 'LAZY_WARM_LOG') { Remove-Item "env:$n" -ErrorAction SilentlyContinue }
    }
}
# Between jobs: stop the warm server when it died, sat idle too long, or got too old.
function Watch-Warm {
    $w = $script:Warm
    if (-not $w) { return }
    if ($w.proc.HasExited) { Stop-Warm "it exited ($($w.proc.ExitCode))"; return }
    $now = Get-Date
    if ($w.idle_s -gt 0 -and ($now - $w.last).TotalSeconds -gt $w.idle_s) { Stop-Warm "idle $($w.idle_s) s"; return }
    if ($w.max_age_s -gt 0 -and ($now - $w.started).TotalSeconds -gt $w.max_age_s) { Stop-Warm "older than $($w.max_age_s) s" }
}
# ---- holds ----
# 2026-12-02 ~19:10: the owner was using the Kiln while a llama-server in their own session held about 19 GB of the
# 3090's 24 GB. This runner then started an art job that wanted about 23.5 GB; the card sat at 100% with 23.6 of
# 24.5 GB in use until the owner's screen went black. Now a GPU job starts only when the card has room for it.
$GpuOthersMaxGb = 8    # a job that does not say its "vram_gb" needs the whole card less this much free
$WarmSlackGb = 1.5     # what a warm server may still hold with its models let go (CUDA context, allocator cache)
$Smi = @((Join-Path $env:WINDIR 'System32\nvidia-smi.exe'), 'C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe') |
    Where-Object { Test-Path $_ } | Select-Object -First 1
$PauseFile = Join-Path $Root 'pause-until'
$LanePauseFile = Join-Path $Root "pause-until-$(if ($Lane) { $Lane } else { 'main' })"   # this runner's own; pcjob looks for this name here
$HoldFile = Join-Path $Root "runner$Suffix.hold"
$script:HoldText = $null; $script:GpuWhy = $null; $script:GpuFor = $null; $script:GpuNext = [datetime]::MinValue
$script:SmiWarned = $false
$Inv = [Globalization.CultureInfo]::InvariantCulture
# 2026-12-24: program starts on the PC froze for 5 s or more in 0.4% of looks with nothing beside the tests, in 2-8% beside
# a film render (Chrome drawing frames, or Blender), and in about half with a video encode beside a render or a page check.
# So a lane job waits for a render or an encode on the main lane, and an encode on the main lane waits for a page check:
# HoldMaxMin at most. Each runner writes the name of its running job to <lane>-job; what a job is, its own job.ps1 says.
$HoldMaxMin = 30
$BesideFile = Join-Path $Root "runner$Suffix.beside"   # there while a lane job sent now would have to wait: `pcjob lane` says busy
$KindSeen = @{}   # job -> its kind, once its script was read: the queue is looked at every 2 s, and tar is a program start
$HoldSeen = @{}   # main lane: job -> when it was first held (it may have queued for hours before it was its turn)
$FilmRe = '(?im)^[^#\r\n]*(\brender\.mjs\b|&\s*"?\$env:BLENDER\b)'
$EncodeRe = '(?im)^[^#\r\n]*\b(libx26[45]|libvpx(-vp9)?|libaom-av1|libsvtav1)\b'
$PageRe = '(?im)^[^#\r\n]*\bcheck\.mjs\b'

# The end of a `pcjob pause` (epoch seconds, so every runner reads it the same) in this PC's local time, or $null:
# a passed or unreadable one is none.
function Get-PausedUntil($file = $PauseFile) {
    if (-not (Test-Path $file)) { return $null }
    try { $t = [DateTimeOffset]::FromUnixTimeSeconds([long]([string](Get-Content $file -TotalCount 1)).Trim()) } catch { return $null }
    if ($t.UtcDateTime -gt [datetime]::UtcNow) { return $t.LocalDateTime }
    return $null
}
# Card 0's total and used memory in GB (nvidia-smi counts MiB), or $null when it gives no usable answer.
function Get-GpuMemory {
    if (-not $Smi) { return $null }
    $ErrorActionPreference = 'Continue'
    $lines = @(& $Smi '--query-gpu=memory.total,memory.used' '--format=csv,noheader,nounits' 2>$null)
    if ($LASTEXITCODE -ne 0 -or $lines.Count -lt 1) { return $null }
    $p = ([string]$lines[0]).Split(',')
    $total = 0.0; $used = 0.0
    $f = [Globalization.NumberStyles]::Float
    if ($p.Count -lt 2 -or -not [double]::TryParse($p[0].Trim(), $f, $Inv, [ref]$total) -or
        -not [double]::TryParse($p[1].Trim(), $f, $Inv, [ref]$used) -or $total -le 0) { return $null }
    return @{ total = $total / 1024; used = $used / 1024 }
}
# job.json "vram_gb": the GB of graphics memory the job needs free (0 = it does not use the card), or $null: not said.
function Get-JobVram($dir) {
    try { $v = (Get-Content (Join-Path $dir 'job.json') -Raw | ConvertFrom-Json).vram_gb } catch { return $null }
    if ($null -eq $v) { return $null }
    try { return [math]::Max(0.0, [double]$v) } catch { return $null }
}
# Make our warm server let go of its models (warm.json "free"), or stop it when it has no such call or the call fails.
function Clear-WarmMemory {
    $w = $script:Warm
    if (-not $w) { return }
    $f = $null
    try { $f = ($w.spec | ConvertFrom-Json).free } catch {}
    if (-not $f -or -not $f.path) { Stop-Warm 'the memory check measures the card without it'; Start-Sleep 2; return }
    try {
        $ProgressPreference = 'SilentlyContinue'
        $body = if ($f.body) { $f.body | ConvertTo-Json -Compress -Depth 5 } else { '{}' }
        Invoke-WebRequest ($w.url + $f.path) -Method Post -Body $body -ContentType 'application/json' -UseBasicParsing -TimeoutSec 5 | Out-Null
        Start-Sleep 3   # ComfyUI lets go between queue items: within a second or two when nothing is queued
        Write-Log "warm $($w.name) let go of its models for the memory check"
    } catch { Stop-Warm "it could not let go of its models: $_"; Start-Sleep 2 }
}
# Why the job in $dir must wait for the graphics card, or $null when it may start.
function Get-GpuHold($dir) {
    $want = Get-JobVram $dir
    if ($want -eq 0) { return $null }
    $m = Get-GpuMemory
    if (-not $m) {
        if (-not $script:SmiWarned) { Write-Log 'nvidia-smi gave no memory numbers: jobs start without the graphics memory check'; $script:SmiWarned = $true }
        return $null
    }
    $need = if ($null -ne $want) { [math]::Min($want, $m.total) } else { $m.total - $GpuOthersMaxGb }
    $slack = 0.0
    if ($m.total - $m.used -lt $need -and $script:Warm) {
        Clear-WarmMemory
        $m = Get-GpuMemory
        if ($m -and $script:Warm -and $m.total - $m.used + $WarmSlackGb -lt $need) {
            Stop-Warm 'the card is still too full with its models let go'; Start-Sleep 2; $m = Get-GpuMemory
        }
        if (-not $m) { return $null }
        if ($script:Warm) { $slack = $WarmSlackGb }
    }
    $free = $m.total - $m.used + $slack
    if ($free -ge $need) { return $null }
    return ('the graphics card has {0:N1} GB free ({1:N1} of {2:N1} GB in use by other programs); the job needs {3:N1} GB' -f
            $free, ($m.used - $slack), $m.total, $need)
}
function Get-JobFile($lane) { return Join-Path $Root "$(if ($lane) { $lane } else { 'main' })-job" }
function Get-JobText($dir) {
    $p = Join-Path $dir 'work\job.ps1'
    if (Test-Path $p) { return [IO.File]::ReadAllText($p) }
    return [string]((& $Tar -xOf (Join-Path $dir 'in.tar') './job.ps1' 'job.ps1' 2>$null) -join "`n")   # still queued: not unpacked yet
}
# ---- short jobs between the long ones ----
$ShortMax = 600                  # seconds: a job with this limit or less is short
$script:ShortLeft = $ShortMax    # how much of the short jobs' time since the last long job is left

# job.json "timeout_s", or an hour when it says none.
function Get-JobLimit($dir) {
    $t = 3600
    try { $t = [int](Get-Content (Join-Path $dir 'job.json') -Raw | ConvertFrom-Json).timeout_s } catch {}
    if ($t -le 0) { $t = 3600 }
    return $t
}
function Test-Short($limit) { return ($limit -gt 0 -and $limit -le $ShortMax) }
# When the job was marked with `pcjob first ID --top` (milliseconds, this PC's clock), or 0: it is not.
function Get-TopMark($dir) {
    $f = Join-Path $dir 'top'
    if (-not (Test-Path $f)) { return [long]0 }
    try { return [long]([string](Get-Content $f -TotalCount 1)).Trim() } catch { return [long]1 }   # a mark all the same
}
# The job to start next from this runner's waiting jobs ($waiting: their folders), or $null.
function Select-Next($waiting) {
    $all = @($waiting | Where-Object { $_ })
    if (-not $all) { return $null }
    $top = $all | Where-Object { (Get-TopMark $_.FullName) -gt 0 } | Sort-Object { Get-TopMark $_.FullName } -Descending | Select-Object -First 1
    if ($top) { return $top }
    $line = @($all | Sort-Object @{ Expression = { -not (Test-Path (Join-Path $_.FullName 'first')) } }, CreationTime)
    if ($Lane) { return $line[0] }
    $long = $null
    foreach ($j in $line) {
        $limit = Get-JobLimit $j.FullName
        if (Test-Short $limit) { if ($limit -le $script:ShortLeft) { return $j } }
        elseif (-not $long) { $long = $j }
    }
    if ($long) { return $long }
    return $line[0]   # only short jobs wait, so they keep nobody waiting
}
# After a job of $limit s that took $took s.
function Set-ShortLeft($limit, $took) {
    if (Test-Short $limit) { $script:ShortLeft = [math]::Max(0, $script:ShortLeft - [int][math]::Ceiling($took)) }
    else { $script:ShortLeft = $ShortMax }
}
# What the job is, when it matters here: 'film render', 'video encode', 'page check', '' (none of these) or '?' (no script to read yet).
function Get-JobKind($dir) {
    $n = Split-Path $dir -Leaf
    if (-not $KindSeen.ContainsKey($n)) { $k = Read-JobKind $dir; if ($k -eq '?') { return $k }; $KindSeen[$n] = $k }
    return $KindSeen[$n]
}
function Read-JobKind($dir) {
    try { $t = Get-JobText $dir } catch { return '?' }
    if (-not $t.Trim()) { return '?' }
    if ($t -match $FilmRe) { return 'film render' }
    if ($t -match $EncodeRe) { return 'video encode' }
    if ($t -match $PageRe) { return 'page check' }
    return ''
}
# The job that lane's runner has going, as @{ id; kind }, or $null. A name left by a runner that died is told by its status.json.
function Get-RunningJob($lane) {
    try {
        $id = ([string](Get-Content (Get-JobFile $lane) -TotalCount 1 -ErrorAction Stop)).Trim()
        if (-not $id) { return $null }
        $dir = Join-Path $Jobs $id
        if ((Get-Content (Join-Path $dir 'status.json') -Raw -ErrorAction Stop | ConvertFrom-Json).state -ne 'running') { return $null }
        $kind = Get-JobKind $dir
        if ($kind -eq '?' -and -not $lane) { $kind = 'film render' }   # just started, its script not there yet: taken for a render, for this look
        return @{ id = $id; kind = $kind }
    } catch { return $null }
}
function Set-Beside {
    if (-not $Lane) { return }
    $o = Get-RunningJob ''
    if ($o -and $o.kind -in 'film render', 'video encode') { if (-not (Test-Path $BesideFile)) { Set-Content $BesideFile "$($o.kind) $($o.id)" } }
    elseif (Test-Path $BesideFile) { Remove-Item $BesideFile -Force }
}
function Get-BesideHold($next) {
    if ($Lane) {
        $other = Get-RunningJob ''
        if (-not $other -or $other.kind -notin 'film render', 'video encode') { return $null }
        try { $from = (Get-Item (Join-Path $next.FullName 'ready') -ErrorAction Stop).LastWriteTime } catch { return $null }
    } else {
        $other = Get-RunningJob 'test'
        if (-not $other -or $other.kind -ne 'page check' -or (Get-JobKind $next.FullName) -ne 'video encode') { return $null }
        if (-not $HoldSeen.ContainsKey($next.Name)) { $HoldSeen[$next.Name] = Get-Date }
        $from = $HoldSeen[$next.Name]
    }
    $until = $from.AddMinutes($HoldMaxMin)
    if ((Get-Date) -ge $until) { return $null }
    return "a $($other.kind) runs ($($other.id)); $($next.Name) starts after it, or at $($until.ToString('HH:mm')) at the latest"   # pcjob wait looks for "starts after it, or at"
}
# Why the queue must wait ($next: the oldest queued job folder, or $null), or $null. The card is looked at once a minute.
function Get-Hold($next) {
    $p = Get-PausedUntil
    if ($p) { return "paused until $($p.ToString('yyyy-MM-dd HH:mm')) (pcjob pause; pcjob pause off lifts it)" }
    $p = Get-PausedUntil $LanePauseFile
    if ($p) {   # never "paused until": tools read those words as a pause of every line
        $n = if ($Lane) { $Lane } else { 'main' }
        return "only the $n line is held, until $($p.ToString('yyyy-MM-dd HH:mm')) (pcjob pause off --lane $n lifts it)"
    }
    if (-not $next) { return $null }
    if ($Lane) { return Get-BesideHold $next }   # lane jobs are short CPU and browser jobs: no memory check
    $why = Get-BesideHold $next
    if ($why) { return $why }
    if ($script:GpuFor -eq $next.Name -and (Get-Date) -lt $script:GpuNext) { return $script:GpuWhy }
    $script:GpuFor = $next.Name
    $script:GpuWhy = Get-GpuHold $next.FullName
    $script:GpuNext = if ($script:GpuWhy) { (Get-Date).AddSeconds(60) } else { [datetime]::MinValue }
    return $script:GpuWhy
}
# ---- priority ----
# 2026-12-22: with 8 tests beside it, a voice job ran about 5 times slower than usual and the graphics card sat at its idle
# clock (540 MHz): the job's few CPU threads, which feed the card, waited their turn among the tests'. At Above Normal
# they go first. Windows starts a child of an Above Normal process at Normal, so the job is looked over every 2 s.
# job.json "priority": "above", or anything else (and every lane job): normal.
function Get-JobPriority($dir) {
    if ($Lane) { return 'normal' }
    try { if ((Get-Content (Join-Path $dir 'job.json') -Raw | ConvertFrom-Json).priority -eq 'above') { return 'above' } } catch {}
    return 'normal'
}
# Raise what a job object holds (the job's, or the warm server's). Returns why not, or $null. Never throws: a job that
# cannot be raised runs at Normal.
function Get-RaiseError($job) {
    try {
        $r = [LazyLink.Native]::MovePriority($job, [LazyLink.Native]::Normal, [LazyLink.Native]::Above)
        if ($r[1] -gt 0) { return "Windows error $($r[2]) on $($r[1]) process(es)" }
        return $null
    } catch { return "$_" }
}
# The warm server is not the job's child but does an image job's work, so it goes at the priority of the job it serves.
function Reset-WarmPriority {
    if (-not $script:Warm) { return }
    try { [void][LazyLink.Native]::MovePriority($script:Warm.job, [LazyLink.Native]::Above, [LazyLink.Native]::Normal) }
    catch { Write-Log "could not put warm $($script:Warm.name) back to normal priority: $_" }
}
# One look at a running job that asked for Above Normal. $st.priority (status.json) says what it got; the first failure
# is noted there and in the runner's log, and in the job's own log when it ends.
function Step-Priority($id, $dir, $st, $jobObj) {
    $why = Get-RaiseError $jobObj
    if (-not $why -and $script:Warm) { $why = Get-RaiseError $script:Warm.job; if ($why) { $why = "warm $($script:Warm.name): $why" } }
    if ($why -and $st.priority -notlike 'normal:*') {
        $st.priority = "normal: could not raise all of it ($why)"
        try { Set-Status $dir $st; Write-Log "$id asked for above normal priority; $($st.priority)" } catch {}   # a note never fails the job
    }
}
# runner<-lane>.hold = "<since> <why>" while the queue waits; gone otherwise. Logged when the reason changes.
function Set-Hold($why) {
    if ($why -eq $script:HoldText) { return }
    $was = $script:HoldText
    $script:HoldText = $why
    if ($why) {
        if (-not $was) { $script:HoldSince = Get-Date -Format o }
        Set-Content $HoldFile "$($script:HoldSince) $why"
        Write-Log "holding: $why"
    } else {
        Remove-Item $HoldFile -Force -ErrorAction SilentlyContinue
        Write-Log 'hold over'
    }
}

function Invoke-Job($dir) {
    $id = Split-Path $dir -Leaf
    $timeout = Get-JobLimit $dir
    if ($Lane -and ($timeout -le 0 -or $timeout -gt $Lanes[$Lane])) { $timeout = $Lanes[$Lane] }
    $above = (Get-JobPriority $dir) -eq 'above'
    $st = @{ id = $id; state = 'running'; started = (Get-Date -Format o); timeout_s = $timeout; pid = $null; exit = $null; seconds = $null
             priority = $(if ($above) { 'above normal' } else { 'normal' }) }
    Set-Status $dir $st
    Write-Log "start $id (timeout ${timeout}s, priority $($st.priority))"
    try { Set-Content (Get-JobFile $Lane) $id } catch { Write-Log "could not write the running job's name: $_" }
    $work = Join-Path $dir 'work'; $out = Join-Path $dir 'out'
    New-Item -ItemType Directory -Force $work, $out | Out-Null
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $jobObj = [IntPtr]::Zero
    try {
        $rc = Invoke-Native $Tar -xf (Join-Path $dir 'in.tar') -C $work
        if ($rc -ne 0) { throw "tar unpack failed ($rc)" }
        if (-not (Test-Path (Join-Path $work 'job.ps1'))) { throw 'job.ps1 missing from in.tar' }
        if (-not $Lane) { Use-Warm $work }   # a lane job never touches the main runner's warm server
        if (-not $above) { Reset-WarmPriority }
        $env:RENDER_JOB = $id; $env:RENDER_OUT = $out
        $p = Start-Process $Ps -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $work 'job.ps1') `
            -WorkingDirectory $work -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $dir 'log.txt') -RedirectStandardError (Join-Path $dir 'err.txt')
        # Assigned right after start: powershell.exe takes far longer to load than this, so
        # job.ps1 cannot have started a child outside the job object yet.
        $jobObj = [LazyLink.Native]::NewKillOnCloseJob()
        [LazyLink.Native]::Assign($jobObj, $p.Handle)   # reading Handle also keeps the exit code readable
        $st.pid = $p.Id; Set-Status $dir $st
        if ($above) { Step-Priority $id $dir $st $jobObj }
        [void][LazyLink.Native]::SetThreadExecutionState($AWAKE)
        $end = 'done'
        while (-not $p.WaitForExit(2000)) {
            Set-Content $Beat (Get-Date -Format o)
            if ($above) { Step-Priority $id $dir $st $jobObj }
            Skip-Cancelled (Get-OpenJobs)
            Watch-Lanes
            $why = if (Test-Path (Join-Path $dir 'cancel')) { 'cancelled' } elseif ($clock.Elapsed.TotalSeconds -gt $timeout) { 'timeout' }
            if ($why) {
                [void][LazyLink.Native]::Kill($jobObj)
                $p.WaitForExit(10000) | Out-Null
                $end = $why; break
            }
        }
        $st.exit = $p.ExitCode
        if ($end -eq 'timeout' -and -not $Lane -and (Test-Short $timeout)) {
            $st.error = "too long for short: it was not done after ${timeout} s. Nothing says the job is faulty: send it again with a limit over ${ShortMax} s (pcjob run --timeout 3600)"
        }
        if ($end -eq 'done' -and $p.ExitCode -ne 0) { $end = 'failed' }
    } catch {
        $end = 'failed'; $st.error = "$_"
    } finally {
        # a job that did not finish may have left work queued in the warm server, or broken it: start fresh next time
        if ($end -ne 'done') { Stop-Warm "job $id ended $end" } elseif ($script:Warm) { $script:Warm.last = Get-Date }
        [void][LazyLink.Native]::SetThreadExecutionState($RELEASE)
        # Closing the job object also ends anything job.ps1 left running in the background.
        if ($jobObj -ne [IntPtr]::Zero) { [void][LazyLink.Native]::CloseHandle($jobObj) }
        if ($st.priority -like 'normal:*') {   # now, not earlier: the job's own output would write over it
            try { Add-Content (Join-Path $dir 'log.txt') "runner: this job asked for above normal priority and ran at $($st.priority)" } catch {}
        }
    }
    if ((Invoke-NativeBeating $Tar -cf (Join-Path $dir 'out.tar') -C $out .) -ne 0) { $st.error = "$($st.error) packing out.tar failed".Trim() }
    $st.state = $end; $st.seconds = [math]::Round($clock.Elapsed.TotalSeconds, 1); $st.ended = Get-Date -Format o
    Set-Status $dir $st
    Write-Log "end $id $end exit=$($st.exit) $($st.seconds)s"
}

New-Item -ItemType Directory -Force $Jobs | Out-Null
# One runner at a time: the lock file stays open (unshared) for this runner's whole life.
try { $lock = [IO.File]::Open((Join-Path $Root "runner$Suffix.lock"), 'OpenOrCreate', 'ReadWrite', 'None') }
catch {
    if ($Lane) { exit 0 }   # this lane already has its runner
    Write-Log "another runner holds runner.lock; pid $PID exits"; Start-Sleep 30; exit 0
}
Write-Log "runner up (pid $PID; $script:Prio)"
Add-Content $StartLog ("{0} pid {1} up" -f (Get-Date -Format s), $PID)
Remove-Item $HoldFile, $BesideFile -Force -ErrorAction SilentlyContinue   # a hold left by the runner before this one
# A job left 'running' by a crash or reboot is marked failed, never silently rerun. Each runner sweeps only its own
# lane: a lane runner keeps running its job while the main runner restarts.
Get-ChildItem $Jobs -Directory | ForEach-Object {
    if ((Get-Lane $_.FullName) -ne $Lane) { return }
    $sf = Join-Path $_.FullName 'status.json'
    if ((Test-Path $sf) -and ((Get-Content $sf -Raw | ConvertFrom-Json).state -eq 'running')) {
        $st = @{}; (Get-Content $sf -Raw | ConvertFrom-Json).psobject.Properties | ForEach-Object { $st[$_.Name] = $_.Value }
        $st.state = 'failed'; $st.error = 'runner restarted while this job was running'
        if ($UpMin -lt 15) { $st.error += ': the PC itself restarted (Windows started about {0:HH:mm})' -f (Get-Date).AddMinutes(-$UpMin) }
        Set-Status $_.FullName $st
    }
}
while ($true) {
    Set-Content $Beat (Get-Date -Format o)
    $t = (Get-Item $Self).LastWriteTimeUtc
    if ($t -ne $script:SelfTime) {
        $script:SelfTime = $t
        if ((Get-FileHash $Self).Hash -ne $SelfHash) { Stop-Warm 'the runner restarts'; Write-Log 'runner.ps1 changed; restarting'; exit 0 }
    }
    if ($Lane -and (-not (Test-Path $MainBeat) -or ((Get-Date) - (Get-Item $MainBeat).LastWriteTime).TotalSeconds -gt 300)) {
        Write-Log 'the main runner has been quiet for 5 min; exiting'; exit 0
    }
    $open = Get-OpenJobs
    Skip-Cancelled $open
    Watch-Lanes
    $next = Select-Next ($open |
        Where-Object { (Test-Path (Join-Path $_.FullName 'ready')) -and -not (Test-Path (Join-Path $_.FullName 'status.json')) -and
                       (Get-Lane $_.FullName) -eq $Lane })
    try { Watch-Warm } catch { Write-Log "warm check failed: $_"; try { Stop-Warm 'its check failed' } catch {} }
    try { Set-Beside } catch { Write-Log "beside check failed: $_" }
    $why = $null
    try { $why = Get-Hold $next } catch { Write-Log "hold check failed: $_" }   # a broken check never blocks the queue
    Set-Hold $why
    if (-not $next -or $why) { Start-Sleep 2; continue }
    $limit = Get-JobLimit $next.FullName; $took = [Diagnostics.Stopwatch]::StartNew()
    try { Invoke-Job $next.FullName }
    catch {
        Write-Log "runner error on $($next.Name): $_"
        try { Set-Status $next.FullName @{ id = $next.Name; state = 'failed'; error = "runner error: $_" } } catch {}
    }
    Set-ShortLeft $limit $took.Elapsed.TotalSeconds
}
