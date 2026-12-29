#!/usr/bin/env python3
"""imagegen - make images, sounds and 3D models on your PC's NVIDIA GPU with open models (ComfyUI,
headless) and bring the files back to the Mac. Models, licences and settings: models.json.

  imagegen.py setup                          install our own ComfyUI on the PC (pinned in models.json)
  imagegen.py sizes                          what each model / recipe downloads, and its licence

  imagegen.py run ASKS.json --out DIR [--models zimage,klein,krea2] [--timeout S]
  imagegen.py one "prompt" --out DIR [--model krea2] [--size 1024x1024] [--seed N] [--name N]
  imagegen.py fetch [--models krea2] [--recipes audio,mesh]   download missing model files (official repos, sha256-checked)
  imagegen.py make RECIPE ASKS.json --out DIR   sound (sfx, audio), 3D (mesh_trellis), normal maps (normals, normals_scene) or video from a recipe
  imagegen.py make video ASKS.json --out DIR --on colab [--gpu T4] [--max-units 10] [--timeout S] [--wait-min 30]
                                             the same on a rented Google Colab machine when the PC is busy (colab.py)
  imagegen.py colab usage | stop             Colab units left and machines running; stop the ones we started
  imagegen.py facet GLB... --out DIR [--colors K] [--cells N]   low-poly faceted copies (flat normals + face colours)
  imagegen.py tile PICTURE... --out DIR      seamless copy of each surface picture, on this computer, no AI (tiles.py)
  imagegen.py pbr PICTURE... --out DIR [--material NAME] [--rough R] [--rough-var V] [--detail D] [--metal 0|1|edges] [--tile]
                                             roughness, metal and ORM maps from surface pictures, on this computer, no AI (pbr.py)
  imagegen.py bump PICTURE... --out DIR [--tile] [--slope 0.35]   bump maps for surface pictures: DIR/<name>_normal/_height/_ao.png (runs make normals);
                                             prints each normal map's mean slope, warns under 0.15; --slope steepens flat ones
                                             --tile for seamless pictures (the maps wrap too)
                                             --object [--plain] for sprites and whole scenes: DIR/<name>_normal.png only
  imagegen.py shrink GLB... --out DIR        phone-size copies of .glb files: DIR/<name>-small.glb (512 px JPEG textures)
  imagegen.py preview DIR                    four turntable renders of every .glb in DIR (Blender on the PC) -> DIR/preview/
  imagegen.py convert TEMPLATE ...           ComfyUI template -> recipes/TEMPLATE.api.json (generated; rerun, never hand-edit)

For make, ASKS.json is a list of {"name": "...", "params": {"prompt": "...", ...}, "image": "in.png"}:
params are the recipe's named inputs (models.json "recipes"), image (3D) is a local file.
make video: params also take "seconds"; "image" is the first frame; "loop": S, "cutout": true, "frames": true
(see models.json "recipes" "video" _doc).
ASKS.json is a list of {"name": "...", "prompt": "...", "w": 1024, "h": 1024, "seed": 1, "cutout": false}.
Repaint part of a picture: "init": "in.png", "mask": "mask.png" (white = repaint), "denoise": 0.6; the pictures are
found beside ASKS.json (or by full path) and sent with the job; pixels outside the mask come back exactly.
New picture of the same subject (a new pose, view or scene): "refs": ["a.png", "b.png"], one or more reference pictures
(beside ASKS.json or full paths), fed to the model at their own size as in ComfyUI's FLUX Klein image-edit templates.
Write the prompt as a full caption of the result with the change folded in. Without "w"/"h" the result takes the first
reference's size (rounded to 16 px). The result follows the reference's layout closely: for a new pose, give ONE pose as
the reference (crop it out of a sheet) and ask for one pose per picture ("Create a new picture of the fighter from the
first image, <pose>, full body, on ..."); a whole 2x2 sheet as the reference comes back as nearly the same sheet.
Put the pose FIRST and keep the look short: a long costume description before the pose words brings back the reference's
stance (a 2026-11-24 test: 0 of 6 takes in the asked pose with the pose last, 6 of 6 with it first). For an exact pose, add a
grey stick mannequin in that pose on the same background as a second reference ("... in exactly the pose of the grey
mannequin in the second image: <pose> ..., nothing of the mannequin's flat grey look"): it follows the limbs, head
direction and figure size (6 of 6, about 2x the time).
Each result is DIR/<name>__<model>.png (+ <name>__<model>-cutout.png with a transparent
background when "cutout" is true), plus DIR/timings.json and DIR/comfy.log.
A cutout that keeps under models.json cutout.min_cover of the picture (an empty mask) is tried once more with the
fallback model; if still empty there is no -cutout.png, its timings.json row says "cutout": {"status": "failed"},
timings.json "cutout_failed" lists it, and this prints CUTOUT FAILED (status "retried" = the fallback made it).
"""
import argparse, importlib.machinery, importlib.util, json, math, os, shutil, sys, tempfile, time
from argparse import Namespace
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MODELS = json.load(open(HERE / "models.json"))
DEFAULT = MODELS["defaults"]["picture"]   # klein3 since 2026-11-10 (owner pick after the bake-off; models.json says why)

RUN_PS1 = r"""$ErrorActionPreference = 'Stop'
$py = Join-Path $env:RENDER_ROOT ((Get-Content models.json -Raw | ConvertFrom-Json).comfy.venv + '\Scripts\python.exe')
& $py -u batch.py
exit $LASTEXITCODE
"""

