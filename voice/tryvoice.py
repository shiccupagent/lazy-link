#!/usr/bin/env python3
"""tryvoice.py ENGINE LINES.json --voices VOICES.json --out DIR [--ref REF.wav --ref-text "what the clip says"] [--seed N]
- try an open voice engine on the PC: say the same lines in each voice VOICES.json asks for, then let Whisper write down
what it heard. For side-by-side tests before picking a narrator engine; the engines, their licences and their pinned
code and weights are in voice/engines.json (one venv each, installed on first use).

VOICES.json is a list of voices; each is {"name", "mode", ...} (mode: clone, design, stock or instruct; voice/pc/tryvoice_pc.py
says what each needs). Voices whose mode the engine lacks are skipped. A clone copies --ref (its words in --ref-text).
LINES.json is describe.py's format ({"lines": [{"id", "text"}]} or a list). Write numbers as words. An optional
"same": [[regex, word], ...] counts other spellings of a made-up name as right (Whisper can only guess those).

Writes DIR/<voice>/<id>.wav and DIR/report.json: per voice the load time, seconds per line, real-time factor, peak graphics
memory, and per line what Whisper heard and the word errors (Whisper large-v3; tech words like "llama.cpp" count as
said when heard as "llama cpp"). One take per line with the same seed for every engine: no retakes, so a test is fair.
Exit 0 when lines came back, 1 when none did.

tryvoice.py --listen DIR LINES.json: only the Whisper pass and the report, for takes made another way (DIR/<voice>/<id>.wav,
DIR/timing.json optional): how the current engine's takes get the same word-error count. It runs Whisper on the CPU, on the
PC's test lane, so it never waits behind the GPU queue (a few minutes of audio at most on a busy PC; --gpu runs it on the
graphics card in the main queue instead).

Big downloads: set "voice_store" in config.json to a folder on a roomy drive of the PC (venvs, code and the weights'
Hugging Face cache go there); the default is the PC's work folder. Windows PC only for now.

    python3 voice/tryvoice.py qwen3tts lines.json --voices voices.json --ref ref.wav --ref-text "..." --out out/qwen3"""
import argparse, json, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "imagegen"))
import imagegen  # noqa: E402

