"""Runner holds (pc/runner.ps1 "Holds"): `pcjob pause` and the graphics memory check keep a queued job waiting, and
pcjob says why in `list` and `wait`. 2026-12-02: an art job started beside the owner's own 19 GB model on the Kiln and
their screen went black; a job queued before a `pcjob quiet` hold started during it.
The sh halves and the sh runners' hold functions run here with bash; the Windows runner's are in
pc/test-runner-hold.ps1. Run: python3 -m unittest test_pcjob_hold"""
import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from test_pcjob_release import REPO, load_pcjob

SH_ONLY = unittest.skipIf(sys.platform == "win32", "the sh halves run only on a Linux or Mac PC")


def runner_holds_block(name):
    """The holds section of an sh runner, as it is in the file."""
    s = (REPO / name / "runner.sh").read_text()
    return s[s.index("# ---- holds"):s.index("# The oldest folder")]


class Ops(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = {k: getattr(self.pc, k) for k in ("ROOT", "on_pc", "QUIET", "runner_alive", "lane_state", "OS_NAME", "JOBS", "MEDIA", "RUNNER_DIR")}
        self.pc.ROOT = str(self.tmp)
        self.pc.JOBS, self.pc.MEDIA, self.pc.RUNNER_DIR = (self.pc.ROOT + "/jobs", self.pc.ROOT + "/media",
                                                            self.pc.ROOT + "/runner")
        (self.tmp / "jobs" / "j1").mkdir(parents=True)
        (self.tmp / "jobs" / "j1" / "ready").write_text("x")

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, op, *args):
        return subprocess.run(["bash", "-c", op(*args)[1]], capture_output=True, text=True, check=True).stdout

    @SH_ONLY
    def test_queued_status_carries_the_hold(self):
        self.assertEqual(json.loads(self.sh(self.pc.op_status, "j1")), {"state": "queued"})
        why = '2026-12-02T19:31:05-06:00 the graphics card has 4.6 GB free; a "quote" and a \\ back'
        (self.tmp / "runner.hold").write_text(why + "\n")
        st = json.loads(self.sh(self.pc.op_status, "j1"))
        self.assertEqual(st, {"state": "queued", "held": why})
        self.assertEqual(self.pc.held_text(st), 'held since 19:31: the graphics card has 4.6 GB free; a "quote" and a \\ back')

    @SH_ONLY
    def test_pause_op_and_holds_op(self):
        self.assertEqual(self.sh(self.pc.op_pause, 1893456000).strip(), "set")
        self.assertEqual((self.tmp / "pause-until").read_text().strip(), "1893456000")
        (self.tmp / "runner.hold").write_text("2026-12-02T19:31:05-06:00 paused until 2030-01-01 00:00\n")
        rows = dict(line.split("\t", 1) for line in self.sh(self.pc.op_holds).splitlines())
        self.assertEqual(rows, {"runner": "2026-12-02T19:31:05-06:00 paused until 2030-01-01 00:00", "pause": "1893456000"})
        self.assertEqual(self.sh(self.pc.op_pause, None).strip(), "lifted")
        self.assertFalse((self.tmp / "pause-until").exists())

    def test_a_hold_of_one_line_is_a_file_of_its_own(self):
        self.pc.OS_NAME = "windows"
        said, calls = {"pause": "set", "lift": "lifted"}, []

        def fake(op, *a, **k):
            calls.append((op.__name__, *a))
            return said["lift" if a[0] is None else "pause"]
        self.pc.on_pc = fake

        def pause(until, lane):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.pc.cmd_pause(argparse.Namespace(until=until, lane=lane))
            return out.getvalue()
        self.assertIn("main line starts no job until", pause("23:59", "main"))
        self.assertEqual((calls[-1][0], calls[-1][2]), ("op_pause", "main"))
        self.assertIn("main line's own hold is lifted", pause("off", "main"))
        self.assertEqual(calls[-1], ("op_pause", None, "main"))
        pause("23:59", None); pause("off", None)
        self.assertEqual([len(c) for c in calls[-2:]], [2, 2])   # without --lane: the call it always was
        said["pause"] = "old runner"   # nothing would have read the file: never say it holds
        with self.assertRaises(SystemExit) as stop:
            pause("23:59", "main")
        self.assertIn("NOT held", str(stop.exception))
        self.pc.OS_NAME = "linux"
        with self.assertRaises(SystemExit):
            pause("23:59", "main")
        self.assertEqual(len(calls), 5)

    def test_the_owners_pause_stays(self):
        """2026-12-27: a program on the PC pauses it for its owner; a timing run's `pause off` must not lift that."""
        self.pc.OS_NAME, self.pc.QUIET = "windows", self.tmp / "quiet"
        until, said, calls = datetime.now() + timedelta(hours=2), [""], []

        def fake(op, *a, **k):
            calls.append((op.__name__, *a))
            return said[0]
        self.pc.on_pc = fake

        def run(cmd, **k):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cmd(argparse.Namespace(**k))
            return out.getvalue().strip()
        said[0] = f"playing {int(until.timestamp())} False"
        stays = f"the owner is playing until {until:%H:%M}, the pause stays"
        soon = f"{datetime.now() + timedelta(minutes=30):%H:%M}"
        for out in (run(self.pc.cmd_pause, until="off", lane=None), run(self.pc.cmd_quiet, until="off", pause=True)):
            self.assertTrue(out.splitlines()[-1].startswith(stays), out)
            self.assertIn("delete owner-playing.json", out)
            self.assertNotIn("lifted: ", out)
        for out in (run(self.pc.cmd_pause, until=soon, lane=None), run(self.pc.cmd_quiet, until=soon, pause=True)):
            self.assertIn(f"{stays} (yours, until {soon},", out)
        said[0] = f"playing {int(until.timestamp()) + 365 * 86400} True"   # until they say so: a year ahead, never shown
        self.assertTrue(run(self.pc.cmd_pause, until="off", lane=None).startswith("the owner is playing until they stop, the pause stays"))
        for word in ("lifted", "set", "", None):
            self.assertIsNone(self.pc.owner_stays(word))
        self.assertEqual({c[0] for c in calls}, {"op_pause"})

    def test_the_pc_side_looks_at_the_owners_note(self):
        off, on = self.pc.op_pause(None)[0], self.pc.op_pause(1893456000)[0]
        for script, want in ((off, "$w = 0;"), (on, "$w = 1893456000;")):
            self.assertIn("/owner-playing.json'", script)
            self.assertIn(want, script)
        for one_line in (self.pc.op_pause(None, "main")[0], self.pc.op_pause(1893456000, "main")[0]):
            self.assertNotIn("owner-playing", one_line)

    def test_a_far_pause_is_shown_with_its_date(self):
        near, far = datetime.now() + timedelta(hours=3), datetime.now() + timedelta(days=365)
        self.assertEqual(self.pc.clock(near), f"{near:%H:%M}")
        self.assertEqual(self.pc.clock(far), f"{far:%Y-%m-%d %H:%M}")

    def test_the_pc_side_of_a_hold_of_one_line(self):
        every, main = self.pc.op_pause(1893456000)[0], self.pc.op_pause(1893456000, "main")[0]
        self.assertIn("/pause-until' '1893456000'", every)
        self.assertIn("/pause-until-main' '1893456000'", main)
        self.assertIn("LanePauseFile", main)   # what a runner that knows such holds has in its script
        runner = (Path(__file__).resolve().parents[1] / "pc" / "runner.ps1").read_text(encoding="utf-8")
        self.assertIn("$LanePauseFile = Join-Path $Root \"pause-until-", runner)
        self.assertNotIn("pause-until-main", self.pc.op_pause(None)[0])
        self.assertIn("/pause-until-main'", self.pc.op_pause(None, "main")[0])
        why = runner[runner.index('return "only the $n line is held'):].splitlines()[0]
        self.assertNotIn("paused until", why)   # other tools read those words as a pause of every line

    @SH_ONLY
    def test_job_json_says_vram_only_when_given(self):
        self.sh(self.pc.op_mark_ready, "j1", 600, "", None)
        self.assertEqual(json.loads((self.tmp / "jobs" / "j1" / "job.json").read_text()), {"timeout_s": 600})
        self.sh(self.pc.op_mark_ready, "j1", 600, "", 0.0)
        self.assertEqual(json.loads((self.tmp / "jobs" / "j1" / "job.json").read_text()), {"timeout_s": 600, "vram_gb": 0.0})

    def test_lane_is_busy_while_its_jobs_would_wait_for_a_render(self):
        for said, state, line in (("2 0 0 0", "free", "test lane: free"), ("2 1 0 1", "busy", "test lane: busy (1 running, 0 queued)"),
                                  ("2 0 0 1", "busy", "test lane: busy (it waits for a film render or an encode)"),
                                  ("90 0 0 1", "down", "test lane: down (heartbeat 90s ago)")):
            self.pc.on_pc = lambda op, *a, **k: said
            st = self.saved["lane_state"]("test")
            self.assertEqual((st[0], self.pc.lane_line("test", st)), (state, line))

    def test_holds_reads_windows_times(self):
        self.pc.on_pc = lambda op, *a, **k: ("runner\t2026-12-02T19:31:05.1234567-06:00 paused until 2026-12-02 20:15\n"
                                             "runner-test\t2026-12-02T19:40:00.0000000-06:00 paused until 2026-12-02 20:15\n"
                                             "pause\t1764728100\n")
        self.assertEqual(self.pc.holds(), {"runner": "holding since 19:31: paused until 2026-12-02 20:15",
                                           "runner-test": "holding since 19:40: paused until 2026-12-02 20:15"})

    def test_list_keeps_the_lines_other_tools_read(self):
        """refresh-kit reads 'runner: up' with re.search(r"runner\\W+(up|down)"), the Kiln keeper and the who-board
        look for 'runner: up' and 'lane: busy': a hold is added inside those lines, never in front of them."""
        def fake(op, *a, **k):
            if op is self.pc.op_list_jobs:
                return "queued     20261202-193000-art"
            if op is self.pc.op_holds:
                return ("runner\t2026-12-02T19:31:05.1-06:00 the graphics card has 4.6 GB free\n"
                        "runner-test\t2026-12-02T19:32:00.1-06:00 paused until 2026-12-02 20:15")
            raise AssertionError(op)
        self.pc.on_pc = fake
        self.pc.OS_NAME = "windows"
        self.pc.runner_alive = lambda: (True, 1)
        self.pc.lane_state = lambda ln: ("busy", 1, 0, 1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.pc.cmd_list(argparse.Namespace(lane=None))
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "queued     20261202-193000-art")
        self.assertEqual(lines[1], "runner: up (heartbeat 1s ago; holding since 19:31: the graphics card has 4.6 GB free)")
        self.assertEqual(re.search(r"runner\W+(up|down)", lines[1], re.I).group(1), "up")
        self.assertTrue(lines[2].startswith("test lane: busy (0 running, 1 queued); holding since 19:32: paused"))

    def test_quiet_pause_pauses_first_and_holds_even_when_the_pc_does_not_answer(self):
        self.pc.QUIET = self.tmp / "quiet"
        calls = []

        def answers(op, *a, **k):
            calls.append((op.__name__, self.pc.QUIET.exists(), a))
            return "set"
        self.pc.on_pc = answers
        with contextlib.redirect_stdout(io.StringIO()):
            self.pc.cmd_quiet(argparse.Namespace(until="23:59", pause=True))
        self.assertEqual([(c[0], c[1]) for c in calls], [("op_pause", True)])   # the hold is set first, then the one ssh
        self.assertAlmostEqual(calls[0][2][0], self.pc.quiet_until().timestamp(), delta=1)

        self.pc.QUIET.unlink()

        def silent(op, *a, **k):
            sys.exit(self.pc.NO_ANSWER + ": ssh gave no answer in 30 s")
        self.pc.on_pc = silent
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.pc.cmd_quiet(argparse.Namespace(until="23:59", pause=True))
        self.assertIsNotNone(self.pc.quiet_until())
        self.assertIn("could not pause", err.getvalue())

        self.pc.QUIET.unlink()
        self.pc.on_pc = lambda *a, **k: self.fail("plain quiet never reaches the PC")
        with contextlib.redirect_stdout(io.StringIO()):
            self.pc.cmd_quiet(argparse.Namespace(until="23:59", pause=False))
        self.assertIsNotNone(self.pc.quiet_until())


