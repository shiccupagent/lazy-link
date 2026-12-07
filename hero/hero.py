#!/usr/bin/env python3
"""hero.py - a game hero from a picture: front picture -> back picture -> 3D mesh (a few seeds) -> rigged on the PC's
Blender -> back gate -> game-size .glb. Everything heavy runs on the PC (imagegen + pcjob); the Mac only compares two
small pictures and writes the sheet.

  hero/hero.py make SPEC.json --out DIR      the whole recipe (about 7 min of PC time a seed)
  hero/hero.py rig MESH.glb [MESH.glb...] --out DIR [--poses]   rig meshes you already have (seconds each)
  hero/hero.py gate RIG_DIR BACK.png         score one rig's back against the back picture

SPEC.json (paths are relative to the spec file):
  {"name": "scout",
   "front": "scout-front.png",                      a cutout picture of the character facing you, arms a little out
   "front_ask": {"prompt": "...", "refs": [...]},   or: paint the front with imagegen (FLUX Klein; refs allowed)
   "back_prompt": "The same character seen from directly behind, ...",   painted from the front picture
   "seeds": [7, 11, 19], "faces": 5000, "texture": 2048, "px": 2048}

The back gate: the mesh model only sees the front, so the back is a guess (on 2026-12-06 one seed grew a black, broken
backpack; another a clean one). Each rig renders its back in flat texture colour; that render is compared with the back
picture: whole-silhouette overlap, and on the body band (where a backpack or cape sits) the worst colour gap and how much
of the picture's colour strength is left (a broken guess comes out grey). A seed passes when every number is inside GATE
below; the most colourful passing seed ships. Look at DIR/sheet.png too: the numbers catch the bad cases we have seen, not all.

Output: DIR/<name>.glb (the winner, textures at "px"), DIR/hero.json (seed, gate numbers, joints, bytes, timings) and
DIR/sheet.png. Bones are hip (root), neck, legL/kneeL/ankleL, legR/kneeR/ankleR, armL/elbowL, armR/elbowR: drive them
by turning each bone as much as your own skeleton's joint turned from rest (docs/HEROES.md).
"""
import argparse, json, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
IMAGEGEN = REPO / 'imagegen' / 'imagegen.py'
SHRINK = REPO / 'imagegen' / 'shrink_glb.py'
PCJOB = REPO / 'mac' / 'pcjob'
# Limits, from the 2026-12-06 pilot. Body band (40-70% of the height, where a backpack or cape sits) against the back
# picture: a clean back kept 0.83 of the picture's colour strength (worst cell 0.15 off); a broken grey-black backpack
# kept 0.21 (worst cell 0.25 off). Whole silhouettes overlapped 0.87 in both.
GATE = {'iou_min': 0.70, 'band_colour_max': 0.20, 'band_sat_min': 0.60}


def run(cmd, **kw):
    print('+', ' '.join(str(c) for c in cmd), flush=True)
    r = subprocess.run([str(c) for c in cmd], **kw)
    if r.returncode:
        sys.exit(f'hero: step failed ({r.returncode}): {cmd[0]} {cmd[1] if len(cmd) > 1 else ""}')
    return r


def paint(asks, out):
    """imagegen run: returns {name: cutout path}."""
    out.mkdir(parents=True, exist_ok=True)
    f = out / 'asks.json'
    f.write_text(json.dumps(asks, indent=1))
    run([sys.executable, IMAGEGEN, 'run', f, '--out', out])
    got = {}
    for a in asks:
        c = sorted(out.glob(f"{a['name']}__*-cutout.png"))
        if not c:
            sys.exit(f"hero: no cutout for {a['name']} in {out}")
        got[a['name']] = c[0]
    return got


def rig(meshes, out, poses=True):
    """One pcjob: rig.py on each mesh (Blender on the PC). Returns {stem: dir}."""
    job = out / 'rigjob'
    if job.exists():
        shutil.rmtree(job)
    job.mkdir(parents=True)
    shutil.copy(HERE / 'rig.py', job / 'rig.py')
    names = []
    for i, m in enumerate(meshes):
        shutil.copy(m, job / f'm{i}.glb')
        names.append((f'm{i}.glb', Path(m).stem.replace('__mesh', '')))
    flag = '' if poses else ' --no-poses'
    lines = ["$ErrorActionPreference = 'Continue'", '$out = $env:RENDER_OUT',
             "if (-not $env:BLENDER) { Write-Output 'HERO ERROR: no Blender on the PC'; exit 2 }", '$rc = 0']
    for f, stem in names:
        lines += [f"$o = Join-Path $out '{stem}'", 'New-Item -ItemType Directory -Force -Path $o | Out-Null',
                  f"& $env:BLENDER -b --factory-startup --python-exit-code 1 -P rig.py -- {f} $o{flag} 2>&1 | "
                  "Tee-Object -FilePath (Join-Path $o 'blender.log') | ForEach-Object { \"$_\" } | Select-String 'Error|Traceback|RIG'",
                  'if ($LASTEXITCODE) { $rc = $LASTEXITCODE }']
    lines.append('exit $rc')
    (job / 'job.ps1').write_text('\r\n'.join(lines) + '\r\n')
    fetched = out / 'rigs'
    run([sys.executable, PCJOB, 'run', job, '--name', 'hero-rig', '--vram-gb', '0', '--timeout', '1800', '--wait', '--fetch', fetched])
    return {stem: fetched / stem for _, stem in names}


