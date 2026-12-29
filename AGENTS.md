# Lazy Link: instructions for AI agents

This repo lets you run AI jobs on the user's big PC's GPU from their small computer (Mac, or Windows/Linux).
You can be any AI coding agent that runs terminal commands (Claude Code, Codex, Gemini CLI, Cursor, ...),
or a person typing the commands. Tested with Claude Code; other agents should work the same way.
The main path is Mac → Windows. A Linux big PC (`"pc_os": "linux"`) runs `job.sh` jobs, check.py, imagegen and local
(tested on CPU in a VM; the CUDA path is untested until a real Linux GPU PC). An Apple Silicon Mac (`"pc_os": "mac"`,
macpc/) runs the same jobs with Metal/MPS; setup is untested on real hardware (docs/MAC-PC.md). `check.py --tidy` is Windows-only. Setup steps: README.md; other mixes: README "Other computers".

## Commands
- `./check.py [--setup]`: what the PC has, what to fix, which models fit (only reads the PC).
- `./imagegen/imagegen.py one "prompt" --out DIR [--model klein3|krea2|klein|zimage] (default klein3 = FLUX 3 klein) [--size WxH] [--cutout]`
  An empty cutout (mask under 2% of the picture) is retried once with plain BiRefNet; still empty = no `-cutout.png`,
  `"cutout": {"status": "failed"}` on its timings.json row, listed in timings.json `cutout_failed`, and a CUTOUT FAILED line.