class QuietHoldSetAgain(unittest.TestCase):
    """2026-12-12: a hold was lifted and set again (quiet off, then quiet 07:00 --pause). A run waiting it out read the
    hold clear once, sent Wake-on-LAN, then hit the new hold and failed. A waiting run now sends only after the hold
    stays off for QUIET_CLEAR checks in a row, never wakes the PC while a hold is set, and `quiet --pause` moves a
    hold with no gap."""

    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        names = ("QUIET", "on_pc", "wake", "runner_alive", "claim_id", "reachable", "magic_packet", "HOLD_BYPASS")
        self.saved = {k: getattr(self.pc, k) for k in names}
        self.saved_cfg = dict(self.pc.CFG)
        self.pc.QUIET = self.tmp / "quiet"
        self.pc.CFG.update(pc_address="test-pc", pc_mac="00-11-22-33-44-55")   # a paired PC; nothing dials it
        self.pc.CFG.pop("cheap_only", None)

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)
        self.pc.CFG.clear(); self.pc.CFG.update(self.saved_cfg)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def hold(self, on):
        if on:
            self.pc.write_quiet(datetime.now() + timedelta(hours=1))
        else:
            self.pc.QUIET.unlink(missing_ok=True)

    def flapping_sleep(self, states):
        """time.sleep stand-in: each call sets the hold on or off from states, then off for good."""
        calls = []

        def sleep(_s):
            calls.append(_s)
            self.hold(states[len(calls) - 1] if len(calls) <= len(states) else False)
        return sleep, calls

    def test_wait_needs_the_hold_off_for_several_checks_in_a_row(self):
        self.assertFalse(self.pc.wait_quiet_clear())   # no hold: no wait at all
        self.hold(True)
        sleep, calls = self.flapping_sleep([False, True, False, True])   # off once, back on, off once, back on
        with mock.patch.object(self.pc.time, "sleep", sleep), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(self.pc.wait_quiet_clear())
        self.assertEqual(len(calls), 4 + self.pc.QUIET_CLEAR)

    def test_run_never_wakes_the_pc_under_a_hold_set_again(self):
        job = self.tmp / "job"; job.mkdir(); (job / "job.ps1").write_text("'hi'")
        woke_under = []
        self.pc.wake = lambda *a: woke_under.append(self.pc.quiet_until())
        self.pc.runner_alive = lambda: (False, 99)   # ends the run right after the wake, before anything is sent
        self.pc.claim_id = lambda name: "20261212-232700-test"
        self.hold(True)
        sleep, calls = self.flapping_sleep([False, True])   # the 23:27 off/on
        with mock.patch.object(self.pc.time, "sleep", sleep), mock.patch.dict(os.environ, {"LAZY_CHEAP": "0"}), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as end:
            self.pc.cmd_run(argparse.Namespace(dir=str(job), name="test", timeout=60, lane=None, vram_gb=None,
                                               cheap=False, wait=False, fetch=None))
        self.assertIn("not running", str(end.exception.code))
        self.assertEqual(woke_under, [None])   # woken once, with no hold set
        self.assertEqual(len(calls), 2 + self.pc.QUIET_CLEAR)

    def test_run_waits_again_when_a_hold_comes_back_while_it_wakes_the_pc(self):
        job = self.tmp / "job"; job.mkdir(); (job / "job.ps1").write_text("'hi'")
        wakes = []

        def wake(*a):
            wakes.append(1)
            if len(wakes) == 1:   # a hold set while the first wake ran
                self.hold(True)
                sys.exit(75)
        self.pc.wake = wake
        self.pc.runner_alive = lambda: (False, 99)
        self.pc.claim_id = lambda name: "20261212-232700-test"
        sleep, calls = self.flapping_sleep([])   # the hold goes for good at the next check
        with mock.patch.object(self.pc.time, "sleep", sleep), mock.patch.dict(os.environ, {"LAZY_CHEAP": "0"}), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as end:
            self.pc.cmd_run(argparse.Namespace(dir=str(job), name="test", timeout=60, lane=None, vram_gb=None,
                                               cheap=False, wait=False, fetch=None))
        self.assertIn("not running", str(end.exception.code))   # waited again, not "exit 75" for the hold
        self.assertEqual(len(wakes), 2)
        self.assertEqual(len(calls), self.pc.QUIET_CLEAR)

    def test_wake_stops_sending_packets_once_a_hold_is_set(self):
        packets = []
        self.pc.reachable = lambda: False

        def packet():
            packets.append(1)
            self.hold(True)
        self.pc.magic_packet = packet
        with mock.patch.object(self.pc.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as end:
            self.pc.wake()
        self.assertEqual(end.exception.code, 75)
        self.assertEqual(len(packets), 1)

    def test_quiet_pause_under_a_hold_keeps_it_and_makes_its_one_ssh(self):
        self.hold(True)
        calls = []

        def on_pc(op, *a, **k):   # like ps(): every ssh checks the hold first
            self.pc.need_config()
            calls.append((op.__name__, self.pc.quiet_until() is not None))
            return "set"
        self.pc.on_pc = on_pc
        with contextlib.redirect_stdout(io.StringIO()):
            self.pc.cmd_quiet(argparse.Namespace(until="23:59", pause=True))
        self.assertEqual(calls, [("op_pause", True)])
        self.assertFalse(self.pc.HOLD_BYPASS)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as end:
            self.pc.need_config()   # every other ssh is still refused
        self.assertEqual(end.exception.code, 75)
        self.assertEqual(list(self.tmp.glob("quiet.*")), [])   # no temp file left beside the hold


@SH_ONLY
class ShRunners(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.tmp / "job").mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def bash(self, runner, body, mem="24576, 19456"):
        smi = self.bin / "nvidia-smi"
        smi.write_text(f'#!/bin/sh\necho x >> "{self.tmp}/smi-calls"\necho "{mem}"\n')
        smi.chmod(0o755)
        script = (f'ROOT={self.tmp}; log() {{ echo "LOG $*" >> "$ROOT/log"; }}; now() {{ echo 2026-12-02T19:31:05-0600; }}\n'
                  + runner_holds_block(runner) + "\n" + body)
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=True).stdout

    def test_mac_runner_pause(self):
        (self.tmp / "pause-until").write_text(f"{int(time.time()) + 3600}\n")
        self.assertIn("paused until", self.bash("macpc", 'pause_hold'))
        (self.tmp / "pause-until").write_text(f"{int(time.time()) - 5}\n")
        self.assertEqual(self.bash("macpc", 'pause_hold'), "")
        (self.tmp / "pause-until").write_text("not a time\n")
        self.assertEqual(self.bash("macpc", 'pause_hold'), "")

    def test_set_hold_writes_and_clears_once(self):
        self.bash("macpc", 'set_hold "paused"; set_hold "paused"; cat "$ROOT/runner.hold"; set_hold ""')
        self.assertFalse((self.tmp / "runner.hold").exists())
        self.assertEqual((self.tmp / "log").read_text().splitlines(), ["LOG holding: paused", "LOG hold over"])

    def test_linux_gpu_hold(self):
        job = self.tmp / "job"
        (job / "job.json").write_text('{"timeout_s": 600}')
        out = self.bash("linux", f'gpu_hold "{job}"; echo "$GPU_WHY"; gpu_hold "{job}"; echo "$GPU_WHY"')
        first, second = out.splitlines()
        self.assertEqual(first, "the graphics card has 5.0 GB free (19.0 of 24.0 GB in use by other programs); "
                                "the job needs 16.0 GB")
        self.assertEqual(second, first)
        self.assertEqual(len((self.tmp / "smi-calls").read_text().splitlines()), 1)   # once a minute, not every loop
        (job / "job.json").write_text('{"timeout_s": 600, "vram_gb": 4}')
        self.assertEqual(self.bash("linux", f'gpu_hold "{job}"; echo "$GPU_WHY"').strip(), "")
        (job / "job.json").write_text('{"timeout_s": 600, "vram_gb": 0}')
        self.assertEqual(self.bash("linux", f'gpu_hold "{job}"; echo "$GPU_WHY"', mem="24576, 24000").strip(), "")
        (job / "job.json").write_text('{"timeout_s": 600}')
        self.assertEqual(self.bash("linux", f'gpu_hold "{job}"; echo "$GPU_WHY"', mem="24576, 2048").strip(), "")



