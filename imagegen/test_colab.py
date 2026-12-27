"""make --on colab without Google: a stand-in `colab` command keeps its "machines" in a folder and runs what it is sent
for real (colab.py's snippets and linux/colab_job.py), with small stand-ins for setup.sh, fetch.sh and batch.py.
What must hold: the machine is stopped on every way out, finished files are kept, the rest can be run again.
Run: python3 -m unittest test_colab     (about a minute, no network, no graphics card)"""
import contextlib, io, json, os, shutil, signal, subprocess, sys, tempfile, textwrap, time, unittest
from pathlib import Path
from unittest import mock

import colab
import imagegen

FAKE = r'''#!PYTHON
import json, os, pathlib, shutil, subprocess, sys, time
D = pathlib.Path(os.environ["FAKE_COLAB"]); cfg = json.loads((D / "cfg.json").read_text())
S = D / "sessions.json"; ses = json.loads(S.read_text()) if S.exists() else {}
a = sys.argv[1:]; cmd = a[0]
with open(D / "calls.txt", "a") as f: f.write(" ".join(a[:3]) + "\n")
def save(): S.write_text(json.dumps(ses))
def arg(k): return a[a.index(k) + 1]
def local(p): return D / "vm" / p.lstrip("/")
if cfg.get("signed_out"):
    print("\nTo authorize colab-cli, visit this URL in any browser:\n\n  https://accounts.example/?secret=1\n", file=sys.stderr)
    input("Enter the authorization code: ")
if cmd == "usage":
    left = cfg["units"] - cfg.get("burn", 0) * (time.time() - cfg["t0"])
    others = cfg.get("others", 0)   # machines somebody else started on the same account
    print(f"Current balance: {left:.2f} compute units\nUsage rate: {(cfg.get('rate', 2) if ses else 0) + 5 * others:.2f}/hr\nActive assignments: {len(ses) + others}")
elif cmd == "sessions":
    if not ses and not cfg.get("others"): print("[colab] No active sessions found on server.")
    for i in range(cfg.get("others", 0)): print(f"[?] cpu-{i} | Hardware: CPU | Shape: STANDARD | Variant: DEFAULT")
    for e, n in ses.items(): print(f"[{n}] {e} | Hardware: T4 | Shape: STANDARD | Variant: GPU")
elif cmd == "new":
    if cfg.get("new") == "refused":
        print("[colab] Backend rejected accelerator 'T4'. You may not have quota.", file=sys.stderr); sys.exit(1)
    if cfg.get("busy", 0) > len([1 for s in (D / "calls.txt").read_text().splitlines() if s.startswith("new")]) - 1:
        print("[colab] Backend returned HTTP 503 while allocating T4. If this is a newly entitled account", file=sys.stderr); sys.exit(1)
    shutil.rmtree(D / "vm/content", ignore_errors=True); (D / "vm/content").mkdir(parents=True)   # each machine starts empty
    ses["gpu-t4-" + str(len(ses))] = "?" if cfg.get("new") == "lost" else arg("-s"); save()
    if cfg.get("new") == "lost": sys.exit(1)
    if cfg.get("new") == "said_no_but_did": print("[colab] timed out", file=sys.stderr); sys.exit(1)
    time.sleep(cfg.get("new_s", 0)); print("[colab] Session READY.")
elif cmd == "stop":
    n = arg("-s"); fails = D / "stop_fails"; left = int(fails.read_text()) if fails.exists() else 0
    if left: fails.write_text(str(left - 1)); print("[colab] server error", file=sys.stderr); sys.exit(1)
    hit = [e for e, x in ses.items() if n in (e, x)]
    if not hit: print("[colab] not found", file=sys.stderr); sys.exit(1)
    for e in hit: del ses[e]
    save()
    for p in (D / "pids").glob("*"):
        try: os.killpg(int(p.name), 9)
        except OSError: pass
else:
    if arg("-s") not in ses.values(): print("[colab] Session not found."); sys.exit(1)
    if cfg.get("deaf", 0) >= len([1 for s in (D / "calls.txt").read_text().splitlines() if s.startswith("new")]):
        print("[colab] no kernel", file=sys.stderr); sys.exit(1)
    if cmd == "exec":
        nth = len([1 for s in (D / "calls.txt").read_text().splitlines() if s.startswith("exec")])
        if nth in cfg.get("lose", []): time.sleep(60)   # sent before there was a connection: the code is lost, and the tool waits
        code = sys.stdin.read().replace("/content/", str(D / "vm/content") + "/")
        code = code.replace("start_new_session=True)", "start_new_session=True); open(" + repr(str(D / "pids")) + " + '/' + str(_lazy.pid), 'w')")
        env = {**os.environ, "LAZY_COLAB_ROOT": str(D / "vm/content/lazy"), "PATH": str(D / "bin") + ":" + os.environ["PATH"]}
        r = subprocess.run([sys.executable, "-c", code], env=env, text=True, capture_output=True)
        if nth in cfg.get("mute", []): time.sleep(60)   # it ran, and only its answer is lost
        sys.stdout.write(r.stdout); sys.stderr.write(r.stderr); sys.exit(r.returncode)
    if cmd == "upload": local(a[4]).parent.mkdir(parents=True, exist_ok=True); local(a[4]).write_bytes(pathlib.Path(a[3]).read_bytes())
    if cmd == "download":
        d = local(a[3]).read_bytes()
        bad = D / "bad_downloads"; left = int(bad.read_text()) if bad.exists() else 0
        if left and a[3].endswith(".mp4"): bad.write_text(str(left - 1)); d = d[:-1] + b"?"
        pathlib.Path(a[4]).write_bytes(d)
'''

