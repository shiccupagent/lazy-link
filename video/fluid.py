#!/usr/bin/env python3
"""fluid - a short vertical video of a liquid flooding a little maze around a character, simulated and rendered on
the PC's NVIDIA graphics card. One small scene file in, a finished clip out, in minutes rather than the hours a
CPU fluid bake takes.

  ./video/fluid.py SCENE.json --out DIR [--quality draft|normal|high] [--engine cycles|eevee] [--seconds S] [--layout] [--full]
                   [--check] [--plan FILE] [--name NAME] [--timeout S] [--wait S]

  --check    plan the scene here and print its size and step counts; nothing is sent
  --plan     write the planned scene (every position in world metres, z up) to FILE and stop; another renderer, such
             as a web page, can build the same set from it
  --layout   the set, the character and the camera only: three stills without liquid (about a minute), to check
             the framing before a full run
  --full     also bring the full-size MP4 back (it always goes into the PC's media store)
  --engine   cycles (path traced with OptiX and the denoiser, the default) or eevee (Blender's real-time renderer:
             screen-space reflections and light, much faster, a little less real)

DIR gets preview.mp4 (half size), sheet.jpg (10 frames, 5x2), poster.jpg, result.json (timings, particle and
triangle counts, and "video": "media:<name>", the full-size MP4 in the PC's media store, ready for a cut list) and
the logs. Windows PC only for now; Blender and ffmpeg must be on the PC, and the first run installs the solver's
Python packages (video/fluid.json, about 300 MB).

How it works (video/pc/): Blender builds the set and exports the character's moving mesh (fluid_blender.py); an
MLS-MPM fluid runs on the graphics card with NVIDIA Warp (fluid_sim.py, Apache-2.0); splashsurf (MIT) turns each
frame's particles into a surface; Cycles renders it with OptiX and the denoiser; ffmpeg makes the MP4
(fluid_run.py runs the steps and times each one). All free for commercial use.

The scene file (JSON; numbers in metres, seconds and degrees; video/examples/fluid-milk-maze.json is a full one):
  "name"      the clip's name
  "seconds", "fps" (30), "size" ([1080, 1920]), "quality" ("normal"), "seed"
  "mesh"      the liquid's surface (splashsurf), over video/fluid.json "mesh", in particle radii:
              {"smoothing_length": 2.0, "cube_size": 0.9, "iso": 0.6, "smoothing_iters": 20, "radius_of_spacing": 0.6,
              "min_piece": 16, "workers": 2}. A longer smoothing_length and more smoothing_iters smooth a grainy
              surface, a smaller cube_size draws finer detail (slower); min_piece leaves out every loose piece smaller
              across than that (lone drops read as white specks; 0 keeps them); workers = frames meshed at once on the
              PC's processor (1-8).
  "maze"      {"rows": [...], "cell": 0.12, "wall_height": 0.09, "bevel": 0.006, "colour": "#46b41e", "gloss": 0.85,
               "margin": 0.4, "spill": 0.1}. In rows, # is a wall block, . or space is open floor, ~ is open floor
               that starts under liquid ("pool" deep), and a letter marks a named open spot. Row 0 is the far side.
  "liquid"    a name from video/fluid.json "liquids" (milk, water, juice, chocolate, honey, slime, paint), or
               {"type": "milk", "colour": "#...", "viscosity": 0.01, ...} to change any of its numbers ("glow": light
               of its own in its colour, so shade does not turn it sky-blue; milk has 0.35);
               "browser": {"colour", "milky", "scattering", "attenuation", "env", "thickness", "visc", "stick", "tension",
               "film", "diffuse", "glow", "rough", "shine"} is the look a browser renderer uses ("colour" over the
               liquid's own: honey's is yellower, as that renderer tints by depth; "thickness" and "visc" are how it
               flows there, "stick" how hard it clings to characters, "tension" its cohesion: 0 for a fine pipe; "film"
               the least colour a thin coat keeps; the rest: docs/FLUID-VIDEOS.md)
  "emitters"  where liquid comes from, any number of:
               {"at": "S", "z": 0.05, "velocity": [0.9, 0, 0], "radius": 0.035, "start": 0, "end": 6}
                 a pipe: a disk (or "shape": "rect", "size": [w, h]) pouring at that speed; "at" is a spot letter
                 or [x, y, z]; "offset" [dx, dy, dz] moves it
               {"type": "block", "cells": "R", "depth": 0.1, "start": 0} or {"type": "block", "min": [...], "max": [...]}
                 a box of liquid dropped in at "start" (a dam to break)
  "pool"      depth of the ~ cells at the start (default a third of the wall height)
  "solids"    extra boxes anywhere in the set, solid to the liquid and drawn in their own colour (a shelf over the
               character, a honeycomb, houses, a water tank): {"min": [x, y, z], "max": [x, y, z]} or {"at": "C" | [x, y],
               "size": [w, d, h], "z": bottom}, with "colour" ("#c8902a"), "gloss" (0.4), "bevel" (0.004), "show"
               (true; false = an unseen wall) and "open": seconds (the box is taken away then: a gate, a tank wall
               that gives way; browser renderer only)
  "props"     models in the set (browser renderer only): {"file": "flower.glb", "at": "C" | [x, y] | [x, y, z],
               "height": 0.06 (fits the model) or "scale": 1, "rot": degrees about z or [x, y, z],
               "collide": "box" (its bounding box) | "sphere" | "none", "path": [{"t": 0, "at": [x, y, z], "rot": 0}, ...]
               (it moves through those keys, smoothly; a moving prop's solid is its box)}. --plan copies the files
               beside the plan.
  "character" {"file": "bear.blend" | "bear.glb", "at": "C" | [x, y] | [x, y, z], "height": 0.32, "facing": 0, "motion": "sip",
               "action": null, "exclude": ["Backdrop"], "no_collide": []}
               or "look": a Swishi look for a browser renderer that reads --plan: a partial look, {"outfit": "farmer"}
               or {"seed": 7} ("seed": 7 on the character is the same); a look-only character plans and checks but
               cannot be sent (export a .glb from the page and give "file")
               or "build": {"script": "make_bear.py", "files": ["rig.py"], "args": ["--shots", "none"]} in place of
               "file": a Blender script that makes the character on the PC (run with -P, then saved). Paths are
               relative to the scene file. "motion" is a name from fluid.json "motions" or {"loop": s, "keys": [...]}.
               A key's "arms" (browser renderer only) aims the arms: {"R": [out, forward, up]} for a straight
               arm or {"R": [[upper arm], [forearm]]}, in the character's own frame, z up; the same numbers on
               "L" and "R" are mirror images; an arm a key leaves out hangs at rest. "wave" is one.
               Appending keeps meshes, hair curves, armatures and empties; lights, cameras and names in "exclude"
               stay behind. The liquid hits every mesh except names in "no_collide".
  "characters" a list of characters like "character" (a crowd on the rooftops); browser renderer only past the first
  "cats"      kittens (browser renderer only): {"at": "C" | [x, y] | [x, y, z], "facing": 0, "size": 1 (a kitten about
               22 cm nose to rump), "coat": "brown-tabby" (CAT_COATS), "wet": 0 (1 = soaked from the start), "dry": 20 (seconds to dry),
               "acts": [{"t": 0, "pose": "sit", "do": "lookup"}, ...]}: from each "t" (sim seconds) the cat takes a
               "pose" (CAT_POSES; "walk" goes at "speed" m/s turning "turn" degrees a second; "hop" jumps down
               "drop" metres and "reach" forward: lands about 0.5 s after its "t", settled by 0.9 s) and does "do"
               (CAT_DOES), easing into it. Its fur gets wet where the liquid touches it, drips, and dries back.
               "ride": i puts it in prop i (a car) and it goes where the prop goes
  "camera"    {"lens": 30, "fstop": 4, "keys": [{"t": 0, "from": [x, y, z], "to": [x, y, z]}, ...]}, positions
               relative to the (first) character's middle (or the maze's middle with no character); left out = a slow
               push-in. "focus": metres, "target" (the "to" point), {"character": i} or {"cat": i} sets what is sharp;
               a browser renderer blurs by "fstop" only when "focus" is given
  "light"     {"sun": [azimuth, elevation], "strength": 3.5, "sky": 1.0, "exposure": 0, "colour": "#fff4e6"}
  "ground"    {"show": true, "colour": "#6f6a60", "colour2": "#b3a998"} (pebbles around the slab)
"""
import argparse
import json
import math

