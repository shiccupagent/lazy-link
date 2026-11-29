"""video/fluid.py: the scene planner (maze, spots, inflows, the grid around them) and the inflow schedule; plus a few
frames of the real solver on the CPU when NVIDIA Warp is installed on this computer (skipped otherwise).
Run: cd video && python3 -m unittest test_fluid"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "pc"))
import fluid  # noqa: E402
import fluid_emit  # noqa: E402

EXAMPLE = json.loads((HERE / "examples" / "fluid-milk-maze.json").read_text())


def tiny(rows=("#####", "#S.C#", "#####"), **extra):
    sc = {"name": "t", "seconds": 0.2, "maze": {"rows": list(rows), "cell": 0.1, "wall_height": 0.08},
          "emitters": [{"at": "S", "z": 0.04, "radius": 0.02, "velocity": [0.5, 0, 0], "end": 0.2}]}
    sc.update(extra)
    return sc


class Planner(unittest.TestCase):
    def test_maze_runs_spots_pools(self):
        rows, spots, pools, boxes, bounds = fluid.parse_maze(
            {"rows": ["####", "#S~#", "# C#", "####"], "cell": 0.1, "wall_height": 0.08})
        self.assertEqual(rows[2], "#.C#")                         # spaces are open floor
        self.assertEqual(sorted(spots), ["C", "S"])
        self.assertEqual(len(pools), 1)
        self.assertEqual(len(boxes), 6)                           # top row, two side blocks in each middle row, bottom row
        self.assertEqual(boxes[0], [-0.2, 0.1, 0.0, 0.2, 0.2, 0.08])
        self.assertEqual(bounds, (-0.2, -0.2, 0.2, 0.2))

    def test_example_plans(self):
        opt, files = fluid.resolve(EXAMPLE, HERE / "examples", "draft")
        self.assertEqual(files, [])
        self.assertEqual(opt["frames"], 300)
        self.assertEqual(opt["liquid"]["type"], "milk")
        self.assertEqual(len(opt["emitters"]), 2)
        o, sh, dx = opt["grid"]["origin"], opt["grid"]["shape"], opt["dx"]
        lo, hi = opt["keep"]
        for i in range(3):   # the 3x3x3 stencil of every kept particle stays inside the grid
            self.assertGreaterEqual(lo[i] - o[i], 0.5 * dx - 1e-9)
            self.assertLessEqual(hi[i] - o[i], (sh[i] - 2.5) * dx + 1e-9)
        self.assertGreater(opt["sound_speed"], 4 * 0.9)          # 4x the inflow speed at least
        self.assertGreater(opt["estimate"]["particles_max"], 1000)

    def test_quality_and_overrides(self):
        opt, _ = fluid.resolve(EXAMPLE, HERE, "high", seconds=2, name="x")
        self.assertEqual((opt["dx"], opt["frames"], opt["name"]), (0.0045, 60, "x"))
        lq = fluid.resolve(dict(EXAMPLE, liquid={"type": "honey", "colour": "#ff0000"}), HERE, "draft")[0]["liquid"]
        self.assertEqual((lq["colour"], lq["viscosity"]), ("#ff0000", 8.0))
        n, dt = fluid_emit.substeps(dict(opt, liquid=lq))
        self.assertLessEqual(dt, 0.15 * lq["density"] * opt["dx"] ** 2 / lq["viscosity"] + 1e-12)   # viscous limit
        self.assertAlmostEqual(n * dt, 1 / 30, places=9)

    def test_layout_needs_no_liquid(self):
        sc = tiny(emitters=[])
        with self.assertRaises(SystemExit):
            fluid.resolve(sc, HERE)
        opt, _ = fluid.resolve(sc, HERE, layout=True)
        self.assertTrue(opt["layout"])

    def test_refusals(self):
        for sc in (tiny(liquid="lava"), tiny(rows=("#####", "#S.!#", "#####")),
                   tiny(emitters=[{"at": "Q", "velocity": [1, 0, 0]}]),
                   tiny(character={"file": "missing.blend", "at": "C"}),
                   tiny(rows=("#####", "#CSC#", "#####"), character={"file": "x.blend", "at": "C"})):
            with self.assertRaises(SystemExit):
                fluid.resolve(sc, HERE)

    def test_character_is_sent_and_anchors_the_camera(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "bear.glb").write_bytes(b"glTF")
            sc = tiny(character={"file": "bear.glb", "at": "C", "height": 0.3, "motion": "sip"})
            opt, files = fluid.resolve(sc, Path(td))
        self.assertEqual([r for _, r in files], ["character/bear.glb"])
        ch = opt["character"]
        self.assertEqual(ch["file"], "bear.glb")
        self.assertAlmostEqual(ch["at"][0], 0.1)                 # the middle of C's cell
        self.assertEqual(ch["motion"]["loop"], fluid.SETTINGS["motions"]["sip"]["loop"])
        k0 = opt["camera"]["keys"][0]
        self.assertAlmostEqual(k0["to"][2], 0.3 * 0.45 - 0.2 * max(0.3, 0.3), places=6)   # relative to his middle
        self.assertGreaterEqual(opt["keep"][1][2], 0.3 * 1.25)    # room above his head for splashes

    def test_build_script_files_go_with_the_job(self):
        with tempfile.TemporaryDirectory() as td:
            for f in ("make.py", "rig.py"):
                (Path(td) / f).write_text("# test\n")
            sc = tiny(character={"build": {"script": "make.py", "files": ["rig.py"], "args": ["--fur", 0.5]}, "at": "C"})
            opt, files = fluid.resolve(sc, Path(td))
        self.assertEqual([r for _, r in files], ["character/make.py", "character/rig.py"])
        self.assertEqual(opt["character"]["build"], {"script": "make.py", "args": ["--fur", "0.5"]})


class Inflows(unittest.TestCase):
    def test_layers_fill_the_mouth_and_capacity_covers_the_run(self):
        opt, _ = fluid.resolve(tiny(), HERE, "draft")
        h = opt["dx"] / 2
        import numpy as np
        rng = np.random.default_rng(0)
        e = opt["emitters"][0]
        layer = fluid_emit.layer_points(e, h, rng)
        area = math.pi * e["radius"] ** 2
        self.assertAlmostEqual(len(layer) * h * h / area, 1.0, delta=0.25)   # lattice density = the disk's area
        d = fluid_emit.boxes_sdf_np(layer, opt["boxes"])
        self.assertTrue((d > -h).all())                          # the mouth is in the open, not in a wall
        # the same schedule fluid_sim runs: one layer each time the liquid has moved h
        nsub, dt = fluid_emit.substeps(opt)
        t, moved, n = 0.0, 0.0, 0
        for _ in range(opt["frames"] * nsub):
            if e["start"] <= t < e["end"]:
                moved += 0.5 * dt
                while moved >= h:
                    moved -= h
                    n += len(fluid_emit.place(layer, opt["boxes"], h))
            t += dt
        self.assertGreater(n, 0)
        self.assertLessEqual(n, fluid_emit.capacity(opt))

    def test_blocks_skip_solids(self):
        import numpy as np
        pts = fluid_emit.block_points({"min": [-0.1, -0.1, -0.05], "max": [0.1, 0.1, 0.1]}, 0.01, np.random.default_rng(1))
        kept = fluid_emit.place(pts, [[-0.02, -0.02, 0, 0.02, 0.02, 0.2]], 0.01)
        self.assertTrue((kept[:, 2] > 0).all())
        self.assertFalse(((abs(kept[:, 0]) < 0.02) & (abs(kept[:, 1]) < 0.02)).any())


try:
    import warp  # noqa: F401
    HAVE_WARP = True
except ImportError:
    HAVE_WARP = False


@unittest.skipUnless(HAVE_WARP, "NVIDIA Warp is not installed here (pip install warp-lang to run the solver test)")
class Solver(unittest.TestCase):
    def test_a_few_frames_on_the_cpu(self):
        import numpy as np
        import fluid_sim
        opt, _ = fluid.resolve(tiny(seconds=0.1), HERE, "draft")
        with tempfile.TemporaryDirectory() as td:
            st = fluid_sim.simulate(opt, None, td, log=lambda m: None, device="cpu")
            p = np.load(Path(td) / "p_0002.npy")
        self.assertEqual(len(st["particles"]), 3)
        self.assertGreater(len(p), 50)
        self.assertTrue(np.isfinite(p).all())
        self.assertTrue((fluid_emit.boxes_sdf_np(p.astype(float), opt["boxes"]) > -opt["dx"]).all())   # none deep in a wall
        self.assertGreater(p[:, 0].mean(), opt["emitters"][0]["at"][0])                                # it flows +x


class Power(unittest.TestCase):
    def test_energy_from_the_pc_logs(self):
        import power
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # one minute at 300 W on the graphics card, half load on the processor; the PC is six hours behind UTC
            d.joinpath("power_gpu.csv").write_text("".join(f"2026/11/29 07:{m:02d}:{s:02d}.000, 300.0, 99, 9000\n"
                                                           for m, s in [(0, 0), (0, 30), (1, 0)]))
            d.joinpath("power_cpu.csv").write_text('"(PDH-CSV 4.0)","\\\\PC\\Processor(_Total)\\% Processor Time"\n'
                                                   '"11/29/2026 07:00:00.000","50.0"\n"11/29/2026 07:01:00.000","50.0"\n')
            d.joinpath("power_tz.txt").write_text("-21600")
            start = 1795957200.0   # 2026-11-29 07:00 at UTC-6
            pw = power.summarize(d, {"sim": [start, start + 30]}, cpu_watts=(10, 110))
        self.assertAlmostEqual(pw["gpu"]["wh"], 5.0, places=2)
        self.assertAlmostEqual(pw["cpu_estimate"]["wh"], 1.0, places=2)
        self.assertAlmostEqual(pw["steps"]["sim"]["gpu_wh"], 2.5, places=2)
        self.assertEqual(pw["total_wh"], 6.0)
        self.assertEqual(pw["cpu_estimate"]["load_of"], "the whole machine")

    def test_load_of_the_jobs_own_processes(self):
        import power
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # the watcher's own lines: invariant timestamps, load, and whose load it is
            d.joinpath("power_cpu.csv").write_text("2026-11-29 07:00:00.000,20,job\n2026-11-29 07:01:00.000,20,job\n")
            d.joinpath("power_tz.txt").write_text("-21600")
            pw = power.summarize(d, cpu_watts=(10, 110))
        self.assertAlmostEqual(pw["cpu_estimate"]["wh"], 0.5, places=2)   # 30 W for a minute
        self.assertEqual(pw["cpu_estimate"]["load_of"], "the job's own processes")
        self.assertNotIn("gpu", pw)


if __name__ == "__main__":
    unittest.main()