BATCH = '''
import json, os, sys, time
from pathlib import Path
asks, out = json.load(open("asks.json")), Path(os.environ["RENDER_OUT"])
key = json.load(open("want.json"))["recipe"]
assert not [k for k in os.environ if k.startswith(("UV_", "PIP_"))], "Colab's own settings leaked in"
print("ComfyUI up in 3.5 s, VRAM in use 1 MB", flush=True)
(out / "comfy.log").write_text("log")
for x in asks:
    pic = (Path("inputs") / x["image"]).read_bytes()
    if x["name"] == "boom": sys.exit("batch: ComfyUI error")
    time.sleep(SLEEP)
    (out / f"{x['name']}__{key}.mp4").write_bytes(b"clip" + pic + bytes(range(256)))
    if x.get("cutout"):   # as finish_video() leaves them
        (out / f"{x['name']}__{key}-cutout.webm").write_bytes(b"webm" + pic)
        (out / f"{x['name']}__{key}-cutout").mkdir()
        for i in range(3):
            (out / f"{x['name']}__{key}-cutout" / f"{i:03d}.png").write_bytes(b"png" + bytes([i]))
    print(json.dumps({"model": key, "ask": x["name"], "seconds": 1.0, "cold": False, "files": 1, "vram_mb": 1}), flush=True)
'''