# the same job on a POSIX PC (job.sh, Linux or Mac): ComfyUI's own venv python runs batch.py
RUN_SH = r"""set -eu -o pipefail
[ -n "${RENDER_ROOT:-}" ] || { echo "RENDER_ROOT is not set (run this as a job)" >&2; exit 3; }
PY="$RENDER_ROOT/$(python3 -c 'import json; print(json.load(open("models.json"))["comfy"]["venv"])')/bin/python"
[ -x "$PY" ] || { echo "no ComfyUI at $PY: run imagegen.py setup first" >&2; exit 3; }
exec "$PY" -u batch.py
"""

def load_pcjob():
    loader = importlib.machinery.SourceFileLoader("pcjob", str(REPO / "mac" / "pcjob"))
    spec = importlib.util.spec_from_loader("pcjob", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def posix_script(name, base=HERE):
    """job.sh text for a POSIX big computer: <base>/<OS_NAME>/<name> (linux, mac). None on Windows (it uses the .ps1)."""
    pc = load_pcjob()
    return (base / pc.OS_NAME / name).read_text() if pc.POSIX else None


def model_keys(s):
    keys = [k.strip() for k in s.split(",") if k.strip()]
    bad = [k for k in keys if k not in MODELS["models"]]
    if bad:
        sys.exit(f"imagegen: unknown model {bad}; known: {', '.join(MODELS['models'])}")
    return keys


def warm_spec():
    """warm.json: the ComfyUI the Windows runner keeps up between jobs (pc/runner.ps1 "Warm server"). One source of
    truth for how it starts: models.json comfy.server_args, which batch.py also uses when it starts its own."""
    c = MODELS["comfy"]
    scratch = "{root}/tmp/comfy"
    return {"name": "comfy", "version": c["version"], "exe": c["venv"] + "/Scripts/python.exe", "cwd": c["dir"],
            "args": [a.replace("{port}", str(c["port"])).replace("{scratch}", scratch) for a in c["server_args"]],
            "mkdirs": [scratch + d for d in ("/out", "/temp", "/user")], "url": f"http://127.0.0.1:{c['port']}",
            "health": "/system_stats", "idle_s": c["warm_idle_s"], "max_age_s": c["warm_max_age_s"],
            # ComfyUI's own call to let go of its models: the runner's graphics memory check uses it before judging
            # the card full, so a busy card costs a model reload (~5 s), not a server restart
            "free": {"path": "/free", "body": {"unload_models": True, "free_memory": True}}}


def send(files, ps1, want, name, out, timeout, sh=None, warm=False, secrets=(), priority=None):
    """Run a job on the PC: ps1 is the Windows script, sh the POSIX job.sh (Linux or Mac). Every command passes both.
    warm=True: ComfyUI jobs; the Windows runner keeps ComfyUI up for the next one (LAZY_WARM=0 turns it off).
    secrets: environment variable names (set by your key manager) copied to the PC's secrets/ folder for this job
    over ssh stdin, and removed again when it ends, whatever happened; the job deletes each one on reading.
    priority: "auto" for voice jobs, whose few CPU threads must not wait behind tests (pcjob job_priority). A recipe asks with
    "priority": "auto" in models.json. Pictures do not: no gain with 9 to 16 of 20 cores busy (2026-12-23); every core
    busy, where voice gained most, was never measured for them."""
    pc = load_pcjob()
    if pc.POSIX and sh is None:   # refuse before pc.wake(): nothing is woken for a command with no POSIX script
        sys.exit(f"imagegen: this command has no {pc.OS_NAME} script yet")
    for n in secrets:   # refuse before pc.wake() too
        if not os.environ.get(n, "").strip():
            sys.exit(f"imagegen: {name} needs {n}; run it through your key manager, e.g. keydrop run {n} -- {' '.join(sys.argv)}")
    woke = pc.wake()
    left = list(secrets)   # still on the PC; dropped before release() below, which may put the PC to sleep
    try:
        for n in secrets:
            pc.put_secret(n)
        with_limit(lambda limit: _send(pc, files, ps1, want, name, out, limit, sh, warm, priority), timeout)
    finally:
        while left:
            pc.drop_secret(left.pop())
    pc.release(woke)   # back to sleep if we woke it and nobody is on it


def stage(src, dst, seen):
    """Put src in the job folder as dst: a hard link (no extra disk; pcjob only reads it to build the tar), or a copy
    when the temp folder is on another disk, or when this job already holds the same file under another name (tar
    would store the second as a link entry, and the PC gets plain files today). seen: (device, inode) already linked.
    Several asks that share one input stage it to the same place: the first puts it there, the rest find it there
    (2026-11-29: copying onto its own hard link raised SameFileError)."""
    if os.path.exists(dst) and os.path.samefile(src, dst):
        return
    st = os.stat(src)
    key = (st.st_dev, st.st_ino)
    if key not in seen:
        try:
            os.link(src, dst)
            seen.add(key)
            return
        except OSError:   # another disk, or a file system without hard links
            pass
    shutil.copy(src, dst)


def _send(pc, files, ps1, want, name, out, timeout, sh, warm, priority=None):
    # The staged folder lives only until pcjob has sent its tar; the wait for the job (hours, in a busy queue) holds
    # nothing on disk (2026-11-27: 12 web-video jobs of the same ~400 MB page each kept a full copy in $TMPDIR while
    # they queued, 4.6 GB in all).
    with tempfile.TemporaryDirectory() as td:
        job = Path(td) / "job"
        job.mkdir()
        seen = set()
        for f in files:  # a path, or (path, place in the job folder)
            src, rel = (f, Path(f).name) if not isinstance(f, tuple) else f
            (job / rel).parent.mkdir(parents=True, exist_ok=True)
            stage(src, job / rel, seen)
        (job / ("job.sh" if pc.POSIX else "job.ps1")).write_text(sh if pc.POSIX else ps1)
        json.dump(want, open(job / "want.json", "w"))
        if warm and not pc.POSIX and os.environ.get("LAZY_WARM", "1") != "0":
            json.dump(warm_spec(), open(job / "warm.json", "w"), sort_keys=True)
        # the PC-side scripts read your extra model folders from here (config.json, never anything else)
        json.dump({"extra_model_folders": pc.CFG.get("extra_model_folders", {})}, open(job / "link.json", "w"))
        a = Namespace(dir=str(job), name=name, timeout=timeout, wait=False, fetch=None, priority=priority)
        job_id = pc.cmd_run(a)   # sends it and returns; run sets a.timeout when it was None
    a.fetch = str(out)
    pc.finish(job_id, a)
    try:
        pc.cmd_rm(Namespace(id=job_id))
    except SystemExit as e:   # 2026-12-08: the runner still held log.txt; the fetched results must survive that
        print(f"imagegen: {job_id}: results fetched; PC cleanup failed, `pcjob prune` clears it later: {e}",
              file=sys.stderr, flush=True)


QUICK_S, QUICK_BASE, TOO_LONG = 600, 300, "too long for short"   # pc/runner.ps1: a job with a limit of 600 s or less is short


class Quick(int):
    """A small job's limit, chosen by us; .long = the limit it gets when that proves too short (with_limit)."""


def quick_limit(n, per_item, long):
    """The limit of a small job: QUICK_BASE (starting, loading the model, a slow day) + per_item s each. At QUICK_S or
    less the PC runs it between the long jobs instead of behind them; else, or on a PC without that, `long`."""
    t = QUICK_BASE + math.ceil(n * per_item)
    if t > QUICK_S or load_pcjob().POSIX:
        return long
    q = Quick(t)
    q.long = long
    return q


def with_limit(go, timeout):
    """go(timeout). A limit we chose ourselves that proves too short (a first download, a slow PC) is no fault of the job:
    it goes again, once, with the long one."""
    try:
        return go(timeout)
    except SystemExit as e:
        if not (isinstance(timeout, Quick) and TOO_LONG in str(e.code)):
            raise
        print(f"imagegen: not done within {int(timeout)} s; sent again as a long job, limit {timeout.long} s", flush=True)
        return go(timeout.long)


def job_timeout(timeout, n, per_ask, what, quick_s=0):
    """--timeout, or one that grows with the batch: an hour, or 600 s + 1.25 x the expected time, whichever is longer;
    a small batch (quick_s: seconds per ask, with room to spare) gets a short one, quick_limit
    (2026-11-14: 36 music takes at ~295 s each hit the flat one-hour default after 12)."""
    if timeout:
        return timeout
    t = max(3600, 600 + round(1.25 * n * per_ask))
    if t > 3600:
        print(f"imagegen: timeout {t} s ({n} {what} at about {per_ask} s each; --timeout to change)")
    return quick_limit(n, quick_s, t) if quick_s else t


def run(asks, keys, out, timeout, inputs=()):
    """inputs: local pictures the asks name in "init" / "mask" / "refs" (sent beside asks.json)."""
    out = Path(out).expanduser().resolve()
    big = sum(max(1, x.get("w", 1024) * x.get("h", 1024) / 1024 ** 2) for x in asks) * len(keys)   # in 1024 px pictures
    # 2026-12-29, 34 batches on a 3090: 3 pictures 34-165 s, 6 up to 404 s, 12 up to 343 s
    timeout = job_timeout(timeout, len(asks) * len(keys), MODELS.get("picture_s", 90), "pictures", 30 * big / max(1, len(asks) * len(keys)))
    with tempfile.TemporaryDirectory() as td:
        a = Path(td) / "asks.json"
        json.dump(asks, open(a, "w"), indent=1)
        send([HERE / "models.json", HERE / "pc" / "batch.py", a, *inputs], RUN_PS1, keys, "imagegen", out, timeout, sh=RUN_SH, warm=True)
    t = json.loads((out / "timings.json").read_text(encoding="utf-8-sig"))
    print(f"ComfyUI start {t['comfy_boot_s']} s ({t.get('comfy', 'own')})")
    for r in t["runs"]:
        cut = r.get("cutout", {}).get("status")
        note = {"retried": "  cutout: first try empty, the fallback model made it", "failed": "  CUTOUT FAILED"}.get(cut, "")
        print(f"{r['model']:7} {r['ask']:24} {r['seconds']:6.1f} s{'  (first: loads the model)' if r['cold'] else ''}{note}")
    print(f"images in {out}")
    if t.get("cutout_failed"):   # loud: these takes have the picture but no cutout file
        print(f"imagegen: {len(t['cutout_failed'])} cutout(s) FAILED (empty mask, also after a retry): no file for "
              f"{', '.join(t['cutout_failed'])}; timings.json runs[].cutout.status = \"failed\"", file=sys.stderr)


def with_pictures(asks_file):
    """The asks in ASKS.json, with each "init" / "mask" / "refs" picture (beside ASKS.json, or a full path) sent as
    inputs/<name> and the ask pointed there. Returns (asks, inputs for run)."""
    asks = json.loads(asks_file.read_text(encoding="utf-8-sig"))
    sent = {}

    def send_one(x, k, path):
        src = (asks_file.parent / path).resolve()
        if not src.is_file():
            sys.exit(f"imagegen: ask {x.get('name', '?')!r}: {k} picture {path} not found (beside {asks_file.name}, or a full path)")
        dest = f"inputs/{src.name}"
        if sent.setdefault(dest, src) != src:
            sys.exit(f"imagegen: two different pictures are both called {src.name}; rename one")
        return dest

    for x in asks:
        for k in ("init", "mask"):
            if x.get(k):
                x[k] = send_one(x, k, x[k])
        if "refs" in x:
            if isinstance(x["refs"], str) or not x["refs"]:
                sys.exit(f"imagegen: ask {x.get('name', '?')!r}: \"refs\" is a list of one or more pictures")
            x["refs"] = [send_one(x, "refs", r) for r in x["refs"]]
    return asks, [(src, dest) for dest, src in sent.items()]


ASK_KEYS = {"name", "params", "image", "loop", "cutout", "frames", "facet"}   # an ask for make; recipe inputs go in "params"
FACET_KEYS = {"colors": (0, 64), "cells": (0, 200), "keep_texture": None}   # make mesh "facet": facet_glb.py options


def facet_errors(key, r, x):
    """A mesh ask's "facet": true, or {"colors": K, "cells": N, "keep_texture": true}: a low-poly faceted copy
    (<name>__mesh-facet.glb, facet_glb.py) is written on this computer as the job returns (2026-12-04, key-art look match)."""
    f, name = x["facet"], x.get("name")
    if "faces" not in r["params"]:
        return [f"{name}: facet makes 3D models faceted; {key} makes no 3D model (use make mesh_trellis)"]
    if f is True:
        return []
    if not isinstance(f, dict):
        return [f"{name}: facet is true or {{\"colors\": 12, \"cells\": 24, \"keep_texture\": false}}, not {f!r}"]
    errs = [f"{name}: facet has no option {k!r} (it takes {', '.join(FACET_KEYS)})" for k in f if k not in FACET_KEYS]
    for k, lim in FACET_KEYS.items():
        if k not in f:
            continue
        v = f[k]
        if lim is None:
            if not isinstance(v, bool):
                errs.append(f"{name}: facet {k} is true or false, not {v!r}")
        elif isinstance(v, bool) or not isinstance(v, int) or not lim[0] <= v <= lim[1]:
            errs.append(f"{name}: facet {k} is a whole number {lim[0]}..{lim[1]} (0 = off), not {v!r}")
    if f.get("cells") and f.get("keep_texture"):
        errs.append(f"{name}: facet cells moves the corners off their UVs, so it cannot keep_texture; pick one")
    return errs


def ask_errors(key, r, asks):
    """Every way an ask's params do not fit the recipe, before anything goes to the PC. A param's kind (number or
    text) comes from the recipe's own template input; models.json "limits" adds ranges. true/false is never a recipe
    value: SCZ sent mesh "texture": true (meant "textured"), Python read it as 1, and 86 props came back with a 1x1
    black colour map (2026-11-04)."""
    tmpl = json.loads((HERE / "recipes" / f"{r['template']}.api.json").read_text(encoding="utf-8"))
    errs, seen = [], {}
    for x in asks:
        # a param written beside "name" instead of inside "params" was silently dropped: every take then ran the
        # template's own prompt and seed, ComfyUI handed back its cached first take, and the job died (2026-11-14)
        for k in x:
            if k not in ASK_KEYS and not k.startswith("_"):
                errs.append(f"{x.get('name')}: {k!r} belongs inside \"params\"" if k in r["params"] or "." in k
                            else f"{x.get('name')}: unknown key {k!r} (an ask has {', '.join(sorted(ASK_KEYS))})")
        if "facet" in x:
            errs += facet_errors(key, r, x)
        same = json.dumps([x.get("params", {}), x.get("image")], sort_keys=True)
        if same in seen:
            errs.append(f"{x.get('name')}: same params as {seen[same]} (same take twice); give it its own \"seed\"")
        seen.setdefault(same, x.get("name"))
        for name, v in x.get("params", {}).items():
            if name == "seconds" and "fps" in r:
                continue   # video: becomes "length" below
            where = r["params"].get(name) or (name.split(".", 1) if "." in name else None)
            if not where:
                errs.append(f"{x.get('name')}: {key} has no param {name!r} (it takes {', '.join(r['params'])})")
                continue
            was = tmpl.get(where[0], {}).get("inputs", {}).get(where[1])
            num = isinstance(v, (int, float)) and not isinstance(v, bool)
            if isinstance(v, bool):
                errs.append(f"{x.get('name')}: {name} is {str(v).lower()}, but it takes a "
                            f"{'number' if isinstance(was, (int, float)) else 'value'}")
            elif isinstance(was, (int, float)) and not isinstance(was, bool) and not num:
                errs.append(f"{x.get('name')}: {name} must be a number, not {v!r}")
            elif isinstance(was, str) and not isinstance(v, str):
                errs.append(f"{x.get('name')}: {name} must be text, not {v!r}")
            lo, hi = r.get("limits", {}).get(name, (None, None))
            if num and lo is not None and not lo <= v <= hi:
                errs.append(f"{x.get('name')}: {name} {v} is outside {lo}..{hi}")
    return errs


def make(key, asks, out, timeout, on="pc", gpu=None, max_units=None, wait_min=None):
    """on="colab": the same recipe on a rented Google Colab machine (colab.py); every check before and after is the same."""
    r = MODELS["recipes"][key]
    blocked = [f"{f}: {MODELS['files'][f]['blocked']}" for f in r["files"] if MODELS["files"][f].get("blocked")]
    if blocked:   # a licence stop (models.json files.<name>.blocked): never a silent fallback to another model
        sys.exit(f"imagegen make {key}: refused, nothing sent. This recipe loads a blocked model:\n  " + "\n  ".join(blocked))
    out = Path(out).expanduser().resolve()
    base = Path(asks).parent
    asks = json.loads(Path(asks).read_text(encoding="utf-8-sig"))
    errs = ask_errors(key, r, asks)
    if errs:
        sys.exit("imagegen make: nothing sent, these asks do not fit the recipe:\n  " + "\n  ".join(errs))
    facets = {x["name"]: x.pop("facet") for x in asks if "facet" in x}   # done here after the job, never sent
    if facets:
        try:
            import facet_glb
        except ImportError as e:
            sys.exit(f"imagegen make: nothing sent, facet needs numpy and Pillow on this computer (pip3 install numpy pillow): {e}")
    if on == "pc":
        timeout = job_timeout(timeout, len(asks), r.get("ask_s", 0), "asks", r.get("quick_s", 0))
    for x in asks:   # video: "seconds" -> the frame count the model takes (4n + 1)
        p = x.get("params", {})
        if "fps" in r and "seconds" in p:
            p["length"] = round(float(p.pop("seconds")) * r["fps"] / 4) * 4 + 1
    pics = []   # an ask's input picture may be any path; the PC gets it as inputs/<name>, a plain relative name
    for i, x in enumerate(asks):
        if "image" not in x: continue
        src, rel = base / x["image"], Path(x["image"])
        if not src.is_file(): sys.exit(f"imagegen make: nothing sent, {x.get('name', i)}'s picture is missing: {src}")
        if rel.is_absolute() or ".." in rel.parts: x["image"] = f"{i:03d}-{src.name}"
        pics.append((src, f"inputs/{x['image']}"))
    if on == "colab":
        import colab
        colab.make(key, r, MODELS, asks, pics, out, gpu, timeout, colab.MAX_UNITS if max_units is None else max_units,
                   colab.CARD_WAIT_S if wait_min is None else wait_min * 60)
    else:
        make_on_pc(key, r, asks, pics, out, timeout)
    t = json.loads((out / "timings.json").read_text(encoding="utf-8-sig"))
    print(f"ComfyUI start {t['comfy_boot_s']} s ({t.get('comfy', 'own')})")
    for row in t["runs"]:
        print(f"{key:6} {row['ask']:24} {row['seconds']:7.1f} s  {row['files']} file(s){'  (first: loads the model)' if row['cold'] else ''}")
    failed = facet_outputs(key, facets, out)
    print(f"results in {out}")
    if failed:
        sys.exit("imagegen make: the job's models came back, but these faceted copies were not made:\n  " + "\n  ".join(failed))


def make_on_pc(key, r, asks, pics, out, timeout):
    with tempfile.TemporaryDirectory() as td:
        a = Path(td) / "asks.json"
        json.dump(asks, open(a, "w"), indent=1)
        files = [HERE / "models.json", HERE / "pc" / "batch.py", a,
                 (HERE / "recipes" / f"{r['template']}.api.json", f"recipes/{r['template']}.api.json")]
        if r.get("fit") == "music":   # exact length and loop-ready on the PC (pc/fit_music.py)
            files.append(HERE / "pc" / "fit_music.py")
        files += pics
        send(files, RUN_PS1, {"recipe": key}, f"imagegen-{key}", out, timeout, sh=RUN_SH, warm=True, priority=r.get("priority"))


def facet_outputs(key, facets, out):
    """Writes <name>__<key>[-n]-facet.glb beside each .glb an ask with "facet" made; returns what failed."""
    failed = []
    for name, opts in facets.items():
        opts = {} if opts is True else opts
        glbs = [g for g in sorted(Path(out).glob(f"{name}__{key}*.glb")) if not g.stem.endswith("-facet")]
        if not glbs:
            failed.append(f"{name}: no {name}__{key}*.glb came back to facet")
        for g in glbs:
            import facet_glb
            dst = g.with_name(g.stem + "-facet.glb")
            try:
                faces, mb = facet_glb.facet(g, dst, opts.get("colors", 0), opts.get("cells", 0), opts.get("keep_texture", False))
                print(f"facet: {dst.name} ({faces} faces, {mb:.2f} MB)")
            except Exception as e:   # one bad model never hides the rest; all are named at the end
                failed.append(f"{g.name}: {e}")
    return failed


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows pipes default to cp1252
    p = argparse.ArgumentParser(prog="imagegen", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("asks"); r.add_argument("--out", required=True)
    r.add_argument("--models", default=DEFAULT); r.add_argument("--timeout", type=int, help="seconds; default grows with the batch (at least 3600)")
    o = sub.add_parser("one"); o.add_argument("prompt"); o.add_argument("--out", required=True)
    o.add_argument("--model", default=DEFAULT); o.add_argument("--size", default="1024x1024")
    o.add_argument("--seed", type=int, default=1); o.add_argument("--name", default="image")
    o.add_argument("--cutout", action="store_true", help="also save a transparent-background copy")
    o.add_argument("--timeout", type=int, default=1800)
    f = sub.add_parser("fetch"); f.add_argument("--models", default=DEFAULT); f.add_argument("--recipes", default="")
    sub.add_parser("setup"); sub.add_parser("sizes")
    mk = sub.add_parser("make"); mk.add_argument("recipe", choices=[k for k in MODELS["recipes"] if not k.startswith("_")])
    mk.add_argument("asks"); mk.add_argument("--out", required=True); mk.add_argument("--timeout", type=int, help="seconds; default grows with the batch (at least 3600)")
    mk.add_argument("--on", choices=["pc", "colab"], default="pc", help="colab: a rented Google Colab machine instead of your PC (colab.py)")
    mk.add_argument("--gpu", help="with --on colab: T4, L4, A100, H100 or G4 (default: the recipe's own, models.json)")
    mk.add_argument("--max-units", type=float, help="with --on colab: stop at this many compute units (default 10)")
    mk.add_argument("--wait-min", type=float, help="with --on colab: how long to keep asking when Google has no such card free (default 30; it costs nothing)")
    co = sub.add_parser("colab", help="usage: units left and machines running; stop: stop the ones make --on colab started")
    co.add_argument("what", choices=["usage", "stop"])
    cv = sub.add_parser("convert"); cv.add_argument("templates", nargs="+")
    pv = sub.add_parser("preview"); pv.add_argument("dir")
    bp = sub.add_parser("bump", help="bump maps (normal, height, AO) for surface pictures or objects; needs numpy, scipy, Pillow here")
    bp.add_argument("pictures", nargs="+"); bp.add_argument("--out", required=True); bp.add_argument("--timeout", type=int, default=1800)
    bp.add_argument("--tile", action="store_true", help="the pictures are seamless: make maps that wrap too")
    bp.add_argument("--object", action="store_true", help="objects or whole scenes (sprites, paintings): keep the whole shape; normal only")
    bp.add_argument("--plain", action="store_true", help="with --object: take the colours out first, so paint colour reads as no shape")
    bp.add_argument("--slope", type=float, help="steepen flat normal maps to this mean slope, e.g. 0.35 (never flattens; gain at most 8x)")
    bp.add_argument("--highpass", type=float, metavar="R", help="take out waves wider than R px (e.g. 16 on a 1K tile): keeps grain and seams, drops broad relief; height and AO follow")
    tl = sub.add_parser("tile", help="seamless copies of surface pictures (tiles.py); needs numpy, scipy and Pillow here")
    tl.add_argument("pictures", nargs="+"); tl.add_argument("--out", required=True)
    tl.add_argument("--overlap", type=float, help="share laid over itself to find the cut (tiles.OVERLAP)")
    tl.add_argument("--flatten", type=float, help="even out light drift wider than this share; 0 = off (tiles.FLATTEN)")
    sk = sub.add_parser("shrink", help="phone-size copies of .glb files (512 px JPEG textures); needs Pillow here")
    sk.add_argument("glbs", nargs="+"); sk.add_argument("--out", required=True)
    fc = sub.add_parser("facet", help="low-poly faceted copies of .glb files: flat normals, flat face colours (facet_glb.py); needs numpy and Pillow here")
    fc.add_argument("glbs", nargs="+"); fc.add_argument("--out", required=True)
    fc.add_argument("--colors", type=int, default=0, help="snap face colours to K shared colours, e.g. 12 (0 = off)")
    fc.add_argument("--cells", type=int, default=0, help="chunkier shape: merge corners on an N-cells-wide grid, e.g. 16-40 (0 = off)")
    fc.add_argument("--keep-texture", action="store_true", help="keep the colour map instead of flat face colours")
    pb = sub.add_parser("pbr", help="roughness and metal maps (plus one ORM) from surface pictures (pbr.py); needs numpy and Pillow here")
    pb.add_argument("pictures", nargs="+"); pb.add_argument("--out", required=True)
    pb.add_argument("--material", help="a preset from imagegen/pbr_materials.json, e.g. wood_lacquer")
    pb.add_argument("--rough", type=float, help="base roughness 0-1; overrides the preset, and alone needs no --material")
    pb.add_argument("--rough-var", type=float, help="how much cavities and albedo detail add on top; overrides the preset")
    pb.add_argument("--detail", type=float, help="roughness the albedo's fine marks add, -1 to 1; negative = lighter marks are rougher (ice); overrides the preset")
    pb.add_argument("--metal", choices=["0", "1", "edges"], help="0, 1, or edges (worn ridges); overrides the preset")
    pb.add_argument("--tile", action="store_true", help="the pictures are seamless: the maps wrap too")
    pb.add_argument("--model", default="heuristic", help="roughness maker; only heuristic for now")
    a = p.parse_args()
    if a.cmd == "run":
        asks, inputs = with_pictures(Path(a.asks).resolve())
        run(asks, model_keys(a.models), a.out, a.timeout, inputs)
    elif a.cmd == "one":
        w, h = (int(x) for x in a.size.lower().split("x"))
        run([{"name": a.name, "prompt": a.prompt, "w": w, "h": h, "seed": a.seed, "cutout": a.cutout}], model_keys(a.model), a.out, a.timeout)
    elif a.cmd == "make":
        if a.on == "pc" and (a.gpu or a.max_units is not None or a.wait_min is not None):
            sys.exit("imagegen make: --gpu, --max-units and --wait-min go with --on colab")
        make(a.recipe, Path(a.asks).resolve(), a.out, a.timeout, a.on, a.gpu, a.max_units, a.wait_min)
    elif a.cmd == "colab":
        import colab
        colab.command(a.what)
    elif a.cmd == "tile":
        try:
            import tiles
        except ImportError as e:
            sys.exit(f"imagegen tile needs numpy, scipy and Pillow on this computer (pip3 install numpy scipy pillow): {e}")
        out = Path(a.out).expanduser().resolve(); out.mkdir(parents=True, exist_ok=True)
        for f in [Path(x).resolve() for x in a.pictures]:
            dst = out / f"{f.stem}_tile.png"
            before, after = tiles.seamless(f, dst, tiles.OVERLAP if a.overlap is None else a.overlap,
                                           tiles.FLATTEN if a.flatten is None else a.flatten)
            tiles.repeat(dst, out / f"{f.stem}_tile_2x2.png")   # 2 x 2 copies: look at the joins, the score can't see everything
            print(f"tile: {dst}  edges jump {before:.1f}x an ordinary step before, {after:.1f}x after")
    elif a.cmd == "bump":
        try:
            import bumpmaps, tiles
        except ImportError as e:
            sys.exit(f"imagegen bump needs numpy, scipy and Pillow on this computer (pip3 install numpy scipy pillow): {e}")
        out = Path(a.out).expanduser().resolve(); out.mkdir(parents=True, exist_ok=True)
        pics = [Path(x).resolve() for x in a.pictures]
        if len({f.stem for f in pics}) != len(pics):
            sys.exit("imagegen bump: two pictures have the same name (file name without extension); rename one")
        if a.tile and a.object:
            sys.exit("imagegen bump: --tile is for surfaces, --object for objects; pick one")
        if a.slope and a.object:
            sys.exit("imagegen bump: --slope is for surfaces (an object's flat background would skew it)")
        if a.highpass is not None and (a.object or not 0 < a.highpass <= 512):
            sys.exit("imagegen bump: --highpass is a radius in px from 0 to 512, for surfaces (an object's broad tilt is its shape)")
        with tempfile.TemporaryDirectory() as td:
            asks = Path(td) / "asks.json"
            names = []   # (name in asks.json, file in the job folder)
            for f in pics:
                if a.object:   # scaled up if small, on mid grey, maybe without colour: what the model reads
                    bumpmaps.prep_object(f, Path(td) / f"{f.stem}.png", a.plain)
                    names.append((f.stem, f"{f.stem}.png"))
                    continue
                shutil.copy(f, Path(td) / f.name)
                names.append((f.stem, f.name))
                if a.tile:   # also the picture moved by half across, down and both, so the maps can wrap
                    for key, (sy, sx) in bumpmaps.SHIFTS.items():
                        if key:
                            tiles.save(bumpmaps.shifted(tiles.load(f), sy, sx), Path(td) / f"{f.stem}{key}.png")
                            names.append((f"{f.stem}{key}", f"{f.stem}{key}.png"))
            asks.write_text(json.dumps([{"name": n, "image": i} for n, i in names]))
            # surfaces: Comfy Tatami's normal LoRA; objects and whole scenes: Marigold V2 normals (bumpmaps docstring)
            key = "normals_scene" if a.object else "normals"
            make(key, asks, Path(td) / "maps", a.timeout)
            m = Path(td) / "maps"   # make saves <name>__<key>.png, the normal map (OpenGL, +Y up)
            for f in pics:
                own = m / f"{f.stem}__{key}.png"
                if a.object:
                    bumpmaps.finish_object(f, Path(td) / f"{f.stem}.png", own, out, f.stem)
                    print(f"bump: {out / (f.stem + '_normal.png')}")
                    continue
                if a.tile:
                    before, after = bumpmaps.finish_tiled(f, {k: m / f"{f.stem}{k}__{key}.png" for k in bumpmaps.SHIFTS}, out, f.stem, a.slope, a.highpass)
                else:
                    before, after = bumpmaps.finish(f, own, out, f.stem, a.slope, a.highpass)
                slope = f"slope {before:.2f}" + (f" -> {after:.2f}" if abs(after - before) > 0.005 else "")
                print(f"bump: {out / (f.stem + '_normal.png')} (+ _height, _ao)  {slope}")
                if after < bumpmaps.SLOPE_LOW:
                    print(f"bump: WARN {f.stem}: normal map nearly flat (mean slope {after:.2f} < {bumpmaps.SLOPE_LOW}); "
                          "the game's light will show little relief. Try --slope 0.35")
    elif a.cmd == "pbr":
        try:
            import pbr
        except ImportError as e:
            sys.exit(f"imagegen pbr needs numpy and Pillow on this computer (pip3 install numpy pillow): {e}")
        try:   # all checks before anything is written
            pbr.check_model(a.model)
            metal = None if a.metal is None else (a.metal if a.metal == "edges" else int(a.metal))
            vals, preset_version = pbr.resolve(a.material, a.rough, a.rough_var, metal, a.detail)
        except ValueError as e:
            sys.exit(f"imagegen pbr: {e}")
        pics = [Path(x).resolve() for x in a.pictures]
        if len({f.stem for f in pics}) != len(pics):
            sys.exit("imagegen pbr: two pictures have the same name (file name without extension); rename one")
        out = Path(a.out).expanduser().resolve(); out.mkdir(parents=True, exist_ok=True)
        for f in pics:
            pbr.make_pbr(f, out, vals, a.tile, a.material, preset_version, a.model)
    elif a.cmd == "shrink":
        try:
            import shrink_glb
        except ImportError as e:
            sys.exit(f"imagegen shrink needs Pillow on this computer (pip3 install pillow): {e}")
        out = Path(a.out).expanduser().resolve(); out.mkdir(parents=True, exist_ok=True)
        for g in a.glbs:
            src = Path(g).resolve()
            print(f"shrink: {out / (src.stem + '-small.glb')} ({shrink_glb.shrink(src, out / (src.stem + '-small.glb')):.2f} MB)")
    elif a.cmd == "facet":
        try:
            import facet_glb
        except ImportError as e:
            sys.exit(f"imagegen facet needs numpy and Pillow on this computer (pip3 install numpy pillow): {e}")
        out = Path(a.out).expanduser().resolve(); out.mkdir(parents=True, exist_ok=True)
        for g in a.glbs:
            src = Path(g).resolve()
            dst = out / (src.stem + "-facet.glb")
            faces, mb = facet_glb.facet(src, dst, a.colors, a.cells, a.keep_texture)
            print(f"facet: {dst} ({faces} faces, {mb:.2f} MB)")
    elif a.cmd == "preview":
        d = Path(a.dir).resolve()
        glbs = sorted(d.glob("*.glb"))
        # Blender writes warnings to stderr; 'Continue' keeps PowerShell from treating them as failures
        ps1 = ("$ErrorActionPreference = 'Continue'\n& $env:BLENDER -b --factory-startup -P render_glb.py -- glb $env:RENDER_OUT 2>&1 "
               "| ForEach-Object { \"$_\" } | Select-String 'rendered|Error|Traceback'\nexit $LASTEXITCODE\n")
        send([HERE / "pc" / "render_glb.py"] + [(g, f"glb/{g.name}") for g in glbs], ps1, [], "imagegen-preview", d / "preview", 1800,
             sh=posix_script("preview.sh"))
    elif a.cmd == "convert":
        out = HERE / "recipes"
        out.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "asks.json").write_text("[]")
            send([HERE / "models.json", HERE / "pc" / "batch.py", HERE / "pc" / "to_api.mjs", Path(td) / "asks.json"],
                 RUN_PS1, {"convert": a.templates}, "imagegen-convert", out, 900, sh=RUN_SH)
        for f in ("_log.txt", "_err.txt", "_status.json", "comfy.log", "timings.json"):
            (out / f).unlink(missing_ok=True)
    elif a.cmd == "sizes":
        gb = lambda names: sum(MODELS["files"][n]["size"] for n in set(names)) / 1e9
        for k, m in MODELS["models"].items():
            print(f"model  {k:9} {gb([m[x] for x in ('unet', 'clip', 'vae', 'lora') if m.get(x)]):5.1f} GB  {m['label']}: {m['licence']}")
        for k, r in MODELS["recipes"].items():
            if not k.startswith("_"):
                print(f"recipe {k:9} {gb(r['files']):5.1f} GB  {r['label']}: {r['licence']}")
        print(f"cutout (any image with --cutout) +{gb([MODELS['cutout']['model']]):.1f} GB  BiRefNet: MIT")
        print("Shared files are counted once per line; fetch never downloads a file twice.")
    elif a.cmd == "setup":
        out = REPO / "reports" / ("setup-" + time.strftime("%Y%m%d-%H%M%S"))
        send([HERE / "models.json"], (HERE / "pc" / "setup-comfy.ps1").read_text(), [], "imagegen-setup", out, 3600,
             sh=posix_script("setup.sh"))
        print((out / "_log.txt").read_text(encoding="utf-8-sig", errors="replace"))
    else:
        files = {MODELS["models"][k][part] for k in model_keys(a.models) for part in ("unet", "clip", "vae", "lora")
                 if MODELS["models"][k].get(part)} | {MODELS["cutout"]["model"]}
        files = sorted(files | {f for r in a.recipes.split(",") if r for f in MODELS["recipes"][r]["files"]})
        out = REPO / "reports" / ("fetch-" + time.strftime("%Y%m%d-%H%M%S"))
        gated = sorted({MODELS["files"][f]["gated"] for f in files if MODELS["files"][f].get("gated")})
        send([HERE / "models.json"], (HERE / "pc" / "fetch.ps1").read_text(),
             files, "imagegen-fetch", out, 4 * 3600, sh=posix_script("fetch.sh"), secrets=gated)
        print((out / "_log.txt").read_text(encoding="utf-8-sig", errors="replace"))


if __name__ == "__main__":
    main()