PS1 = r"""$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'   # Windows PowerShell's progress bars made Expand-Archive take 12 min for a 1.6 MB zip
$job = (Get-Location).Path
$e = Get-Content engine.json -Raw | ConvertFrom-Json
$store = '__STORE__'; if (-not $store) { $store = $env:RENDER_ROOT }
$store = $store.Replace('/', '\')   # one kind of slash: ZONOS3 compares cache paths as text (2026-12-10)
$tools = Join-Path $env:RENDER_ROOT 'tools'; $uv = "$tools\uv\uv.exe"
if (-not (Test-Path $uv)) { 'uv is not installed on the PC: run imagegen.py setup first'; exit 3 }
$env:UV_PYTHON_INSTALL_DIR = "$store\python"; $env:UV_CACHE_DIR = "$store\uv-cache"   # nothing on C: (owner 2026-12-09: C: is Windows only)
$env:HF_HOME = "$store\hf"; $env:HF_HUB_DISABLE_TELEMETRY = '1'; $env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'
New-Item -ItemType Directory -Force "$store\src", "$store\venv", "$store\tmp" | Out-Null
function Get-Code($repo, $sha, $dest) {
  $tmp = "$store\tmp\code-$PID"; if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
  New-Item -ItemType Directory -Force $tmp | Out-Null
  & curl.exe -L -s -S --fail -o "$tmp\code.zip" "https://codeload.github.com/$repo/zip/$sha"
  if ($LASTEXITCODE) { return $false }
  New-Item -ItemType Directory -Force "$tmp\x" | Out-Null
  & tar.exe -xf "$tmp\code.zip" -C "$tmp\x"
  if ($LASTEXITCODE) { Expand-Archive -Force "$tmp\code.zip" "$tmp\x" }
  if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
  Move-Item (Get-ChildItem "$tmp\x")[0].FullName $dest
  Remove-Item -Recurse -Force $tmp
  return $true
}
# one install at a time per engine: a job that finds another one installing waits for it (up to 30 min)
$lock = "$store\venv\$($e.key).lock"
for ($i = 0; ($i -lt 120) -and (Test-Path $lock) -and (((Get-Date) - (Get-Item $lock).LastWriteTime).TotalMinutes -lt 30); $i++) {
  if ($i -eq 0) { 'another job is installing this engine: waiting for it' }; Start-Sleep 15
}
'x' | Set-Content $lock
$src = ''
if ($e.code_repo) {
  $src = "$store\src\$($e.key)-$($e.code_sha.Substring(0, 12))"
  if (-not (Test-Path "$src\tryvoice.ok")) {
    "getting the $($e.name) code (pinned revision)"
    if (-not (Get-Code $e.code_repo $e.code_sha $src)) { 'code download failed'; Remove-Item $lock; exit 2 }
    if ($e.submodule) {
      if (-not (Get-Code $e.submodule[0] $e.submodule[1] (Join-Path $src $e.submodule[2]))) { 'submodule download failed'; Remove-Item $lock; exit 2 }
    }
    'ok' | Set-Content "$src\tryvoice.ok"
  }
}
$env:ENGINE_SRC = $src
$v = "$store\venv\$($e.key)"; $py = "$v\Scripts\python.exe"
# a venv only works while the Python it was made from stays put: rebuild it (from the uv cache) when that Python
# is gone or lives outside the store (a drive move, or one made before the store held its own Python)
if (Test-Path "$v\tryvoice.ok") {
  $home_ = (Get-Content "$v\pyvenv.cfg" -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1) -replace '^\s*home\s*=\s*', ''
  $mine = "$home_".Replace('/', '\').ToLower().StartsWith("$env:UV_PYTHON_INSTALL_DIR".Replace('/', '\').ToLower())
  & $py -c "import sys" 2>$null
  if ($LASTEXITCODE -or -not $mine) { "rebuilding the $($e.name) venv: its Python ($home_) is gone or outside the store"; Remove-Item "$v\tryvoice.ok" }
}
if (-not (Test-Path "$v\tryvoice.ok")) {
  "installing $($e.name) into its own venv"
  if (Test-Path $v) { Remove-Item -Recurse -Force $v }
  & $uv venv --python $e.python $v 2>&1 | Select-Object -Last 2
  if ($e.torch) {
    & $uv pip install --python $py $e.torch.Split(' ') --index-url $e.torch_index 2>&1 | Select-Object -Last 3
    if ($LASTEXITCODE) { 'torch install failed'; Remove-Item $lock; exit 2 }
  }
  foreach ($step in $e.pip) {
    $a = @($step | ForEach-Object { "$_".Replace('{src}', $src) })
    $optional = $a[0] -eq '?'; if ($optional) { $a = $a[1..($a.Count - 1)] }
    "pip install $($a -join ' ')"
    & $uv pip install --python $py @a 2>&1 | Select-Object -Last 12
    if ($LASTEXITCODE -and -not $optional) { "install step failed: $($a -join ' ')"; Remove-Item $lock; exit 2 }
  }
  'ok' | Set-Content "$v\tryvoice.ok"
}
Remove-Item $lock -ErrorAction SilentlyContinue
if (__FETCH_ONLY__) { & $py -u tryvoice_pc.py $job --fetch-only 2>&1 | ForEach-Object { "$_" }; exit $LASTEXITCODE }
& $uv pip freeze --python $py 2>$null | Set-Content "$env:RENDER_OUT\freeze.txt"
# engines that shell out to "ffmpeg" get the runner's copy: the first one on PATH may be one this account cannot run
# (2026-12-10: ZONOS3 hit C:\ProgramData\anaconda3's ffmpeg, "Access is denied")
if ($env:FFMPEG) { $env:PATH = (Split-Path $env:FFMPEG) + ';' + $env:PATH; "ffmpeg: $env:FFMPEG" } else { 'no FFMPEG from the runner' }
& $py -u tryvoice_pc.py $job 2>&1 | ForEach-Object { "$_" }
$rc = $LASTEXITCODE
$wh = Join-Path $env:RENDER_ROOT 'tools\whisper-venv\Scripts\python.exe'
if (Test-Path $wh) { & $wh -u listen_pc.py 2>&1 | ForEach-Object { "$_" } } else { 'Whisper is not installed: run local/local.py setup' }
exit $rc
"""

