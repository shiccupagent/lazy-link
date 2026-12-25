"""Runs on the PC (ComfyUI's own venv python) as part of an imagegen job.

Starts our own ComfyUI headless on 127.0.0.1 only (its own port, no custom nodes, its own
user/temp folders), queues every ask in asks.json
for every model in want.json, saves <ask>__<model>.png and timings.json to $RENDER_OUT, then
stops ComfyUI. The graphs follow ComfyUI's own templates; settings are data in models.json.

Warm ComfyUI (Windows runner): when the job sent warm.json, the runner starts ComfyUI itself, or hands over the one
the last job used, and keeps it up after this job (env LAZY_WARM = started | reused, LAZY_WARM_PID, LAZY_WARM_LOG).
This script then never starts or stops ComfyUI; it leaves the last model loaded (SCRATCH/loaded.json says which), so
a next job on the same model skips the load too. If the warm one dies before it answers, it starts its own as before.

want.json can also be {"recipe": KEY}: each ask then fills a converted template (recipes/<template>.api.json,
inputs named in models.json "recipes") and every file it saves (audio, 3D model, image) comes back as
<ask>__<KEY>.<ext>. {"convert": [template, ...]} turns ComfyUI templates into those .api.json files.
"""
import json, mimetypes, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request, uuid
from pathlib import Path

M = json.load(open("models.json", encoding="utf-8"))
ASKS = json.load(open("asks.json", encoding="utf-8"))
WANT = json.load(open("want.json", encoding="utf-8"))
OUT = Path(os.environ["RENDER_OUT"])
BASE = Path(os.environ["RENDER_ROOT"])
ROOT = BASE / M["comfy"]["dir"]
WINDOWS = os.name == "nt"
PYTHON = BASE / M["comfy"]["venv"] / ("Scripts/python.exe" if WINDOWS else "bin/python")
PORT = M["comfy"]["port"]
URL = f"http://127.0.0.1:{PORT}"
SCRATCH = BASE / "tmp" / "comfy"
LOADED = SCRATCH / "loaded.json"   # warm ComfyUI only: which model the last job left loaded
WARM = os.environ.get("LAZY_WARM") if os.environ.get("LAZY_WARM_URL") == URL else None
JOB = "job-" + uuid.uuid4().hex[:8]   # this job's own folder under ComfyUI's output: no two jobs ever share a file name
PROMPTS = iter(range(1, 1 << 30))     # and each prompt its own folder inside it (see own_prefixes)



def snap_alpha(alpha):
    """models.json cutout "snap": [lo, hi]: alpha at or under lo becomes 0, at or over hi 255. A matting model leaves solid
    things at 250-254 (a faint ghost of the background shows through in a game) and a light haze around them."""
    import numpy as np
    lo, hi = M["cutout"].get("snap", (0, 255))
    a = np.asarray(alpha).copy()
    a[a <= lo] = 0
    a[a >= hi] = 255
    return a


def snap_png(path):
    from PIL import Image
    im = Image.open(path).convert("RGBA")
    im.putalpha(Image.fromarray(snap_alpha(im.getchannel("A"))))
    im.save(path)


def cutout_cover(path):
    """Share of the picture a cutout keeps (alpha > 0), 0..1."""
    import numpy as np
    from PIL import Image
    return float((np.asarray(Image.open(path).getchannel("A")) > 0).mean())


def cutout_verdict(first, retry, min_cover):
    """What to do with a cutout. first/retry: cover of each try (retry None = no second try was possible).
    The matting model now and then returns an empty mask for a plain object on a plain background
    (2026-11-13: 8 of 330 icons, dark blocks most). An empty cutout must never ship as a finished take."""
    if first >= min_cover:
        return "ok"
    if retry is not None and retry >= min_cover:
        return "retried"
    return "failed"


def retry_cutout(picture, dst, model_file, prefix):
    """Second try for an empty cutout: the fallback BiRefNet on the finished picture -> dst (snapped)."""
    g = {"img": {"class_type": "LoadImage", "inputs": {"image": upload(picture)}},
         "bgm": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": model_file}},
         "fg": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["img", 0]}},
         "bgmask": {"class_type": "InvertMask", "inputs": {"mask": ["fg", 0]}},
         "rgba": {"class_type": "JoinImageWithAlpha", "inputs": {"image": ["img", 0], "alpha": ["bgmask", 0]}},
         "save": {"class_type": "SaveImage", "inputs": {"images": ["rgba", 0], "filename_prefix": prefix + "-recut"}}}
    _, imgs = run_one(g)
    img = imgs[0]
    shutil.move(str(SCRATCH / "out" / img.get("subfolder", "") / img["filename"]), dst)
    snap_png(dst)


