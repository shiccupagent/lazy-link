# Liquid videos (video/fluid.py)

A short vertical clip of a liquid flooding a little maze, with a character standing in it: the kind of fluid-sim clip
that does well as a Short. A CPU fluid bake of a clip like this takes hours; here the liquid is simulated on the PC's
NVIDIA graphics card in minutes, and the whole clip (sim, surface, render, encode) is one command.

```bash
./video/fluid.py video/examples/fluid-milk-maze.json --check                    # plan only: grid, particles, steps
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk --layout    # three stills, no liquid (about a minute)
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk --quality draft   # a quick look
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk             # the clip (normal quality)
./video/fluid.py video/examples/fluid-milk-maze.json --out out/milk --engine eevee   # the same, drawn with EEVEE (fast)
./video/fluid.py video/examples/fluid-milk-maze.json --plan plan.json           # the planned set as JSON, for other renderers
```

You get `preview.mp4` (half size), `sheet.jpg` (ten frames, 5x2), `poster.jpg`, `result.json` and the logs. The
full-size MP4 (1080x1920, 30 fps, H.264) goes into the PC's media store, named like `pcjob put` names files;
`result.json` says `"video": "media:<name>"`. `--full` brings it back too. Particle and mesh files (several GB for a
10 s clip) stay in the job's folder on the PC and are deleted with the job.

## What happens on the PC

| Step | Tool | Notes |
|---|---|---|
| character | Blender | a `.blend` is appended, a `.glb` imported (without its custom `_NAME` vertex attributes: Blender 5.1's importer fails at random on two of different widths, as on a page-exported bear), or a build script runs (`-P script.py`) and its result is saved |
| set | Blender (`pc/fluid_blender.py`, stage `scene`) | glossy maze walls with bevelled edges, the slab, a pebble ground, sky and sun, the camera; the character is scaled to `height`, put on its spot, animated, and its mesh is exported at every frame for the liquid to hit |
| liquid | NVIDIA Warp (`pc/fluid_sim.py`) | MLS-MPM on the GPU: weakly compressible, viscous; the maze is an exact box distance field, the character a triangle mesh refitted every substep (winding-number inside test, so open meshes work) |
| surface | splashsurf (`pysplashsurf`) | one smoothed triangle mesh per frame, made in two worker processes while the sim is still running |
| frames | Blender Cycles, or EEVEE with `--engine eevee` | Cycles: OptiX (CUDA, Metal or CPU elsewhere), adaptive sampling, Open Image Denoise on the GPU, persistent data. EEVEE: screen-space ray tracing and global light, soft shadows; much faster, a little less real. Both AgX Medium High Contrast |
| video | ffmpeg | NVENC when the PC has it (else x264), plus the preview, sheet and poster |

`pc/fluid_run.py` runs the steps and times each one (`result.json` → `timings`, and `clock` with each step's start and
end). While it runs the PC logs the graphics card's power draw (nvidia-smi) and the processor's load (typeperf);
`power.json` beside the results gives the watt-hours, in all and by step (`video/power.py`; the processor's share is an
estimate from its load, since Windows has no standard power reading for it). The solver's Python packages live in
their own venv on the PC (`video/fluid.json` → `pip`); the first job installs them, and changing the pins reinstalls.

## The scene file

The full format is in the docstring of `video/fluid.py`; `video/examples/fluid-milk-maze.json` is a complete one.
Maze rows use `#` for wall blocks, `.` or a space for open floor, `~` for floor that starts under liquid, and letters for
named spots (`S` where a pipe pours, `C` where the character stands). Quality levels (`fluid.json`):

| quality | grid cell | particle spacing | Cycles samples | EEVEE samples | render size |
|---|---|---|---|---|---|
| draft | 10 mm | 5 mm | 16 | 16 | 540x960 |
| normal | 6 mm | 3 mm | 48 | 64 | 1080x1920 |
| high | 4.5 mm | 2.25 mm | 96 | 128 | 1080x1920 |

Liquids (`fluid.json` → `liquids`) carry the solver's numbers (viscosity in Pa*s, density, how much a stretched surface
pulls back, friction on walls) and the look (colour, roughness, coat, subsurface, see-through and its absorption).
Motions (`fluid.json` → `motions`) are key lists for the character's root and for Rigify-style bone names (`spine`,
`chest`, `neck`, `head`, ...), looped; a file's own action plays with `"action": "<name>"`.

`"solids"` adds boxes anywhere in the set: a shelf over the character's head, a honeycomb, a lid. They are solid to the
liquid and drawn in their own colour. Give each one `"min"` and `"max"` corners, or `"at"` (a spot letter or `[x, y]`),
`"size": [w, d, h]` and `"z"` (its bottom). `"colour"` (`#c8902a`), `"gloss"` (0.4, 0 matte to 1 shiny) and `"bevel"`
(0.004 m) are optional. A row of boxes with gaps between them makes a shelf with holes for liquid to drip through:

```json
"solids": [{"min": [-0.15, -0.15, 0.40], "max": [-0.03, 0.08, 0.42], "colour": "#c8902a", "gloss": 0.6},
           {"at": "C", "size": [0.05, 0.05, 0.02], "z": 0.40}]
```

A pipe above the solids (an emitter with a high `"z"`) or a block of liquid on the shelf (`"type": "block"` with
`"min"` and `"max"` just above it) drips down onto whatever is below.

The character can also be a Swishi described by its look, for a browser renderer that reads `--plan` and builds the
character the way the games do: `"character": {"look": {"outfit": "farmer"}, "at": "C", "height": 0.32}`. The look is any partial
look object, `{"outfit": "<outfit id>"}` or `{"seed": 7}` for a random one (`"seed": 7` on the character is the
same). Such a scene plans and checks, but fluid.py will not send it to the PC, which has no way to build it; export it
as a `.glb` from that renderer and give `"file"`.

### Keys for a browser renderer

`--plan` also carries keys that only a browser renderer plays. fluid.py plans and checks them, but refuses to send a
scene that uses them to the PC, and `--check` says why.

| key | what it does |
|---|---|
| `"characters": [...]` | several characters, each like `"character"`, in place of it; `"at"` takes `[x, y, z]`, so one can stand on a roof |
| `"props": [{"file", "at", "height" or "scale", "rot", "collide"}]` | models from `.glb` files, stood on their spot and fitted to `"height"`; `"collide"` is `"box"` (the default), `"sphere"` or `"none"`. `"path"`: `[{"t", "at", "rot"}, ...]` moves it smoothly through those keys (a car driving off; its solid is its box). `--plan` copies each file beside the plan, over any file of the same name |
| solid `"open": seconds` | the box is taken away at that time: a tank wall that gives way, a gate. With a block of liquid behind it, it is also how a renderer without pipes makes a stream |
| motion key `"arms"` | aims the arms: `{"R": [out, forward, up]}` for a straight arm, or `{"R": [[upper arm], [forearm]]}` for a bent one, in the character's own frame with z up (the same numbers on `"L"` and `"R"` are mirror images). An arm a key leaves out hangs at rest; keys ease into each other like the rest of a motion. `"motion": "wave"` waves the right hand. The page's stats line gives each character's hand positions at the start (`hands`, plan metres), for putting a prop in a hand |
| solid `"show": false` | an unseen wall the liquid still meets (the PC job honours this one) |
| `"cats": [...]` | kittens: `{"at", "facing", "size", "coat", "wet", "dry", "acts"}` (`"wet"`: 0 dry to 1 soaked at the start). Coats: brown-tabby, orange-tabby, grey-tabby, cream, black, tuxedo, calico. `"acts"`: `[{"t": 0, "pose": "sit", "do": "lookup"}, ...]`; poses stand, sit, lie, walk (with `"speed"` m/s and `"turn"` degrees a second), hop (down `"drop"` metres, `"reach"` forward: a real fall that lands about 0.5 s in); `"do"` idle, lookup, lap, lick (a paw), wash (the face), groom (the back), shake, noses, steer. Each act eases into the next. The fur gets wet where the liquid touches it (darker, flatter, clumped, shiny; milk leaves it milky), drips from low points, throws drops when the cat shakes, and dries back over `"dry"` seconds (20). The body is solid to the liquid, part by part, as it moves. `"ride": i` puts the cat in prop i, so it goes where the prop goes |
| camera `"focus": {"cat": i}` | sharp on that cat's eyes |
| camera `"focus"` | metres, `"target"` (the point the camera looks at) or `{"character": i}`. A browser renderer blurs by `"fstop"` only when `"focus"` is given; the PC job focuses on the target, or at those metres |
| light `"colour"` | the sun's colour (default `#fff4e6`; both renderers). A low sun such as `"sun": [250, 12]` with `"colour": "#ffb469"` is golden hour |
| liquid `"browser"` | the browser look: `colour` (its own colour over the liquid's), `milky` (0 clear, 1 an opaque milk-like body), `scattering`, `attenuation` (metres), `env`, `thickness` (how thick it flows), `visc` (a light per-step blend, 0.012 by default), `stick` (how hard it clings to characters, 0.3 by default; honey has 300, 0.1 and 1: a gold rope that coats a head, where 20 fell as a thin clear thread), `tension` (cohesion, 0.12 by default; 0 for a pipe a few mm wide, whose sub-millimetre drops it flings across the set as spray), `film` (the least colour a thin coat keeps, as a depth in attenuation lengths; honey 0.9, so a coat on a face reads amber, not clear), `diffuse` (0-1, how much a milky body blurs what is seen through it), `glow` (extra depth, in attenuation lengths, of the light a clear liquid scatters back: honey over a blue shirt reads amber, not green), `rough` (surface roughness, over 0.6x the liquid's own), `shine` (the sun highlight's strength, 1 by default). The browser page's filmed mode picks its own defaults for these four and `film` (milk: dimmer body, broader and 8x stronger highlight); a key set here wins. Milk, honey and water have them in fluid.json; a scene changes one key and keeps the rest. A browser renderer tints by depth (colour to the power path / attenuation), so a short attenuation or an orange colour turns thick liquid red: honey's browser colour is #f5c758 at 0.03 m |

Times in a plan (motions, `"open"`) are simulation seconds.

## On this computer

Nothing heavy runs here. `--check` and `--plan` only do arithmetic: particles are counted, never built, so even a
pool of hundreds of millions plans in about 30 MB and a fraction of a second. As a backstop, a fluid.py run that
holds more than 1.5 GB on this computer stops itself (exit 4; `FLUID_LOCAL_GB` moves the line). Before sending,
fluid.py refuses a scene that needs more graphics memory than `gpu_gb_max` in fluid.json (21 GB, for a 24 GB card)
or whose `minutes_rough` (simulation and surfaces on an RTX 3090, scaled from a measured run) is longer than
`--timeout`. `--check` prints both numbers and says why a scene would not be sent.

## Tips

- Check the camera with `--layout` before a full run; it costs about a minute.
- Real scale matters: liquid at the scale of a cat or a teddy bear splashes in big drops, which is the look these clips
  have. Keep the character 0.25-0.4 m tall and maze cells about 0.1-0.15 m.
- A pipe that pours fast needs a stiffer liquid: the sound speed is set from the fastest inflow or fall, so substeps grow
  with it. `--check` prints the step count before anything is sent.
- The character's collision mesh is every mesh in it (hair curves are not); `no_collide` drops parts by name.

## The look: specks and shade

Each particle that flies off alone becomes its own little round blob in the surface, so spray reads as white sugar
and drops resting on a character's hat as beads (2026-11-30). `"min_piece"` (video/fluid.json "mesh", in particle
radii, 16 by default) leaves every piece of a frame's surface that is smaller across than that out of the picture;
the liquid itself keeps those particles. On a 3 s milk maze with 2.4 million particles, a frame had 2,900 to 5,100
loose pieces, most of them 4-6 radii across (single particles); 16 left out 2,800 to 4,900 of them (8-15% of the
triangles) in under a second a frame and cleared the hat, while the splash itself kept its shape. Faster streaks
of a few drops stay, longer than 16 radii. 0 keeps every piece.

