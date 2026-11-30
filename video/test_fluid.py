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
import fluid_pieces  # noqa: E402
import glb_plain  # noqa: E402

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


class Solids(unittest.TestCase):
    def test_solids_and_a_look_character_plan(self):
        sc = tiny(rows=("#####", "#S.C#", "#####"),
                  solids=[{"min": [-0.1, -0.05, 0.3], "max": [0.1, 0.05, 0.32]},
                          {"at": "C", "size": [0.1, 0.08, 0.02], "z": 0.4, "colour": "#ffcc00", "gloss": 0.2}],
                  character={"look": {"outfit": "farmer"}, "at": "C", "height": 0.3})
        opt, files = fluid.resolve(sc, HERE, "draft")
        self.assertEqual(files, [])
        s0, s1 = opt["solids"]
        self.assertEqual((s0["min"], s0["max"], s0["colour"]), ([-0.1, -0.05, 0.3], [0.1, 0.05, 0.32], "#c8902a"))
        cx, cy = opt["character"]["at"][:2]
        self.assertAlmostEqual(s1["min"][0], cx - 0.05)
        self.assertAlmostEqual(s1["max"][1], cy + 0.04)
        self.assertEqual((s1["min"][2], s1["max"][2], s1["gloss"]), (0.4, 0.42, 0.2))
        self.assertGreaterEqual(opt["keep"][1][2], 0.42)                 # the domain reaches over the top solid
        self.assertEqual(opt["character"]["look"], {"outfit": "farmer"})
        self.assertIn("look", fluid.refusal(opt, 3 * 3600))             # the PC cannot build a look: never sent

    def test_bad_solids_are_refused(self):
        for s in ({"min": [0, 0, 0.3], "max": [0.1, 0.1, 0.3]}, {"size": [0.1, 0.1]}, {"at": "Q", "size": [1, 1, 1]}, {}):
            with self.assertRaises(SystemExit):
                fluid.resolve(tiny(solids=[s]), HERE, "draft")


