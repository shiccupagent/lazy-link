#!/usr/bin/env python3
"""describe.py LINES.json --out DIR [--rounds 4] [--respell auto|always|never] - say lines in voices made from a written
description, on the PC, with Ming-3.0-TTS (voice/ming.json: version, licence, pinned code and weights). No recording
needed; for a copy of a real voice use clone.py + speak.py instead. Installs Ming on the PC on first use (a few minutes, about 4 GB).

Whisper checks each line after Ming says it (the same check and word matching as speak.py, voice/pc/check_pc.py). A line
whose words are not heard word for word is said again with a new seed, up to --rounds times; the best attempt is kept.
--respell: as in speak.py, spoken spellings from voice/lexicon.json ("Claude" as "Clawd") are tried on the retries (auto).

describe.py LINES.json --check-only DIR - run only the Whisper check over the existing DIR/<id>.wav files (the same lines
file, so the same texts and voices), redo only the lines that miss, with new seeds, and update DIR/report.json. Round 0 in
the report is the file as it was; the redo rounds continue after the highest round in the old report.

LINES.json is a list of {"id", "text", "voice"}, where "voice" is a description ("a bright cheerful young woman,
upbeat, like a game show host"), or {"voices": {name: description}, "lines": [{"id", "text", "voice": name}]}.
Write numbers as words. Writes DIR/<id>.wav per line and DIR/report.json (per line: what Whisper heard, the score, the
round, pass or fail, whether it was said again). Exit 0 when every line passes, 1 when some still fail. Windows PC only
for now, like speak.py.

    python3 voice/describe.py voice/examples/describe.json --out out/lines --rounds 4
    python3 voice/describe.py voice/examples/describe.json --check-only out/lines --rounds 2"""
import argparse, json, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "imagegen"))
sys.path.insert(0, str(HERE))
import imagegen  # noqa: E402
from speak import lexicon, respell as respell_text  # noqa: E402  (the same lexicon and spellings speak.py uses)

PS1 = r"""$ErrorActionPreference = 'Continue'
$job = (Get-Location).Path
$c = Get-Content ming.json -Raw | ConvertFrom-Json
$tools = Join-Path $env:RENDER_ROOT 'tools'; $uv = "$tools\uv\uv.exe"
$env:UV_PYTHON_INSTALL_DIR = "$tools\python"; $env:UV_CACHE_DIR = "$env:RENDER_ROOT\tmp\uv-cache"
$env:HF_HOME = "$env:RENDER_ROOT\models\hf"; $env:HF_HUB_DISABLE_TELEMETRY = '1'
if (-not (Test-Path $uv)) { 'uv is not installed on the PC: run imagegen.py setup first'; exit 3 }
$src = "$tools\ming-tts-$($c.code_sha)"
if (-not (Test-Path "$src\requirements.txt")) {
  'installing the Ming code (pinned revision)'
  $zip = "$env:RENDER_ROOT\tmp\ming-tts.zip"; $tmp = "$tools\ming-tmp"
  & curl.exe -L -s -S --fail -o $zip "https://codeload.github.com/$($c.code_repo)/zip/$($c.code_sha)"
  if ($LASTEXITCODE) { 'Ming code download failed'; exit 2 }
  if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
  Expand-Archive -Force $zip $tmp; Move-Item (Get-ChildItem $tmp)[0].FullName $src; Remove-Item -Recurse $tmp, $zip
}
$v = Join-Path $env:RENDER_ROOT $c.venv; $py = "$v\Scripts\python.exe"
if (-not (Test-Path $py)) {
  'installing the Ming venv (torch + requirements)'
  & $uv venv --python $c.python $v 2>&1 | Out-Null
  & $uv pip install --python $py $c.torch.Split(' ') --index-url $c.torch_index 2>&1 | Select-Object -Last 2
  & $uv pip install --python $py -r "$src\requirements.txt" 2>&1 | Select-Object -Last 3
  if ($LASTEXITCODE) { 'Ming install failed'; Remove-Item -Recurse -Force $v; exit 2 }
}
$wh = Join-Path $env:RENDER_ROOT 'tools\whisper-venv\Scripts\python.exe'
if (-not (Test-Path $wh)) { 'Whisper is not installed: run local/local.py setup'; exit 3 }
Set-Location $job
if (__CHECK_ONLY__) {
  & $wh -u check_pc.py 0 2>&1 | ForEach-Object { "$_" }
  if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
for ($r = __FIRST__; $r -lt __END__; $r++) {
  if ((Test-Path todo.json) -and ((Get-Content todo.json -Raw).Trim() -eq '[]')) { break }
  Set-Location $src
  & $py -u "$job\describe_pc.py" $job $r 2>&1 | ForEach-Object { "$_" }
  $rc = $LASTEXITCODE
  Set-Location $job
  if ($rc) { exit $rc }
  & $wh -u check_pc.py $r 2>&1 | ForEach-Object { "$_" }
  if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
& $py -u check_pc.py join 2>&1 | ForEach-Object { "$_" }
exit $LASTEXITCODE
"""


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    voices, lines = (data.get("voices", {}), data["lines"]) if isinstance(data, dict) else ({}, data)
    out = []
    for ln in lines:
        if not ln.get("id") or not ln.get("text") or not ln.get("voice"):
            sys.exit(f"describe: every line needs id, text and voice: {ln}")
        out.append({"id": ln["id"], "text": ln["text"], "voice": voices.get(ln["voice"], ln["voice"])})
    ids = [ln["id"] for ln in out]
    if len(set(ids)) != len(ids):
        sys.exit("describe: line ids must be unique")
    return out