- `./imagegen/imagegen.py run ASKS.json --out DIR`: many images in one job (format in the script's docstring).
  `"init"` + `"mask"` repaint part of a picture; `"refs": [pictures]` paints a NEW picture of what they show (new pose, view
  or scene, same character and style; klein3/klein only, ComfyUI's Klein image-edit wiring).
- `./imagegen/imagegen.py make audio|sfx|music3|mesh_trellis|normals|normals_scene ASKS.json --out DIR`: sounds/music (`audio` = Stable Audio 3 medium, the pick for game sounds and music; `sfx` = the small SFX model; `music3` = MiniMax Music 3, the owner's pick for game music: every take comes back exactly `seconds` long and loop-ready, see models.json; credit rule in models.json), picture to 3D (`mesh_trellis` = TRELLIS.2 alone, commercial-safe; the old `mesh` needs MoGe-2 and is off), or picture to a normal map (`normals` = Comfy Tatami's normal model, for surfaces; `normals_scene` = Marigold V2, for objects and whole scenes; both Apache-2.0).
  Every recipe input goes inside `"params"` (a `"prompt"` beside `"name"` is refused, not ignored); two asks with the same
  params are refused too (give each take its own `seed`). The default `--timeout` grows with the batch (models.json `ask_s`).
  mesh params: `faces` (triangles after decimation; 4000-5000 for phone props, the normal map keeps the detail),
  `texture` (map size in px, 256-4096; a number, never true/false), `seed`. `make` refuses asks that don't fit (models.json "limits").
- `./imagegen/imagegen.py make video ASKS.json --out DIR --on colab [--gpu T4] [--max-units 10] [--timeout S] [--wait-min 30]`: the same clips on
  a rented Google Colab machine when the PC is busy (imagegen/colab.py): same graph, model files (sha256), asks, output names and checks;
  the PC stays the default. One machine for the whole batch, so send everything in one ASKS.json. Needs Google's tool (`uv tool install google-colab-cli`), and
  the user signs in once by running `colab usage`; it uses the compute units of a plan they already have. Never run `colab pay`.
  The machine is stopped on every way out, and gives itself back after 15 minutes if this computer dies; it stops at `--max-units` (10 a batch), at `--timeout`
  (the whole session), and at 20 units a day over all batches (`DAY_UNITS` in colab.py, counted in ~/.lazy-link-colab.json; only our own machine counts, also when others run on the account). Finished files are kept, the same command again makes only the rest, DIR/colab.json has minutes and units.
  Google's tool can lose what it is sent when its connection is slow, and then waits for ever. A call over its time counts as lost: a look is
  simply repeated, the start is sent up to 3 times and can begin only once (START in colab.py). Machines that never answered count towards the limits.
  Refused: a recipe with no `"colab"` entry in models.json, a blocked or gated model, another card than asked for, no units left.
  For when the PC sleeps or is held: a 2.5 to 3 s clip at 704x1280 takes 12 to 16 min on a T4 (3 to 6 on a 3090) and about 0.3 units, plus 6 min set-up per machine.
  Off unless you write `--on colab`. Clips only: no pictures there.
  A card is never promised: with none free it asks again every 3 minutes for `--wait-min` minutes (free), then says so.
  `imagegen.py colab usage | stop` = units left and machines running / stop ours. Everything sent leaves the house: only pictures the user may share with a
  cloud service, never photos of real people, voices or keys. Test: `imagegen/test_colab.py` (a stand-in for Google's tool; Linux or Mac).
- `./imagegen/imagegen.py make video ASKS.json --out DIR`: short clips from a prompt, or from a picture as the first frame (Wan 2.2
  TI2V 5B, Apache-2.0, 24 fps). Ask: `{"name", "params": {"prompt", "seconds", "width", "height", "seed"}, "image": "first.png",
  "loop": 0.5, "cutout": true, "frames": true}`; `loop` crossfades the end into the start so it repeats; `cutout` adds a
  transparent `.webm` (VP9 alpha), `frames` its PNG frames. `"cutout": true` = BiRefNet HR-matting (soft edges kept; drops motion-blurred
  ones), `"cutout": "black"` = brightness key for glows, sparks and things falling on black (prompt for a black background).
  Sizes in multiples of 32; a 3 s 768x768 clip takes about 2 min on a 3090. Look at every clip before you use it.
- `./imagegen/imagegen.py tile PICTURE... --out DIR`: seamless copy of each surface picture (`<name>_tile.png` + a 2x2 preview to check the seams); no AI, needs numpy, scipy, Pillow on this computer.
- `./imagegen/imagegen.py pbr PICTURE... --out DIR [--material NAME] [--rough R] [--rough-var V] [--detail D] [--metal 0|1|edges] [--tile] [--model heuristic]`: roughness, metal and packed ORM maps from a surface picture (`<name>_roughness.png`, `_metal.png`, `_orm.png`, `_pbr.json`; reads `<name>_height.png` and `<name>_ao.png` beside it); no AI, needs numpy and Pillow on this computer; presets in imagegen/pbr_materials.json, written by imagegen/pbr_table.py from our researched PBR table (edit a preset's var, detail, pick or row there, never its rough; then rerun).
- `./imagegen/imagegen.py bump PICTURE... --out DIR [--tile] [--slope S] [--highpass R] [--object [--plain]]`: bump maps (`<name>_normal.png` + `_height.png` + `_ao.png`) from a surface picture; runs `make normals` (`normals_scene` with `--object`) on the PC, then needs numpy, scipy, Pillow on this computer. `--tile` makes the maps wrap for seamless pictures; `--object` gives a normal map only for sprites and whole scenes (`--plain` takes the colour out first). `--highpass R` takes out waves wider than R px (height and AO follow); `--slope S` steepens a flat map.
- `./imagegen/imagegen.py shrink GLB... --out DIR`: phone-size copies of `make mesh` .glb files (512 px JPEG textures); needs Pillow on this computer.
- `./imagegen/imagegen.py facet GLB... --out DIR [--colors K] [--cells N] [--keep-texture]`: low-poly faceted copies of `make mesh` .glb files for flat-shaded key art: one flat normal and one colour (sampled from the colour map in linear light) per face, no textures, matte non-metal. `--colors 12` snaps to a shared palette; `--cells 16-40` merges corners for a chunkier shape. For a low-poly start, ask the mesh recipe for faces 1000-3000. Runs on this computer (numpy + Pillow), no GPU. A `make mesh` ask can carry `"facet": true` or `"facet": {"colors": 12, "cells": 24}`: the copy (`<name>__mesh-facet.glb`) is written here as the job returns; the key is checked before anything is sent and never reaches the PC.
- `python3 imagegen/bake.py MODEL.glb --out DIR [--mode full|hybrid] [--allow-dark NAME] [--opt key=value]`: light map + AO for a .glb, baked by Blender on the PC (Windows PC only). `full` for props and backdrops, `hybrid` for scenes with realtime lights; `--make-test-scene` bakes a built-in room. Check `summary.json` first: `"status": "failed"` means no GLB. Don't pass `--allow-dark` for a mesh that should be lit (README "Bake light maps").
- `python3 imagegen/env.py [VENUE.glb --at=X,Y,Z] [--sky --sun=AZ,EL [--turbidity 1-10 | --ground R,G,B]] --out DIR [--size W] [--also W,...] [--name NAME]`: linear HDR environment map for three.js (equirectangular `<name>_env.hdr`, a png preview, and a json sidecar with `suggestedEnvMapIntensity`), rendered by Blender on the PC (Windows PC only). A render that fails its checks writes no `.hdr`; read the sidecar's `checks` first (README "Make a lighting map") `--ground` (linear albedo) puts a sunlit ground plane under the sky, so bounce light is not the sky model's dark blue.
- `./imagegen/imagegen.py preview DIR`: turntable pictures of every .glb (needs Blender on the PC).
- `python3 imagegen/audio_check.py DIR [--frequent a,b] [--tonal a,b] [--granular a,b] [--phone] [--listen-set OUT] [--fix OUTDIR]`: the never-harsh gate for sounds (brightness and >4 kHz share), plus ring checks for `--frequent` sounds: one pitch held 0.3 s like a bell, a granular material (ice, snow, sand, grass...) holding any pitch 0.1 s, or a pitch held 0.15 s with a loud 0.4 s tail (`--tonal a,b`: frequent sounds meant to ring, such as chimes, pickups and UI blips). On the finished copies: true peak above -0.9 dBTP and a take 6 dB off its family fail; level, variety, phone-speaker loss, late start, end click and long tails warn (check.json `warn`, details in the script's docstring). `--phone` writes a phone-speaker soundboard; `--listen-set` a blind listening set (shuffled 1 s WAVs + key.json). Writes DIR/soundboard.mp3 to listen to; `--fix` writes game-ready .mp3 copies (`--loop a,b`: sounds that repeat get a seamless copy, no fades, the silence a model pads onto the ends cut;
  `--music a,b`: stereo tracks at -16 LUFS; copies are held to -1.5 dBTP true peak). Needs numpy and ffmpeg.
- `python3 imagegen/pick_sounds.py TAKES_DIR --ref FILE... --dest DIR [--keep 3] [--often a,b] [--tonal a,b] [--tone-floor 2000 | --no-tone-match]`: finishes, tone-matches and scores takes against reference sounds; keeps the best per sound (the tone match never muffles a take below --tone-floor Hz). A take that rings (the same ring checks as audio_check) is never kept unless its references ring or `--tonal` names it; picks.md shows the kept takes' level spread. Needs numpy, scipy and ffmpeg.
- `python3 imagegen/sheet.py OUT.png ASKS.json COL=DIR[:label] ...` or `sheet.py grid OUT.png ASKS.json DIR MODEL`: side-by-side comparison sheet (Pillow).
- `python3 imagegen/watch.py [--mark]`: new open image models on Hugging Face (public API, no key). Pictures only; every kind: `tools/model_watch.py`.
- `./local/local.py ask ASKS.jsonl --out DIR` / `ask-one "..."` / `transcribe FILE... --out DIR`.
- `./mac/pcjob run DIR --fetch OUT`: any folder with a job.ps1 (PowerShell; write results to $env:RENDER_OUT).
  `--lane test` (Windows PC): a short CPU/browser job (page tests, shelf checks), at most 15 min, run by the PC's test
  lane runner beside the GPU job instead of behind it, one at a time. `./mac/pcjob lane test` says if it is free (exit 0
  free, 1 busy, 2 down, 75 quiet hold): run the test on this computer when it is not. `run --lane` exits 75 when the
  lane is down. A lane job waits while a film render (`render.mjs`, Blender) or a video encode runs on the main lane, and a
  main-lane encode waits for a page check, 30 min at most; `--queue-max` of 300 s or more leaves that wait out. Send a video encode to the main
  lane, not here: a film render can start beside one that already runs. `pcjob list` shows the main jobs plus a `test lane:` line; `list --lane test` shows that lane's jobs.
- `./video/webvideo.py PAGE.html --out DIR [--query "a=1"] [--seconds 6] [--fps 30] [--size 1920x1080]`: animated web page to .mp4 + .png, rendered on the PC (docs/WEB-TO-VIDEO.md).
- `./video/fluid.py SCENE.json --out DIR [--quality draft|normal|high] [--seconds S] [--layout] [--full] [--check]`: a liquid
  flooding a maze around a character, as a 1080x1920 clip (Windows PC): MLS-MPM fluid on the GPU (NVIDIA Warp), splashsurf
  surfaces, Blender Cycles (OptiX, denoised), or EEVEE with `--engine eevee` (faster, a little less real). DIR gets preview.mp4
  (half size), sheet.jpg, poster.jpg, power.json (watt-hours) and result.json, whose
  `"video": "media:<name>"` is the full MP4 in the PC's media store (`--full` also fetches it). `--layout` = three stills
  without liquid to check the camera first. Scene format: the script's docstring; example video/examples/fluid-milk-maze.json;
  notes and timings docs/FLUID-VIDEOS.md. Look at the sheet before using a clip. `--check`/`--plan` only count (cheap
  here at any size); scenes too big for the card or slower than `--timeout` are refused before sending. `--plan` also
  carries keys only a browser renderer plays (several characters, Swishi looks, props, solids that open, focus, arm keys); fluid.py
  refuses to send those to the PC (docs/FLUID-VIDEOS.md, "Keys for a browser renderer").
- `./voice/install.py [--script FILE]`: the walk-up voice recorder on a Windows PC ("Record voices" desktop icon).
  `./voice/clone.py --setup` once, then `./voice/clone.py [--only ID,...]`: AI copies of the recorded voices (Chatterbox, offline
  on the PC; Whisper checks every take, misread ones never become the reference, and the lines with the least vocal fry go first).
  `./voice/speak.py LINES.json --out DIR [--map speaker=voice] [--script FILE]`: narration in those voices; Whisper listens to
  each sentence and anything not heard word for word is said again with a new seed (up to --rounds 4; report.json).
  Misread tech words: spoken spellings in voice/lexicon.json, tried on the retries (`--respell auto|always|never`).
  `./voice/lipsync.py --setup` once, then `./voice/lipsync.py VOICE.wav... --out DIR [--text T...]`: mouth shapes for a
  talking character (Rhubarb Lip Sync on the PC; `<name>.json` mouthCues A-H/X; words from --text or `<name>.txt` beside
  the recording make them land right). Windows PC only. Shape table in the script's docstring.
  `./voice/describe.py LINES.json --out DIR [--rounds 4]`: lines in voices made from a written description (Ming-3.0-TTS 0.5B, MIT; voice/ming.json),
  the default for game voice lines; installs itself on the PC on first use; about 11 s per line on a 3090. Write numbers as words.
  Whisper checks each line like speak.py; misses are said again with a new seed (report.json per line; exit 1 if any still fail).
  `./voice/describe.py LINES.json --check-only DIR [--rounds 4]`: check existing DIR/<id>.wav files, redo only the misses.
  `./voice/tryvoice.py ENGINE LINES.json --voices VOICES.json --out DIR [--ref CLIP.wav --ref-text T]`: try another open voice
  engine (voice/engines.json: Qwen3-TTS, VoxCPM2, MOSS-TTS, Fun-CosyVoice3, ZONOS3-Mini; licences checked, weights pinned, one
  venv each) on the same lines, cloned from a clip, from a description or in a built-in voice; one take per line, same seed,
  Whisper words, seconds per line and peak graphics memory in DIR/report.json. `--install-only` installs on the test lane
  first (no GPU). `--listen DIR LINES.json [--gpu]` runs only the Whisper pass over takes made another way (CPU test lane;
  `--gpu` for more than a few minutes of audio). Windows PC only. config.json `"voice_store"` puts the venvs and weights on
  a roomy drive (never C:). The same seed gives the same take. Each engine's test results: its `"tested"` entry in
  engines.json (2026-12-10: Fun-CosyVoice3 cloned a narrator clip best, blind and by Whisper, at 3.7 GB).
- `python3 tools/model_watch.py --out DIR`: the week's trending new open models on Hugging Face per category (pictures, cutouts, audio, voice, 3D, video, depth), plus
  whatever ComfyUI added lately (Comfy-Org repacks, any kind), that
  are not ours, not copies, and not barred from commercial use; settings and ruled-out licences in tools/model_watch.json. Candidates for a side-by-side test, not picks.
  Voice recordings are personal: never commit, upload or paste them; they stay in voice/recordings and voice/refs.
- `./examples/try.py [spin|pictures|sounds|room|3d|all]`: end-to-end examples, each ending in a file to open (out/try/).
- `./mac/pcjob prune [--older-than 7d] [--legacy] [--yes]`: lists (removes, with `--yes`) finished jobs on the PC older than that
  whose results this Mac fetched (`fetch` leaves a `fetched` mark); `--legacy` also counts done/failed/timeout jobs from before
  2026-11-11. Never a running or cancelled job: a cancelled job's frames may be the only copy (`pcjob rm ID` once its owner agrees).
  It also lists `unsent` folders (a send that stopped part way: no `ready` file, nothing changed for an hour); no runner
  takes them, and `pcjob list` shows them as `unsent`, never `queued`.
- `./mac/pcjob ping | list | status ID | log ID | cancel ID | wake | sleep | cheap` (`cancel` on a queued job ends it
  within seconds, without starting it). `run` and `wait` ride out a PC that stops answering for up to 10 min
  (`LAZY_LINK_WAIT_GRACE` s) before giving up; the job keeps running on the PC either way.
  `sleep` (and the put-down after a job that woke the PC) sleeps or hibernates as config.json `"rest"` says
  (`--sleep`/`--hibernate` override), then does not check: an ssh or ping to a sleeping PC can wake it (Setup-PC turns the
  card's pattern wake off, so only the magic packet wakes it); `pcjob quiet` keeps every other check off it.
- `./mac/pcshare setup | keychain | check | mount [DIR]`: a folder on the Windows PC (D:\MacShare) that the Mac opens over
  SMB; `setup` puts a one-click admin shortcut on the PC's desktop for the user, `keychain` moves the share's random
  password into the Mac's keychain (never print it). What it changes and -Undo: pc/setup-share.ps1.
- `./mac/pcjob secret put|drop|has NAME`: a secret for one job, taken from the environment variable NAME (set by a key
  manager: `keydrop run NAME -- ...`), sent over ssh stdin to the PC's `secrets\` (job account only). Gated Hugging
  Face files (`"gated": "HF_TOKEN"` in models.json) do this by themselves: `keydrop run HF_TOKEN -- ./imagegen/imagegen.py fetch ...`.
  Never echo, print or pass a secret on a command line; accepting a gated model's terms is the user's step.
- `./mac/pcjob quiet HH:MM | off`: leave the PC alone until then (an overnight hibernate: any ssh can wake it). `run` waits;
  every other PC command exits 75 without touching the network. Respect a hold someone else set; ask before `quiet off`.
  Jobs already queued on the PC still start during it; `quiet HH:MM --pause` also pauses the PC's runners (one ssh, allowed
  under a hold: never `quiet off` just to add it). A waiting `run` sends after the hold stays off ~1 min.
- `./mac/pcjob pause HH:MM | off`: someone is using the PC: its runners start no job until then (jobs still go there and
  wait; a running job goes on). Before any GPU job the main runner also checks the card's free memory: a job needs
  `--vram-gb G` free (`pcjob run`; 0 = no GPU), else the whole card less 8 GB, and waits (looked at each minute) while
  other programs hold more (2026-12-02: an art job beside the owner's 19 GB model blacked out their screen).
  `pcjob list` and `wait` say why a job waits (`holding since HH:MM: ...`). A pause does not use up a queued job's
  `--queue-max` (two hours at most); a limit under 5 minutes means "start now or never" and still counts it.
  `./mac/pcjob pause HH:MM --lane main` holds only the main line (the big GPU jobs), while the test lane goes on; `pause off
  --lane main` lifts it. It is a hold of its own: a `pause` set and lifted meanwhile leaves it standing (Windows PC).
- **Give a small job an honest limit**: on a Windows PC a job with `--timeout 600` or less is short, and up to 10 minutes of short
  jobs run after each long job, before the long ones that wait (marked first or not). One that reaches its limit ends as a
  `timeout` whose error starts "too long for short": the job isn't faulty, send it again with a longer limit. imagegen
  pictures, `make sfx|audio|normals` and the voice tools set short limits for small batches and resend by themselves (quick_limit).
  `./mac/pcjob first ID` goes before the jobs without a mark; `first ID --top` before everything that waits, the last one
  marked first. Test: `pc/test-runner-short.ps1` on the PC, `imagegen/test_short_jobs.py` here.
- Voice and music jobs run at above-normal CPU priority on a Windows PC, so tests beside them cannot starve the card; every
  other job stays at normal. A hand-made job of that kind asks with `pcjob run DIR --priority auto` (Python: `priority="auto"`); never
  for a film render or Blender, which would starve the tests. Pictures do not ask: no gain on 2026-12-23 with 9 to 16 of 20 cores
  busy, not measured with every core busy. A recipe asks in models.json (`"priority": "auto"`). Off for every job: config.json `"gpu_priority": "normal"`.
  Tests: `pc/test-runner-priority.ps1` there, `imagegen/test_pcjob_priority.py` here.
- `./mac/pcjob sleep --keep-queue`: put the PC down with jobs still queued, once a `pcjob pause` holds them.
- Cheap electricity: `--cheap` on `pcjob run`, or `LAZY_CHEAP=1` before any command, holds the job until
  config.json `cheap_hours` (`"cheap_only": true` = every job). Use it for big batches that aren't urgent.

## Rules
- **Never sleep, restart or shut down the PC while someone is using it.** `pcjob sleep` checks;
  never work around it. A job that woke the PC puts it back to sleep by itself.
- Batch: one job with many asks, not many jobs. On Windows the runner keeps ComfyUI up between jobs (`warm.json`,
  pc/runner.ps1), so a job right after another skips the ~20 s start, and on the same model the ~5 s load too;
  a first job, or one after Blender/voice/10 idle minutes, still pays 15-55 s. Test: `pc/test-runner-warm.ps1` on the PC
  (holds: `pc/test-runner-hold.ps1` there, `imagegen/test_pcjob_hold.py` here; the open-job list that skips ended job
  folders: `pc/test-runner-open.ps1 -Jobs <jobs folder>` there, which also times the old full pass against it).
- Long jobs: run them in the background and wait for them to finish; don't poll in a tight loop.
- Look at every image you make before you use it (models drift toward famous characters and logos).
  Listen to, or at least measure, sounds before you ship them (new sounds often come out harsh): `imagegen/audio_check.py` measures them.
- Check a model's licence (`imagegen.py sizes`) before its output goes into something sold.
  Check the original publisher's licence for the WEIGHTS, not a repack's card (2026-12-17: Comfy-Org/MoGe is tagged MIT,
  but microsoft/MoGe licenses MoGe-2's weights CC BY-NC-SA 4.0). A file with `"blocked"` in models.json stops every
  recipe that loads it (`make` refuses before sending); today that is MoGe-2, so `make maps` and `make mesh` are off; since 2026-12-17 `bump` uses the Apache-2.0 `normals` recipes and 3D uses `make mesh_trellis`.
- Anything that needs admin on the PC is one line for the user to paste into an admin PowerShell.
  Never widen the firewall rule or make `lazylink` an administrator.
- config.json is personal (PC address, network card). Never commit it or paste it anywhere.
- Moving PC folders to another drive: leave no junction or link behind for a tool to read. Windows refuses links
  made by the `lazylink` account ("untrusted mount point", WinError 448, 2026-11-29), so a tool reading through one
  fails. Move only what nothing reads, copy and check before deleting, and note where it went.
- New model: add it to imagegen/models.json (official URL, size and sha256 from the Hugging Face API,
  licence), then `imagegen.py fetch`. ComfyUI templates become recipes with `imagegen.py convert`
  (generated files: rerun it, never hand-edit recipes/, except the hand-written moge_maps, tatami_normals and
  marigold_normals .api.json: ComfyUI has no template for them; their notes are in models.json "maps", "normals", "normals_scene"). convert needs Node 22 and Chrome on the PC.
- Before anything leaves the machine: `tools/privacy-scan.sh` (repo) and `tools/frame-scan.sh VIDEO` (videos).
- `"cheap_hours_auto": true` in config.json: keep `cheap_hours` right for the user. Ask once which electricity
  company and plan they have, or their town (never guess; it stays in config.json only). Look up that plan's
  time-of-use or off-peak hours on the company's own site, then write `cheap_hours`, plus `cheap_hours_note`
  (plan name, source link, date checked). Check again when the note is over 90 days old or the season changes.
  With no time-of-use plan, say so: every hour costs the same, so off-peak only helps the grid.
  If the utility is ComEd (Northern Illinois) or the plan is Octopus Agile (UK), set `cheap_feed` instead of fixed hours.
