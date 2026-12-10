"""fluid_run - one fluid video, start to finish, on the PC (video/fluid.py sends it; job.ps1 runs it in the fluid venv).

Reads options.json in the job folder (the scene, already resolved by fluid.py) and runs, timing each step:
  1. the character's own build script, when the scene has one (Blender; saves the result for step 2)
  2. the set, the character and its collision mesh (Blender, fluid_blender.py stage "scene")
  3. the liquid: MLS-MPM on the graphics card (fluid_sim.simulate), then its surface per frame (fluid_sim.mesh_all)
  4. the frames: Cycles on the graphics card, denoised (fluid_blender.py stage "render")
  5. the video: an H.264 MP4 at full size, put in the PC's media store (RENDER_MEDIA, else RENDER_ROOT/media, named like `pcjob put`),
     plus a small preview MP4, a 5x2 frame sheet and a poster for the small computer.
With "layout": true it stops after step 2 and renders three stills without liquid (a camera check, about a minute).

Everything heavy stays on the PC: particle and mesh files live in the job's work folder (removed with the job), and
only RENDER_OUT comes back: preview.mp4, sheet.jpg, poster.jpg, result.json, timings.json and the logs.
Runs on a Mac or Linux box too when BLENDER and FFMPEG point at the programs (that is how it is tested).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.getcwd()
OUT = os.environ.get("RENDER_OUT", os.path.join(JOB, "out"))
ROOT = os.environ.get("RENDER_ROOT", JOB)
WORK = os.path.join(JOB, "fluid-work")
BLENDER = os.environ.get("BLENDER", "")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
T0 = time.time()
TIMES = {}
CLOCK = {}   # step -> [start, end], Unix seconds: video/power.py splits the job's energy by step with them


def log(msg):
    print(f"fluid: {msg}", flush=True)


def step(name, fn, *a, **k):
    t = time.time()
    r = fn(*a, **k)
    TIMES[name] = round(time.time() - t, 1)
    CLOCK[name[:-2] if name.endswith("_s") else name] = [round(t, 2), round(time.time(), 2)]
    log(f"{name} took {TIMES[name]} s")
    return r


def blender(stage, logname, extra_env=None, pre=None, args=()):
    """Runs Blender in the background with fluid_blender.py; keeps the whole log, shows the FLUID lines."""
    if not BLENDER:
        sys.exit("fluid: Blender is not installed on this PC")
    env = dict(os.environ, FLUID_STAGE=stage, FLUID_WORK=WORK, FLUID_OPT=os.path.join(JOB, "options.json"))
    env.update(extra_env or {})
    cmd = [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1"]
    for p in pre or []:
        cmd += ["-P", p]
    cmd += ["-P", os.path.join(HERE, "fluid_blender.py"), "--", *args]
    with open(os.path.join(OUT, logname), "w", encoding="utf-8", errors="replace") as lf:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=WORK,
                             text=True, encoding="utf-8", errors="replace")
        for line in p.stdout:
            lf.write(line)
            if line.startswith("FLUID ") or "Error" in line or "Traceback" in line:
                print(line.rstrip(), flush=True)
        rc = p.wait()
    if rc:
        sys.exit(f"fluid: Blender stage {stage} failed (exit {rc}); see {logname}")


def ffmpeg(*args):
    r = subprocess.run([FFMPEG, "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"fluid: ffmpeg failed: {r.stderr.strip()[-800:]}")


def encoder():
    r = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True)
    if "h264_nvenc" in r.stdout:
        return ["-c:v", "h264_nvenc", "-preset", "p7", "-rc", "vbr", "-cq", "17", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "slow", "-crf", "16"]


def media_name(path, name):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    stem = "".join(c if c.isalnum() or c in "-_" else "-" for c in name)[:40]
    return f"{h.hexdigest()[:12]}-{stem}.mp4"


def finish_video(opt):
    fps, F = opt["fps"], opt["frames"]
    frames = os.path.join(WORK, "render", "f_%04d.png")
    final = os.path.join(WORK, "final.mp4")
    ffmpeg("-framerate", str(fps), "-i", frames, *encoder(), "-pix_fmt", "yuv420p", "-movflags", "+faststart", final)
    w, h = opt["size"]
    pw, ph = (w // 2) // 2 * 2, (h // 2) // 2 * 2
    ffmpeg("-i", final, "-vf", f"scale={pw}:{ph}", "-c:v", "libx264", "-preset", "medium", "-crf", "26",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", os.path.join(OUT, "preview.mp4"))
    stepn = max(1, F // 10)
    ffmpeg("-i", final, "-vf", f"select='not(mod(n\\,{stepn}))',scale={w // 4}:{h // 4},tile=5x2",
           "-frames:v", "1", "-q:v", "3", os.path.join(OUT, "sheet.jpg"))
    ffmpeg("-ss", f"{0.4 * F / fps:.3f}", "-i", final, "-frames:v", "1", "-vf", f"scale={pw}:{ph}", "-q:v", "3",
           os.path.join(OUT, "poster.jpg"))
    name = media_name(final, opt["name"])
    media = os.environ.get("RENDER_MEDIA") or os.path.join(ROOT, "media")   # the runner's where.json may move it
    os.makedirs(media, exist_ok=True)
    shutil.copyfile(final, os.path.join(media, name + ".part"))
    os.replace(os.path.join(media, name + ".part"), os.path.join(media, name))
    if opt.get("fetch_full"):
        shutil.copyfile(final, os.path.join(OUT, f"{opt['name']}.mp4"))
    return {"media": f"media:{name}", "bytes": os.path.getsize(final)}


def layout(opt):
    F = opt["frames"]
    frames = sorted({0, F // 2, F - 1})
    blender("render", "blender_layout.log", {"FLUID_FRAMES": ",".join(map(str, frames)), "FLUID_NO_LIQUID": "1"})
    w, h = opt["size"]
    for f in frames:
        ffmpeg("-i", os.path.join(WORK, "render", f"f_{f:04d}.png"), "-vf", f"scale={w // 2}:{h // 2}", "-q:v", "3",
               os.path.join(OUT, f"layout_{f:04d}.jpg"))
    return [f"layout_{f:04d}.jpg" for f in frames]


def disk_check(opt):
    free = shutil.disk_usage(JOB).free / 1e9
    need = 2 if opt.get("layout") else opt["estimate"]["disk_gb"] + 5   # a layout is three stills: no particles
    if free < need:
        sys.exit(f"fluid: only {free:.0f} GB free on the PC's work drive; this clip needs about {need:.0f} GB "
                 "while it runs (it is all freed when the job is removed)")
    return round(free, 1)


def main():
    opt = json.load(open(os.path.join(JOB, "options.json")))
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(os.path.join(WORK, "frames"), exist_ok=True)
    os.environ.setdefault("WARP_CACHE_PATH", os.path.join(ROOT, "tmp", "warp-cache"))
    result = {"name": opt["name"], "quality": opt["quality"], "frames": opt["frames"], "fps": opt["fps"],
              "size": opt["size"], "free_gb_at_start": disk_check(opt)}
    ch = opt.get("character")
    if ch and ch.get("build"):
        b = ch["build"]
        saved = os.path.join(WORK, "character_built.blend")
        step("character_build_s", blender, "save_char", "blender_character.log", {"FLUID_SAVE": saved},
             pre=[os.path.join(JOB, "character", b["script"])], args=b.get("args", []))
        ch["path"] = saved
    elif ch:
        ch["path"] = os.path.join(JOB, "character", ch["file"])
    json.dump(opt, open(os.path.join(JOB, "options.json"), "w"), indent=1)
    step("scene_s", blender, "scene", "blender_scene.log")
    result["scene"] = json.load(open(os.path.join(WORK, "scene_info.json")))
    if opt.get("layout"):
        result["layout"] = step("layout_s", layout, opt)
    else:
        import numpy as np
        sys.path.insert(0, HERE)
        import fluid_sim
        col = None
        cpath = os.path.join(WORK, "colliders.npz")
        if os.path.exists(cpath):
            col = dict(np.load(cpath))
        frames = os.path.join(WORK, "frames")
        mesher = fluid_sim.Mesher(opt, frames, opt.get("mesh_workers", 2))
        result["sim"] = step("sim_s", fluid_sim.simulate, opt, col, frames, log, on_frame=mesher.submit)
        result["mesh"] = step("mesh_wait_s", mesher.finish, log)
        step("render_s", blender, "render", "blender_render.log")
        result["render"] = json.load(open(os.path.join(WORK, "render_info.json")))
        result["video"] = step("encode_s", finish_video, opt)
    TIMES["total_s"] = round(time.time() - T0, 1)
    result["timings"] = TIMES
    result["clock"] = CLOCK
    json.dump(result, open(os.path.join(OUT, "result.json"), "w"), indent=1)
    log(f"done in {TIMES['total_s']} s" + (f"; video {result['video']['media']}" if "video" in result else ""))


if __name__ == "__main__":
    main()