def check_cutout(picture, cut, files, prefix):
    """Cover check after the snap; one retry with the fallback model; a failed cutout file is removed (the raw picture
    stays) so no blank ships. Returns the row's "cutout" field: {"status": ok|retried|failed, "cover": ...}."""
    c = M["cutout"]
    min_cover = c.get("min_cover", 0.02)
    first = cutout_cover(cut)
    if first >= min_cover:
        return {"status": "ok", "cover": round(first, 4)}
    retry = None
    if files.get("cutout_fallback"):
        tmp = cut.with_name(cut.stem + "-retry.png")
        retry_cutout(picture, tmp, files["cutout_fallback"], prefix)
        retry = cutout_cover(tmp)
        if retry > first:
            shutil.move(str(tmp), cut)
        else:
            tmp.unlink()
    verdict = cutout_verdict(first, retry, min_cover)
    out = {"status": verdict, "cover": round(max(first, retry or 0), 4), "first_cover": round(first, 4)}
    if verdict == "failed":
        cut.unlink()
        print(f"batch: CUTOUT FAILED {cut.name}: the mask keeps {out['cover']:.2%} of the picture "
              f"(under {min_cover:.0%}{', after a retry with ' + c['fallback'] if retry is not None else ''}); "
              f"no cutout file, {picture.name} kept", file=sys.stderr, flush=True)
    return out

def api(path, body=None, timeout=30):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def vram_used_mb():
    try:
        d = api("/system_stats")["devices"][0]
        return round((d["vram_total"] - d["vram_free"]) / 2**20)
    except Exception:
        return None


def resolve(kind, name):
    """ComfyUI lists files by path inside its model folders (e.g. FLUX1\\ae.safetensors)."""
    node = {"unet": ("UNETLoader", "unet_name"), "clip": ("CLIPLoader", "clip_name"), "vae": ("VAELoader", "vae_name"),
            "lora": ("LoraLoaderModelOnly", "lora_name"),
            "cutout": ("LoadBackgroundRemovalModel", "bg_removal_name")}[kind]
    spec = api(f"/object_info/{node[0]}")[node[0]]["input"]["required"][node[1]]
    choices = spec[1]["options"] if spec[0] == "COMBO" else spec[0]  # newer nodes: ["COMBO", {"options": [...]}]
    hits = [c for c in choices if c.replace("\\", "/").split("/")[-1] == name]
    if not hits:
        lib = BASE / M["library"]
        if any(lib.glob(f"*/{name}")):   # downloaded, but this ComfyUI does not search our library (one set up before Lazy Link)
            sys.exit(f"batch: {name} is in {lib} but ComfyUI does not look there (its extra_model_paths.yaml); "
                     "any imagegen.py fetch adds the folder, then the next job sees it")
        sys.exit(f"batch: {name} not found by ComfyUI ({node[0]}); run: imagegen.py fetch --models ...")
    return hits[0]


def ref_size(path):
    """A reference picture's size rounded to the 16 px the FLUX latents want."""
    from PIL import Image
    w, h = Image.open(path).size
    return max(16, round(w / 16) * 16), max(16, round(h / 16) * 16)