class BrowserScenes(unittest.TestCase):
    """Keys a browser renderer plays from --plan: a crowd, props, solids that open, focus, sun colour, liquid looks."""

    def test_a_village_plans_and_is_kept_off_the_pc(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "flower.glb").write_bytes(b"glTF")
            sc = tiny(rows=("#####", "#SAB#", "#####"),
                      solids=[{"min": [-0.1, -0.05, 0.3], "max": [0.1, 0.05, 0.32], "open": 1.5},
                              {"min": [-0.2, 0.0, 0.0], "max": [-0.18, 0.02, 0.1], "show": False}],
                      characters=[{"look": {"outfit": "farmer"}, "at": "A"}, {"seed": 3, "at": [0.1, 0.0, 0.125], "height": 0.12}],
                      props=[{"file": "flower.glb", "at": "B", "height": 0.06, "rot": 30}],
                      camera={"focus": {"character": 1}}, light={"sun": [250, 12], "colour": "#ffb469"}, seconds=3)
            opt, files = fluid.resolve(sc, Path(d), "draft")
            a, b = opt["characters"]
            self.assertEqual(opt["character"], a)                              # the first one, for the PC's single slot
            self.assertEqual((b["look"], b["at"], b["height"]), ({"seed": 3}, [0.1, 0.0, 0.125], 0.12))
            self.assertGreaterEqual(opt["keep"][1][2], 0.125 + 0.12)          # room over the rooftop one
            self.assertEqual(opt["props"][0]["rot"], [0.0, 0.0, 30.0])
            self.assertEqual((opt["props"][0]["file"], opt["props"][0]["collide"]), ("flower.glb", "box"))
            self.assertEqual([dest for _, dest in files], ["props/flower.glb"])
            self.assertEqual((opt["solids"][0]["open"], opt["solids"][1]["show"]), (1.5, False))
            self.assertEqual((opt["camera"]["focus"], opt["light"]["colour"]), ({"character": 1}, "#ffb469"))
            why = fluid.refusal(opt, 3 * 3600)
            for part in ("several characters", "props", "opens"):
                self.assertIn(part, why)

    def test_plan_copies_props_beside_it(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "art").mkdir()
            (d / "art" / "can.glb").write_bytes(b"glTF-can")
            sc = tiny(props=[{"file": "art/can.glb", "at": [0, 0]}])
            (d / "scene.json").write_text(json.dumps(sc))
            (d / "page").mkdir()
            import subprocess
            r = subprocess.run([sys.executable, str(HERE / "fluid.py"), str(d / "scene.json"), "--quality", "draft",
                                "--plan", str(d / "page" / "plan.json")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((d / "page" / "can.glb").read_bytes(), b"glTF-can")
            self.assertEqual(json.loads((d / "page" / "plan.json").read_text())["props"][0]["file"], "can.glb")

    def test_liquid_browser_look_merges_key_by_key(self):
        opt, _ = fluid.resolve(tiny(liquid={"type": "water", "browser": {"env": 0.4}}), HERE, "draft")
        self.assertEqual(opt["liquid"]["browser"], {"milky": 0, "scattering": 0.0, "attenuation": 1.5, "env": 0.4})
        self.assertEqual(fluid.resolve(tiny(liquid="milk"), HERE, "draft")[0]["liquid"]["browser"]["milky"], 1)

    def test_honey_has_its_own_browser_colour(self):
        # A browser renderer tints by depth, so honey's Cycles orange read red there (2026-11-29): its browser look
        # carries a yellower colour, and a scene can still change it.
        honey = fluid.resolve(tiny(liquid="honey"), HERE, "draft")[0]["liquid"]
        self.assertEqual(honey["browser"]["colour"], "#f5c758")
        self.assertNotEqual(honey["colour"], honey["browser"]["colour"])
        mine = fluid.resolve(tiny(liquid={"type": "honey", "browser": {"colour": "#ffd070"}}), HERE, "draft")[0]["liquid"]
        self.assertEqual((mine["browser"]["colour"], mine["browser"]["thickness"]), ("#ffd070", 300))

    def test_honey_flows_thick_and_clings_in_a_browser(self):
        # On the fine browser surface (2026-11-30), thickness 20 fell as a thin clear thread; 300 with a 0.1 blend and
        # stick 1 is a gold rope that domes over a head and coats the face. 2000 looked the same and ran no faster.
        b = fluid.resolve(tiny(liquid="honey"), HERE, "draft")[0]["liquid"]["browser"]
        self.assertEqual((b["thickness"], b["visc"], b["stick"]), (300, 0.1, 1))
        # A thin coat keeps its amber (a 1-2 mm film read clear at attenuation 0.03, 2026-11-30).
        self.assertEqual(b["film"], 0.9)

    def test_bad_village_keys_are_refused(self):
        bad = ({"characters": {"seed": 1}}, {"characters": [{"seed": 1}], "character": {"seed": 2}},
               {"characters": [{"at": "C"}]}, {"characters": [{"seed": 1, "at": [1]}]},
               {"props": [{"file": "missing.glb"}]}, {"props": [{}]},
               {"solids": [{"min": [0, 0, 0], "max": [0.1, 0.1, 0.1], "open": 99}]},
               {"camera": {"focus": {"character": 4}}}, {"camera": {"focus": -1}})
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                fluid.resolve(tiny(**extra), HERE, "draft")

    def test_arm_keys_aim_the_arms_and_stay_off_the_pc(self):
        can = {"loop": 0, "keys": [{"t": 0, "arms": {"R": [0, 1, -0.4]}}]}
        sc = tiny(characters=[{"seed": 1, "at": "C", "motion": can}, {"seed": 2, "at": "S", "motion": "wave"}])
        opt, _ = fluid.resolve(sc, HERE, "draft")
        pip, roof = opt["characters"]
        self.assertEqual(pip["motion"]["keys"][0]["arms"], {"R": [[0.0, 1.0, -0.4], [0.0, 1.0, -0.4]]})  # straight arm
        swing = [k["arms"]["R"][1][0] for k in roof["motion"]["keys"]]
        self.assertEqual((roof["motion"]["loop"], swing), (1.2, [0.57, -0.26, 0.57]))                 # out, in, out
        self.assertNotIn("arms", fluid.SETTINGS["motions"]["breathe"]["keys"][0])
        self.assertIn("arms", fluid.refusal(opt, 3 * 3600))
        one, _ = fluid.resolve(tiny(character={"seed": 1, "motion": can}), HERE, "draft")
        self.assertIn("moves the arms", fluid.refusal(one, 3 * 3600))                                 # one character too

    def test_cats_plan_and_stay_off_the_pc(self):
        sc = tiny(cats=[{"at": "C", "coat": "orange-tabby", "acts": [{"t": 1.5, "pose": "sit", "do": "lookup"},
                                                                      {"t": 0, "pose": "walk", "speed": 0.1}]},
                        {"at": [0.05, 0.02, 0.1], "size": 1.2}],
                  camera={"focus": {"cat": 1}})
        opt, _ = fluid.resolve(sc, HERE, "draft")
        a, b = opt["cats"]
        self.assertEqual([x["t"] for x in a["acts"]], [0.0, 1.5])                      # in time order
        self.assertEqual(a["acts"][0], {"t": 0.0, "pose": "walk", "do": "idle", "speed": 0.1})
        self.assertEqual((b["coat"], b["at"], b["size"], b["dry"], b["wet"]), ("brown-tabby", [0.05, 0.02, 0.1], 1.2, 20.0, 0.0))
        self.assertEqual(b["acts"], [{"t": 0.0, "pose": "stand", "do": "idle"}])
        self.assertNotEqual(a["seed"], b["seed"])
        self.assertGreaterEqual(opt["keep"][1][2], 0.1 + 0.25 * 1.2)                   # room over the raised one
        self.assertEqual(opt["camera"]["focus"], {"cat": 1})
        self.assertIn("cats", fluid.refusal(opt, 3 * 3600))
        self.assertIn("x1920", fluid.summary(opt))   # a cat's "size" never takes the frame size's name (2026-11-29)

    def test_a_cat_hops_down(self):
        sc = tiny(cats=[{"at": "C", "acts": [{"t": 0, "pose": "stand"}, {"t": 1, "pose": "hop", "drop": 0.15},
                                             {"t": 2, "pose": "walk"}]}])
        opt, _ = fluid.resolve(sc, HERE, "draft")
        self.assertEqual(opt["cats"][0]["acts"][1], {"t": 1.0, "pose": "hop", "do": "idle", "drop": 0.15, "reach": 0.12})
        self.assertNotIn("drop", opt["cats"][0]["acts"][2])
        with self.assertRaises(SystemExit):
            fluid.resolve(tiny(cats=[{"acts": [{"t": 0, "pose": "hop", "drop": 2}]}]), HERE, "draft")

    def test_a_cat_rides_a_prop_on_a_path(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "car.glb").write_bytes(b"glTF")
            sc = tiny(props=[{"file": "car.glb", "at": [0, 0], "height": 0.12,
                              "path": [{"t": 2, "at": [0.5, 0, 0], "rot": 10}, {"t": 0}]}],
                      cats=[{"at": [0, 0, 0.03], "ride": 0, "acts": [{"t": 0, "pose": "sit", "do": "steer"}]}])
            opt, _ = fluid.resolve(sc, Path(d), "draft")
            path = opt["props"][0]["path"]
            self.assertEqual([k["t"] for k in path], [0.0, 2.0])
            self.assertEqual((path[0]["at"], path[0]["rot"], path[1]["at"], path[1]["rot"]),
                             ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.5, 0.0, 0.0], [0.0, 0.0, 10.0]))
            self.assertEqual(opt["cats"][0]["ride"], 0)
            for extra in ({"cats": [{"ride": 1}]}, {"props": [{"file": "car.glb", "path": [{"at": [0, 0]}]}]},
                          {"props": [{"file": "car.glb", "collide": "sphere", "path": [{"t": 0}]}]}):
                with self.subTest(extra=extra), self.assertRaises(SystemExit):
                    fluid.resolve(tiny(**{"props": [{"file": "car.glb"}], **extra}), Path(d), "draft")

    def test_bad_cat_keys_are_refused(self):
        bad = ({"cats": {"at": "C"}}, {"cats": ["C"]}, {"cats": [{"coat": "plaid"}]}, {"cats": [{"size": 9}]},
               {"cats": [{"acts": [{"pose": "sit"}]}]}, {"cats": [{"acts": [{"t": 0, "pose": "fly"}]}]},
               {"cats": [{"acts": [{"t": 0, "do": "bark"}]}]}, {"cats": [{"acts": []}]},
               {"cats": [{}], "camera": {"focus": {"cat": 1}}}, {"cats": [{"wet": 2}]})
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                fluid.resolve(tiny(**extra), HERE, "draft")

    def test_bad_arm_keys_are_refused(self):
        for arms in ({"X": [0, 1, 0]}, {}, {"R": [0, 0, 0]}, {"R": [1, 2]}, {"R": [[0, 1, 0], [0, "up", 0]]}, [0, 1, 0]):
            with self.subTest(arms=arms), self.assertRaises(SystemExit):
                fluid.resolve(tiny(character={"seed": 1, "motion": {"loop": 1, "keys": [{"t": 0, "arms": arms}]}}),
                              HERE, "draft")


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


