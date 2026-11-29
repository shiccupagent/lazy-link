"""power - how much electricity a PC job used: the graphics card's own power reading (nvidia-smi, twice a second) and
the processor's load (about once a second), logged on the PC while the job runs, turned into watt-hours here.

A job script wraps its work in PS_START ... PS_STOP (Windows PowerShell); both files land in the job's results:
  power_gpu.csv   timestamp, power.draw W, utilization.gpu %, memory.used MiB    (nvidia-smi, NVIDIA cards only)
  power_cpu.csv   timestamp, processor time %, whose load: machine (Windows performance data) or job (the job
                  account's own processes, when it may not read the machine's counters)

summarize(DIR) gives the graphics card's energy measured (Wh, average and peak watts) and the processor's estimated
from its load: CPU_WATTS idle and flat out, a typical desktop processor unless the caller passes its own. Windows has
no standard way to read a processor's power, so that part is always marked as an estimate. Spans (name -> [start,
end] Unix seconds) split the energy by step.

  python3 video/power.py DIR [--cpu-watts IDLE FULL]   # prints the summary of a finished job's folder
"""
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

CPU_WATTS = (15.0, 125.0)   # a desktop processor: about this much idle and with every core busy

# The loggers run under a small watcher process that stops them when the job asks (PS_STOP) or when the job's own
# PowerShell is gone (killed for running too long, say), so a log never outlives its job.
WATCHER = r"""
$parent = [int]$env:POWER_PARENT
$smi = (Get-Command nvidia-smi -ErrorAction SilentlyContinue).Source
if (-not $smi -and (Test-Path "$env:SystemRoot\System32\nvidia-smi.exe")) { $smi = "$env:SystemRoot\System32\nvidia-smi.exe" }
$kids = @()
if ($smi) { $kids += Start-Process -FilePath $smi -PassThru -WindowStyle Hidden -ArgumentList @('--query-gpu=timestamp,power.draw,utilization.gpu,memory.used', '--format=csv,noheader,nounits', '-lms', '500', '-f', "$env:RENDER_OUT\power_gpu.csv") }
$cpu = "$env:RENDER_OUT\power_cpu.csv"
$cores = [Environment]::ProcessorCount; $prev = $null; $prevAt = $null
while ((Get-Process -Id $parent -ErrorAction SilentlyContinue) -and -not (Test-Path "$env:RENDER_OUT\power_stop")) {
  $now = [DateTime]::Now; $of = 'machine'
  $load = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'" -ErrorAction SilentlyContinue).PercentProcessorTime
  if ($load -eq $null) {
    # A job account may not read the machine's counters (the job runner's account often cannot): its own processes' CPU time instead.
    $of = 'job'; $sum = (Get-Process | Where-Object { $_.CPU -ne $null } | Measure-Object CPU -Sum).Sum
    if ($prev -ne $null) { $load = [math]::Round([math]::Min(100, [math]::Max(0, 100 * ($sum - $prev) / ($now - $prevAt).TotalSeconds / $cores)), 1) }
    $prev = $sum; $prevAt = $now
  }
  if ($load -ne $null) { Add-Content -Path $cpu -Value ($now.ToString('yyyy-MM-dd HH:mm:ss.fff', [Globalization.CultureInfo]::InvariantCulture) + ",$load,$of") }
  Start-Sleep -Milliseconds 700
}
foreach ($k in $kids) { Stop-Process -Id $k.Id -Force -ErrorAction SilentlyContinue }
"""


def _encoded(script):
    import base64
    return base64.b64encode(script.strip().encode("utf-16-le")).decode()


PS_START = r"""
[string][int][DateTimeOffset]::Now.Offset.TotalSeconds | Set-Content -NoNewline "$env:RENDER_OUT\power_tz.txt"
$env:POWER_PARENT = $PID
$__pw = Start-Process -FilePath powershell -PassThru -WindowStyle Hidden -ArgumentList @('-NoProfile', '-NonInteractive', '-EncodedCommand', '__WATCHER__')
""".replace("__WATCHER__", _encoded(WATCHER))

PS_STOP = r"""
New-Item -ItemType File -Force "$env:RENDER_OUT\power_stop" | Out-Null
if ($__pw) { $__pw.WaitForExit(8000) | Out-Null }
Remove-Item -Force -ErrorAction SilentlyContinue "$env:RENDER_OUT\power_stop"
"""


TZ = 0   # the PC's offset from UTC in seconds (power_tz.txt); both logs are in the PC's local time