LISTEN_PS1 = r"""$ErrorActionPreference = 'Continue'
$env:WHISPER_DEVICE = 'cpu'
Copy-Item -Recurse -Force takes\* $env:RENDER_OUT
$wh = Join-Path $env:RENDER_ROOT 'tools\whisper-venv\Scripts\python.exe'
if (-not (Test-Path $wh)) { 'Whisper is not installed: run local/local.py setup'; exit 3 }
& $wh -u listen_pc.py 2>&1 | ForEach-Object { "$_" }
exit $LASTEXITCODE
"""

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
# names that Whisper writes several ways: each pattern becomes one word, so a right reading counts as right
SAME = [(r"\bllama\s*(?:\.|dot)?\s*c\s*\.?\s*p\s*\.?\s*p\b", " llamacpp "), (r"\bcomfy\s*-?\s*u\s*\.?\s*i\b", " comfyui "),
        (r"\bd\s*\.?\s*r\s*\.?\s*o\b", " dro "), (r"\bgpu\b", " gpu ")]

EXTRA = []   # a LINES.json "same": [[pattern, word], ...] adds its own: made-up names Whisper can only guess the spelling of


def lines_of(path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(d, dict):
        EXTRA[:] = [(p, f" {w} ") for p, w in d.get("same", [])]
    return [{"id": ln["id"], "text": ln["text"]} for ln in (d["lines"] if isinstance(d, dict) else d)]


def spell(n):
    if n < 20: return ONES[n]
    if n < 100: return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000: return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + spell(n % 100))
    return str(n)


def words(s):
    """the words as said: lower case, numbers spelled out, known names made one word, letters only"""
    s = re.sub(r"\$\s*(\d+)", r"\1 dollars", s.lower())   # Whisper writes "forty dollars" as "$40"
    s = re.sub(r"\d+", lambda m: " " + spell(int(m.group())) + " ", s)
    for pat, rep in SAME + EXTRA:
        s = re.sub(pat, rep, s)
    return [w for w in (re.sub(r"[^a-z]", "", x) for x in s.split()) if w]