CAT_COATS = ("brown-tabby", "orange-tabby", "grey-tabby", "cream", "black", "tuxedo", "calico")   # realtime/cat.ts COATS
CAT_POSES = ("stand", "sit", "lie", "walk", "hop")
CAT_DOES = ("idle", "lookup", "lap", "lick", "wash", "groom", "shake", "noses", "steer")
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PC = HERE / "pc"
sys.path.insert(0, str(PC))
sys.path.insert(0, str(HERE.parent / "imagegen"))
from fluid_emit import capacity, substeps  # noqa: E402

SETTINGS = json.loads((HERE / "fluid.json").read_text())
DEFAULT_TIMEOUT = 3 * 3600
# Everything heavy (particles, surfaces, frames) happens on the PC. On this computer fluid.py only does arithmetic and
# sends files, in well under 100 MB; past this much memory something is building particles here, and it stops.
LOCAL_MEMORY_GB = float(os.environ.get("FLUID_LOCAL_GB", "1.5"))
WAIT_LIMIT = 3 * 3600
SLAB_THICK = 0.05
PC_FILES = ["fluid_run.py", "fluid_sim.py", "fluid_emit.py", "fluid_pieces.py", "fluid_blender.py", "glb_plain.py"]

PS1 = r"""$ErrorActionPreference = 'Continue'
if (-not $env:BLENDER) { 'fluid: Blender is not installed on this PC'; exit 3 }
if (-not $env:FFMPEG) { 'fluid: ffmpeg is not on this PC'; exit 3 }
$c = Get-Content fluid.json -Raw | ConvertFrom-Json
$tools = Join-Path $env:RENDER_ROOT 'tools'; $uv = "$tools\uv\uv.exe"
$env:UV_PYTHON_INSTALL_DIR = "$tools\python"; $env:UV_CACHE_DIR = "$env:RENDER_ROOT\tmp\uv-cache"
if (-not (Test-Path $uv)) { 'fluid: uv is not installed on the PC: run imagegen.py setup first'; exit 3 }
$v = Join-Path $env:RENDER_ROOT $c.venv; $py = "$v\Scripts\python.exe"; $stamp = "$v\fluid-pins.txt"
$pins = ($c.pip -join ' ') + ' py' + $c.python
$have = ''; if (Test-Path $stamp) { $have = Get-Content $stamp -Raw }
if (-not (Test-Path $py) -or $have -ne $pins) {
  'fluid: installing the solver packages (once)'
  if (Test-Path $v) { Remove-Item -Recurse -Force $v }
  & $uv venv --python $c.python $v 2>&1 | Out-Null
  & $uv pip install --python $py @($c.pip) 2>&1 | Select-Object -Last 4
  if ($LASTEXITCODE) { 'fluid: install failed'; Remove-Item -Recurse -Force $v; exit 2 }
  Set-Content -NoNewline -Path $stamp -Value $pins
}
__POWER_START__
& $py -u fluid_run.py 2>&1 | ForEach-Object { "$_" }
$rc = $LASTEXITCODE
__POWER_STOP__
exit $rc
"""


