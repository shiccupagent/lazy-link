#!/usr/bin/env python3
"""audio_check.py - the "never harsh" gate for generated sounds, plus a soundboard to listen to.

  audio_check.py DIR [--frequent a,b,...] [--tonal a,b,...] [--fix OUTDIR [--loop a,b,...] [--music a,b,...] [--swell a,b,...]]

For every .mp3/.wav/.flac/.ogg in DIR: length, loudness (LUFS; a clip under 0.4 s is measured tiled), true peak, spectral centroid and the share of
energy above 4 kHz. Gate: sounds that fire often need centroid <= 2.5 kHz and a >4 kHz share <= 15%; the rest need
centroid <= 4 kHz and <= 25%. --frequent names the sounds that fire often (the part of the file name before the
first "__"). Writes DIR/soundboard.mp3 (every sound in a row, 0.7 s apart) and DIR/check.json.
Rings: a --frequent sound that holds one pitch 0.3 s or more, like a bell, also fails (check.json "why": ["rings"];
ringing() says how it is measured; every row has tone_held_s and tone_hz). An audio model can turn a footstep or a
dig into a ding: Swish Craft's glass steps (2026-11-17) passed the brightness gate, shipped, and rang on ice.
On 1354 game sounds, footsteps, digs and knocks held a pitch 0.01 s at the median and 0.10 s at the 90th percentile;
chimes, horns and coins 0.3-2 s. --tonal a,b names frequent sounds meant to ring (chimes, pickups, UI blips, stingers);
--music tracks are never checked for it. No filter fixes a ring: make new takes.

--fix also writes game-ready copies to OUTDIR (.mp3): silence trimmed, a one-shot started on its hit (below), short fades, shelf cut above 6 kHz and a
3-4 kHz dip, loudness -18 LUFS with a -1 dBFS ceiling; the fixed copies are checked again.
A take that still fails gets the highest low-pass cutoff that passes; OUTDIR/fix.json lists each copy's
cutoff (lowpass_hz, null = none) so a picker can prefer the least-cut take.
One-shots (not --loop, not --music) start 50 ms before their first 5 ms window at a quarter of their loudest window
(150 ms for the --swell names, e.g. a whoosh); a cut under 20 ms is skipped. A quiet lead-in above -40 dB used to
survive and the hit landed 0.4-0.8 s late in the game (ChipForge/DressForge 2026-11-06). A quarter, not a half,
keeps the first knock of a double tap.
--loop names sounds that repeat in the game (engine hum, ambience, a music bed): only the silence padded onto the
ends is cut (10 ms windows more than 40 dB under the peak; looped, it is a dropout every time round), no fades; the tail is
crossfaded into the head (equal power, 0.25 s, 1 s for music) and the copy starts on an upward zero crossing, so it
wraps with no dip or click. The EQ runs over three copies in a row and the middle one is kept, so the filters
have settled at both ends. --music names tracks that stay stereo, at -16 LUFS, as 192 kbps mp3.

Needs ffmpeg on the PATH and numpy (pip3 install numpy). Nothing else.
"""
import argparse, json, subprocess, sys
from pathlib import Path

try:
    import numpy as np
except ImportError:  # --help works without numpy; the real run checks it in main()
    np = None

SR = 44100
EXTS = (".mp3", ".wav", ".flac", ".ogg")