def make_jobs(lines, lex, respell="auto"):
    """One job per line (key = id): the forms to say, one per round in turn (written, spoken, or both on auto)."""
    jobs = []
    for ln in lines:
        spoken = respell_text(ln["text"], lex)
        says = [ln["text"]] if respell == "never" or spoken == ln["text"] else \
            [spoken] if respell == "always" else [ln["text"], spoken]
        jobs.append({"key": ln["id"], "id": ln["id"], "text": ln["text"], "voice": ln["voice"], "says": says})
    return jobs


def next_round(prev):
    """Redo rounds after the highest round in an old report (their seeds are new); 1 when there is none."""
    return 1 + max([r.get("round", 0) for r in prev.values()] + [0])   # a report from before the check has no rounds


def build_report(lines, best_rows, timing, rounds, check_only, first, prev=None):
    """DIR/report.json from check_pc.py's best attempts (best_rows: one per line) and describe_pc.py's timing.
    A line is redone when it was said in any round, except the first round of a fresh run (round 0 says every line)."""
    best = {r["key"]: r for r in best_rows}
    said = timing.get("rounds", [])
    redone = set().union(*[set(x["ids"]) for x in said[(0 if check_only else 1):]]) if said else set()
    secs, audio = {}, {}
    for x in said:
        secs.update(x["seconds"]); audio.update(x["audio_s"])
    rows = []
    for ln in lines:
        b = best[ln["id"]]
        row = {"id": ln["id"], "text": ln["text"], "voice": ln["voice"], "round": b["round"], "score": b["score"],
               "heard": b["said"], "pass": bool(b["exact"]), "redone": ln["id"] in redone}
        if ln["id"] in secs:
            row.update(seconds=secs[ln["id"]], audio_s=audio[ln["id"]])
        if check_only and not row["redone"] and prev and ln["id"] in prev:
            row["round"] = prev[ln["id"]].get("round", 0)   # kept from the old report: it passed then and now
        rows.append(row)
    failed = [r["id"] for r in rows if not r["pass"]]
    return {"rounds": rounds, "first_round": first, "load_s": timing.get("load_s"),
            "peak_vram_gb": timing.get("peak_vram_gb"), "passed": len(rows) - len(failed),
            "redone": sum(r["redone"] for r in rows), "failed": failed, "lines": rows}