def die(msg):
    sys.exit(f"fluid: {msg}")


def guard_memory(limit_gb=LOCAL_MEMORY_GB):
    """Stop this process if it ever holds more than limit_gb of memory. Planning a scene is arithmetic (fluid_emit
    counts particles without making them); a run that grows past the limit is doing the PC's work on this computer,
    which once took 8.5 GB of a 16 GB Mac and pushed it into swap. A watchdog thread, so it also catches what nobody
    foresaw. No `resource` module (Windows): no guard."""
    try:
        import resource
    except ImportError:
        return
    import threading
    import time
    unit = 1 if sys.platform == "darwin" else 1024   # ru_maxrss: bytes on macOS, KiB on Linux

    def watch():
        while True:
            used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit / 2 ** 30
            if used > limit_gb:
                sys.stderr.write(f"fluid: stopped at {used:.1f} GB of memory on this computer (the limit is {limit_gb:g} GB). "
                                 "The simulation, surfaces and frames belong on the PC: run fluid.py SCENE --out DIR, "
                                 "which sends the job there.\n")
                sys.stderr.flush()
                os._exit(4)
            time.sleep(0.05)

    threading.Thread(target=watch, daemon=True, name="fluid-memory-guard").start()


def parse_maze(mz):
    rows = [r.replace(" ", ".") for r in mz["rows"]]
    if not rows or len({len(r) for r in rows}) != 1:
        die("maze rows must all be the same length")
    cell = mz["cell"]
    nr, nc = len(rows), len(rows[0])
    x0, y1 = -nc * cell / 2, nr * cell / 2
    spots, pools, boxes = {}, [], []
    for r, row in enumerate(rows):
        for c, ch in enumerate(row):
            if ch == "#" or ch == ".":
                continue
            lo = (x0 + c * cell, y1 - (r + 1) * cell)
            if ch == "~":
                pools.append(lo)
            elif ch.isalpha():
                spots.setdefault(ch, []).append(lo)
            else:
                die(f"maze row {r} has {ch!r}: use #, ., space, ~ or a letter")
        c = 0
        while c < nc:   # one box per run of wall blocks in a row
            if row[c] != "#":
                c += 1
                continue
            s = c
            while c < nc and row[c] == "#":
                c += 1
            boxes.append([x0 + s * cell, y1 - (r + 1) * cell, 0.0, x0 + c * cell, y1 - r * cell, mz["wall_height"]])
    return rows, spots, pools, boxes, (x0, -y1, -x0, y1)


def spot(spots, key, cell, what):
    if isinstance(key, str):
        if key not in spots:
            die(f"{what}: the maze has no spot {key!r} (it has {sorted(spots)})")
        if len(spots[key]) > 1 and what.startswith("character"):
            die(f"character: spot {key!r} appears {len(spots[key])} times in the maze; use a letter once")
        return [(x + cell / 2, y + cell / 2) for x, y in spots[key]]
    return [tuple(key[:2])]


def liquid_of(scene):
    lq = scene.get("liquid", "milk")
    spec = {"type": lq} if isinstance(lq, str) else dict(lq)
    kind = spec.get("type", "milk")
    if kind not in SETTINGS["liquids"]:
        die(f"liquid {kind!r} is not one of {sorted(k for k in SETTINGS['liquids'] if not k.startswith('_'))}")
    out = dict(SETTINGS["liquids"][kind])
    browser = dict(out.get("browser", {}), **spec.get("browser", {}))   # merged key by key, like the rest
    out.update({k: v for k, v in spec.items() if v is not None})
    if browser:
        out["browser"] = browser
    out["type"] = kind
    return out


def motion_of(m):
    """A motion name or {"loop", "keys"} -> the motion, with every key's "arms" written as
    {"L"|"R": [[out, forward, up], [out, forward, up]]} (upper arm, forearm)."""
    if m is None:
        return None
    if not isinstance(m, dict):
        if m not in SETTINGS["motions"]:
            die(f"motion {m!r} is not one of {sorted(k for k in SETTINGS['motions'] if not k.startswith('_'))}")
        m = SETTINGS["motions"][m]
    m = json.loads(json.dumps(m))
    for k in m.get("keys", []):
        if "arms" in k:
            k["arms"] = arms_of(k["arms"], k.get("t"))
    return m


def arms_of(arms, t):
    """A motion key's "arms": {"L"|"R": [out, forward, up] (a straight arm) or [[upper arm], [forearm]]}."""
    def vec(v):
        if (isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)
                and any(v)):
            return [float(x) for x in v]
        return None
    if not isinstance(arms, dict) or not arms or set(arms) - {"L", "R"}:
        die(f"motion key at t={t}: \"arms\" is {{\"L\": ..., \"R\": ...}} (either or both)")
    out = {}
    for s, v in arms.items():
        one = vec(v)
        pair = [vec(x) for x in v] if isinstance(v, (list, tuple)) and len(v) == 2 else None
        if one:
            out[s] = [one, list(one)]
        elif pair and all(pair):
            out[s] = pair
        else:
            die(f"motion key at t={t}: arm {s} is [out, forward, up] or [[upper arm], [forearm]], "
                "each three numbers, not all zero")
    return out


