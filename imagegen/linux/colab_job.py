"""Runs on a rented Google Colab machine for `imagegen.py make RECIPE ... --on colab` (colab.py sends and starts it).

The same scripts as a Linux PC do the work: setup.sh (ComfyUI at the version pinned in models.json), fetch.sh (model
files, size + sha256 checked) and pc/batch.py (the graph). This file starts them, writes down what happened for the
small computer to read, and gives the machine back when nobody asks for it any more: a forgotten one keeps using up
the monthly compute units.

ROOT/events.jsonl  one JSON line per event: phase, ready, done (an ask's files with their sha256), exit
ROOT/log.txt       everything the scripts print
ROOT/seen          touched each time the small computer looks; ABANDON_S without a look = give the machine back
"""
import hashlib, json, os, shutil, signal, subprocess, sys, tarfile, threading, time, urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("LAZY_COLAB_ROOT", "/content/lazy"))
JOB = Path(__file__).resolve().parent
OUT = ROOT / "out"
ABANDON_S = 900      # the small computer looks about once a minute
T0 = time.time()
LOCK = threading.Lock()
RAM = {"low": None}      # the least free memory seen, GB: a model too big for the machine's memory dies without a word


def event(kind, **more):
    line = json.dumps({"kind": kind, "at": round(time.time() - T0, 1), **more}) + "\n"
    with LOCK, open(ROOT / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(line)


def log(text):
    with LOCK, open(ROOT / "log.txt", "a", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def give_back(why):
    """What google.colab.runtime.unassign() does, without the notebook page it wants to talk to."""
    event("give_back", why=why)
    addr = os.environ.get("TBE_RUNTIME_ADDR")
    if not addr:
        return event("give_back_failed", why="TBE_RUNTIME_ADDR is not set")
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://{addr}/unassign", data=b"", method="POST"), timeout=60)
    except Exception as e:
        event("give_back_failed", why=str(e)[:300])


def free_ram():
    try:
        text = Path("/proc/meminfo").read_text()
    except OSError:
        return   # not Linux (the test on a Mac)
    gb = int(text.split("MemAvailable:")[1].split()[0]) / 1e6
    RAM["low"] = round(min(gb, RAM["low"] or gb), 1)


def watch(limit_s, abandon_s):
    """Runs beside the work: past the session's limit, or with nobody looking, stop everything and give it back."""
    while True:
        time.sleep(min(5, abandon_s / 4))
        free_ram()
        idle = time.time() - (ROOT / "seen").stat().st_mtime
        if time.time() - T0 > limit_s:
            why = f"the session's limit of {limit_s:.0f} s"
        elif idle > abandon_s:
            why = f"nobody looked for {idle:.0f} s"
        else:
            continue
        end_all()
        give_back(why)
        return


RUNNING = []


def end_all():
    for p in list(RUNNING):
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass


def start(name, cmd, cwd, env):
    """One script in a process group of its own, so end_all() also reaches what it started."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", start_new_session=True)
    RUNNING.append(p)
    return p


def follow(p, prefix, on_line=lambda s: None):
    """Its output into log.txt line by line, each line also to on_line; returns the exit code."""
    for line in p.stdout:
        log(f"{prefix}| {line.rstrip()}")
        on_line(line.strip())
    code = p.wait()
    RUNNING.remove(p)
    return code


def fail(phase, why):
    event("exit", ok=False, phase=phase, why=f"{why} (least free memory: {RAM['low']} GB)")
    raise SystemExit(1)


def clean_env(root):
    """The kernel's own Python settings and Colab's uv/pip pins must not leak into our ComfyUI's Python."""
    drop = ("UV_", "PIP_", "PYTHON", "MPLBACKEND", "VIRTUAL_ENV")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    return {**env, "RENDER_ROOT": str(root), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}


def sha256(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main(limit_s):
    models = json.loads((JOB / "batch" / "models.json").read_text(encoding="utf-8"))
    want = json.loads((JOB / "batch" / "want.json").read_text())   # {"recipe", "files": its model files, "ask_s": longest one ask may take}
    key = want["recipe"]
    work = ROOT / "work"
    env = clean_env(work)

    # 1. ComfyUI and the model files at the same time: one waits for package servers, the other for Hugging Face
    event("phase", name="setup")
    dirs = {}
    for name, extra in (("setup", None), ("fetch", want["files"])):
        d = dirs[name] = ROOT / name
        d.mkdir(parents=True)
        shutil.copy(JOB / f"{name}.sh", d / "job.sh")
        shutil.copy(JOB / "batch" / "models.json", d / "models.json")
        if extra is not None:
            (d / "want.json").write_text(json.dumps(extra))
        (d / "out").mkdir()
    work.mkdir(exist_ok=True)
    codes, times, first_bad = {}, {}, []

    def one(name):
        t = time.time()
        p = start(name, ["bash", "job.sh"], dirs[name], {**env, "RENDER_OUT": str(dirs[name] / "out")})
        codes[name] = follow(p, name)
        times[name] = round(time.time() - t, 1)
        if codes[name] and not first_bad:   # no point in paying for the rest of the other one
            first_bad.append(name)
            end_all()

    ts = [threading.Thread(target=one, args=(n,)) for n in dirs]
    for t in ts: t.start()
    for t in ts: t.join()
    if first_bad:
        fail(first_bad[0], f"{first_bad[0]}.sh ended with {codes[first_bad[0]]}")

    # 2. setup.sh accepts a machine without a graphics card (minutes per picture); here that would only burn units
    py = work / models["comfy"]["venv"] / "bin" / "python"
    r = subprocess.run([str(py), "-c", "import sys, torch; print(sys.version.split()[0], torch.__version__); "
                        "sys.exit(0 if torch.cuda.is_available() else 1)"], env=env, capture_output=True, text=True, timeout=300)
    if r.returncode:
        fail("setup", "torch does not see the graphics card: " + (r.stdout + r.stderr).strip()[-400:])
    event("ready", setup_s=times["setup"], fetch_s=times["fetch"], python_torch=r.stdout.strip(), comfy=models["comfy"]["version"])

    # 3. the asks. batch.py prints one JSON row per ask once its files are in OUT
    def row(line):
        if not line.startswith('{"model"'):
            return
        x = json.loads(line)
        files = []
        for p in sorted(p for p in OUT.iterdir() if p.name.startswith((f"{x['ask']}__{key}.", f"{x['ask']}__{key}-"))):
            folder = p.is_dir()
            if folder:   # a clip's PNG frames: one file to send instead of a hundred
                p, d = ROOT / f"{p.name}.tar", p
                with tarfile.open(p, "w") as t:
                    t.add(d, arcname=d.name)
            files.append({"name": p.name, "at": p.relative_to(ROOT).as_posix(), "folder": folder, "size": p.stat().st_size, "sha256": sha256(p)})
        event("done", row=x, files=files)

    event("phase", name="make")
    code = follow(start("make", [str(py), "-u", "batch.py"], JOB / "batch", {**env, "RENDER_OUT": str(OUT), "LAZY_ASK_S": str(want["ask_s"])}), "make", row)
    if code:
        fail("make", f"batch.py ended with {code}")
    event("exit", ok=True, ram_low_gb=RAM["low"])


if __name__ == "__main__":
    limit, abandon = float(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else ABANDON_S
    OUT.mkdir(parents=True, exist_ok=True)
    (ROOT / "seen").touch()
    # not a daemon: once the work has ended this keeps watching, until colab.py stops the session or nobody looks
    threading.Thread(target=watch, args=(limit, abandon)).start()
    try:
        main(limit)
    except SystemExit:
        pass
    except BaseException as e:
        event("exit", ok=False, phase="driver", why=f"{type(e).__name__}: {e}"[:400])
        raise