def errors(want, got):
    """word errors (substitutions + insertions + deletions) between the text and what was heard"""
    a, b = words(want), words(got)
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (a[i - 1] != b[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(b)], len(a)


def report(out, lines, timing, heard):
    voices = {}
    for name, t in timing.get("voices", {}).items():
        rows, errs, total = [], 0, 0
        for ln in lines:
            r = {"id": ln["id"], "text": ln["text"]}
            if ln["id"] in t.get("seconds", {}):
                said = heard.get(f"{name}/{ln['id']}", "")
                e, n = errors(ln["text"], said)
                errs, total = errs + e, total + n
                r.update(seconds=t["seconds"][ln["id"]], audio_s=t["audio_s"][ln["id"]], heard=said, word_errors=e)
            else:
                r["error"] = (t.get("errors", {}).get(ln["id"]) or t.get("load_error") or "not made").strip().splitlines()[-1]
            rows.append(r)
        made = [r for r in rows if "seconds" in r]
        secs, audio = sum(r["seconds"] for r in made), sum(r["audio_s"] for r in made)
        voices[name] = {"mode": t["mode"], "load_s": t.get("load_s"), "made": len(made), "of": len(rows),
                        "seconds_per_line": round(secs / len(made), 2) if made else None,
                        "rtf": round(secs / audio, 2) if audio else None,
                        "peak_vram_gb": t.get("peak_vram_gb"), "peak_reserved_gb": t.get("peak_reserved_gb"),
                        "word_errors": errs, "words": total, "wer": round(errs / total, 3) if total else None,
                        "lines": rows}
    rep = {"engine": timing.get("engine"), "torch": timing.get("torch"), "voices": voices}
    (out / "report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")
    return rep


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    if "--listen" in sys.argv:
        return listen()
    ap.add_argument("engine"); ap.add_argument("lines")
    ap.add_argument("--voices", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--ref"); ap.add_argument("--ref-text", default="")
    ap.add_argument("--seed", type=int, default=20261209)
    ap.add_argument("--timeout", type=int, help="seconds (default: 3 hours; up to 12 takes a short limit, so the PC runs them "
                    "between its long jobs)")
    ap.add_argument("--report-only", action="store_true", help="rebuild DIR/report.json from DIR/timing.json and heard.json")
    ap.add_argument("--install-only", action="store_true",
                    help="only install the engine and fetch its weights, on the PC's test lane (no graphics card, at most "
                         "15 min; run it again if it runs out of time): the GPU queue then only says the lines")
    a = ap.parse_args()
    engines = json.loads((HERE / "engines.json").read_text(encoding="utf-8"))
    if a.engine not in engines or a.engine.startswith("_") or a.engine == "not_tested":
        sys.exit(f"tryvoice: no engine {a.engine!r}; voice/engines.json has: "
                 + ", ".join(k for k in engines if not k.startswith("_") and k != "not_tested"))
    e = {**engines[a.engine], "key": a.engine}
    lines = lines_of(a.lines)
    out = Path(a.out).expanduser().resolve()
    if a.report_only:
        rep = report(out, lines, json.loads((out / "timing.json").read_text(encoding="utf-8")),
                     json.loads((out / "heard.json").read_text(encoding="utf-8")) if (out / "heard.json").exists() else {})
        return summary(rep, out)
    if a.install_only:
        return install_only(e, out)
    voices = [v for v in json.loads(Path(a.voices).read_text(encoding="utf-8")) if v["mode"] in e["modes"]]
    if not voices:
        sys.exit(f"tryvoice: none of the voices fits {a.engine} (it does: {', '.join(e['modes'])})")
    if any(v["mode"] in ("clone", "instruct") for v in voices) and not (a.ref and a.ref_text):
        sys.exit("tryvoice: a clone needs --ref and --ref-text")
    if imagegen.load_pcjob().POSIX:
        sys.exit("tryvoice: Windows PC only for now")
    print(f"{e['name']} ({e['licence']}): {len(lines)} lines x {len(voices)} voice(s): {', '.join(v['name'] for v in voices)}")
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "engine.json").write_text(json.dumps(e, indent=1), encoding="utf-8")
        (t / "run.json").write_text(json.dumps({"voices": voices, "ref_text": a.ref_text, "seed": a.seed}, indent=1), encoding="utf-8")
        (t / "lines.json").write_text(json.dumps(lines, indent=1), encoding="utf-8")
        files = [HERE / "pc" / "tryvoice_pc.py", HERE / "pc" / "listen_pc.py", t / "engine.json", t / "run.json", t / "lines.json"]
        if a.ref:
            files.append((Path(a.ref), "ref.wav"))
        imagegen.send(files, ps1(), [], f"voice-try-{a.engine}", out,
                      a.timeout or imagegen.quick_limit(len(lines) * len(voices), 25, 3 * 3600), priority="auto")   # up to 28 s a take, 2026-12
    timing_p = out / "timing.json"
    if not timing_p.exists():
        sys.exit(f"tryvoice: no timing.json came back; see the job log in {out}")
    heard = json.loads((out / "heard.json").read_text(encoding="utf-8")) if (out / "heard.json").exists() else {}
    rep = report(out, lines, json.loads(timing_p.read_text(encoding="utf-8")), heard)
    return summary(rep, out)


def ps1(fetch_only=False):
    store = str(imagegen.load_pcjob().CFG.get("voice_store", "")).replace("'", "")
    return PS1.replace("__STORE__", store).replace("__FETCH_ONLY__", "$true" if fetch_only else "$false")


def lane_send(files, ps1_text, name, out, lane="test", vram_gb=0, timeout=None):
    """a job on the PC's test lane (CPU and network only, at most 15 min, beside the GPU queue); files: paths or (path, name).
    lane="" with vram_gb sends it to the main (GPU) queue instead."""
    import shutil, tempfile
    from argparse import Namespace
    pc = imagegen.load_pcjob()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        job = Path(td) / "job"
        job.mkdir()
        for f in files:
            src, rel = (f, Path(f).name) if not isinstance(f, tuple) else f
            (job / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, job / rel)
        (job / "job.ps1").write_text(ps1_text)
        a = Namespace(dir=str(job), name=name, timeout=timeout, wait=False, fetch=None, lane=lane, vram_gb=vram_gb)
        job_id = pc.cmd_run(a)
    a.fetch = str(out)
    pc.finish(job_id, a)
    return job_id


def install_only(e, out):
    """the install and weight download alone, as a test-lane job (CPU and network only, beside the GPU queue)"""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "engine.json").write_text(json.dumps(e, indent=1), encoding="utf-8")
        job_id = lane_send([Path(td) / "engine.json", HERE / "pc" / "tryvoice_pc.py"], ps1(fetch_only=True),
                           f"voice-install-{e['key']}", out)
    print(f"install job {job_id} finished; log in {out}")
    return 0