def resolve(scene, base, quality=None, seconds=None, layout=False, name=None, full=False, engine=None):
    """The scene file -> options.json for the PC (every position in world metres) and the files to send with it."""
    q = quality or scene.get("quality", "normal")
    if q not in SETTINGS["quality"] or q.startswith("_"):
        die(f"quality must be draft, normal or high, not {q!r}")
    Q = SETTINGS["quality"][q]
    fps = int(scene.get("fps", 30))
    secs = float(seconds or scene.get("seconds", 10))
    frames = max(2, int(round(secs * fps)))
    size = list(scene.get("size", [1080, 1920]))
    mz = dict({"cell": 0.12, "wall_height": 0.09, "bevel": 0.006, "colour": "#46b41e", "gloss": 0.85,
               "margin": 0.4}, **scene["maze"])
    rows, spots, pools, boxes, (bx0, by0, bx1, by1) = parse_maze(mz)
    mz["rows"] = rows
    cell, wh = mz["cell"], mz["wall_height"]
    dx = Q["dx"]
    files = []
    liq = liquid_of(scene)

    emitters, fastest, top = [], 0.0, wh
    for i, e in enumerate(scene.get("emitters", [])):
        kind = e.get("type", "inflow")
        if kind == "block":
            if "cells" in e:
                d = e.get("depth", wh)
                for x, y in [(sx - cell / 2, sy - cell / 2) for sx, sy in spot(spots, e["cells"], cell, f"emitter {i}")]:
                    emitters.append({"type": "block", "min": [x, y, 0.0], "max": [x + cell, y + cell, d],
                                     "start": e.get("start", 0.0), "velocity": e.get("velocity", [0, 0, 0])})
                top = max(top, d)
            else:
                emitters.append({"type": "block", "min": list(e["min"]), "max": list(e["max"]),
                                 "start": e.get("start", 0.0), "velocity": e.get("velocity", [0, 0, 0])})
                top = max(top, e["max"][2])
            fastest = max(fastest, math.sqrt(2 * 9.81 * top))
            continue
        if "velocity" not in e:
            die(f"emitter {i} needs a velocity [vx, vy, vz] (m/s)")
        off = e.get("offset", [0, 0, 0])
        if isinstance(e.get("at"), str):
            pts = [(x, y, e.get("z", wh * 0.5)) for x, y in spot(spots, e["at"], cell, f"emitter {i}")]
        else:
            pts = [tuple(e["at"])]
        for p in pts:
            em = {"type": "inflow", "at": [p[0] + off[0], p[1] + off[1], p[2] + off[2]], "velocity": list(e["velocity"]),
                  "shape": e.get("shape", "disk"), "start": e.get("start", 0.0), "end": e.get("end", secs)}
            if em["shape"] == "rect":
                em["size"] = list(e["size"])
            else:
                em["radius"] = e.get("radius", 0.03)
            emitters.append(em)
            top = max(top, em["at"][2] + 0.05)
            speed = math.sqrt(sum(c * c for c in e["velocity"]))
            fastest = max(fastest, speed + math.sqrt(2 * 9.81 * max(em["at"][2], 0)))
    depth = scene.get("pool", wh / 3)
    for x, y in pools:
        emitters.append({"type": "block", "min": [x, y, 0.0], "max": [x + cell, y + cell, depth], "start": 0.0,
                         "velocity": [0, 0, 0]})
    if not emitters and not layout:
        die("the scene has no liquid: add an emitter, or ~ cells to the maze")

    solids = []
    for i, s in enumerate(scene.get("solids", [])):
        if "min" in s and "max" in s:
            lo, hi = [float(v) for v in s["min"]], [float(v) for v in s["max"]]
        elif len(s.get("size", [])) == 3:
            at = spot(spots, s["at"], cell, f"solid {i}")[0] if isinstance(s.get("at"), str) else tuple(s.get("at", (0, 0)))[:2]
            w, d, hgt = (float(v) for v in s["size"])
            z0 = float(s.get("z", 0.0))
            lo, hi = [at[0] - w / 2, at[1] - d / 2, z0], [at[0] + w / 2, at[1] + d / 2, z0 + hgt]
        else:
            die(f"solid {i} needs \"min\" and \"max\", or \"size\" [w, d, h] (with \"at\" and \"z\")")
        if any(hi[k] <= lo[k] for k in range(3)):
            die(f"solid {i} has no volume: min {lo} max {hi}")
        lo, hi = [round(v, 6) for v in lo], [round(v, 6) for v in hi]
        sd = {"min": lo, "max": hi, "colour": s.get("colour", "#c8902a"), "gloss": s.get("gloss", 0.4),
              "bevel": s.get("bevel", 0.004), "show": bool(s.get("show", True))}
        if s.get("open") is not None:
            if not 0 <= float(s["open"]) <= secs:
                die(f"solid {i} \"open\" is a time in seconds within the clip (0-{secs:g})")
            sd["open"] = float(s["open"])
        solids.append(sd)
        top = max(top, hi[2])

    def place(where, z, what):
        """A spot letter, [x, y] (on the floor, or at "z") or [x, y, z] -> [x, y, z]."""
        if isinstance(where, str):
            x, y = spot(spots, where, cell, what)[0]
            return [x, y, float(z)]
        if isinstance(where, (list, tuple)) and len(where) in (2, 3):
            return [float(where[0]), float(where[1]), float(where[2]) if len(where) == 3 else float(z)]
        die(f"{what} \"at\" is a spot letter, [x, y] or [x, y, z]")

    def character_of(c, what):
        c = dict(c)
        if c.get("seed") is not None and c.get("look") is None:
            c["look"] = {"seed": c["seed"]}
        ch = {k: c[k] for k in ("height", "facing", "exclude", "no_collide", "action") if k in c}
        ch.setdefault("height", 0.32)
        ch["motion"] = motion_of(c.get("motion"))
        ch["at"] = place(c.get("at", "C"), c.get("z", 0.0), what)
        if c.get("build"):
            b = c["build"]
            script = (base / b["script"]).resolve()
            extra = [(base / f).resolve() for f in b.get("files", [])]
            for f in [script, *extra]:
                if not f.is_file():
                    die(f"{what} build file {f} not found")
                files.append((f, f"character/{f.name}"))
            ch["build"] = {"script": script.name, "args": [str(a) for a in b.get("args", [])]}
        elif c.get("file"):
            f = (base / c["file"]).resolve()
            if not f.is_file() or f.suffix.lower() not in (".blend", ".glb", ".gltf"):
                die(f"{what} file {f} is not a .blend, .glb or .gltf")
            files.append((f, f"character/{f.name}"))
            ch["file"] = f.name
        elif c.get("look") is not None:
            if not isinstance(c["look"], dict):
                die(f"{what} \"look\" is an object: look fields, {{\"outfit\": \"farmer\"}} or {{\"seed\": 7}}")
            ch["look"] = c["look"]
        else:
            die(f"{what} needs a \"file\", a \"build\", a \"look\" or a \"seed\"")
        return ch

    listed = scene.get("characters")
    if listed is not None and scene.get("character"):
        die("give \"character\" or \"characters\", not both")
    if listed is not None and not isinstance(listed, list):
        die("\"characters\" is a list of characters")
    listed = listed if listed is not None else ([scene["character"]] if scene.get("character") else [])
    chars = [character_of(c, f"character {i}" if len(listed) > 1 else "character") for i, c in enumerate(listed)]
    ch = chars[0] if chars else None
    anchor = [(bx0 + bx1) / 2, (by0 + by1) / 2, wh * 0.5]
    if ch:
        anchor = [ch["at"][0], ch["at"][1], ch["at"][2] + ch["height"] * 0.45]
    for c in chars:
        top = max(top, c["at"][2] + c["height"] * 1.25)

    props, prop_names = [], {}
    for i, pr in enumerate(scene.get("props", [])):
        if not isinstance(pr, dict) or not pr.get("file"):
            die(f"prop {i} needs a \"file\" (.glb or .gltf)")
        f = (base / pr["file"]).resolve()
        if not f.is_file() or f.suffix.lower() not in (".glb", ".gltf"):
            die(f"prop {i}: {f} is not a .glb or .gltf file")
        if prop_names.setdefault(f.name, f) != f:
            die(f"prop {i}: two different prop files are both named {f.name}; rename one")
        rot = pr.get("rot", 0)
        rot = [0.0, 0.0, float(rot)] if isinstance(rot, (int, float)) else [float(v) for v in rot]
        if len(rot) != 3:
            die(f"prop {i} \"rot\" is degrees about z, or [x, y, z] degrees")
        collide = {True: "box", False: "none", None: "none"}.get(pr.get("collide", "box"), pr.get("collide", "box"))
        if collide not in ("box", "sphere", "none"):
            die(f"prop {i} \"collide\" is \"box\", \"sphere\" or \"none\"")
        p = {"file": f.name, "at": place(pr.get("at", [0, 0]), pr.get("z", 0.0), f"prop {i}"), "rot": rot, "collide": collide}
        if pr.get("path") is not None:
            path = pr["path"]
            if not isinstance(path, list) or not path:
                die(f"prop {i} \"path\" is a list of {{\"t\": seconds, \"at\": [x, y, z], \"rot\": degrees}}")
            keys = []
            for j, k in enumerate(path):
                if not isinstance(k, dict) or not isinstance(k.get("t"), (int, float)) or k["t"] < 0:
                    die(f"prop {i} path key {j} needs a \"t\" (sim seconds, 0 or more)")
                kr = k.get("rot", rot)
                kr = [0.0, 0.0, float(kr)] if isinstance(kr, (int, float)) else [float(v) for v in kr]
                if len(kr) != 3:
                    die(f"prop {i} path key {j} \"rot\" is degrees about z, or [x, y, z] degrees")
                keys.append({"t": float(k["t"]), "at": place(k.get("at", p["at"]), k.get("z", p["at"][2]), f"prop {i} path key {j}"), "rot": kr})
            p["path"] = sorted(keys, key=lambda k: k["t"])
            if collide == "sphere":
                die(f"prop {i}: a prop with a \"path\" takes \"collide\": \"box\" or \"none\" (a sphere stays where it starts)")
        if pr.get("height") is not None:
            p["height"] = float(pr["height"])
        else:
            p["scale"] = float(pr.get("scale", 1.0))
        if p.get("height", 1) <= 0 or p.get("scale", 1) <= 0:
            die(f"prop {i} needs a positive \"height\" or \"scale\"")
        props.append(p)
        files.append((f, f"props/{f.name}"))
        top = max(top, p["at"][2] + p.get("height", 0.1))

    cats = []
    listed_cats = scene.get("cats", [])
    if not isinstance(listed_cats, list):
        die("\"cats\" is a list of cats")
    for i, ct in enumerate(listed_cats):
        what = f"cat {i}"
        if not isinstance(ct, dict):
            die(f"{what} is an object: {{\"at\": \"C\", \"coat\": \"brown-tabby\", \"acts\": [...]}}")
        coat = ct.get("coat", "brown-tabby")
        if coat not in CAT_COATS:
            die(f"{what} \"coat\" is one of {', '.join(CAT_COATS)}")
        csize = float(ct.get("size", 1.0))   # never `size`: that name is the frame size summary() prints
        if not 0 <= float(ct.get("wet", 0)) <= 1:
            die(f"{what} \"wet\" is 0 (dry) to 1 (soaked)")
        if not 0.3 <= csize <= 3:
            die(f"{what} \"size\" is 0.3 to 3 (1 = a kitten about 22 cm long)")
        acts = ct.get("acts", [{"t": 0, "pose": "stand", "do": "idle"}])
        if not isinstance(acts, list) or not acts:
            die(f"{what} \"acts\" is a list of {{\"t\": seconds, \"pose\": ..., \"do\": ...}}")
        out_acts = []
        for j, a in enumerate(acts):
            if not isinstance(a, dict) or not isinstance(a.get("t", None), (int, float)) or a["t"] < 0:
                die(f"{what} act {j} needs a \"t\" (sim seconds, 0 or more)")
            if a.get("pose", "stand") not in CAT_POSES:
                die(f"{what} act {j} \"pose\" is one of {', '.join(CAT_POSES)}")
            if a.get("do", "idle") not in CAT_DOES:
                die(f"{what} act {j} \"do\" is one of {', '.join(CAT_DOES)}")
            act = {"t": float(a["t"]), "pose": a.get("pose", "stand"), "do": a.get("do", "idle")}
            for k in ("speed", "turn"):
                if k in a:
                    act[k] = float(a[k])
            for k, d in (("drop", 0.1), ("reach", 0.12)):
                if act["pose"] == "hop":
                    act[k] = float(a.get(k, d))
                    if not 0 <= act[k] <= 0.5:
                        die(f"{what} act {j} \"{k}\" is 0 to 0.5 m")
            out_acts.append(act)
        ride = ct.get("ride")
        if ride is not None and not (isinstance(ride, int) and 0 <= ride < len(props)):
            die(f"{what} \"ride\" is the index of a prop")
        cat = {"at": place(ct.get("at", "C"), ct.get("z", 0.0), what), "facing": float(ct.get("facing", 0)), "size": csize,
               "coat": coat, "acts": sorted(out_acts, key=lambda a: a["t"]), "dry": float(ct.get("dry", 20)), "wet": float(ct.get("wet", 0)), "seed": int(ct.get("seed", 7 + 13 * i))}
        if ride is not None:
            cat["ride"] = ride
        cats.append(cat)
        top = max(top, cat["at"][2] + 0.25 * csize)
    if not ch and cats:
        anchor = [cats[0]["at"][0], cats[0]["at"][1], cats[0]["at"][2] + 0.09 * cats[0]["size"]]

    cam = dict(scene.get("camera", {}))
    S = max(ch["height"] if ch else (0.2 * cats[0]["size"] if cats else 0.0), 3 * cell)
    keys = cam.get("keys") or [{"t": 0.0, "from": [0.08 * S, -1.25 * S, 1.1 * S], "to": [0, 0, -0.2 * S]},
                               {"t": secs, "from": [0.03 * S, -0.85 * S, 0.75 * S], "to": [0, 0, -0.05 * S]}]
    focus = cam.get("focus")
    if focus is not None and not (focus == "target" or (isinstance(focus, (int, float)) and focus > 0) or (
            isinstance(focus, dict) and isinstance(focus.get("character"), int) and 0 <= focus["character"] < len(chars)) or (
            isinstance(focus, dict) and isinstance(focus.get("cat"), int) and 0 <= focus["cat"] < len(cats))):
        die("camera \"focus\" is metres, \"target\", {\"character\": i} or {\"cat\": i} (an index into the characters or cats)")
    cam_out = {"lens": cam.get("lens", 30), "fstop": cam.get("fstop", 4.0), **({"focus": focus} if focus is not None else {}),
               "keys": [dict(k, **{"from": [a + o for a, o in zip(anchor, k["from"])],
                                   "to": [a + o for a, o in zip(anchor, k["to"])]}) for k in keys]}

    spill = mz.get("spill", 0.5 * cell)
    dom_lo = [bx0 - spill, by0 - spill, 0.0]
    top = max(top, 2.5 * wh)   # room for splashes over the walls
    dom_hi = [bx1 + spill, by1 + spill, top + 0.05]
    pad = 3
    origin = [dom_lo[0] - pad * dx, dom_lo[1] - pad * dx, -pad * dx]
    shape = [int(math.ceil((dom_hi[i] - dom_lo[i]) / dx)) + 2 * pad + 1 for i in range(3)]
    margin = mz["margin"]
    mesh, workers = mesh_settings(scene.get("mesh"))
    opt = {
        "name": name or scene.get("name", "fluid"), "quality": q, "fps": fps, "frames": frames, "seconds": secs,
        "size": size, "seed": scene.get("seed", 1), "layout": bool(layout), "fetch_full": bool(full),
        "dx": dx, "cfl": SETTINGS["solver"]["cfl"],
        "sound_speed": max(SETTINGS["solver"]["sound_speed_min"], 4 * fastest),
        "liquid": liq, "emitters": emitters, "boxes": boxes, "maze": mz,
        "slab": [[bx0 - margin, by0 - margin, -SLAB_THICK], [bx1 + margin, by1 + margin, 0.0]],
        "grid": {"origin": origin, "shape": shape},
        "keep": [[dom_lo[0], dom_lo[1], -2 * dx], [dom_hi[0], dom_hi[1], dom_hi[2]]],
        "character": ch, "characters": chars, "cats": cats, "props": props, "camera": cam_out, "solids": solids,
        "light": dict({"sun": [210, 38], "strength": 3.0, "sky": 0.4, "exposure": -0.8, "colour": "#fff4e6"},
                      **scene.get("light", {})),
        "ground": dict({"show": True}, **scene.get("ground", {})),
        "render": {"samples": scene.get("samples", Q["samples"]), "percent": Q["percent"],
                   "engine": engine or scene.get("engine", "cycles"), "eevee_samples": Q.get("eevee_samples", 64)},
        "mesh": mesh, "mesh_workers": workers,
    }
    if layout:
        opt["render"] = dict(opt["render"], samples=16, percent=50)
    nsub, dt = substeps(opt)
    cap = capacity(opt) if emitters else 0
    cells = shape[0] * shape[1] * shape[2]
    opt["estimate"] = {"particles_max": cap, "grid_cells": cells, "substeps_per_frame": nsub,
                       "substeps": nsub * frames, "dt_ms": round(dt * 1000, 4),
                       "disk_gb": round(frames * (cap * 6 / 1e9 + 0.03), 1),
                       "gpu_gb": gpu_gb(cap, cells),
                       "minutes_rough": minutes_rough(cap, nsub * frames, frames, mesh["smoothing_length"])}
    return opt, files