class Fake(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        d = self.fake = self.tmp / "google"
        for x in ("bin", "pids", "vm/content"):
            (d / x).mkdir(parents=True)
        self.exe(d / "bin" / "colab", FAKE.replace("PYTHON", sys.executable))
        self.smi("Tesla T4, 15360, 580.1")
        here = self.tmp / "imagegen"   # the tool's own folder, with the three slow scripts replaced
        shutil.copytree(imagegen.HERE, here, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        venv = imagegen.MODELS["comfy"]["venv"]
        (here / "linux" / "setup.sh").write_text(
            f'set -eu\nmkdir -p "$RENDER_ROOT/{venv}/bin"\ncat > "$RENDER_ROOT/{venv}/bin/python" <<X\n#!/bin/sh\n'
            f'[ "\\$1" = -c ] && {{ echo 3.12 torch; exit 0; }}\nexec {sys.executable} "\\$@"\nX\n'
            f'chmod +x "$RENDER_ROOT/{venv}/bin/python"\necho setup ran\n')
        (here / "linux" / "fetch.sh").write_text('set -eu\ngrep -q wan2.2 want.json\ncat want.json > "$RENDER_ROOT/fetched.json"\necho fetch ran\n')
        self.here = here
        self.batch(0)
        self.set(units=50, t0=time.time())
        pics = self.tmp / "in"
        pics.mkdir()
        for n in ("lamp", "vase", "boom"):
            (pics / f"{n}.png").write_bytes(n.encode())
        self.out = self.tmp / "out"
        for p in (mock.patch.dict(os.environ, {"FAKE_COLAB": str(d), "PATH": f"{d / 'bin'}:{os.environ['PATH']}", "UV_CONSTRAINT": "x", "TBE_RUNTIME_ADDR": ""}),   # never the real machine's own give-back address
                 
                  mock.patch.object(colab, "HERE", here), mock.patch.object(colab, "LEDGER", self.tmp / "day.json"), mock.patch.object(colab, "LOOK_S", 1), mock.patch.object(colab, "UNITS_EVERY_S", 0),
                  mock.patch.object(colab.time, "sleep", lambda s, real=time.sleep: real(min(s, 0.05)))):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        for p in (self.fake / "pids").glob("*"):
            with contextlib.suppress(OSError):
                os.killpg(int(p.name), signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def exe(self, f, text):
        f.write_text(text)
        f.chmod(0o755)

    def smi(self, line):
        self.exe(self.fake / "bin" / "nvidia-smi", f"#!/bin/sh\necho '{line}'\n")

    def batch(self, sleep):
        (self.here / "pc" / "batch.py").write_text(BATCH.replace("SLEEP", str(sleep)))

    def set(self, **k):
        f = self.fake / "cfg.json"
        f.write_text(json.dumps({**(json.loads(f.read_text()) if f.exists() else {}), **k}))

    def running(self):
        f = self.fake / "sessions.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def calls(self, what):
        f = self.fake / "calls.txt"
        return [s for s in (f.read_text().splitlines() if f.exists() else []) if s.startswith(what)]

    def make(self, *names, more={}, **k):
        """more: other keys of every ask -> (what it ended with or None, everything it printed)"""
        asks = self.tmp / "asks.json"
        asks.write_text(json.dumps([{"name": n, "image": f"in/{n}.png", **more, "params": {"prompt": "it turns", "seconds": 2, "seed": i}} for i, n in enumerate(names)]))
        text, end = io.StringIO(), None
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            try:
                imagegen.make("video", asks, self.out, k.pop("timeout", None), on="colab", **k)
            except SystemExit as e:
                end = str(e)
        return end, text.getvalue()

    def names(self):
        return sorted(p.name for p in self.out.glob("*.mp4*"))

    # ------------------------------------------------------------ goes well

    def test_a_batch(self):
        end, text = self.make("lamp", "vase")
        self.assertIsNone(end, text)
        self.assertEqual(self.names(), ["lamp__video.mp4", "vase__video.mp4"])
        self.assertIn(b"lamp", (self.out / "lamp__video.mp4").read_bytes())
        self.assertEqual(self.running(), {})
        t = json.loads((self.out / "timings.json").read_text())
        self.assertEqual([r["ask"] for r in t["runs"]], ["lamp", "vase"])
        self.assertEqual(t["comfy_boot_s"], 3.5)
        self.assertIn("colab before: 50.00", text)
        self.assertIn("colab after: 50.00", text)
        self.assertEqual((self.out / "comfy.log").read_text(), "log")
        # the same command again: nothing to do, no machine
        end, text = self.make("lamp", "vase")
        self.assertIsNone(end, text)
        self.assertEqual(len(self.calls("new")), 1)
        # another picture under the same name is made again
        (self.tmp / "in" / "lamp.png").write_bytes(b"another")
        self.assertIsNone(self.make("lamp", "vase")[0])
        self.assertIn(b"another", (self.out / "lamp__video.mp4").read_bytes())

    def test_a_clip_with_cutout_and_frames(self):
        more = {"cutout": True, "frames": True, "loop": 0.5}
        end, text = self.make("lamp", more=more)
        self.assertIsNone(end, text)
        self.assertEqual(sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("lamp*")),
                         ["lamp__video-cutout", "lamp__video-cutout.webm", "lamp__video.mp4"])
        self.assertEqual([p.read_bytes() for p in sorted((self.out / "lamp__video-cutout").iterdir())], [b"png\0", b"png\1", b"png\2"])
        fetched = json.loads((self.fake / "vm/content/lazy/work/fetched.json").read_text())
        self.assertIn(imagegen.MODELS["cutout"]["model"], fetched)   # a new machine has no cutout model
        sent = json.loads((self.fake / "vm/content/lazy/job/batch/asks.json").read_text())[0]
        self.assertEqual((sent["params"]["length"], sent["loop"]), (49, 0.5))
        self.assertIsNone(self.make("lamp", more=more)[0])
        self.assertEqual(len(self.calls("new")), 1)
        (self.out / "lamp__video-cutout" / "001.png").unlink()   # a lost frame: made again
        self.assertIsNone(self.make("lamp", more=more)[0])
        self.assertEqual((len(self.calls("new")), len(list((self.out / "lamp__video-cutout").iterdir()))), (2, 3))

    def test_a_damaged_download_is_fetched_again(self):
        (self.fake / "bad_downloads").write_text("2")
        end, text = self.make("lamp")
        self.assertIsNone(end, text)
        self.assertEqual(self.names(), ["lamp__video.mp4"])

    # ------------------------------------------------------------ goes wrong: stopped, and what is done is kept

    def test_downloads_that_stay_damaged(self):
        (self.fake / "bad_downloads").write_text("9")
        end, text = self.make("lamp")
        self.assertIn("did not come back whole", text)
        self.assertIn("Not made: lamp", end)
        self.assertEqual((self.names(), self.running()), ([], {}))

    def test_the_recipe_fails_half_way(self):
        end, text = self.make("lamp", "boom", "vase")
        self.assertIn("1 of 3 came back", end)
        self.assertIn("Not made: boom, vase", end)
        self.assertIn("ComfyUI error", text)
        self.assertEqual((self.names(), self.running()), (["lamp__video.mp4"], {}))
        self.assertIsNone(self.make("lamp", "vase")[0])   # lamp has the same seed as before, so only vase goes up
        sent = json.loads((self.fake / "vm/content/lazy/job/batch/asks.json").read_text())
        self.assertEqual([x["name"] for x in sent], ["vase"])

    def test_setup_and_fetch_fail(self):
        for script, words in (("fetch.sh", "echo 'fetch: x sha256 mismatch (y)' >&2; exit 1"), ("setup.sh", "exit 1")):
            with self.subTest(script):
                old = (self.here / "linux" / script).read_text()
                (self.here / "linux" / script).write_text(words)
                end, text = self.make("lamp")
                (self.here / "linux" / script).write_text(old)
                self.assertIn(f"{script} ended with 1", text)
                self.assertIn("Not made: lamp", end)
                self.assertEqual(self.running(), {})

    def test_the_wrong_card(self):
        for smi, why in (("Tesla L4, 23034, 580.1", "asked for a T4, got a Tesla L4"), ("", "no graphics card")):
            self.smi(smi)
            end, text = self.make("lamp")
            self.assertIn(why, text)
            self.assertEqual((self.running(), self.calls("upload")), ({}, []))

    def test_no_machine_to_be_had(self):
        self.set(new="refused")
        end, text = self.make("lamp")
        self.assertIn("Backend rejected", text)
        self.assertEqual(self.running(), {})

    def test_waits_for_a_card(self):
        self.set(busy=2)
        with mock.patch.object(colab, "CARD_RETRY_S", 0.1):
            end, text = self.make("lamp", wait_min=1)
        self.assertIsNone(end, text)
        self.assertEqual((len(self.calls("new")), self.running()), (3, {}))
        self.set(busy=99)
        end, text = self.make("vase", wait_min=0)
        self.assertIn("no T4 free at Google", text)
        self.assertEqual((len(self.calls("new")), self.running()), (4, {}))

    def test_a_machine_that_does_not_answer_is_swapped(self):
        self.set(deaf=2)
        end, text = self.make("lamp")
        self.assertIsNone(end, text)
        self.assertEqual((len(self.calls("new")), self.running(), text.count("Taking another one")), (3, {}, 2))
        self.set(deaf=99)
        end, text = self.make("vase")
        self.assertIn("does not answer", text)
        self.assertEqual((len(self.calls("new")), self.running()), (6, {}))

    def lost(self, *names, **cfg):
        """make() with some of the tool's calls lost: exec 1 asks for the card, exec 2 is the start, then come the looks"""
        real = colab.call
        self.set(**cfg)
        with mock.patch.object(colab, "call", lambda args, timeout, *a, **k: real(args, 6 if args[0] == "exec" else timeout, *a, **k)):
            end, text = self.make(*names)
        return end, text, len(list((self.fake / "pids").glob("*")))

    def test_a_lost_start_is_sent_again(self):
        end, text, began = self.lost("lamp", lose=[1, 3, 5])   # the first question, the first start, a look
        self.assertIsNone(end, text)
        self.assertEqual((began, len(self.calls("new")), text.count("sending it again"), self.running()), (1, 1, 1, {}))

    def test_a_start_with_a_lost_answer_does_not_run_twice(self):
        end, text, began = self.lost("lamp", mute=[2, 3])
        self.assertIsNone(end, text)
        self.assertEqual((began, text.count("sending it again"), text.count("lamp is here"), self.running()), (1, 2, 1, {}))

    def test_a_start_that_never_arrives(self):
        end, text, began = self.lost("lamp", lose=[2, 3, 4])
        self.assertIn("the job did not start, sent 3 times", text)
        self.assertEqual((began, len(self.calls("new")), self.running()), (0, 1, {}))

    def test_machines_that_never_answered_count_too(self):
        self.set(deaf=2, new_s=1.5)
        seen = []

        def work(m, *a):
            seen.append(m.deaf_s)
            raise colab.Colab("far enough")
        with mock.patch.object(colab, "work", work):
            self.make("lamp")
        self.assertGreaterEqual(seen[0], 3)
        self.assertGreaterEqual(json.loads((self.out / "colab.json").read_text())["sessions"][-1]["minutes"], 0.1)   # 4.5 s, the last one alone has 1.5

    def test_one_machine_only(self):
        self.set(deaf=1)
        with self.assertRaises(colab.Deaf), contextlib.redirect_stdout(io.StringIO()):
            with colab.Machine("T4", machines=1):
                pass
        self.assertEqual((len(self.calls("new")), self.running()), (1, {}))

    def test_new_fails_but_google_started_one(self):
        self.set(new="said_no_but_did")
        self.make("lamp")
        self.assertEqual(self.running(), {})

    def test_a_machine_without_a_name_is_reported_and_left_alone(self):
        self.set(new="lost")
        _, text = self.make("lamp")
        self.assertIn("CHECK THIS", text)
        self.assertEqual(self.running(), {"gpu-t4-0": "?"})

    def test_google_takes_it_back(self):
        self.batch(60)
        n = []
        real = colab.Machine.python

        def python(m, code, *a):
            n.append(1)
            if len(n) == 5:
                (self.fake / "sessions.json").write_text("{}")
            return real(m, code, *a)
        with mock.patch.object(colab.Machine, "python", python):
            end, text = self.make("lamp")
        self.assertIn("the session ended early", text)

    def test_the_limits(self):
        self.batch(60)
        for k, cfg, why in (({"timeout": 4}, {}, "limit of 0 min"), ({"max_units": 1}, {"burn": 0.5}, "stopped at 1 units"),
                            ({"max_units": 0.01}, {"rate": 9999}, "stopped at 0.01 units"), ({}, {"units": 1, "burn": 0.5}, "no units left")):
            with self.subTest(why):
                (self.tmp / "day.json").unlink(missing_ok=True)   # the made-up price above uses up a day
                self.set(**{"units": 50, "burn": 0, "rate": 2, "t0": time.time(), **cfg})
                end, text = self.make("lamp", **k)
                self.assertIn(why, text)
                self.assertEqual(self.running(), {})

    def test_other_machines_on_the_account_are_not_our_units(self):
        self.set(units=50, burn=0.5, rate=1.32, others=2, t0=time.time())   # the others empty the balance fast
        end, text = self.make("lamp", max_units=0.3)
        self.assertIsNone(end, text)
        self.assertNotIn("stopped at", text)
        last = json.loads((self.out / "colab.json").read_text())["sessions"][-1]
        self.assertTrue(last["shared"])
        self.assertLess(last["units"], 0.1)
        self.assertLess(json.loads((self.tmp / "day.json").read_text())["used"], 0.1)
        self.assertEqual([c for c in self.calls("stop") if "cpu-" in c], [])   # and nobody else's machine is stopped

    def test_beside_others_our_own_limits_still_stop_it(self):
        self.batch(60)
        for k, cfg, rates, why in (({"max_units": 0.01}, {"rate": 9999}, {"T4": 9999}, "stopped at 0.01 units"),
                                   ({"max_units": 0.01}, {"rate": 9999}, {}, "stopped at 0.01 units"),   # a card without a known price: the whole sum
                                   ({}, {"units": 1, "burn": 0.5}, {"T4": 1.32}, "no units left")):
            with self.subTest(why, rates=rates), mock.patch.object(colab, "RATES", rates):
                (self.tmp / "day.json").unlink(missing_ok=True)
                self.set(**{"units": 50, "burn": 0, "rate": 1.32, "others": 2, "t0": time.time(), **cfg})
                _, text = self.make("lamp", **k)
                self.assertIn(why, text)
                self.assertEqual(self.running(), {})

    def test_no_units(self):
        self.set(units=0.2)
        end, _ = self.make("lamp")
        self.assertIn("no Colab units left", end)
        self.assertEqual(self.calls("new"), [])

    def test_the_day_has_a_cap(self):
        day, today = self.tmp / "day.json", time.strftime("%Y-%m-%d")
        self.batch(60)
        day.write_text(json.dumps({"day": today, "used": 19}))
        self.set(units=50, burn=0.5, t0=time.time())
        _, text = self.make("lamp", max_units=100)   # --max-units cannot go past the day
        self.assertIn("stopped at 1 units", text)
        self.assertEqual(self.running(), {})
        self.assertGreaterEqual(json.loads(day.read_text())["used"], 20)
        n = len(self.calls("new"))
        end, _ = self.make("lamp")
        self.assertIn("today's 20 Colab units are used", end)
        self.assertEqual(len(self.calls("new")), n)
        day.write_text(json.dumps({"day": "2026-01-01", "used": 20}))   # another day's do not count
        self.batch(0)
        self.set(units=50, burn=0, t0=time.time())
        self.assertIsNone(self.make("lamp")[0])
        self.assertEqual(json.loads(day.read_text())["day"], today)

    def test_not_signed_in(self):
        self.set(signed_out=True)
        end, text = self.make("lamp")
        self.assertIn("not signed in", end)
        self.assertNotIn("accounts.example", end + text)

    def test_one_at_a_time(self):
        (self.fake / "sessions.json").write_text('{"gpu-t4-7": "lazylink-old"}')
        end, _ = self.make("lamp")
        self.assertIn("already running", end)
        with contextlib.redirect_stdout(io.StringIO()):
            colab.command("stop")
        self.assertEqual(self.running(), {})

    def test_a_stop_that_fails_is_tried_again_and_never_quiet(self):
        (self.fake / "stop_fails").write_text("3")
        self.assertIsNone(self.make("lamp")[0])
        self.assertEqual(self.running(), {})
        (self.fake / "stop_fails").write_text("99")
        _, text = self.make("vase")
        self.assertIn("MAY STILL BE RUNNING", text)

    def test_only_recipes_cleared_for_it(self):
        asks = self.tmp / "asks.json"
        asks.write_text('[{"name": "a", "image": "in/lamp.png"}]')
        for key, why in (("normals", "not set up for Colab"), ("mesh_trellis", "not set up for Colab"), ("mesh", "refused, nothing sent")):
            with self.assertRaises(SystemExit) as e:
                imagegen.make(key, asks, self.out, None, on="colab")
            self.assertIn(why, str(e.exception))

    def test_killed(self):
        """A real process, told to stop while its machine starts and while it works."""
        self.batch(60)
        asks = self.tmp / "asks.json"
        asks.write_text('[{"name": "lamp", "image": "in/lamp.png"}]')
        code = textwrap.dedent(f"""
            import sys; sys.path.insert(0, {str(imagegen.HERE)!r})
            import colab, imagegen, pathlib
            colab.HERE = pathlib.Path({str(self.here)!r}); colab.LOOK_S = 1; colab.LEDGER = pathlib.Path({str(self.tmp / "day.json")!r})
            imagegen.make("video", pathlib.Path({str(asks)!r}), {str(self.out)!r}, None, on="colab")""")
        for sig, until in ((signal.SIGTERM, "new"), (signal.SIGINT, "exec -s"), (signal.SIGHUP, "exec -s")):
            with self.subTest(sig):
                self.set(new_s=2 if until == "new" else 0)
                (self.fake / "calls.txt").unlink(missing_ok=True)
                p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
                want = 1 if until == "new" else 4
                for _ in range(400):
                    if len(self.calls(until)) >= want:
                        break
                    subprocess.run(["sleep", "0.05"])
                subprocess.run(["sleep", "0.5"])
                p.send_signal(sig)
                text = p.communicate(timeout=60)[0]
                self.assertIn(f"stopped by {sig.name}", text)
                self.assertEqual(self.running(), {}, text)
                self.assertTrue(self.calls("stop"), text)


class Driver(unittest.TestCase):
    def test_gives_the_machine_back_when_nobody_looks(self):
        """colab_job.py on its own, with a stand-in for Google's give-back address."""
        import http.server, threading
        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for limit, abandon, why in ((60, 1, "nobody looked"), (1, 60, "limit")):
                with tempfile.TemporaryDirectory() as td:
                    job = Path(td) / "job"
                    (job / "batch").mkdir(parents=True)
                    shutil.copy(imagegen.HERE / "linux" / "colab_job.py", job)
                    shutil.copy(imagegen.HERE / "models.json", job / "batch")
                    (job / "batch" / "want.json").write_text('{"recipe": "video", "files": [], "ask_s": 60}')
                    for s in ("setup.sh", "fetch.sh"):
                        (job / s).write_text("sleep 60\n")
                    subprocess.run([sys.executable, "colab_job.py", str(limit), str(abandon)], cwd=job, timeout=40, env={
                        **os.environ, "LAZY_COLAB_ROOT": str(Path(td) / "root"), "TBE_RUNTIME_ADDR": f"127.0.0.1:{srv.server_port}"})
                    self.assertIn(why, (Path(td) / "root" / "events.jsonl").read_text())
            self.assertEqual(got, ["/unassign"] * 2)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