def graph(m, files, ask, prefix):
    if ask.get("refs") and not (ask.get("w") or ask.get("h")):   # a new picture of a reference: its size by default
        ask["w"], ask["h"] = ref_size(ask["refs"][0])
    w, h, seed = ask.get("w", 1024), ask.get("h", 1024), ask.get("seed", 1)
    g = {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": files["unet"], "weight_dtype": "default"}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": files["clip"], "type": m["clip_type"], "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": files["vae"]}},
        "pos": {"class_type": "CLIPTextEncode", "inputs": {"text": ask["prompt"], "clip": ["clip", 0]}},
        "neg": {"class_type": "CLIPTextEncode", "inputs": {"text": ask.get("negative", ""), "clip": ["clip", 0]}}
        if m.get("negative") == "empty" else  # real guidance (cfg > 1) wants an encoded negative
        {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos", 0]}},
        "latent": {"class_type": m["latent"], "inputs": {"width": w, "height": h, "batch_size": 1}},
        "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": prefix}},
    }
    if ask.get("init"):  # repaint a picture: start from it (VAE-encoded) and, with a mask, only where the mask is white
        g["init"] = {"class_type": "LoadImage", "inputs": {"image": upload(ask["init"])}}
        g["latent"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["init", 0], "vae": ["vae", 0]}}
        if ask.get("mask"):
            g["mask"] = {"class_type": "LoadImageMask", "inputs": {"image": upload(ask["mask"]), "channel": "red"}}
            g["noisemask"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["init_latent", 0], "mask": ["mask", 0]}}
            g["init_latent"], g["latent"] = g["latent"], g["noisemask"]
            # outside the mask the saved picture keeps the original pixels exactly (the VAE round trip would soften them)
            g["keep"] = {"class_type": "ImageCompositeMasked", "inputs": {"destination": ["init", 0], "source": ["decode", 0],
                                                                        "x": 0, "y": 0, "resize_source": False, "mask": ["mask", 0]}}
            g["save"]["inputs"]["images"] = ["keep", 0]
    if ask.get("cutout"):  # + a transparent copy: BiRefNet foreground mask -> alpha
        g["bgm"] = {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": files["cutout"]}}
        g["fg"] = {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["decode", 0]}}
        g["bgmask"] = {"class_type": "InvertMask", "inputs": {"mask": ["fg", 0]}}  # JoinImageWithAlpha wants 1 = clear
        g["rgba"] = {"class_type": "JoinImageWithAlpha", "inputs": {"image": ["decode", 0], "alpha": ["bgmask", 0]}}
        g["save_cut"] = {"class_type": "SaveImage", "inputs": {"images": ["rgba", 0], "filename_prefix": prefix + "-cutout"}}
    pos, neg = ["pos", 0], ["neg", 0]
    for i, r in enumerate(ask.get("refs") or []):
        # reference pictures, as in ComfyUI's image_flux3_klein_distilled_image_edit / image_flux2_klein_image_edit
        # templates: each one VAE-encoded (at its own size) and added to BOTH the positive and the negative
        if m.get("latent") != "EmptyFlux2LatentImage":
            sys.exit(f"batch: \"refs\" needs a FLUX Klein model (klein3, klein); {m['label']} has no reference input")
        g[f"ref{i}"] = {"class_type": "LoadImage", "inputs": {"image": upload(r)}}
        g[f"ref{i}_lat"] = {"class_type": "VAEEncode", "inputs": {"pixels": [f"ref{i}", 0], "vae": ["vae", 0]}}
        g[f"ref{i}_pos"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos, "latent": [f"ref{i}_lat", 0]}}
        g[f"ref{i}_neg"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg, "latent": [f"ref{i}_lat", 0]}}
        pos, neg = [f"ref{i}_pos", 0], [f"ref{i}_neg", 0]
    model = ["unet", 0]
    if m.get("lora"):  # e.g. a few-step distillation LoRA on the model ("lora_strength", default 1)
        g["lora"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": model, "lora_name": files["lora"], "strength_model": m.get("lora_strength", 1)}}
        model = ["lora", 0]
    if m.get("shift"):
        g["shift"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": m["shift"]}}
        model = ["shift", 0]
    if m.get("skip_layers"):  # MOSS-Image: skip a layer on the negative branch (its template's SkipLayerGuidanceDiTSimple)
        sl = m["skip_layers"]
        g["slg"] = {"class_type": "SkipLayerGuidanceDiTSimple", "inputs": {
            "model": model, "double_layers": sl.get("double", ""), "single_layers": sl.get("single", ""),
            "start_percent": sl.get("start", 0), "end_percent": sl.get("end", 1)}}
        model = ["slg", 0]
    if m["graph"] == "ksampler":
        g["sample"] = {"class_type": "KSampler", "inputs": {
            "model": model, "positive": pos, "negative": neg, "latent_image": ["latent", 0],
            "seed": seed, "steps": m["steps"], "cfg": m["cfg"], "sampler_name": m["sampler"],
            "scheduler": m["scheduler"], "denoise": ask.get("denoise", 1)}}
    else:  # flux2: custom sampler with the Flux2 schedule, as in image_flux2_klein_text_to_image
        g["noise"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}}
        g["sampler"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": m["sampler"]}}
        g["sigmas"] = {"class_type": "Flux2Scheduler", "inputs": {"steps": m["steps"], "width": w, "height": h}}
        g["guider"] = {"class_type": "CFGGuider", "inputs": {"model": model, "positive": pos, "negative": neg, "cfg": m["cfg"]}}
        g["sample"] = {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["noise", 0], "guider": ["guider", 0], "sampler": ["sampler", 0],
            "sigmas": ["sigmas", 0], "latent_image": ["latent", 0]}}
    return g


def sub_parts(f):
    """A saved file's subfolder below this prompt's own folder, as parts (ComfyUI on Windows reports a\\b)."""
    parts = [x for x in re.split(r"[\\/]", f.get("subfolder", "")) if x]
    return parts[1:] if parts[:1] and parts[0].startswith(JOB + "-") else parts


def own_prefixes(g):
    """Every SaveImage/SaveAudio/... in the graph saves under a folder of its own: JOB-<n>/ per prompt. Two prompts
    that are otherwise the same graph then still differ, so ComfyUI saves a new file instead of handing back the
    first one's cached output (which batch.py had already moved away: FileNotFoundError, 2026-11-14), and a file
    left by an earlier, killed job can never be taken for this one's."""
    n = next(PROMPTS)
    for node in g.values():
        fp = node.get("inputs", {}).get("filename_prefix")
        if isinstance(fp, str) and not fp.startswith(JOB + "-"):
            node["inputs"]["filename_prefix"] = f"{JOB}-{n}/{fp}"
    return g


def clear_leftovers():
    """Before this job's first prompt: stop anything still queued in ComfyUI and empty its output folder. The runner
    restarts the warm server after a job that did not finish, but the files a killed job saved stay in the output
    folder (2026-11-14: 6 found). Only one job uses ComfyUI at a time, so anything there now is an orphan."""
    q = api("/queue")
    left = len(q.get("queue_running", [])) + len(q.get("queue_pending", []))
    if left:
        api("/queue", {"clear": True})
        api("/interrupt", {})
        t0 = time.time()
        while api("/queue").get("queue_running"):
            if time.time() - t0 > 180:
                sys.exit("batch: ComfyUI kept running an earlier job's prompt 3 min after an interrupt; giving up")
            time.sleep(1)
        print(f"batch: stopped {left} prompt(s) an earlier job left in ComfyUI", flush=True)
    out = SCRATCH / "out"
    stale = [p for p in out.iterdir()] if out.exists() else []
    for p in stale:
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    if stale:
        print(f"batch: removed {len(stale)} leftover output(s) from an earlier job", flush=True)


ASK_LIMIT_S = int(os.environ.get("LAZY_ASK_S", "1800"))   # longer on a rented slower card (linux/colab_job.py)


def run_one(g):
    own_prefixes(g)
    t0 = time.time()
    try:
        pid = api("/prompt", {"prompt": g, "client_id": "imagegen"})["prompt_id"]
    except urllib.error.HTTPError as e:
        sys.exit(f"batch: ComfyUI refused the graph: {e.read().decode()[:2000]}")
    while True:
        h = api(f"/history/{pid}")
        if pid in h:
            st = h[pid].get("status", {})
            if st.get("status_str") == "error":
                msgs = [m for m in st.get("messages", []) if m[0] == "execution_error"]
                sys.exit(f"batch: ComfyUI error: {json.dumps(msgs)[:2000]}")
            files = [f for o in h[pid]["outputs"].values() for v in o.values() if isinstance(v, list)
                     for f in v if isinstance(f, dict) and "filename" in f and f.get("type") == "output"]
            return time.time() - t0, files
        if time.time() - t0 > ASK_LIMIT_S:
            sys.exit(f"batch: one ask took over {ASK_LIMIT_S / 60:.0f} min; giving up")
        time.sleep(0.25)


def upload(path):
    """Put a local input image into ComfyUI's input folder; returns the name LoadImage wants."""
    b = uuid.uuid4().hex
    data = Path(path).read_bytes()
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{Path(path).name}\"\r\n"
            f"Content-Type: {mimetypes.guess_type(path)[0] or 'image/png'}\r\n\r\n").encode() + data + \
           f"\r\n--{b}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(URL + "/upload/image", data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["name"]