def gpu_gb(particles, cells):
    """Graphics memory the simulation needs: per particle position, velocity, affine matrix, volume and a live flag
    (68 bytes), per grid cell momentum, mass and velocity (28 bytes), plus 15% for Warp and the character mesh."""
    return round((particles * 68 + cells * 28) * 1.15 / 1e9, 1)


def minutes_rough(particles, substeps_total, frames, smoothing_length=2.0):
    """Simulation and surfaces on an RTX 3090 with a 13th-gen Core i5; the surfaces are made while the simulation runs,
    so the slower of the two sets the time. Scaled from two measured runs. 2026-11-29: 831,168 particles at most,
    21,000 substeps and 300 frames: 182 s of simulation, 1,027 s of surfaces (smoothing_length 2.0, 2 mesh workers).
    2026-11-30: 2,685,517 particles at most, 48,018 substeps and 318 frames: 1,321 s, and the surfaces done 4,437 s
    after the start (smoothing_length 2.6, 6 workers); this formula says 1,349 s and 4,577 s. Meshing time grew about
    in step with smoothing_length on those two runs, and 6 workers were no faster per particle than 2, so workers are
    not counted. Frames come on top. A guide, not a promise."""
    sim = particles * substeps_total * 182.4 / (831168 * 21000)
    mesh = particles * frames * 1026.7 / (831168 * 300) * smoothing_length / 2.0
    return round(max(sim, mesh) / 60)