In shade, EEVEE lights milk mostly with the blue sky, so it came out bluish grey. Milk's `"glow": 0.35` (a little
light of its own, in its colour) brings it back to milk white and hides the grain of thin layers; more subsurface
scattering made no difference.

## Timings

Measured on an RTX 3090 (24 GB) with an i5-13600K, Blender 5.1.2: a 10 s clip at 30 fps, 1080x1920, `--quality normal
--engine eevee`, about 740,000 particles (a milk maze like the example, 2026-11-29). The processor's share is estimated
from its load (`power.json`).

| step | minutes | graphics card Wh | processor Wh (estimate) |
|---|---|---|---|
| scene (Blender builds the set) | 0.05 | 0.1 | 0.0 |
| simulation (Warp, 70 substeps a frame) | 3.0 | 11.4 | 2.3 |
| surfaces (splashsurf, on the processor) | 17.1 | 5.3 | 10.0 |
| frames (EEVEE, 64 samples, about 1.6 s a frame) | 7.8 | 24.1 | 3.9 |
| encode | 0.05 | 0.0 | 0.0 |
| **all** | **28** | **40.9** (average 89 W, peak 253 W) | **16.3** |

The surfaces step is the slow one: splashsurf runs on the processor while the graphics card waits. A scene's
`"mesh"` key changes it per scene (2026-11-30): `"workers"` (1-8 frames meshed at once), and any splashsurf setting
from video/fluid.json "mesh" in particle radii. This run's milk read grainy, like snow: a longer `"smoothing_length"`
(2.0 now) and more `"smoothing_iters"` (20) smooth it, a bigger `"cube_size"` (0.9) is faster and coarser. Example:
`"mesh": {"smoothing_length": 2.6, "smoothing_iters": 40, "workers": 6}`. Fewer particles (`draft`) also shortens it.
Cycles was not timed on this scene.

A bigger run with that example (2026-11-30): a browser maze scene scaled to a quarter of its size, `normal`, EEVEE,
10.6 s (318 frames), 2.4 million particles, 151 substeps a frame. 84 minutes in all: simulation 22, then 52 more
waiting for the surfaces (56 s a frame each, 2.1 million triangles, 6 at once: no faster per particle than 2
workers), frames 10 (1.9 s each). Graphics card 133 Wh, processor about 52 Wh. A browser renderer
(see "Keys for a browser renderer" above) filmed the same scene with 400,000 particles in 81 s for
3.5 Wh, and looked better at phone size: for short vertical clips, use that. This pipeline is for when a
real surface, real reflections and Blender's lights matter more than the time. `--check`'s `minutes_rough` now
counts that run (it said 42 minutes for it before; it says 76 now).

## Licences

NVIDIA Warp: Apache-2.0. splashsurf / pysplashsurf: MIT. numpy: BSD. Blender: GPL (a tool; the frames you render are
yours). All free for commercial use; nothing here is paid or non-commercial.