def _norm(path, h=128, w=96):
    import numpy as np
    from PIL import Image
    im = Image.open(path).convert('RGBA')
    a = np.asarray(im)[:, :, 3] > 127
    ys, xs = np.nonzero(a)
    if len(ys) == 0:
        sys.exit(f'hero: {path} is empty')
    im = im.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    # same height, centred, same canvas: the silhouettes line up by their bounding boxes
    s = h / im.height
    im = im.resize((max(1, round(im.width * s)), h))
    can = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    can.paste(im, ((w - im.width) // 2, 0), im)
    arr = np.asarray(can).astype(float) / 255
    return arr[:, :, :3], arr[:, :, 3] > 0.5


def gate(render, picture):
    """Back render vs back picture: {'iou', 'band_colour', 'band_sat', 'pass'}."""
    import numpy as np
    rc, ra = _norm(render)
    pc, pa = _norm(picture)
    iou = (ra & pa).sum() / max(1, (ra | pa).sum())
    H, W = ra.shape
    y0, y1 = int(0.40 * H), int(0.70 * H)
    both = (ra & pa)[y0:y1]
    diffs = []
    for x in range(0, W, W // 6):
        m = both[:, x:x + W // 6]
        if m.sum() < 12:
            continue
        a = rc[y0:y1, x:x + W // 6][m].mean(0)
        b = pc[y0:y1, x:x + W // 6][m].mean(0)
        diffs.append(float(np.linalg.norm(a - b) / np.sqrt(3)))
    colour = max(diffs) if diffs else 1.0
    sat = lambda c, m: float((c.max(-1) - c.min(-1))[y0:y1][m[y0:y1]].mean())
    ratio = sat(rc, ra) / max(1e-6, sat(pc, pa))
    ok = iou >= GATE['iou_min'] and colour <= GATE['band_colour_max'] and ratio >= GATE['band_sat_min']
    return {'iou': round(float(iou), 3), 'band_colour': round(colour, 3), 'band_sat': round(ratio, 3), 'pass': bool(ok)}


def sheet(rows, back, out):
    from PIL import Image, ImageDraw
    H = 360
    cells = [(Image.open(back), 'back picture (the gate)')]
    for name, d, g in rows:
        for f, cap in (('gate-front.png', f'{name} front'), ('gate-back.png', f"{name} back: {'PASS' if g['pass'] else 'FAIL'} iou {g['iou']} colour {g['band_colour']} strength {g['band_sat']}")):
            if (d / f).exists():
                cells.append((Image.open(d / f), cap))
    W = sum(int(im.width * H / im.height) for im, _ in cells) + 12 * len(cells)
    s = Image.new('RGB', (W, H + 40), '#eef1f4')
    dr = ImageDraw.Draw(s)
    x = 0
    for im, cap in cells:
        im = im.convert('RGBA')
        w = int(im.width * H / im.height)
        im = im.resize((w, H))
        s.paste(im, (x, 0), im)
        dr.text((x + 4, H + 8), cap, fill='#1d2733')
        x += w + 12
    s.save(out)


def matte(glb, roughness=0.82):
    """Rewrites a .glb's materials in place as matte: no metal (glTF's metallic factor is 1, so the mesh model's map
    made the first hero 0.45 metal and its shaded side near black in a game), a fixed roughness, no AO map."""
    import struct
    b = Path(glb).read_bytes()
    n = struct.unpack('<I', b[12:16])[0]
    j = json.loads(b[20:20 + n])
    for m in j.get('materials', []):
        pbr = m.setdefault('pbrMetallicRoughness', {})
        pbr.pop('metallicRoughnessTexture', None)
        pbr['metallicFactor'] = 0.0
        pbr['roughnessFactor'] = roughness
        m.pop('occlusionTexture', None)
    js = json.dumps(j, separators=(',', ':')).encode()
    js += b' ' * (-len(js) % 4)
    rest = b[20 + n:]
    body = struct.pack('<I', len(js)) + b'JSON' + js + rest
    Path(glb).write_bytes(b[:8] + struct.pack('<I', 12 + len(body)) + body)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('make'); m.add_argument('spec'); m.add_argument('--out', required=True)
    r = sub.add_parser('rig'); r.add_argument('meshes', nargs='+'); r.add_argument('--out', required=True); r.add_argument('--poses', action='store_true')
    g = sub.add_parser('gate'); g.add_argument('rigdir'); g.add_argument('back')
    a = ap.parse_args()
    if a.cmd == 'gate':
        print(json.dumps(gate(Path(a.rigdir) / 'gate-back.png', a.back)))
        return
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if a.cmd == 'rig':
        dirs = rig([Path(x).resolve() for x in a.meshes], out, a.poses)
        print(json.dumps({k: str(v) for k, v in dirs.items()}, indent=1))
        return
    spec_path = Path(a.spec).resolve()
    spec = json.loads(spec_path.read_text())
    base = spec_path.parent
    name = spec['name']
    t = {}
    t0 = time.time()
    pics = out / 'pictures'
    pics.mkdir(parents=True, exist_ok=True)
    if spec.get('front'):
        front = pics / f'{name}-front.png'
        shutil.copy(base / spec['front'], front)
    else:
        ask = {'name': f'{name}-front', 'w': 1536, 'h': 1536, 'seed': 3, 'cutout': True, **spec['front_ask']}
        ask['refs'] = [str((base / r).resolve()) for r in ask.get('refs', [])]
        for r in ask['refs']:
            shutil.copy(r, pics / Path(r).name)
        ask['refs'] = [Path(r).name for r in ask['refs']]
        front = paint([ask], pics)[f'{name}-front']
    back_ask = {'name': f'{name}-back', 'refs': [front.name], 'w': 1536, 'h': 1536, 'seed': spec.get('back_seed', 5), 'cutout': True,
                'prompt': spec['back_prompt']}
    back = paint([back_ask], pics)[f'{name}-back']
    t['pictures_s'] = round(time.time() - t0)
    t1 = time.time()
    meshes = out / 'meshes'
    meshes.mkdir(exist_ok=True)
    shutil.copy(front, meshes / 'front.png')
    asks = [{'name': f'{name}-s{sd}', 'image': 'front.png', 'params': {'faces': spec.get('faces', 5000), 'texture': spec.get('texture', 2048), 'seed': sd}}
            for sd in spec.get('seeds', [7, 11])]
    (meshes / 'asks.json').write_text(json.dumps(asks, indent=1))
    run([sys.executable, IMAGEGEN, 'make', 'mesh', meshes / 'asks.json', '--out', meshes])
    t['meshes_s'] = round(time.time() - t1)
    t2 = time.time()
    dirs = rig([meshes / f"{x['name']}__mesh.glb" for x in asks], out, poses=spec.get('poses', True))
    t['rig_s'] = round(time.time() - t2)
    rows = []
    for stem, d in dirs.items():
        g = gate(d / 'gate-back.png', back)
        rows.append((stem, d, g))
        print(f"gate {stem}: {'PASS' if g['pass'] else 'FAIL'} {g}")
    sheet(rows, back, out / 'sheet.png')
    good = sorted([r for r in rows if r[2]['pass']], key=lambda r: (-r[2]['band_sat'], r[2]['band_colour'], -r[2]['iou']))
    report = {'name': name, 'gate_limits': GATE, 'seeds': {s: g for s, _, g in rows}, 'timings': t}
    if not good:
        (out / 'hero.json').write_text(json.dumps(report, indent=1))
        sys.exit(f'hero: no seed passed the back gate; see {out / "sheet.png"} (try other seeds or a clearer back picture)')
    stem, d, g = good[0]
    glb = out / f'{name}.glb'
    run([sys.executable, SHRINK, d / 'rigged.glb', glb, '--px', str(spec.get('px', 2048))])
    matte(glb)
    report.update({'winner': stem, 'glb': glb.name, 'bytes': glb.stat().st_size, 'joints': json.loads((d / 'joints.json').read_text()).get('joints')})
    (out / 'hero.json').write_text(json.dumps(report, indent=1))
    print(f'hero: {glb} ({glb.stat().st_size / 1e6:.2f} MB), seed {stem}, sheet {out / "sheet.png"}')


if __name__ == '__main__':
    main()