SECTIONS = ["Instrumental", "Chorus", "Instrumental", "Solo", "Bridge", "Chorus"]


def music_ask(params):
    """A recipe with "fit": "music" (MiniMax Music 3 ends songs when it likes: 11-22 s for a 40 s ask in the
    2026-11-10 bake-off). Ask for more than needed so fit_music.py can cut an exact, loop-ready length: section tags
    sized to the length (about 9 s each) and a length line in the caption took 6 of 6 test asks to 25-75 s for
    20-60 s asks, where "[Instrumental]" alone made 16 s. Returns (seconds, bpm, beats per bar) for the fit."""
    import re
    target = float(params["seconds"])
    plan = min(330.0, target * 1.25 + 6)
    params["seconds"] = round(min(360.0, target * 1.5 + 10), 2)   # max_duration: the model may stop before it
    n = max(3, min(36, round(plan / 9) + 1))
    tags = ["Intro"] + [SECTIONS[i % len(SECTIONS)] for i in range(n - 2)] + ["Outro"]
    if params.get("lyrics", "[Instrumental]").strip() in ("", "[Instrumental]"):
        params["lyrics"] = "\n".join(f"[{t}]" for t in tags)
    key = "prompt" if "prompt" in params else "caption"
    cap = params.get(key, "")
    params[key] = (cap.rstrip() + f" Instrumental piece about {round(plan)} seconds long: "
                   + ", then ".join(t.lower() for t in tags) + ", each section a full phrase.")
    bpm = re.search(r"(\d{2,3}(?:\.\d+)?)\s*BPM", cap, re.I)
    meter = re.search(r"\b([2-7])/[48]\b", cap)
    return target, float(bpm.group(1)) if bpm else None, int(meter.group(1)) if meter else 4