MESH_KEYS = ("radius_of_spacing", "smoothing_length", "cube_size", "iso", "smoothing_iters", "min_piece")


def mesh_settings(over):
    """The scene's "mesh" over fluid.json's: (splashsurf settings, how many frames are meshed at once)."""
    mesh = dict(SETTINGS["mesh"])
    if over is None:
        return mesh, 2
    if not isinstance(over, dict):
        die('"mesh" is a set of splashsurf settings, e.g. {"smoothing_length": 2.5, "workers": 4}')
    for k, v in over.items():
        if k == "workers":
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 8:
                die(f'"mesh" "workers" is how many frames are meshed at once, 1 to 8 (got {v!r})')
            continue
        if k not in MESH_KEYS:
            die(f'"mesh" has no "{k}"; it takes {", ".join(MESH_KEYS)} and workers')
        zero_ok = k == "min_piece"   # min_piece 0 keeps every piece
        if (not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
                or not (v >= 0 if zero_ok else v > 0)):
            die(f'"mesh" "{k}" must be a number {"of 0 or more" if zero_ok else "above 0"} (got {v!r})')
        mesh[k] = int(v) if k == "smoothing_iters" else float(v)
    return mesh, over.get("workers", 2)


def refusal(opt, timeout):
    """Why this scene should not be sent (the PC's graphics card cannot hold it, or it would outrun the job's
    timeout), or None. --check prints it; a real run stops on it before anything is sent."""
    e, most = opt["estimate"], SETTINGS["solver"].get("gpu_gb_max", 21)
    c = opt.get("character")
    moves = [k for ch in (opt.get("characters") or ([c] if c else []))
             for k in ((ch or {}).get("motion") or {}).get("keys", [])]
    browser = [why for why, on in (
        ("it has several characters", len(opt.get("characters") or []) > 1),
        ("it has cats", bool(opt.get("cats"))),
        ("a motion moves the arms", any("arms" in k for k in moves)),
        ("it has props", bool(opt.get("props"))),
        ("a solid opens part way", any("open" in s for s in opt.get("solids", [])))) if on]
    if browser:
        return (f"{' and '.join(browser)}, which only a browser renderer plays; the PC job takes one character "
                "without arm keys, solids that stay put and no props")
    if c and "look" in c and not (c.get("file") or c.get("build")):
        return ("the character is a Swishi \"look\", which only a browser renderer builds; for the PC export it as a "
                ".glb from that renderer and give the character a \"file\"")
    if e["gpu_gb"] > most:
        return (f"this scene needs about {e['gpu_gb']:g} GB of graphics memory ({e['particles_max']:,} particles, "
                f"{e['grid_cells'] / 1e6:.0f}M grid cells); the limit is {most:g} GB (fluid.json solver gpu_gb_max). "
                "Use --quality draft, a smaller pool or a lower maze, and check with --check first.")
    if not opt["layout"] and e["minutes_rough"] * 60 > timeout:
        return (f"this scene would take about {e['minutes_rough']} minutes of simulation and surfaces alone, more than "
                f"the {timeout} s timeout; use --quality draft or a smaller pool (or a longer --timeout if you mean it)")
    return None