def _when(text):
    text = text.strip().strip('"')
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp() - TZ
        except ValueError:
            continue
    return None


def _num(text):
    try:
        return float(text.strip().strip('"'))
    except ValueError:
        return None


def read_gpu(path):
    rows = []
    if not Path(path).is_file():
        return rows
    for r in csv.reader(Path(path).read_text(errors="replace").splitlines()):
        if len(r) >= 2:
            t, w = _when(r[0]), _num(r[1])
            if t is not None and w is not None:
                rows.append((t, w, _num(r[2]) if len(r) > 2 else None, _num(r[3]) if len(r) > 3 else None))
    return rows


def read_cpu(path):
    rows = []
    if not Path(path).is_file():
        return rows
    for r in csv.reader(Path(path).read_text(errors="replace").splitlines()):
        if len(r) >= 2:
            t, p = _when(r[0]), _num(r[1])
            if t is not None and p is not None:
                rows.append((t, p, r[2].strip() if len(r) > 2 else "machine"))
    return rows


def _energy(samples, lo=None, hi=None):
    """Trapezoid sum of (t, watts) inside [lo, hi] -> (Wh, seconds covered)."""
    pts = [(t, w) for t, w in samples if (lo is None or t >= lo) and (hi is None or t <= hi)]
    if len(pts) < 2:
        return 0.0, 0.0
    j = sum((b[0] - a[0]) * (a[1] + b[1]) / 2 for a, b in zip(pts, pts[1:]))
    return j / 3600.0, pts[-1][0] - pts[0][0]


def summarize(folder, spans=None, cpu_watts=CPU_WATTS):
    """The job's energy. `spans` {name: [start, end]} in Unix seconds as the PC's clock read them (its result.json)."""
    global TZ
    tz = Path(folder) / "power_tz.txt"
    TZ = int(tz.read_text().strip() or 0) if tz.is_file() else int(datetime.now().astimezone().utcoffset().total_seconds())
    gpu = read_gpu(Path(folder) / "power_gpu.csv")
    cpu = read_cpu(Path(folder) / "power_cpu.csv")
    idle, full = cpu_watts
    cpu_w = [(t, idle + (full - idle) * min(max(p, 0.0), 100.0) / 100.0) for t, p, _ in cpu]
    out = {"samples": {"gpu": len(gpu), "cpu": len(cpu)}}
    if gpu:
        wh, secs = _energy([(t, w) for t, w, _, _ in gpu])
        out["gpu"] = {"wh": round(wh, 2), "seconds": round(secs, 1), "avg_w": round(sum(w for _, w, _, _ in gpu) / len(gpu), 1),
                      "peak_w": round(max(w for _, w, _, _ in gpu), 1),
                      "avg_util_pct": round(sum(u or 0 for _, _, u, _ in gpu) / len(gpu), 1),
                      "peak_mem_mib": max((m or 0) for _, _, _, m in gpu)}
    if cpu:
        wh, secs = _energy(cpu_w)
        whose = "the job's own processes" if any(o == "job" for _, _, o in cpu) else "the whole machine"
        out["cpu_estimate"] = {"wh": round(wh, 2), "seconds": round(secs, 1), "avg_load_pct": round(sum(p for _, p, _ in cpu) / len(cpu), 1),
                               "load_of": whose, "watts_idle_full": [idle, full],
                               "note": "estimated from processor load, not measured"}
    if gpu or cpu:
        out["total_wh"] = round(out.get("gpu", {}).get("wh", 0) + out.get("cpu_estimate", {}).get("wh", 0), 2)
    if spans:
        out["steps"] = {}
        for name, (lo, hi) in spans.items():
            g = _energy([(t, w) for t, w, _, _ in gpu], lo, hi)[0] if gpu else 0.0
            c = _energy(cpu_w, lo, hi)[0] if cpu else 0.0
            out["steps"][name] = {"seconds": round(hi - lo, 1), "gpu_wh": round(g, 2), "cpu_wh_estimate": round(c, 2)}
    return out


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return
    cw = CPU_WATTS
    if "--cpu-watts" in args:
        i = args.index("--cpu-watts")
        cw = (float(args[i + 1]), float(args[i + 2]))
        del args[i:i + 3]
    folder = Path(args[0])
    spans = None
    rj = folder / "result.json"
    if rj.is_file():
        spans = json.loads(rj.read_text()).get("clock")
    print(json.dumps(summarize(folder, spans, cw), indent=1))


if __name__ == "__main__":
    main()