def run_recipe(key, timings):
    r = M["recipes"][key]
    base = json.load(open(Path("recipes") / f"{r['template']}.api.json", encoding="utf-8"))
    for i, ask in enumerate(ASKS):
        g = json.loads(json.dumps(base))
        params = dict(ask.get("params", {}))
        fit = music_ask(params) if r.get("fit") == "music" and "seconds" in params else None
        for name, value in {**r.get("fixed", {}), **params}.items():
            node, inp = r["params"][name] if name in r["params"] else name.split(".", 1)
            g[node]["inputs"][inp] = value
        if "image" in ask and "start_image" in r:   # video: the picture becomes the first frame (the template leaves it unwired)
            node, inp = r["start_image"]
            g["start"] = {"class_type": "LoadImage", "inputs": {"image": upload(Path("inputs") / ask["image"])}}
            g[node]["inputs"][inp] = ["start", 0]
        elif "image" in ask:
            node, inp = r["image"]
            g[node]["inputs"][inp] = upload(Path("inputs") / ask["image"])
        if ask.get("cutout") is True and "frames" in r:   # video: BiRefNet on every frame -> RGBA frames, made into a .webm below
            g["bgm"] = {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": resolve("cutout", M["cutout"]["model"])}}
            g["fg"] = {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": r["frames"]}}
            g["bgmask"] = {"class_type": "InvertMask", "inputs": {"mask": ["fg", 0]}}
            g["rgba"] = {"class_type": "JoinImageWithAlpha", "inputs": {"image": r["frames"], "alpha": ["bgmask", 0]}}
            g["save_cut"] = {"class_type": "SaveImage", "inputs": {"images": ["rgba", 0], "filename_prefix": "cutframes/f"}}
        secs, files = run_one(g)
        if "frames" in r:   # a video recipe: loop and cutout are done here, after ComfyUI
            cut = sorted((f for f in files if sub_parts(f)[:1] == ["cutframes"]), key=lambda f: f["filename"])
            files = [f for f in files if f not in cut]
            t1 = time.time()
            finish_video(ask, key, [SCRATCH / "out" / f.get("subfolder", "") / f["filename"] for f in files],
                         [SCRATCH / "out" / f.get("subfolder", "") / f["filename"] for f in cut])
            secs += time.time() - t1
            files = []
        for n, f in enumerate(sorted(files, key=lambda f: f["filename"])):
            ext = Path(f["filename"]).suffix
            dest = OUT / f"{ask['name']}__{key}{'' if n == 0 else '-' + str(n)}{ext}"
            shutil.move(str(SCRATCH / "out" / f.get("subfolder", "") / f["filename"]), dest)
        report = None
        if fit and files:   # exact length, loop-ready: OUT/<name>__<key>.mp3 (the model's own take: -raw, with "keep_raw")
            import fit_music
            t1 = time.time()
            src = OUT / f"{ask['name']}__{key}{Path(sorted(files, key=lambda f: f['filename'])[0]['filename']).suffix}"
            raw = src.with_name(src.stem + "-raw" + src.suffix)
            src.replace(raw)
            out, report = fit_music.fit(fit_music.load(raw), fit[0], fit[1], fit[2])
            report["check"] = fit_music.seam_check(out, fit[1])
            fit_music.save(out, OUT / f"{ask['name']}__{key}.mp3")
            if not ask.get("keep_raw"):
                raw.unlink()
            secs += time.time() - t1
        row = {"model": key, "ask": ask["name"], "seconds": round(secs, 2), "cold": i == 0,
               "files": len(files) or len(list(OUT.glob(f"{ask['name']}__{key}*"))), "vram_mb": vram_used_mb()}
        if report:
            row["fit"] = report
        timings["runs"].append(row)
        print(json.dumps(row), flush=True)


def finish_video(ask, key, saved, cut):
    """The clip ComfyUI saved -> OUT/<name>__<key>.mp4; with "cutout", also <name>__<key>-cutout.webm (VP9 with
    alpha, plays in Chrome/Android/Firefox) and, with "frames": true, the RGBA frames as <name>__<key>-cutout/NNN.png.
    "cutout": true = BiRefNet (solid things; it drops motion-blurred ones), "black" = a brightness key for glows,
    sparks and things falling on black (dark = clear, the colour un-darkened so it looks the same over anything).
    "loop": S crossfades the last S seconds into the first S, so the clip repeats with no jump (it gets S shorter)."""
    import av, numpy as np
    from PIL import Image
    src = next(p for p in saved if p.suffix.lower() in (".mp4", ".webm", ".mov"))
    with av.open(str(src)) as c:
        s = c.streams.video[0]
        fps = s.average_rate or 24
        rgb = [f.to_ndarray(format="rgb24") for f in c.decode(s)]
    alpha = None
    if cut:
        if len(cut) != len(rgb):
            sys.exit(f"batch: {ask['name']}: {len(cut)} cutout frames for {len(rgb)} video frames")
        alpha = [snap_alpha(np.asarray(Image.open(p))[..., 3]) for p in cut]
    elif ask.get("cutout") == "black":
        lo, hi = 10.0, 110.0   # max channel: below lo clear, above hi solid
        alpha = [(np.clip((f.max(axis=2).astype(np.float32) - lo) / (hi - lo), 0, 1) * 255).round().astype(np.uint8) for f in rgb]
    k = int(round(float(ask.get("loop", 0)) * float(fps)))
    if k:
        if k * 2 >= len(rgb):
            sys.exit(f"batch: {ask['name']}: loop {ask['loop']} s is too long for a {len(rgb) / float(fps):.1f} s clip")
        def fold(fr):   # frame i of the first k = the clip's tail fading into its head (equal weights sum to 1)
            n = len(fr)
            head = [(fr[n - k + i].astype(np.float32) * (1 - (i + 1) / (k + 1)) +
                     fr[i].astype(np.float32) * ((i + 1) / (k + 1))).round().astype(np.uint8) for i in range(k)]
            return head + fr[k:n - k]
        rgb = fold(rgb)
        alpha = fold(alpha) if alpha else None
    name = f"{ask['name']}__{key}"
    h, w = rgb[0].shape[:2]

    def write(path, codec, fmt, frames, opts, container=None):
        with av.open(str(path), "w", options=container or {}) as o:
            st = o.add_stream(codec, rate=fps)
            st.width, st.height, st.pix_fmt, st.options = w, h, fmt, opts
            for fr in frames:
                for p in st.encode(av.VideoFrame.from_ndarray(fr, format="rgba" if fr.shape[2] == 4 else "rgb24")):
                    o.mux(p)
            for p in st.encode():
                o.mux(p)

    write(OUT / f"{name}.mp4", "libx264", "yuv420p", rgb, {"crf": "16", "preset": "slow"}, {"movflags": "+faststart"})
    if alpha:
        if ask.get("cutout") == "black":   # the frame was the colour times alpha over black: divide it back out
            rgb = [np.clip(c.astype(np.float32) * 255 / np.maximum(a, 1)[..., None], 0, 255).astype(np.uint8)
                   for c, a in zip(rgb, alpha)]
        rgba = [np.dstack([c, a]) for c, a in zip(rgb, alpha)]
        write(OUT / f"{name}-cutout.webm", "libvpx-vp9", "yuva420p", rgba, {"crf": "24", "b": "0", "row-mt": "1", "auto-alt-ref": "0"})
        if ask.get("frames"):
            d = OUT / f"{name}-cutout"
            d.mkdir(exist_ok=True)
            for i, f in enumerate(rgba):
                Image.fromarray(f).save(d / f"{i:03d}.png", optimize=False)
    for p in [*saved, *cut]:
        p.unlink(missing_ok=True)


def site_packages():
    venv = PYTHON.parent.parent
    if WINDOWS:
        return venv / "Lib" / "site-packages"
    return next(venv.glob("lib/python*/site-packages"))


def convert(names):
    site = site_packages()
    dirs = [site / "comfyui_workflow_templates_json" / "templates", ROOT / "blueprints"]
    paths = []
    for n in names:
        hit = next((d / f"{n}.json" for d in dirs if (d / f"{n}.json").exists()), None)
        if hit is None:
            sys.exit(f"batch: no template {n}")
        paths.append(str(hit))
    if WINDOWS:
        node = os.environ.get("NODE", r"C:\Program Files\nodejs\node.exe")
    else:
        node = os.environ.get("NODE") or shutil.which("node") or "node"
    env = dict(os.environ)
    if not WINDOWS and not env.get("CHROME"):   # to_api.mjs drives Chrome; find a Linux one
        chrome = next((shutil.which(c) for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if shutil.which(c)), None)
        if chrome is None:
            sys.exit("batch: convert needs Google Chrome or Chromium on this PC (install one, or set CHROME)")
        env["CHROME"] = chrome
    r = subprocess.run([node, "to_api.mjs", URL, str(OUT), *paths], capture_output=True, text=True, timeout=600, env=env)
    print(r.stdout, r.stderr)
    if r.returncode:
        sys.exit("batch: template conversion failed")


def server_args():
    return [a.replace("{port}", str(PORT)).replace("{scratch}", str(SCRATCH)) for a in M["comfy"]["server_args"]]


def pid_alive(pid):
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes   # os.kill on Windows would end the process; ask for its exit code instead (259 = still running)
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259


def wait_up(alive, what):
    """Wait for ComfyUI to answer; False if it exited first."""
    for _ in range(480):
        if not alive():
            return False
        try:
            api("/system_stats", timeout=3)
            return True
        except Exception:
            time.sleep(0.5)
    sys.exit(f"batch: {what} ComfyUI did not come up in 4 min")


def start_own(log):
    # a PC without an NVIDIA GPU (or a CPU-only torch) needs --cpu, or ComfyUI stops at import; a Mac's Apple GPU is MPS
    cuda = subprocess.run([str(PYTHON), "-c", "import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)"]).returncode == 0
    mps = not cuda and subprocess.run([str(PYTHON), "-c", "import torch, sys; sys.exit(0 if torch.backends.mps.is_available() else 1)"]).returncode == 0
    comfy = subprocess.Popen([str(PYTHON)] + server_args() + ([] if cuda or mps else ["--cpu"]),
                             cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    print("ComfyUI on " + ("the GPU" if cuda else "the Apple GPU (MPS)" if mps else "the CPU (no CUDA torch: slow)"), flush=True)
    if not wait_up(lambda: comfy.poll() is None, "our own"):
        sys.exit(f"batch: ComfyUI exited early ({comfy.returncode}); see comfy.log")
    return comfy


def warm_logs():
    out = Path(os.environ.get("LAZY_WARM_LOG", ""))
    return [p for p in (out, Path(str(out) + ".err")) if out.name and p.exists()]


def copy_warm_log(starts):
    """This job's part of the warm server's log (stdout, then stderr) -> OUT/comfy.log."""
    with open(OUT / "comfy.log", "a", encoding="utf-8", errors="replace") as w:
        w.write(f"--- warm ComfyUI ({WARM}, pid {os.environ.get('LAZY_WARM_PID')}): this job's part of its log ---\n")
        for p in warm_logs():
            with open(p, "rb") as f:
                f.seek(starts.get(str(p), 0))
                w.write(f.read().decode("utf-8", "replace"))


def loaded():
    try:
        return json.loads(LOADED.read_text())["key"]
    except Exception:
        return None


def set_loaded(key):
    if WARM:
        LOADED.write_text(json.dumps({"key": key}))


def ready_for(key):
    """Warm server: drop the last job's model if this job wants another one. True = the model is already loaded."""
    if not WARM:
        return False
    if WARM == "reused" and loaded() == key:
        return True
    api("/free", {"unload_models": True, "free_memory": True})
    set_loaded(None)
    return False


def main():
    global WARM
    for d in ("user", "temp", "out"):
        (SCRATCH / d).mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    comfy, starts = None, {}
    if WARM:
        starts = {str(p): (0 if WARM == "started" else p.stat().st_size) for p in warm_logs()}
        pid = int(os.environ.get("LAZY_WARM_PID", "0"))
        if wait_up(lambda: pid_alive(pid), f"the runner's warm ({WARM})"):
            print(f"ComfyUI: the runner's warm server ({WARM}, pid {pid})", flush=True)
            if WARM == "reused":
                api("/history", {"clear": True})
        else:
            print(f"ComfyUI: the runner's warm server (pid {pid}) exited; starting our own", flush=True)
            copy_warm_log(starts)
            WARM = None
    log = None
    if not WARM:
        LOADED.unlink(missing_ok=True)
        log = open(OUT / "comfy.log", "a")
        comfy = start_own(log)
    try:
        clear_leftovers()
        boot = time.time() - t_start
        print(f"ComfyUI up in {boot:.1f} s, VRAM in use {vram_used_mb()} MB", flush=True)
        timings = {"comfy_boot_s": round(boot, 1), "comfy": WARM or "own", "runs": []}
        if isinstance(WANT, dict) and "convert" in WANT:
            return convert(WANT["convert"])
        if isinstance(WANT, dict) and "recipe" in WANT:
            key = WANT["recipe"]
            warm_model = ready_for("recipe:" + key)
            run_recipe(key, timings)
            if warm_model and timings["runs"]:
                timings["runs"][0]["cold"] = False
            set_loaded("recipe:" + key)
            json.dump(timings, open(OUT / "timings.json", "w"), indent=1)
            return
        for n, key in enumerate(WANT):
            m = M["models"][key]
            warm_model = ready_for(key) if n == 0 else False
            files = {k: resolve(k, m[k]) for k in ("unet", "clip", "vae", "lora") if m.get(k)}
            if any(a.get("cutout") for a in ASKS):
                files["cutout"] = resolve("cutout", M["cutout"]["model"])
                try:   # the retry model for an empty cutout; without it an empty cutout fails at once
                    files["cutout_fallback"] = resolve("cutout", M["cutout"]["fallback"]) if M["cutout"].get("fallback") else None
                except SystemExit:
                    files["cutout_fallback"] = None
            for i, ask in enumerate(ASKS):
                prefix = f"{ask['name']}__{key}"
                secs, imgs = run_one(graph(m, files, ask, prefix))
                for img in imgs:  # SaveImage names files <prefix>_00001_.png
                    tag = "-cutout" if img["filename"].startswith(prefix + "-cutout") else ""
                    shutil.move(str(SCRATCH / "out" / img.get("subfolder", "") / img["filename"]), OUT / f"{prefix}{tag}.png")
                    if tag:
                        snap_png(OUT / f"{prefix}{tag}.png")
                row = {"model": key, "ask": ask["name"], "seconds": round(secs, 2), "cold": i == 0 and not warm_model,
                       "w": ask.get("w", 1024), "h": ask.get("h", 1024), "vram_mb": vram_used_mb()}
                if ask.get("cutout") and (OUT / f"{prefix}-cutout.png").exists():
                    row["cutout"] = check_cutout(OUT / f"{prefix}.png", OUT / f"{prefix}-cutout.png", files, prefix)
                    if row["cutout"]["status"] == "failed":
                        timings.setdefault("cutout_failed", []).append(f"{prefix}-cutout.png")
                timings["runs"].append(row)
                print(json.dumps(row), flush=True)
            set_loaded(key)
            if WARM and n == len(WANT) - 1:
                break   # the warm server keeps the last model for the next job
            api("/free", {"unload_models": True, "free_memory": True})
            set_loaded(None)
            time.sleep(2)
        json.dump(timings, open(OUT / "timings.json", "w"), indent=1)
    finally:
        if comfy is not None:
            comfy.terminate()
            try:
                comfy.wait(20)
            except subprocess.TimeoutExpired:
                comfy.kill()
        if WARM:
            copy_warm_log(starts)


if __name__ == "__main__":
    main()