def huge_pool():
    """A 3 m square pool 2 m deep, 0.2 s long: about 250 million particles at normal quality, too big for a 24 GB
    card but short enough not to outrun the timeout."""
    rows = ["#" * 32] + ["#" + "~" * 30 + "#"] * 29 + ["#" + "." * 14 + "C" + "." * 15 + "#", "#" * 32]
    return {"name": "huge", "seconds": 0.2, "maze": {"rows": rows, "cell": 0.1, "wall_height": 2.1, "pool": 2.0}}


class Guard(unittest.TestCase):
    """The small computer only plans (2026-11-29: counting a big pool by building it took 8.5 GB on a 16 GB Mac)."""

    def test_capacity_counts_without_building(self):
        rng = __import__("numpy").random.default_rng(0)
        for e in ({"type": "block", "min": [0.013, -0.2, 0.001], "max": [0.31, 0.07, 0.29]},
                  {"type": "inflow", "velocity": [0.3, 0.1, -1], "at": [0, 0, 0.3], "radius": 0.031},
                  {"type": "inflow", "velocity": [1, 0, 0], "at": [0, 0, 0], "shape": "rect", "size": [0.07, 0.023]}):
            for h in (0.0015, 0.0021, 0.004):
                built = fluid_emit.block_points(e, h, rng) if e["type"] == "block" else fluid_emit.layer_points(e, h, rng)
                counted = (math.prod(fluid_emit._count(e["min"][i], e["max"][i], h) for i in range(3))
                           if e["type"] == "block" else fluid_emit.layer_count(e, h))
                self.assertEqual(counted, len(built))

    def test_a_huge_scene_plans_in_little_memory(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "huge.json"
            sp.write_text(json.dumps(huge_pool()))
            code = ("import resource, runpy, sys; sys.argv = ['fluid.py', sys.argv[1], '--quality', 'normal', '--check']\n"
                    "try: runpy.run_path(sys.argv[0] if False else %r, run_name='__main__')\n"
                    "except SystemExit: pass\n"
                    "print('PEAK', resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)") % str(HERE / "fluid.py")
            r = subprocess.run([sys.executable, "-c", code, str(sp)], capture_output=True, text=True, timeout=60,
                               env={**__import__("os").environ, "FLUID_LOCAL_GB": "0.5"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would not be sent", r.stdout)                 # far too big for the card: refused before sending
        planned = json.loads(r.stdout[r.stdout.index("{"):r.stdout.index("}") + 1])
        self.assertGreater(planned["particles_max"], 100_000_000)
        peak = int(r.stdout.split("PEAK")[1]) * (1 if sys.platform == "darwin" else 1024)
        self.assertLess(peak, 300 * 2 ** 20)                          # a few tens of MB, whatever the size

    def test_the_watchdog_stops_a_run_that_grows(self):
        import subprocess
        code = ("import sys, time; sys.path.insert(0, %r); import fluid\n"
                "fluid.guard_memory(0.15)\n"
                "keep = []\n"
                "for i in range(40): keep.append(bytearray(50 * 2 ** 20)); time.sleep(0.02)\n"
                "print('never stopped')") % str(HERE)
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        if sys.platform.startswith("win"):
            self.skipTest("no resource module on Windows")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("belong on the PC", r.stderr)
        self.assertNotIn("never stopped", r.stdout)

    def test_a_scene_can_smooth_the_surface_and_mesh_on_more_cores(self):
        opt, _ = fluid.resolve(EXAMPLE, HERE / "examples", "draft")
        self.assertEqual(opt["mesh"], fluid.SETTINGS["mesh"])
        self.assertEqual(opt["mesh_workers"], 2)
        smooth = dict(EXAMPLE, mesh={"smoothing_length": 2.6, "smoothing_iters": 40, "workers": 6})
        opt2, _ = fluid.resolve(smooth, HERE / "examples", "draft")
        self.assertEqual((opt2["mesh"]["smoothing_length"], opt2["mesh"]["smoothing_iters"]), (2.6, 40))
        self.assertEqual(opt2["mesh"]["cube_size"], fluid.SETTINGS["mesh"]["cube_size"])   # the rest unchanged
        self.assertEqual(opt2["mesh_workers"], 6)
        self.assertGreater(opt2["estimate"]["minutes_rough"], opt["estimate"]["minutes_rough"])   # smoother is slower
        keep_all = dict(EXAMPLE, mesh={"min_piece": 0})
        self.assertEqual(fluid.resolve(keep_all, HERE / "examples", "draft")[0]["mesh"]["min_piece"], 0)
        for bad in ({"smoothing": 2}, {"cube_size": 0}, {"iso": "high"}, {"workers": 20}, {"workers": 1.5},
                    {"min_piece": -1}):
            with self.assertRaises(SystemExit, msg=bad):
                fluid.resolve(dict(EXAMPLE, mesh=bad), HERE / "examples", "draft")

    def test_refusals_before_sending(self):
        opt, _ = fluid.resolve(huge_pool(), HERE, "normal")
        self.assertIn("graphics memory", fluid.refusal(opt, 3 * 3600))
        opt, _ = fluid.resolve(EXAMPLE, HERE / "examples", "draft")
        self.assertIsNone(fluid.refusal(opt, 3 * 3600))
        self.assertIn("timeout", fluid.refusal(opt, 1))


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



class CharacterFile(unittest.TestCase):
    """Blender 5.1.1's glTF importer failed on a page-exported character with custom vertex attributes of mixed widths
    (_CHARAO, 1 number; _SMOOTHNORMAL, 3); fluid_blender.py loads a copy without them (glb_plain.py)."""

    @staticmethod
    def glb(attrs):
        import struct
        doc = {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 4}],
               "accessors": [{"count": 1, "componentType": 5126, "type": t} for t in attrs.values()],
               "meshes": [{"primitives": [{"attributes": {k: i for i, k in enumerate(attrs)}}]}]}
        text = json.dumps(doc).encode()
        text += b" " * (-len(text) % 4)
        binary = b"\0\0\0\0"
        return (struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(text) + 8 + len(binary))
                + struct.pack("<I4s", len(text), b"JSON") + text + struct.pack("<I4s", len(binary), b"BIN\0") + binary)

    def read(self, path):
        import struct
        data = Path(path).read_bytes()
        magic, _, total = struct.unpack_from("<4sII", data, 0)
        size, kind = struct.unpack_from("<I4s", data, 12)
        self.assertEqual((magic, kind, total, size % 4), (b"glTF", b"JSON", len(data), 0))
        bsize, bkind = struct.unpack_from("<I4s", data, 20 + size)
        self.assertEqual((bkind, data[28 + size:28 + size + bsize]), (b"BIN\0", b"\0\0\0\0"))
        return json.loads(data[20:20 + size])

    def test_custom_attributes_are_left_out_of_a_copy(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bear.glb"
            src.write_bytes(self.glb({"POSITION": "VEC3", "_CHARAO": "SCALAR", "_SMOOTHNORMAL": "VEC3"}))
            path, n = glb_plain.plain_copy(str(src))
            self.assertEqual((Path(path).name, n), ("bear.plain.glb", 2))
            self.assertEqual(self.read(path)["meshes"][0]["primitives"][0]["attributes"], {"POSITION": 0})
            self.assertEqual(len(self.read(src)["meshes"][0]["primitives"][0]["attributes"]), 3)   # untouched

    def test_a_plain_file_is_loaded_as_it_is(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bear.glb"
            src.write_bytes(self.glb({"POSITION": "VEC3", "NORMAL": "VEC3"}))
            self.assertEqual(glb_plain.plain_copy(str(src)), (str(src), 0))
            self.assertEqual(glb_plain.plain_copy(str(Path(td) / "bear.blend")), (str(Path(td) / "bear.blend"), 0))


class SmallPieces(unittest.TestCase):
    """Lone drops read as white specks on a Warp clip (2026-11-30); fluid_pieces.py leaves small pieces out."""

    @staticmethod
    def blob(at, size, rings=6):
        """A closed little sphere-ish mesh (an octahedron, subdivided by rings around z), size across."""
        import numpy as np
        v, f = [[0, 0, -1]], []
        for i in range(1, rings):
            z = -math.cos(math.pi * i / rings)
            r = math.sin(math.pi * i / rings)
            v += [[r * math.cos(2 * math.pi * k / 8), r * math.sin(2 * math.pi * k / 8), z] for k in range(8)]
        v.append([0, 0, 1])
        for k in range(8):
            f.append([0, 1 + (k + 1) % 8, 1 + k])
        for i in range(rings - 2):
            a, b = 1 + 8 * i, 1 + 8 * (i + 1)
            for k in range(8):
                k2 = (k + 1) % 8
                f += [[a + k, a + k2, b + k], [a + k2, b + k2, b + k]]
        top, last = len(v) - 1, 1 + 8 * (rings - 2)
        for k in range(8):
            f.append([last + k, last + (k + 1) % 8, top])
        return np.asarray(v, np.float32) * (size / 2) + np.asarray(at, np.float32), np.asarray(f, np.int32)

    def mesh(self, blobs):
        import numpy as np
        vs, fs, n = [], [], 0
        for at, size in blobs:
            v, f = self.blob(at, size)
            vs.append(v)
            fs.append(f + n)
            n += len(v)
        return np.concatenate(vs), np.concatenate(fs)

    def test_pieces_smaller_than_the_limit_go(self):
        v, f = self.mesh([((0, 0, 0), 1.0), ((5, 0, 0), 0.1), ((0, 5, 0), 0.2), ((9, 9, 9), 2.0)])
        sizes = fluid_pieces.piece_sizes(v, f)
        self.assertEqual(len(sizes), 4)
        self.assertGreater(sizes[0], sizes[1])
        v2, f2, pieces, tris = fluid_pieces.drop_small_pieces(v, f, 0.5)
        self.assertEqual(pieces, 2)
        self.assertEqual(len(f2), len(f) - tris)
        self.assertEqual(len(fluid_pieces.piece_sizes(v2, f2)), 2)
        self.assertEqual(f2.max(), len(v2) - 1)                    # every index still points at a vertex
        self.assertGreater(float(v2[:, 0].max()), 8)               # the big far blob stayed

    def test_zero_keeps_everything_and_a_chain_is_one_piece(self):
        import numpy as np
        v, f = self.mesh([((0, 0, 0), 1.0), ((5, 0, 0), 0.1)])
        self.assertEqual(fluid_pieces.drop_small_pieces(v, f, 0)[2:], (0, 0))
        n = 5000
        order = np.random.default_rng(3).permutation(n)            # one long strip, vertices numbered at random
        strip = np.stack([order[:-2], order[1:-1], order[2:]], 1)
        self.assertEqual(len(np.unique(fluid_pieces.piece_labels(strip, n))), 1)


if __name__ == "__main__":
    unittest.main()
