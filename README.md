# Lazy Link: your own private AI cloud at home

**Use your big gaming PC lazily, from your small nice computer.** It wakes up, does the heavy lifting,
and goes back to sleep.

Lazy Link turns the gaming PC you already own into a private AI cloud for your home. Your AI agent does the setup, the model research and the running. You get the results.

- **All the AI:** pictures, sound effects and music, 3D models, a chat model, and speech-to-text.
- **Rendering:** 3D scenes, and web pages turned into video through headless Chrome.
- **Compute:** heavy jobs run headless on your gaming PC's NVIDIA graphics card, started from your small computer.

You don't need to do the work or the research. `check.py` picks the models that fit your PC, `imagegen/watch.py` finds new open image models, and your AI agent runs the jobs. Any AI agent that can run terminal commands works: Claude Code, Codex, Gemini CLI, Cursor and others, or you typing the commands yourself. Tested with Claude Code; other agents should work the same way.

No hosted service: your prompts and files stay on your own machines and your home network. The only internet traffic is downloading models from their official sites and reading the public model list. The locked-down design is why it is safe; see [Safety, in plain words](#safety-in-plain-words).

How it fits together: your small computer sends jobs over your home network, and the gaming PC does the heavy work and sends the files back.

```
Mac (you or your AI agent)                          Windows PC (NVIDIA GPU)
  imagegen.py / local.py                              hidden standard account "lazylink"
  pcjob run JOB  ── SSH, your key only ───────▶       job runner (scheduled task), one job at a time
                 ◀── results folder ─────────         ComfyUI (images, sound, 3D) · llama.cpp · Whisper
  pcjob wake (Wake-on-LAN) / pcjob sleep              everything lives in C:\lazylink
```

Speeds we measured on an RTX 3090: a 1-megapixel image in 3-15 s, a sound effect in about 2 s,
a textured 3D model in 2.5-8.5 min, and a chat model writing about 200 tokens (roughly 150 words) per second.

## What you need
- A Mac with an AI agent such as Claude Code, Codex, Gemini CLI or Cursor, or any Mac/Linux terminal with `python3` 3.9+ and `ssh` (you can type the commands yourself).
- A Windows 10/11 PC with an NVIDIA GPU (12 GB of video memory or more is comfortable; 24 GB runs
  everything here), an up-to-date NVIDIA driver, and 40-100 GB free disk for models.
- Both on the same home network. A network **cable** on the PC if you want the Mac to wake it.

## Setup (about 15 minutes, plus downloads)
1. **Mac:** download this repo, open Terminal in its folder, run `./install-mac.sh`.
   It makes a key that lets this Mac (and only this Mac) into the PC.
2. **PC:** copy the same folder over (USB stick, or download the repo again there), then
   double-click **`pc\Setup-PC.cmd`** and click *Yes* on the admin prompt. It is the only step
   that needs admin. Want to see first what it changes? Run `Setup-PC.cmd -DryRun`.
3. **Mac:** run the line the PC shows at the end, e.g. `./mac/pcjob pair 192.168.1.50`.
   Check that the fingerprint matches the one on the PC's screen and answer `y`.
4. **Mac:** see what your PC can run, and what to fix first if it sat unused for months:
   ```bash
   ./check.py            # graphics card, memory, disks, updates, wake settings -> which models fit
   ./check.py --setup    # then install exactly what it recommends
   ./check.py --setup --want images,sounds   # or only the jobs you want (see "What gets installed")
   ./check.py --setup --kit game-assets      # or a ready-made set from kits.json
   ./check.py --tidy     # old PC: sizes first; asks before deleting, and only Lazy Link's own files
   ```
   Or install by hand (no admin needed, all into `C:\lazylink`):
   ```bash
   ./imagegen/imagegen.py setup          # ComfyUI + Python + PyTorch (about 5 GB)
   ./imagegen/imagegen.py sizes          # what each model downloads, and its licence
   ./imagegen/imagegen.py fetch --models krea2 --recipes audio
   ./local/local.py setup                # chat models + Whisper (about 35 GB)
   ./voice/clone.py --setup              # voice copying (about 6 GB)
   ```

### What gets installed
Everything goes into the PC's work folder (`C:\lazylink`); nothing needs admin, and `Undo-PC -RemoveWorkFolder`
takes it all away. Pick jobs with `--want` (comma-separated) or a kit from `kits.json` with `--kit`.
With neither, `--setup` installs every job that fits your card except `maps`, `video` and `voice`.

| Job | What you can do | What it installs | Download |
|---|---|---|---|
| `images` | pictures, transparent cutouts | ComfyUI + PyTorch, the best picture model that fits your card (FLUX 3 klein, Krea 2 Turbo, Z-Image or FLUX.2 klein), BiRefNet HR-matting | 5 GB + 16-21 GB |
| `sounds` | sound effects, music | Stable Audio 3 (small and/or medium) | 4-14 GB |
| `3d` | picture to 3D model (.glb) | TRELLIS.2 (MIT) with Meta's DINOv3 image encoder | about 9 GB |
| `maps` | bump maps for game surfaces and scenes | Comfy Tatami normal + Marigold V2 normals (Apache-2.0) | about 24 GB |
| `video` | short clips: text or picture to video, loops, transparent .webm | Wan 2.2 TI2V 5B | about 18 GB |
| `text` | chat, speech-to-text | llama.cpp, Qwen3-30B-A3B, gpt-oss-20b, Whisper large-v3 | about 35 GB |
| `voice` | copy your own voice | Chatterbox + its own PyTorch, the "Record voices" icon | about 6 GB |

Kits: `pictures` (images), `game-assets` (images, sounds, 3d, maps), `everything`. `./imagegen/imagegen.py sizes`
lists every file, its size and its licence. `./check.py` prints the exact total for your card before anything downloads.

## Other computers
The main path above is a **Mac controlling a Windows PC**. Other mixes:

| Small computer → big computer | How | State |
|---|---|---|
| Mac → Windows | the steps above | tested end to end |
| Windows → Windows | [docs/WINDOWS-SMALL-COMPUTER.md](docs/WINDOWS-SMALL-COMPUTER.md) | installer tested on Windows 11; pairing not yet |
| Linux → Windows | `./install-mac.sh` works on Linux too (it only uses `ssh-keygen`) | not yet tested |
| Any → Linux | [docs/LINUX-PC.md](docs/LINUX-PC.md) | pictures, sound, chat and speech now run there; tested on CPU in a virtual machine; GPU not yet tested on real hardware |
| Any → Mac (Apple Silicon) | [docs/MAC-PC.md](docs/MAC-PC.md) | setup, undo, job runner, check and the picture, sound, chat and speech scripts written; tested on one Mac without a second machine; the real setup run and the models not yet |
| Any → Google Colab, no PC of your own | `imagegen.py make video ASKS.json --out DIR --on colab` | short clips only; needs a Colab plan and Google's `google-colab-cli`; stops the rented machine by itself, and stops at 10 compute units a batch and 20 a day; about 0.3 units and 12 to 16 min per 3 s clip on a T4; your pictures go to Google's machine |

## Try these first
Each one runs the real commands on your PC and ends in a file to open, in `out/try/<name>/`:
```bash
./examples/try.py            # the list, with what each one needs installed
./examples/try.py spin       # an animated web page made into a video (no AI model)    -> spin.mp4
./examples/try.py pictures   # floor, wall and brick surfaces + a lantern, side by side -> sheet.png
./examples/try.py sounds     # six game sounds, checked for harshness                  -> soundboard.mp3
./examples/try.py room       # AI bump maps on those surfaces, in a lit room            -> room.mp4
./examples/try.py 3d         # the lantern as a 3D model, on a turntable               -> turntable.mp4
```
Every step prints its command, so you can run the same thing on your own pictures and sounds afterwards.
They need ffmpeg and `pip3 install numpy scipy pillow` on your small computer.

## Use it
```bash
./imagegen/imagegen.py one "a red ceramic mug, product photo" --out out/ --cutout
./imagegen/imagegen.py run imagegen/examples/images.json --out out/          # many at once
                    # an ask with "refs": ["hero.png"] paints a new picture of what the references show (a new pose, view or
                    # scene, same character and style; FLUX Klein models; see the top of imagegen.py)
./imagegen/imagegen.py make audio imagegen/examples/sounds.json --out out/   # sounds / music
./imagegen/imagegen.py make mesh_trellis imagegen/examples/mesh.json --out out/ # picture -> 3D (.glb)
./imagegen/imagegen.py make video imagegen/examples/video.json --out out/    # short looping clips (.mp4, + transparent .webm)
./imagegen/imagegen.py preview out/                                          # 3D turntable pictures (needs Blender on the PC)
./imagegen/imagegen.py tile floor.png --out out/                             # seamless copy of a surface picture (no AI; a 2x2 preview shows the seams)
./imagegen/imagegen.py bump floor.png --out out/                             # bump maps: a normal map + a height map, so a flat picture looks raised in games and 3D
./imagegen/imagegen.py pbr floor.png --material wood_lacquer --out out/     # roughness + metal + ORM maps (no AI; presets in imagegen/pbr_materials.json, from our researched PBR table)
./imagegen/imagegen.py shrink out/red-mug__mesh.glb --out out/               # game-size .glb: 512 px JPEG textures instead of PNG
python3 imagegen/bake.py model.glb --out out/bake/ --mode full               # light map + AO baked on the PC's GPU (Windows PC only, see below)
./local/local.py ask-one "Explain Wake-on-LAN in two sentences"
./local/local.py ask local/examples-asks.jsonl --out out/
./local/local.py transcribe talk.m4a --out out/                              # .txt, .srt, word timings
./mac/pcjob run my-job-folder --fetch out/                                   # anything else: a folder with a job.ps1
./video/webvideo.py video/examples/spin.html --out out/ --seconds 6          # animated web page -> .mp4 + .png (docs/WEB-TO-VIDEO.md)
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk/         # milk floods a little maze: GPU fluid sim + Cycles (docs/FLUID-VIDEOS.md)
python3 imagegen/audio_check.py out/sounds/ --fix out/game/                 # is a sound harsh? soundboard to listen to; --fix writes game-ready copies
python3 imagegen/audio_check.py out/sounds/ --fix out/game/ --loop engine --music theme   # engine hum and theme repeat with no dip at the loop point; theme stays stereo
python3 imagegen/pick_sounds.py out/takes/ --ref liked.wav --dest out/picks/  # keep the best takes that sound like your reference clips
python3 imagegen/sheet.py cmp.png asks.json krea2=out/krea2:"Krea 2"         # compare pictures from several models side by side
python3 imagegen/watch.py                                                    # new open image models worth a test (public Hugging Face pages)
```
`bump` asks the PC's normal model for the shapes (Comfy Tatami's for surfaces, Marigold V2's for `--object`; both Apache-2.0), then does the rest on the Mac. `bump --tile` makes the maps wrap for a seamless picture from `tile`; `bump --object [--plain]` makes a normal map only, for sprites and whole scenes. `bump --highpass R` takes the waves wider than R pixels out of the normal map (it filters the slopes, so the height and AO made from it agree); use it when broad relief looks wrong, for example a varnished floor that reads as crumpled foil. Check first which size the unwanted relief is: on the 1K Buckets court tile, relief wider than 12 px was under 1% of the total. Varnished or coated surfaces (a gym floor, lacquered wood) are smooth: the grain is colour under the coat, not relief. A normal map made from their picture turns that grain into bumps, worse when the texture is drawn larger than life (the Buckets court's planks are about 10x real maple). Use the picture plus the AO there and skip the normal map, or keep it very weak (normalScale about 0.15).
It and `shrink` need Python libraries on the Mac: `pip3 install numpy scipy pillow` (`shrink` needs only Pillow).
`audio_check` and `pick_sounds` need ffmpeg (`brew install ffmpeg`) and numpy (`audio_check`) or numpy and scipy (`pick_sounds`);
`sheet` needs Pillow; `watch` needs nothing extra. One install covers all: `pip3 install numpy scipy pillow`.
`tile`, `bump` (with `--tile` and `--object`) and `shrink` are new; the PC step of `bump` has not yet run from this repo.
`pbr` (new) makes roughness and metal maps and one packed ORM (R = ambient occlusion, G = roughness, B = metal) from a surface picture; it uses `<name>_height.png` and `<name>_ao.png` beside the picture when they exist, and `--tile` wraps the maps for seamless pictures. Load the outputs in three.js with NoColorSpace. It needs numpy and Pillow only.
Fine marks in the picture make it rougher where they are darker; `--detail` (or a preset's `detail`) sets how much, and a negative value makes lighter marks rougher instead (the `ice` preset: whiter skate scratches). A tiled picture needs its own `bump --tile` maps (`<name>_tile_height.png`); the untiled ones don't line up.
The presets follow a researched table of real-world surface values (roughness ranges, albedo, IOR; each with its sources, in the file's `sources`): a preset's roughness is the middle of its surface's range unless it names a `pick` inside it (chrome takes the polished end). `python3 imagegen/pbr_table.py TABLE.md` rewrites the file from a newer table (`--check` only compares); `clay` and `paint_glossy` have no researched row yet and keep their hand-picked numbers.
Every `<name>_pbr.json` says `"source": "heuristic"`, and `--model` accepts only `heuristic` for now (a model-made roughness comes in v2 on the PC).
Or just ask your AI agent in this folder: *"make me 10 coin sounds"*. [AGENTS.md](AGENTS.md) tells it how.

### Bake light maps and ambient occlusion (Windows PC)
```bash
python3 imagegen/bake.py model.glb --out out/bake/ --mode full   # one .glb: light map + AO
python3 imagegen/bake.py --make-test-scene --out out/test-room/  # built-in test room, to check the setup
```
`bake` lights a .glb once, so the game does not have to: `<mesh>_lightmap.png` (the light on each surface), `<mesh>_ao.png` (the dark corners, one channel), and `<stem>_baked.glb` with the bake in its second UV set (TEXCOORD_1). Blender's Cycles renders it on the PC's GPU. Windows PC only for now: any other PC stops with "bake: Windows PC only for now" before anything is sent.

Which mode for which scene:

| Scene | Mode |
|---|---|
| A prop on its own (table, crate, sign) | `full` |
| A static backdrop, or a room with no realtime lights | `full` |
| A game scene that keeps its realtime lights and applies `aoMap` | `hybrid` (the default) |

`hybrid` on a prop on its own gives a near-black light map, because almost no light bounces onto it from nothing around it (the test table: 0.0028 against a 0.005 threshold). That is a warning, not a failure: the GLB is still written and `summary.json` lists it under `warnings`. Use `full` for a prop.

Each `<mesh>_lightmap.json` says how to use its map:
```json
{"mode": "full", "intensity": 3.141593, "colorSpace": "sRGB", "aoMap": false}
```
`intensity` is the three.js `lightMapIntensity` (pi, divided by the gain, because three.js divides lightmaps by pi). `aoMap` is true for `hybrid`, so apply the AO map with it; for `full`, leave `aoMap` off.

A scene with no light at all fails in every mode, before the bake: sun 0, sky 0, no lamp, and no emissive material. The job says `scene has no light: sun 0.0, sky 0.0, 0 lamps, 0 emissive`, no GLB is written, and `--allow-dark` does not skip it. An emissive material counts as light, so a neon-lit scene passes.

A mesh whose AO bakes black or flat fails the job, and in `full` so does one whose light map bakes black: no GLB is written, and `summary.json` says `"status": "failed"` and names the mesh. In `hybrid` a black light map is only a warning (`bounce-only light map is very dark: little nearby surface to bounce from`): the GLB is written and the line goes under `warnings`. A black or flat AO still fails in `hybrid`, because then the mesh was not seen. Fix the scene first. `--allow-dark NAME` lets through only a mesh that really is unlit; it is listed as `dark_allowed` in `summary.json`.

Materials: only a texture can make a surface transparent (leaves, cutouts). A factor alpha with no texture is baked as opaque, and the GLB's own materials are written back unchanged. A mesh with no UVs gets a placeholder UV layer named `UVMap`, which becomes TEXCOORD_0, so the bake layer lands in TEXCOORD_1.

A job waits in the PC's queue: `--wait` (default 3 hours) counts the queue and the run, and the queue position prints while it waits. Other options (`--opt budget=2048`, `samples`, `lights`, ...) are listed in the header of `imagegen/pc/bake_blender.py`.

### Make a lighting map for three.js: a venue, a sky, or both (Windows PC)
```bash
python3 imagegen/env.py venue.glb --at=0,1.6,0 --out out/env/ --size 512 --also 256       # a venue lit by its own lights
python3 imagegen/env.py --sky --sun=90,35 --out out/env/                                    # a sky: sun at azimuth 90, 35 up
python3 imagegen/env.py --sky --sun=90,35 --ground 0.10,0.22,0.06 --out out/env/           # the same sky over sunlit grass
python3 imagegen/env.py venue.glb --at=0,1.6,0 --sky --sun=-90,20 --turbidity 3 --out out/env/
```
`env` renders an equirectangular panorama with Blender on the PC (its GPU when one is found, else the CPU) and writes `<name>_env.hdr`: linear float Radiance RGBE, so the values stay scene light and are not tone-mapped. three.js loads it with `RGBELoader`. Alongside it: `<name>_env.png` (a preview), `<name>_env.json` (the sidecar), and one extra `.hdr` per `--also` width.

- `--sun=AZ,EL`: AZ 0 is glTF -Z and 90 is +X; EL 0 is the horizon, 90 the zenith. The sun disc is off: the map has the sky's glow around the sun but not the sun itself, so the game's directional light stays the sun and is not counted twice.
- `--ground R,G,B` (linear albedo 0 to 1, e.g. `0.10,0.22,0.06` for grass) puts a 100 km diffuse plane under the sky, 1.6 m below the camera (or just under a venue's lowest point). The sky and its sun light it, so the ground is as bright as that sky makes it, while the map still shows no sun. Without it the lower half is the sky model's own dark blue-grey, which tints bounce light blue. Not with `--turbidity` (that sky has no sun to light the ground).
- The sky is Blender's Multiple Scattering model. `--turbidity 1` to `10` switches to Hosek-Wilkie, the only model that reads it.
- The sidecar's `suggestedEnvMapIntensity` is `round(0.5 / meanLuminance, 3)`, where meanLuminance is the solid-angle-weighted Rec.709 mean of the map. Use it for a venue. For a sky with `--ground` (no venue), the game's DirectionalLight is the sun, so keep the sky-to-sun ratio instead: the sidecar's `sunIrradiance.normal` is the sun's irradiance at right angles, measured off the ground, and `envMapIntensity = directionalLight.intensity / sunIrradiance.normal`, whatever units the game's light uses.
- Orientation: the centre of the picture looks at +X, a quarter across at -Z, three quarters across at +Z, and both edges at -X. Row 0 is up.
- A render that fails its checks (nearly black, flat, wrong aspect, or left and right edges that do not meet) writes no `.hdr`; the raw render is kept beside it. The seam check looks only at the left-right wrap (the poles are not neighbours) and compares the step there with the steps just beside it, so a sun near the edge is fine; warn 2.0, fail 4.0. Blender renders a few columns past 360 degrees and env.py crops them off, so the denoiser's picture border never lands on the wrap.
- Windows PC only for now: other PCs are refused before anything is sent. A venue with no light and no `--sky` is refused too.

### Venues exported from three.js

A venue exported from three.js renders like any other venue, with three additions for its lights and for helper objects that only exist in the editor.

```bash
python3 imagegen/env.py venue.glb --lights three --at=0,1.7,14 --size 2048 --also 512,1024 --name buckets-arena --out out/env/
```

- `--lights three` reads the venue's lights as three.js intensities. The glTF importer's COMPAT mode does it: a sun of intensity I becomes a Blender sun of strength I, and a point or spot of candela I becomes power 4π·I, the same numbers the three.js scene shows. Measured on Blender 5.1.2: sun 5.0 for I=5, point and spot 125.66 for I=10, with no energies set by hand. The default `--lights standard` keeps glTF's physical units (sun I/683, point and spot 4π·I/683), which is right for a venue whose lights are already in lux and candela. `--lights three` needs a venue `.glb`; without one it is refused.
- `userData.env` on a node (exported as glTF extras) acts on that node and everything under it:
  - `"drop"` deletes the node and its subtree before the render, GPU-instanced copies included. Use it for editor-only helpers such as blob shadows or vignette cards.
  - `"light-only"` keeps the object so it still lights the scene, but turns off its visibility to the camera. Use it for a sky panel that should bounce light without showing in the picture.
  - Any other value is ignored and reported as a warning.
- `userData.castShadow` (the exporter writes `mesh.castShadow` on every mesh) sets whether the object casts a shadow. `false` switches its shadow off (Blender's `visible_shadow`): the object still lights the scene and shows in the picture, but casts no shadow. Cycles casts from every mesh, while the game casts only from its castShadow meshes, so the map matches the game only when the non-casting meshes are marked.
- The counts go in the sidecar's `extras`: `dropRoots`, `dropped`, `lightOnly`, `castShadowOff` and `unknown`.
- `--lights three` sets `suggestedEnvMapIntensity` to 1.0 with `"calibratedToGame": true`, because the map is already in the game's light units and the mean-based scale does not apply. The mean-based number stays in the sidecar as `meanBasedEnvMapIntensity`.
- Each DirectionalLight needs its target parented to it at (0, 0, -1). The glTF light points along its own -Z and the exporter writes no target, so without this the sun in Blender does not point where the three.js light does:

```js
light.target.position.set(0, 0, -1);
light.add(light.target);
```

### Copy your own voice (Windows PC)
```bash
./voice/install.py          # puts a "Record voices" icon on the PC's desktop
./voice/clone.py --setup    # once: installs Chatterbox on the PC (about 6 GB with its own torch)
./voice/clone.py            # after you record: your recording and the AI copy, side by side
./voice/speak.py LINES.json --out DIR   # many lines in your copied voices, each sentence checked by Whisper
./voice/describe.py LINES.json --out DIR   # or: voices made from a description, no recording (Ming-3.0-TTS)
./voice/describe.py LINES.json --check-only DIR   # Whisper checks existing takes, redoes only the misses
```
Double-click **Record voices** on the PC, put on your headset and read the lines (about 20 minutes, one line at a
time, Space to record). The page records the plain microphone (no noise filters, which the copy would learn too)
and warns when a take is too loud, too quiet or the room is noisy. Then `clone.py` brings the takes back, has Whisper check each
one against its line, picks about 10 s of the cleanest correctly read lines (the ones with the least vocal fry, the low
creak as a line trails off, because the copy learns it too) and has [Chatterbox](https://huggingface.co/ResembleAI/chatterbox) (MIT) say a new
line in your voice, on the PC, offline. Your recordings are personal: they stay on the PC and your small computer
(`voice/recordings` and `voice/refs`, never committed) and never go anywhere else. Change the lines in
`voice/scripts.json`; `voice/example-voices.json` has two made-up character voices. Only copy a voice you have the
right to use. Everything Chatterbox makes carries an inaudible watermark that marks it as AI speech.

Tech words: some models read "Claude" as "Cloud". `voice/lexicon.json` lists how to say such words ("Clawd",
"Comfy U I", "check dot P Y"); add your own. `speak.py` says each sentence as written first and uses the spoken
spelling only on the retries after Whisper heard it wrong (`--respell always` for models that want it every time,
`never` to turn it off). `./voice/speak.py --respell-only "text"` prints the spoken spelling without the PC.

### Make a character talk (Windows PC)
```bash
./voice/lipsync.py --setup                                # once: installs Rhubarb Lip Sync (MIT) on the PC
./voice/lipsync.py line1.wav line2.wav --out DIR          # DIR/line1.json, DIR/line2.json
```
Each `.json` says which mouth shape to show when (`{"mouthCues": [{"start": 0.0, "end": 0.12, "value": "X"}, ...]}`),
using the nine cartoon-mouth letters A-H and X (the table is in `voice/lipsync.py`). Put the words in `line1.txt` beside
`line1.wav` (or pass `--text`) and the shapes land on the right sounds. English only. Draw one mouth per letter, or turn
the letters into a 3D mouth's jaw and lip numbers; ease into each new shape over about 60 ms so it never snaps.

**Batch your asks.** A job spends 15-55 s starting ComfyUI or loading a model; after that, every
extra image or answer is quick. One job with 50 asks beats 50 jobs with one. On a Windows PC the runner
keeps ComfyUI running for 10 minutes after a job, so the next picture or sound job starts at once
(`LAZY_WARM=0` turns that off).

### Liquid videos: milk floods a little maze (Windows PC)
```bash
./video/fluid.py video/examples/fluid-milk-maze.json --check                 # plan it here: grid, particles, steps
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk/ --layout  # three stills, no liquid: check the camera
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk/          # the clip
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk/ --engine eevee   # the same, drawn with EEVEE: faster
```
One small JSON file sets the maze (rows of `#` walls and open floor), the liquid (milk, water, juice, chocolate, honey,
slime, paint, or your own numbers), where it pours in, an optional character (a `.blend`, a `.glb`, or a Blender
script that builds one) and its motion, the camera and the light. The PC simulates the liquid on its graphics card
(NVIDIA Warp), turns it into a surface each frame (splashsurf) and renders 1080x1920 frames in Blender Cycles. You get a
half-size preview, a frame sheet and a poster; the full-size MP4 stays in the PC's media store (`--full` brings it
back too). Details, the scene format and timings: [docs/FLUID-VIDEOS.md](docs/FLUID-VIDEOS.md).
Only the PC does heavy work: on this computer `--check` and `--plan` are arithmetic (tens of MB at any size), a
fluid.py run that passes 1.5 GB here stops itself, and a scene too big for a 24 GB card, or slower than its timeout,
is refused before anything is sent (`--check` shows `gpu_gb` and `minutes_rough`).

## Run big jobs when electricity is cheap (optional)
If your power company charges less at night, put the cheap hours in `config.json`:
`"cheap_hours": ["23:00-07:00"]`. Then `LAZY_CHEAP=1 ./imagegen/imagegen.py run ...` (or `pcjob run --cheap`)
waits until then, and `"cheap_only": true` makes every job wait. Don't know your hours? Set
`"cheap_hours_auto": true` and your AI agent looks up your plan's off-peak hours and keeps them current.
`./mac/pcjob cheap` shows the hours and whether they're on now.
In Northern Illinois (ComEd) or on the UK's Octopus Agile tariff, `"cheap_feed": {"source": "comed"}` or
`{"source": "octopus", "region": "C"}` picks the cheapest 6 hours of each day from the utility's free live
price feed instead. Keep `cheap_hours` set too: it is used if the feed is down.

## Leave the PC alone for a while (optional)
Hibernating the PC overnight, or playing a game on it? `./mac/pcjob quiet 09:15` keeps every tool off it until then:
`pcjob run` (and so every imagegen, local and voice command) waits and sends at 09:15; every other PC command stops
with exit code 75 ("try later") without touching the network, so not even a quick check wakes the PC.
`./mac/pcjob quiet` shows the hold, `./mac/pcjob quiet off` lifts it early.

Jobs already waiting on the PC still start during a quiet hold. To stop those too, while you use the PC yourself,
`./mac/pcjob pause 21:00` tells the PC's job runner to start nothing until then (one quick message to the PC, so set it
before `quiet`, or use `./mac/pcjob quiet 21:00 --pause` for both). A job that is already running finishes, and a job
that waits does not lose its place: up to two hours of the pause are left out of its `--queue-max`.
On a Windows PC, `./mac/pcjob pause 21:00 --lane main` holds only the big jobs, while short ones sent with `--lane test`
go on; `./mac/pcjob pause off --lane main` lifts it.

## Small jobs don't wait for the big ones
On a Windows PC, a job with a time limit of 10 minutes or less (`./mac/pcjob run DIR --timeout 300`) goes between the long
ones: after each long job, up to 10 minutes of short jobs run, then the next long one. Small picture, sound and voice
batches get such a limit by themselves. In a hurry with one job? `./mac/pcjob first ID --top` makes it the next to start.

A program on the Windows PC can offer its own "I'm playing" button. It writes the end of the pause into `pause-until` in
the runner's folder (`C:\lazylink`, unless you moved it), and beside it `owner-playing.json`: `{"since": s, "until": s, "open": false, "wrote": s, "before": 0}`,
times in seconds since 1970, `open` true for "until I say so" (`until` is then far ahead), `wrote` the time it put into
`pause-until`, `before` a pause that was there already. While its `until` is still to come, `pcjob pause off` or a shorter
`pcjob pause` leaves that pause standing and says "the owner is playing until 22:00, the pause stays". Your own shorter
pause is kept in `before`, so the program can put it back when the player stops early. To lift the player's pause on their
word, delete `owner-playing.json` on the PC first, then run `./mac/pcjob pause off`. A `--lane` hold is separate, as always.

`quiet 21:00 --pause` also works while a hold is on, so never lift a hold just to add the pause: a waiting `run` sends
only after the hold has stayed off for about a minute, and never wakes the PC while one is set.

On a Windows or Linux PC with an NVIDIA card, the runner also checks the card's free memory before each job. If other
programs (a game, your own AI model) hold more than about 8 GB, the job waits and is looked at again each minute, so
the two never fill the card together. `./mac/pcjob list` says why a job waits. A job that needs less can say so:
`pcjob run DIR --vram-gb 6` (or `--vram-gb 0` for one that does not use the card).

On a Windows PC, voice and music jobs run at above-normal CPU priority, so other programs cannot slow them down much.
If the PC feels sluggish while you use it, set `"gpu_priority": "normal"` in `config.json`.

## Free up the PC's job folder (optional)
Every job leaves its folder on the PC. `./mac/pcjob prune` lists the finished ones over a week old whose results the
Mac has already fetched, with their size; `./mac/pcjob prune --yes` removes them (`--older-than 3d` to go further back).
It never touches a running job or a cancelled one, whose half-made results may be the only copy. It also lists folders
whose send stopped part way (`unsent` in `./mac/pcjob list`; nothing in them changed for an hour), since no job will
ever run from them.

Installed before 2026-10-30? Re-run Setup-PC; it renames `render` to `lazylink` and keeps your models. Then pair again from the Mac.

## Safety, in plain words
- **A separate, hidden, standard account** (`lazylink`) runs every job. It is not an administrator,
  can't sign in at the keyboard, and its password is random and never shown.
- **Key only.** SSH accepts only your Mac's key, only for `lazylink`. Passwords are switched off.
- **Home network only.** The firewall opens port 22 only on networks Windows calls *Private*, and
  only to addresses on your own home network. ComfyUI and the chat model listen on 127.0.0.1 (the
  PC itself), never the network.
- **Your PC, your rules.** `pcjob sleep` refuses while someone is signed in and using the PC.
  A job that woke the PC puts it back to sleep afterwards, and only then.
- **Undo:** double-click `pc\Undo-PC.cmd` (add `-RemoveWorkFolder -RemoveOpenSSH` to remove everything).

**What a job can reach on the PC.** Every job runs as `lazylink`, so a job (or an AI agent sending jobs) can reach only what that account can:
- **Can:** the work folder `C:\lazylink` (tools, models, jobs), your extra model folders (`extra_model_folders`
  in config.json; open on purpose so ComfyUI can read them), and what any standard account can read: Windows,
  Program Files, ProgramData.
- **Can't:** your own user folder (Windows keeps each account's folder private), other drives and the folders straight under `C:\`
  once Setup-PC's drive lock has run (it adds a DENY for `lazylink` alone; your own access doesn't change), and admin
  settings.
- **Check it yourself:** `./check.py` lists every place outside the work folder that `lazylink` can still read or change.

**Leftover risks, honestly:**
- Anything in an extra model folder can be read, and maybe changed, by jobs. Keep only models there.
- Folders other accounts left open to "Users" or "Everyone" inside Program Files or ProgramData stay readable (some apps do this).
- Jobs can use the internet (to download models). A job you didn't write could send out what it can read, so run only jobs you trust.
- Whoever holds your Mac's key can run jobs. Treat that computer like the PC's front door.
- A drive you plug in after setup isn't locked until you run Setup-PC again.

More: [docs/FAQ.md](docs/FAQ.md) (for example, how to let your AI organise your whole PC, and how to take that back).

## Licences of the models (check before you sell what you make)
| Use | Model | Licence |
|---|---|---|
| Images (default) | FLUX 3 Image klein | FLUX Kommunity: free while yearly revenue < $5M; review every picture before use, say it's AI where the law asks. Gated: accept the terms on Hugging Face, then `keydrop run HF_TOKEN -- imagegen/imagegen.py fetch` (any key manager that sets HF_TOKEN works) |
| Images | Krea 2 Turbo | Krea 2 Community: free while yearly revenue < $1M |
| Images, quick / any use | FLUX.2 klein 4B, Z-Image Turbo | Apache-2.0 |
| Transparent cutouts | BiRefNet HR-matting (soft edges: hair, glass, smoke) | MIT |
| Sounds and music | Stable Audio 3 medium (`make audio`; small SFX is `make sfx`) | Stability AI Community: free while yearly revenue < $1M |
| Music | MiniMax Music 3 (`make music3`: every take exactly the length asked for, loop-ready) | MiniMax-Music3 Community: free while yearly revenue < $20M, but your product must show "MiniMax-Music3" and music you publish must say it's AI-made |
| Voice lines from a description | Ming-3.0-TTS 0.5B (`voice/describe.py`) | MIT |
| Picture to 3D | Pixal3D + TRELLIS.2 | MIT |
| Video | Wan 2.2 TI2V 5B | Apache-2.0 |
| Chat | Qwen3-30B-A3B, gpt-oss-20b | Apache-2.0 |
| Speech-to-text | Whisper large-v3 (faster-whisper) | MIT |
| Liquid videos (not AI) | NVIDIA Warp (the fluid solver), splashsurf (the surface), Blender (the render) | Apache-2.0, MIT, GPL (a tool: what you render with it is yours) |

Every file comes from the maker's official repository (or ComfyUI's official repack) and is checked
against its size and sha256 before use. This repo's own code is MIT.

## Support this project

Lazy Link is free and stays free (MIT). If it saves you money or time, you can chip in:
- [GitHub Sponsors](https://github.com/sponsors/shiccupagent): once or monthly, any amount.
  Personal sponsorships go 100% to the project.
- [Any amount, once](https://buy.stripe.com/cNieVf6aIbMz1dJ0jUdZ601) (card, Apple Pay and more, through Stripe).
- [Monthly, through Stripe](https://buy.stripe.com/5kQdRb42AdUH1dJaYydZ600): $1 a month for each one you pick.
  [Cancel any time here](https://billing.stripe.com/p/login/5kQdRb42AdUH1dJaYydZ600).

Thank you!

## More
- [docs/FAQ.md](docs/FAQ.md): what jobs can reach, letting your AI reach more, and other questions.
- [docs/BIOS-AND-WAKE.md](docs/BIOS-AND-WAKE.md): make the PC wake from the network (BIOS and Windows settings).
- [docs/MAC-PC.md](docs/MAC-PC.md): an Apple Silicon Mac as the big computer: setup, what it changes, what is tested.
- [docs/ROADMAP.md](docs/ROADMAP.md): what's done and what's next (every operating system, live power prices, more machines).
- [docs/REMOTE-DESKTOP.md](docs/REMOTE-DESKTOP.md): optional, see and use your computers from anywhere, safely.
- [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md): why each piece is built the way it is.
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md): the gotchas we hit, and their fixes.