def decode(path, channels=1):
    """float32 samples at SR: shape (n,) mono, (n, 2) stereo."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", str(channels), "-ar", str(SR), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    return x.reshape(-1, channels) if channels > 1 else x


def loop_crossfade(x, xf):
    """x made to repeat with no gap: its first xf samples blend (equal power) with the xf samples after the loop
    point, so the last kept sample runs on into the sound's own continuation. Returns len(x) - xf samples, or None
    when x is too short for that crossfade."""
    keep = len(x) - xf
    if xf < 1 or keep < 2 * xf:
        return None
    out = x[:keep].copy()
    t = np.linspace(0.0, np.pi / 2, xf, endpoint=False).reshape((xf,) + (1,) * (x.ndim - 1))
    out[:xf] = out[:xf] * np.sin(t) + x[keep:] * np.cos(t)
    return out


def sound_span(x, below=40, win=0.01):
    """(start, end) samples of x from its first to its last 10 ms window whose RMS is within `below` dB of the
    loudest sample: the silence a model pads onto the ends goes, quiet tails and breaths inside stay."""
    m = np.abs(x).max(axis=1) if x.ndim == 2 else np.abs(x)
    w = max(1, int(win * SR))
    n = len(m) // w
    if n == 0:
        return 0, len(m)
    rms = np.sqrt((m[:n * w].reshape(n, w) ** 2).mean(axis=1))
    on = np.nonzero(rms > m.max() * 10 ** (-below / 20))[0]
    if not on.size:
        return 0, len(m)
    return int(on[0]) * w, len(m) if on[-1] == n - 1 else (int(on[-1]) + 1) * w


def rotate_to_zero(y, keep):
    """One period of the 3x tiled loop y, from the middle copy, starting at its first upward zero crossing
    (an mp3 starts from silence, so a loop that starts mid-wave clicks on every restart)."""
    m = y.mean(axis=1) if y.ndim == 2 else y
    seg = m[keep:2 * keep]
    hits = np.nonzero((seg[:-1] < 0) & (seg[1:] >= 0))[0]
    a = keep + (int(hits[0]) + 1 if hits.size else 0)
    return y[a:a + keep]


def _loudnorm(inp, data=None):
    r = subprocess.run(["ffmpeg", "-hide_banner", *inp, "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                       input=data, capture_output=True)
    err = r.stderr.decode(errors="replace")
    j = json.loads(err[err.rindex("{"):err.rindex("}") + 1])
    return float(j["input_i"]), float(j["input_tp"])


def loudness(path):
    """(integrated LUFS, true peak dBTP). A clip shorter than one 400 ms gating block has no integrated loudness
    (ffmpeg says -inf), so it is measured tiled end to end to 3 s instead: the mean square stays the same, so the
    value is the clip's own loudness (padding with silence would read it too quiet). Digital silence stays -inf."""
    lufs, tp = _loudnorm(["-i", str(path)])
    if lufs != float("-inf"):
        return lufs, tp
    ch = int(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
                             "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip() or 1)
    x = decode(path, ch)
    if len(x) == 0 or not np.abs(x).max():
        return lufs, tp
    reps = -(-3 * SR // len(x))
    y = np.tile(x, (reps, 1) if ch > 1 else reps)
    lufs, _ = _loudnorm(["-f", "f32le", "-ar", str(SR), "-ac", str(ch), "-i", "-"],
                        np.ascontiguousarray(y, dtype=np.float32).tobytes())
    return lufs, tp


def spectrum(x):
    """(spectral centroid in Hz, share of energy above 4 kHz) of the non-silent part of x."""
    x = x[np.abs(x) > 1e-4 * max(1e-9, np.abs(x).max())] if len(x) else x  # ignore digital silence
    if len(x) < 1024:
        return 0.0, 0.0
    win = 2048 if len(x) >= 2048 else 1024  # very short clips (a 0.03 s shell click) get the smaller window
    frames = np.lib.stride_tricks.sliding_window_view(x, win)[::win // 2] * np.hanning(win)
    p = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).sum(axis=0)
    f = np.fft.rfftfreq(win, 1 / SR)
    return float((f * p).sum() / p.sum()), float(p[f > 4000].sum() / p.sum())


RING_HOLD = 0.3   # seconds one pitch may hold before a sound counts as a ring (see ringing)


def ringing(x):
    """How much a sound is one pure pitch, like a bell: (held, pitch, prom). Per 46 ms frame (11.6 ms apart) within
    60 dB of the loudest frame (still heard in a quiet room): the strongest peak between 200 Hz and 8 kHz, over the
    median of its neighbours (a third of an octave each side, the peak's own 5 bins left out). held = the longest run
    of frames whose peak is 10x its neighbours or more on one pitch (within 3%, or 1.5 bins; one frame may drop out),
    in seconds; pitch = that run's Hz; prom = the 90th percentile of the ratio over the frames within 30 dB.
    Neighbours, not the whole spectrum: a deep thud's low hump is far above the median of the whole band too, so
    whole-clip peak/median fails half of all game sounds. 60 dB, not 30: Swish Craft's glass step 2 hits with a
    thud, and its 732 Hz ding then rings for 1.1 s between 14 and 60 dB under it (2026-12-20).
    Measured on 1354 game sounds: footsteps, digs and knocks hold a pitch 0-0.2 s; chimes, horns and coins 0.3-2 s."""
    win, hop = 2048, 512
    x = np.asarray(x, dtype=np.float64)
    if len(x) < win:
        x = np.pad(x, (0, win - len(x)))
    fr = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
    rms = np.sqrt((fr ** 2).mean(axis=1))
    if not rms.max():
        return 0.0, 0.0, 0.0
    heard = np.nonzero(rms > rms.max() * 10 ** (-60 / 20))[0]
    mag = np.abs(np.fft.rfft(fr[heard] * np.hanning(win), axis=1))
    f = np.fft.rfftfreq(win, 1 / SR)
    lo, hi = np.searchsorted(f, 200), np.searchsorted(f, 8000)
    prom, pitch = np.zeros(len(heard)), np.zeros(len(heard))
    for i, m in enumerate(mag):
        j = lo + int(m[lo:hi].argmax())
        a, b = np.searchsorted(f, f[j] / 2 ** (1 / 3)), np.searchsorted(f, f[j] * 2 ** (1 / 3))
        nb = np.concatenate([m[a:j - 2], m[j + 3:b]])
        prom[i], pitch[i] = (m[j] / (np.median(nb) + 1e-12) if nb.size else 0.0), f[j]
    near = lambda p, q: abs(p - q) <= max(0.03 * q, 1.5 * SR / win)
    held, held_hz = 0, 0.0
    start = last = tone = None   # current run: first and last frame (indices into heard), its pitch
    for i in range(len(heard)):
        if prom[i] < 10:
            continue
        if tone is not None and near(pitch[i], tone) and heard[i] - heard[last] <= 2:   # one frame may drop out
            last = i
        else:
            start = last = i; tone = pitch[i]
        n = heard[last] - heard[start] + 1
        if n > held:
            held, held_hz = n, tone
    loud = rms[heard] > rms.max() * 10 ** (-30 / 20)
    return float(held * hop / SR), float(held_hz), float(np.percentile(prom[loud], 90)) if loud.any() else 0.0


def check(files, frequent, tonal=frozenset()):
    rows = []
    for p in files:
        x = decode(p)
        lufs, tp = loudness(p)
        cen, hf = spectrum(x)
        name = p.stem.split("__")[0]
        often = name in frequent
        lim_c, lim_h = (2500, 0.15) if often else (4000, 0.25)
        harsh = not (cen <= lim_c and hf <= lim_h)
        held, hz, prom = ringing(x)
        ring = bool(often and held >= RING_HOLD and name not in tonal)
        why = [w for w, bad in (("harsh", harsh), ("rings", ring)) if bad]
        rows.append({"file": p.name, "seconds": round(len(x) / SR, 2), "lufs": round(lufs, 1), "true_peak": round(tp, 1),
                     "centroid_hz": round(cen), "hf_share": round(hf, 3), "frequent": often,
                     "tone_held_s": round(held, 2), "tone_hz": round(hz), "tone_prom": round(prom, 1),
                     "tonal_ok": name in tonal, "rings": ring, "why": why, "pass": not why})
        print(f"{p.name:34} {len(x)/SR:5.2f} s  {lufs:6.1f} LUFS  peak {tp:5.1f}  centroid {cen:5.0f} Hz  >4k {hf*100:4.1f}%  "
              f"holds {hz:4.0f} Hz {held:4.2f} s  {'often ' if often else ''}"
              f"{' '.join(w.upper() for w in why) or 'PASS'}")
    return rows


def soundboard(files, out):
    gap = ["-f", "lavfi", "-t", "0.7", "-i", "anullsrc=r=44100:cl=mono"]
    args, parts = [], []
    for i, p in enumerate(files):
        args += ["-i", str(p)] + gap
        parts += [f"[{2*i}:a]aresample=44100,aformat=channel_layouts=mono[a{i}]", f"[{2*i+1}:a]anull[g{i}]"]
    chain = "".join(f"[a{i}][g{i}]" for i in range(len(files)))
    flt = ";".join(parts) + f";{chain}concat=n={2*len(files)}:v=0:a=1[out]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", flt, "-map", "[out]", "-q:a", "2", str(out)], check=True)


