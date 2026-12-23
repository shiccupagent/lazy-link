"""pcjob's CPU priority for graphics card jobs (job.json "priority") and `sleep --keep-queue`. The runner's half is in
pc/test-runner-priority.ps1. Run: python3 -m unittest test_pcjob_priority"""
import argparse
import contextlib
import io
import json
import time
import unittest

from test_pcjob_release import REPO, load_pcjob


class Base(unittest.TestCase):
    KEEP = ("CFG", "OS_NAME", "on_pc", "in_use")

    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.saved = {k: getattr(self.pc, k) for k in self.KEEP}
        self.pc.CFG, self.pc.OS_NAME = {}, "windows"

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)


class Priority(Base):
    def pick(self, lane="", **k):
        return self.pc.job_priority(argparse.Namespace(**k), lane)

    def test_voice_and_music_senders_go_above(self):
        self.assertEqual(self.pick(priority="auto"), "above")
        self.assertEqual(self.pick(priority="auto", vram_gb=6.0), "above")

    def test_every_other_job_stays_normal(self):
        self.assertIsNone(self.pick())                      # a caller whose Namespace has neither field
        self.assertIsNone(self.pick(vram_gb=10.0))          # a film set: it uses the card, but nobody asked
        self.assertIsNone(self.pick(priority="normal"))

    def test_auto_gives_way(self):
        self.assertIsNone(self.pick(priority="auto", vram_gb=0.0))
        self.assertIsNone(self.pick(lane="test", priority="auto"))
        self.pc.CFG = {"gpu_priority": "normal"}            # the switch for every job
        self.assertIsNone(self.pick(priority="auto"))
        self.assertEqual(self.pick(priority="above"), "above")
        self.pc.CFG, self.pc.OS_NAME = {}, "linux"
        self.assertIsNone(self.pick(priority="auto"))

    def test_asking_for_what_cannot_be_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "test lane"):
            self.pick(lane="test", priority="above")
        self.pc.OS_NAME = "mac"
        with self.assertRaisesRegex(SystemExit, "Windows"):
            self.pick(priority="above")
        self.pc.OS_NAME, self.pc.CFG = "windows", {"gpu_priority": "high"}
        with self.assertRaisesRegex(SystemExit, "gpu_priority"):
            self.pick(priority="auto")

    def test_which_senders_ask(self):
        """Voice senders and the music recipe ask; pictures, clips, film renders, Blender and the local language model do not."""
        asks = {f: 'priority="auto"' in (REPO / f).read_text() for f in (
            "imagegen/imagegen.py", "voice/describe.py", "voice/speak.py", "voice/clone.py", "voice/tryvoice.py",
            "imagegen/pcsubmit.py", "video/webvideo.py", "video/fluid.py", "local/local.py")}
        self.assertEqual([f for f, y in asks.items() if not y],
                         ["imagegen/imagegen.py", "imagegen/pcsubmit.py", "video/webvideo.py", "video/fluid.py", "local/local.py"])
        recipes = json.loads((REPO / "imagegen/models.json").read_text())["recipes"]
        self.assertEqual({k: r["priority"] for k, r in recipes.items() if "priority" in r}, {"music3": "auto"})
        self.assertIn('priority=r.get("priority")', (REPO / "imagegen/imagegen.py").read_text())

    def test_job_json(self):
        def js(*a, **k):
            return json.loads(self.pc.op_mark_ready("j1", 600, *a, **k)[0].split("job.json' '")[1].split("'; ")[0])
        self.assertEqual(js(), {"timeout_s": 600})          # as before: the runner reads that as normal
        self.assertEqual(js("", 6.0, False, "above"), {"timeout_s": 600, "vram_gb": 6.0, "priority": "above"})


class KeepQueue(Base):
    def go(self, main="", test="", pause=None, keep=True):
        slept = []

        def fake(op, *a, **k):
            if op is self.pc.op_list_jobs:
                return test if a and a[0] == "test" else main
            if op is self.pc.op_holds:
                return f"pause\t{int(pause)}" if pause else ""
            if op is self.pc.op_busy_jobs:
                return str((main + "\n" + test).count("queued") + (main + "\n" + test).count("running"))
            if op is self.pc.op_sleep:
                slept.append(a)
                return ""
            raise AssertionError(op)
        self.pc.on_pc, self.pc.in_use = fake, lambda: False
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                self.pc.cmd_sleep(argparse.Namespace(hibernate=True, sleep=False, nobody_there=False, keep_queue=keep))
        except SystemExit as e:
            return slept, str(e.code)
        return slept, out.getvalue()

    def test_queued_jobs_under_a_pause_stay(self):
        slept, said = self.go("done       a\nqueued     b\nqueued     c", pause=time.time() + 3600)
        self.assertEqual(slept, [(True,)])
        self.assertIn("2 queued job(s) wait there", said)

    def test_nothing_queued_needs_no_pause(self):
        self.assertEqual(self.go("done       a")[0], [(True,)])

    def test_refuses(self):
        later = time.time() + 3600
        for main, test, pause, why in (("running    a\nqueued     b", "", later, "a still running"),
                                       ("", "running    t1", later, "t1 still running"),
                                       ("cancelling a", "", later, "a still running"),
                                       ("queued     b", "", None, "pcjob pause"),
                                       ("queued     b", "", time.time() - 5, "pcjob pause")):
            slept, said = self.go(main, test, pause)
            self.assertEqual(slept, [], said)
            self.assertIn(why, said)

    def test_without_the_option_a_queued_job_still_stops_it(self):
        slept, said = self.go("queued     b", pause=time.time() + 3600, keep=False)
        self.assertEqual(slept, [])
        self.assertIn("1 job(s) queued or running", said)


if __name__ == "__main__":
    unittest.main()