def parser():
    ap = argparse.ArgumentParser(description="say lines in described voices with Ming-3.0-TTS on the PC, checked by Whisper")
    ap.add_argument("lines")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", help="new lines go here (DIR/<id>.wav, report.json)")
    mode.add_argument("--check-only", metavar="DIR", help="check the existing DIR/<id>.wav files and redo only the misses")
    ap.add_argument("--rounds", type=int, default=4, help="most times a line is said (default 4)")
    ap.add_argument("--respell", choices=("auto", "always", "never"), default="auto")
    ap.add_argument("--lexicon", default=str(HERE / "lexicon.json"))
    ap.add_argument("--timeout", type=int, help="seconds (default: 2 hours; up to 15 lines a short limit, so the PC runs "
                    "them between its long jobs)")
    return ap


def main():
    a = parser().parse_args()
    if a.rounds < 1:
        sys.exit("describe: --rounds is at least 1")
    lines = load(a.lines)
    lex = lexicon(a.lexicon)
    jobs = make_jobs(lines, lex, a.respell)
    if imagegen.load_pcjob().POSIX:
        sys.exit("describe: Windows PC only for now")
    out = Path(a.check_only or a.out).expanduser().resolve()
    prev, first, files = {}, 0, []
    if a.check_only:
        if not out.is_dir():
            sys.exit(f"describe: {out} is not a folder")
        missing = [ln["id"] for ln in lines if not (out / f"{ln['id']}.wav").is_file()]
        if missing:
            sys.exit(f"describe: no <id>.wav in {out} for: {', '.join(missing)} (say them first with --out)")
        if (out / "report.json").is_file():
            prev = {r["id"]: r for r in json.loads((out / "report.json").read_text(encoding="utf-8"))["lines"]}
        first = next_round(prev)
        files = [(out / f"{ln['id']}.wav", f"att/{ln['id']}_0.wav") for ln in lines]
    print(f"{len(lines)} lines, {len({ln['voice'] for ln in lines})} voices, "
          f"{'checking existing takes, ' if a.check_only else ''}up to {a.rounds} round{'s' if a.rounds != 1 else ''} "
          f"from round {first}, --respell {a.respell}")
    ps1 = (PS1.replace("__CHECK_ONLY__", "$true" if a.check_only else "$false")
              .replace("__FIRST__", str(first)).replace("__END__", str(first + a.rounds)))
    with tempfile.TemporaryDirectory() as td:
        sent = Path(td) / "sentences.json"
        sent.write_text(json.dumps(jobs, indent=1), encoding="utf-8")
        send = [HERE / "pc" / "describe_pc.py", HERE / "pc" / "check_pc.py", HERE / "ming.json", sent] + files
        imagegen.send(send, ps1, [], "voice-describe", out,
                      a.timeout or imagegen.quick_limit(len(lines), 5 * max(a.rounds, 4), 2 * 3600), priority="auto")   # 8 lines took 123 s
    join = json.loads((out / "report.json").read_text(encoding="utf-8"))
    timing_path = out / "timing.json"
    timing = json.loads(timing_path.read_text(encoding="utf-8")) if timing_path.exists() else {}
    timing_path.unlink(missing_ok=True)
    rep = build_report(lines, join, timing, a.rounds, a.check_only is not None, first, prev)
    (out / "report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")
    n = len(rep["lines"])
    print(f"{rep['passed']} of {n} lines heard word for word, {rep['redone']} said again, "
          f"{len(rep['failed'])} still failing" + (":" if rep["failed"] else "") +
          f" (Ming loaded in {rep['load_s']} s, {rep['peak_vram_gb']} GB)")
    for r in rep["lines"]:
        if not r["pass"]:
            print(f"  {r['id']}: score {r['score']:.2f}, wanted {r['text']!r}, heard {r['heard']!r}")
    print(f"report: {out / 'report.json'}")
    return 1 if rep["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