CLEAR, LEAD, SWELL_LEAD, MIN_CUT = 0.25, 0.05, 0.15, 0.02   # first_event: see the top


def first_event(env, lead=LEAD):
    """Sample a one-shot should start at: `lead` s before its first 5 ms window at CLEAR of its loudest window;
    0 when that is under MIN_CUT from the start or the sound is silent. env = |x| (mono) or its per-sample max."""
    w = int(0.005 * SR)
    n = len(env) // w
    if n == 0:
        return 0
    rms = np.sqrt((env[:n * w].astype(np.float64).reshape(n, w) ** 2).mean(axis=1))
    if rms.max() <= 0:
        return 0
    start = max(0, int(np.argmax(rms >= CLEAR * rms.max())) * w - int(lead * SR))
    return start if start >= int(MIN_CUT * SR) else 0


def fix(files, outdir, frequent=frozenset(), loops=frozenset(), music=frozenset(), swells=frozenset()):
    """Game-ready copy: trim silence (relative to the sound's own peak), 5 ms fade-in / 30 ms fade-out,
    shelf cut above 6 kHz and a dip at 3-4 kHz (the audio rules). If it still fails the never-harsh gate, a
    low-pass is lowered (bisected) to the highest cutoff that passes. Then gain to -18 LUFS (clips under 0.4 s
    measured tiled, see loudness) without letting the peak pass -1 dBFS.
    loops / music: names (before "__") of sounds that repeat, and of stereo tracks (-16 LUFS, 192k); see the top."""
    outdir.mkdir(parents=True, exist_ok=True)
    done, report = [], {}
    for p in files:
        name = p.stem.split("__")[0]
        is_loop, is_music = name in loops, name in music
        ch = 2 if is_music else 1
        x = decode(p, ch)
        env = np.abs(x).max(axis=1) if ch > 1 else np.abs(x)
        if env.size == 0 or env.max() == 0:
            print(f"{p.name}: silent, nothing to fix")
            continue
        keep = 0
        if is_loop:
            a, b = sound_span(x)  # Stable Audio pads a short ask with digital silence; looped, it is a dropout
            if b - a < len(x):
                print(f"{p.name}: {a / SR:.2f} s of silence off the start, {(len(x) - b) / SR:.2f} s off the end")
            x = loop_crossfade(x[a:b], int((1.0 if is_music else 0.25) * SR))
            if x is None:
                print(f"{p.name}: too short to loop, skipped")
                continue
            keep = len(x)
            x = np.concatenate([x, x, x])
        else:
            on = np.where(env > env.max() * 10 ** (-40 / 20))[0]
            a = max(0, on[0] - int(0.002 * SR))
            if not is_music:   # a one-shot starts on its hit, not on a quiet lead-in above -40 dB
                hit = first_event(env, SWELL_LEAD if name in swells else LEAD)
                if hit > a:
                    print(f"{p.name}: starts {hit / SR:.2f} s in, on its hit")
                    a = hit
            x = x[a: on[-1] + int(0.03 * SR)].copy()
            n_in, n_out = int(0.005 * SR), min(int(0.03 * SR), len(x) // 4)
            fade = lambda r: r.reshape((-1,) + (1,) * (x.ndim - 1))
            x[:n_in] *= fade(np.linspace(0, 1, n_in))
            x[-n_out:] *= fade(np.linspace(1, 0, n_out))

        def eq(cut=None):
            af = "highshelf=f=6000:g=-4,equalizer=f=3500:width_type=o:width=1:g=-4" + (f",lowpass=f={cut:.0f}" if cut else "")
            out = subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", str(ch), "-i", "-",
                                  "-af", af, "-f", "f32le", "-"],
                                 input=np.ascontiguousarray(x, dtype=np.float32).tobytes(), capture_output=True, check=True).stdout
            y = np.frombuffer(out, dtype=np.float32).copy()
            y = y.reshape(-1, ch) if ch > 1 else y
            return rotate_to_zero(y, keep) if keep else y

        often = name in frequent
        lim_c, lim_h = (2500, 0.15) if often else (4000, 0.25)

        def passes(arr, spare=False):
            # spare: room for the MP3 encode, which moves a sound that sits on the limit (it adds about 1 point
            # to the >4 kHz share): 3% under the centroid limit and 2 points under the share limit.
            c, h = spectrum(arr.mean(axis=1) if arr.ndim == 2 else arr)
            return c <= lim_c * (0.97 if spare else 1) and h <= lim_h - (0.02 if spare else 0)

        y = eq()
        cut = None
        if not passes(y, spare=True):
            lo, hi = 150.0, 16000.0  # bisect for the highest low-pass cutoff that passes the gate with room to spare
            for _ in range(12):
                mid = (lo * hi) ** 0.5
                if passes(eq(mid), spare=True):
                    lo = mid
                else:
                    hi = mid
            if passes(eq(lo)):
                cut, y = lo, eq(lo)
            print(f"{p.name}: low-pass at {lo:.0f} Hz to pass the gate" if cut else
                  f"{p.name}: still fails the gate at 150 Hz low-pass (not fixable this way; listen or regenerate)")
        report[p.stem + ".mp3"] = {"from": p.name, "lowpass_hz": round(cut) if cut else None,
                                    "passes": cut is not None or passes(y)}
        tmp = outdir / (p.stem + ".tmp.wav")
        enc = lambda arr, dst, codec: subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", str(ch),
                                                      "-i", "-", *codec, str(dst)],
                                                     input=np.ascontiguousarray(arr, dtype=np.float32).tobytes(), check=True)
        enc(y, tmp, [])
        now, _ = loudness(tmp)
        tmp.unlink()
        gain = 10 ** (((-16 if is_music else -18) - now) / 20)
        gain = min(gain, 10 ** (-1 / 20) / (np.abs(y).max() + 1e-9))
        dst = outdir / (p.stem + ".mp3")
        enc(y * gain, dst, ["-c:a", "libmp3lame"] + (["-b:a", "192k"] if is_music else ["-q:a", "2"]))
        if keep:
            print(f"{p.name}: loop of {keep / SR:.2f} s")
        done.append(dst)
    # fix.json: the low-pass each copy needed (null = none). A kit choosing among takes should prefer the highest
    # cutoff: a click cut to ~1.2 kHz passes the gate but sounds dull (FlatHead bolt-off 2026-11-06).
    (outdir / "fix.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return done


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir", help="folder of sounds to check")
    p.add_argument("--frequent", default="", help="comma-separated sound names that fire often (stricter gate)")
    p.add_argument("--fix", metavar="OUTDIR", help="also write game-ready copies to OUTDIR and check them again")
    p.add_argument("--loop", default="", help="with --fix: comma-separated sound names that repeat (seamless copies)")
    p.add_argument("--music", default="", help="with --fix: comma-separated names of stereo music tracks (-16 LUFS)")
    p.add_argument("--swell", default="", help="with --fix: comma-separated one-shots that rise in (keep 150 ms before the hit)")
    p.add_argument("--tonal", default="", help="comma-separated sounds meant to ring (chimes, pickups, UI blips, stingers): no ringing check")
    a = p.parse_args()
    if np is None:
        sys.exit("audio_check needs numpy on this computer: pip3 install numpy")
    d = Path(a.dir)
    frequent = {x for x in a.frequent.split(",") if x}
    tonal = {x for x in a.tonal.split(",") if x} | {x for x in a.music.split(",") if x}
    files = sorted(f for f in d.iterdir() if f.suffix in EXTS and f.stem != "soundboard")
    if not files:
        sys.exit(f"no sounds ({', '.join(EXTS)}) in {d}")
    rows = check(files, frequent, tonal)
    soundboard(files, d / "soundboard.mp3")
    out = {"raw": rows}
    if a.fix:
        fixed_dir = Path(a.fix)
        print("--- game-ready copies")
        fixed = fix(files, fixed_dir, frequent, {x for x in a.loop.split(",") if x}, {x for x in a.music.split(",") if x},
                    {x for x in a.swell.split(",") if x})
        out["fixed"] = check(fixed, frequent, tonal)
        out["skipped"] = sorted({f.stem for f in files} - {f.stem for f in fixed})  # silent, or too short to loop
        if fixed:
            soundboard(fixed, fixed_dir / "soundboard.mp3")
    json.dump(out, open(d / "check.json", "w"), indent=1)
    if a.fix and not out["fixed"]:
        sys.exit(f"no game-ready copies: every sound was skipped ({', '.join(out['skipped'])}; see above)")
    ring = sorted({r["file"] for r in out.get("fixed", rows) if r["rings"]})
    if ring:
        print(f"RINGS (one pure pitch, like a bell; no filter fixes that): {', '.join(ring)}. Make new takes, or name the "
              f"sounds meant to ring with --tonal.")
    print(f"soundboard: {d / 'soundboard.mp3'}")


if __name__ == "__main__":
    main()