def summary(opt):
    e = opt["estimate"]
    g = opt["grid"]["shape"]
    return (f"{opt['name']}: {opt['frames']} frames ({opt['seconds']} s at {opt['fps']} fps), {opt['quality']} "
            f"(grid {opt['dx'] * 1000:.1f} mm, {g[0]}x{g[1]}x{g[2]} = {e['grid_cells'] / 1e6:.1f}M cells), "
            f"{opt['liquid']['type']}, up to {e['particles_max']:,} particles, {e['substeps_per_frame']} substeps per "
            f"frame ({e['substeps']:,} in all), {opt['render']['engine']}, "
            f"{opt['render']['samples'] if opt['render']['engine'] == 'cycles' else opt['render']['eevee_samples']} samples at {opt['render']['percent']}% of "
            f"{opt['size'][0]}x{opt['size'][1]}, about {e['gpu_gb']:g} GB on the graphics card")


def main():
    ap = argparse.ArgumentParser(description="Liquid-floods-a-maze video, simulated and rendered on the PC.")
    ap.add_argument("scene")
    ap.add_argument("--out")
    ap.add_argument("--quality", choices=["draft", "normal", "high"])
    ap.add_argument("--engine", choices=["cycles", "eevee"], help="Cycles (path traced, the default) or EEVEE (fast)")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--name")
    ap.add_argument("--layout", action="store_true", help="three stills without liquid, to check the camera")
    ap.add_argument("--full", action="store_true", help="also fetch the full-size MP4")
    ap.add_argument("--check", action="store_true", help="plan only; nothing is sent")
    ap.add_argument("--plan", help="write the planned scene as JSON to this file and stop")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    ap.add_argument("--wait", type=int, default=WAIT_LIMIT)
    a = ap.parse_args()
    guard_memory()
    sp = Path(a.scene).expanduser().resolve()
    scene = json.loads(sp.read_text())
    opt, files = resolve(scene, sp.parent, a.quality, a.seconds, a.layout, a.name, a.full, a.engine)
    print(summary(opt))
    if a.plan:
        out = Path(a.plan).expanduser()
        out.write_text(json.dumps(opt, indent=1))
        for f, dest in files:   # props go beside the plan, where a browser renderer looks for them
            if dest.startswith("props/") and (out.parent / f.name).resolve() != f:
                shutil.copy2(f, out.parent / f.name)
        print(f"plan written to {a.plan}")
        return
    why = refusal(opt, a.timeout)
    if a.check:
        print(json.dumps(opt["estimate"], indent=1))
        if why:
            print(f"fluid: would not be sent: {why}")
        return
    if why:
        die(why)
    if not a.out:
        ap.error("--out DIR is needed (or --check)")
    from pcsubmit import load_imagegen, submit
    import power
    ig = load_imagegen()
    if ig.load_pcjob().POSIX:
        die("Windows PC only for now")
    out = Path(a.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as td:
        of = Path(td) / "options.json"
        of.write_text(json.dumps(opt, indent=1))
        send = [(PC / f, f) for f in PC_FILES] + [(HERE / "fluid.json", "fluid.json"), (of, "options.json")] + files
        ps1 = PS1.replace("__POWER_START__", power.PS_START.strip()).replace("__POWER_STOP__", power.PS_STOP.strip())
        submit(ig, send, ps1, out, a.timeout, a.wait, name="fluid", label="fluid",
               on_fail=lambda o: f"fluid: the PC job failed; see {o / 'log.txt'} and the blender_*.log files in {o}")
    rf = out / "result.json"
    if not rf.exists():
        die(f"no result.json in {out}; see the logs there")
    r = json.loads(rf.read_text())
    t = r["timings"]
    print("fluid: " + ", ".join(f"{k[:-2]} {v} s" for k, v in t.items()))
    pw = power.summarize(out, r.get("clock"))
    (out / "power.json").write_text(json.dumps(pw, indent=1))
    if "gpu" in pw:
        print(f"fluid: graphics card {pw['gpu']['wh']} Wh (average {pw['gpu']['avg_w']} W, peak {pw['gpu']['peak_w']} W)"
              + (f", processor about {pw['cpu_estimate']['wh']} Wh (estimated from its load)" if "cpu_estimate" in pw else "")
              + f"; by step in {out / 'power.json'}")
    if "video" in r:
        print(f"fluid: {r['video']['media']} on the PC ({r['video']['bytes'] / 1e6:.0f} MB); "
              f"preview {out / 'preview.mp4'}, sheet {out / 'sheet.jpg'}")
    else:
        print(f"fluid: layout stills in {out}: {', '.join(r.get('layout', []))}")


if __name__ == "__main__":
    main()