def listen():
    """--listen DIR LINES.json: Whisper over takes made another way, then the same report"""
    ap = argparse.ArgumentParser(description="Whisper pass over existing takes")
    ap.add_argument("--listen", required=True, metavar="DIR"); ap.add_argument("lines")
    ap.add_argument("--timeout", type=int, help="seconds, with --gpu (default: an hour; up to 60 takes a short limit)")
    ap.add_argument("--gpu", action="store_true", help="Whisper on the graphics card, in the main queue: for more audio "
                    "than the CPU lane hears in its 15 min (2026-12-10: 36 lines timed out there on a busy PC)")
    a = ap.parse_args()
    out = Path(a.listen).expanduser().resolve()
    lines = lines_of(a.lines)
    wavs = sorted(out.glob("*/*.wav"))
    if not wavs:
        sys.exit(f"tryvoice: no DIR/<voice>/<id>.wav in {out}")
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        res = Path(td) / "res"
        files = [HERE / "pc" / "listen_pc.py"] + [(w, f"takes/{w.parent.name}/{w.name}") for w in wavs]
        if a.gpu:
            imagegen.with_limit(lambda limit: lane_send(files, LISTEN_PS1.replace("$env:WHISPER_DEVICE = 'cpu'\n", ""),
                                                        "voice-listen", res, lane="", vram_gb=6, timeout=limit),
                                a.timeout or imagegen.quick_limit(len(wavs), 5, 3600))   # 36 takes took 51 s
        else:   # Whisper on the CPU, on the test lane: no wait behind the GPU queue
            lane_send(files, LISTEN_PS1, "voice-listen", res)
        heard = json.loads((res / "heard.json").read_text(encoding="utf-8"))
    (out / "heard.json").write_text(json.dumps(heard, indent=1, ensure_ascii=False), encoding="utf-8")
    tp = out / "timing.json"
    timing = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else \
        {"voices": {v: {"mode": "?", "seconds": {w.stem: 0 for w in wavs if w.parent.name == v},
                        "audio_s": {w.stem: 0 for w in wavs if w.parent.name == v}} for v in {w.parent.name for w in wavs}}}
    return summary(report(out, lines, timing, heard), out)


def summary(rep, out):
    for name, v in rep["voices"].items():
        print(f"  {name}: {v['made']}/{v['of']} lines, {v['seconds_per_line']} s a line (x{v['rtf']} real time), "
              f"{v['peak_vram_gb']} GB, {v['word_errors']} word errors in {v['words']}")
    print(f"report: {out / 'report.json'}")
    return 0 if any(v["made"] for v in rep["voices"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