class StateFilesInWorkFolder(unittest.TestCase):
    """The runner writes its heartbeat and hold files in its work folder (Root), not beside runner.ps1. 2026-12-10: with
    pc_runner_dir on C: and the work folder on M:, pcjob read C:\\render\\runner.heartbeat, called the runner DOWN and
    refused every send."""

    def test_heartbeat_and_holds_read_from_root(self):
        pc = load_pcjob()
        saved = (pc.ROOT, pc.RUNNER_DIR)
        try:
            pc.ROOT, pc.RUNNER_DIR = "M:/render", "C:/render/runner"
            for ps in (pc.op_heartbeat_age()[0], pc.op_lane_state("test")[0], pc.ps_held("D:/render/jobs/x")):
                self.assertIn("M:/render/runner", ps)
                self.assertNotIn("C:/render/runner.", ps)
                self.assertNotIn("C:/render/runner-", ps)
        finally:
            pc.ROOT, pc.RUNNER_DIR = saved



@SH_ONLY
class OddBytesFromThePC(unittest.TestCase):
    """2026-12-10: a job log with bytes that aren't UTF-8 crashed `pcjob log` (UnicodeDecodeError). ps() and sh()
    read the PC's output with bad bytes replaced."""

    def test_bad_bytes_are_replaced(self):
        pc = load_pcjob()
        tmp = Path(tempfile.mkdtemp())
        saved = (pc.QUIET, os.environ["PATH"], dict(pc.CFG))
        try:
            ssh = tmp / "ssh"   # stands in for the PC: prints a log line with a cp1252 byte and a stray 0xff
            ssh.write_text("#!/bin/sh\nprintf 'caf\\351 ok \\377 done\\n'\n")
            ssh.chmod(0o755)
            pc.QUIET = tmp / "no-quiet-hold"
            pc.CFG["pc_address"] = "test-pc"   # a paired PC; the fake ssh never dials it
            os.environ["PATH"] = f"{tmp}{os.pathsep}{saved[1]}"
            for run in (pc.ps, pc.sh):
                out = run("Get-Content log.txt", check=False)
                self.assertIn("ok", out)
                self.assertIn("done", out)
                self.assertIn("\ufffd", out)
        finally:
            pc.QUIET, os.environ["PATH"] = saved[:2]
            pc.CFG.clear(); pc.CFG.update(saved[2])
            shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
