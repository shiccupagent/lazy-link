"""pcjob wait looks at the PC gently: one shared snapshot of the PC's queue for every waiting pcjob on this computer,
looked at every 15 s while the job runs or is next, every 60 s while it waits behind others and every 150 s while the
PC holds its queue. 2026-12-09: about 20 waiters each made 2 ssh logons every 10 s, 36 PowerShells ran on the Kiln at
once and its owner, using it, could not open Windows Settings.
Run: python3 -m unittest test_pcjob_wait"""
import argparse
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_pcjob_release import load_pcjob

SH_ONLY = unittest.skipIf(sys.platform == "win32", "the sh halves run only on a Linux or Mac PC")


class Snapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = {k: getattr(self.pc, k) for k in ("ROOT", "on_pc", "SNAPSHOT", "HOST", "JOBS", "MEDIA", "RUNNER_DIR")}
        self.pc.ROOT = str(self.tmp / "root")
        self.pc.JOBS, self.pc.MEDIA, self.pc.RUNNER_DIR = (self.pc.ROOT + "/jobs", self.pc.ROOT + "/media",
                                                            self.pc.ROOT + "/runner")
        self.pc.SNAPSHOT = self.tmp / ".pc-snapshot.json"

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def job(self, name, *files, status=None, lane=""):
        d = Path(self.pc.ROOT) / "jobs" / name
        d.mkdir(parents=True)
        for f in files:
            (d / f).write_text("x")
        if lane:
            (d / "lane").write_text(lane + "\n")
        if status:
            (d / "status.json").write_text(json.dumps({"state": status, "error": ""}, indent=1))

    @SH_ONLY
    def test_sh_snapshot_lists_every_job_hold_and_pause(self):
        self.job("j1", "ready", status="done")
        self.job("j2", "ready", status="running", lane="test")
        self.job("j3", "ready")
        self.job("j4")
        self.job("j5", "ready", "cancel")
        (Path(self.pc.ROOT) / "runner-test.hold").write_text("2026-12-09T20:30:00-05:00 paused until 01:00\n")
        (Path(self.pc.ROOT) / "pause-until").write_text("1893456000\n")
        out = subprocess.run(["bash", "-c", self.pc.op_snapshot()[1]], capture_output=True, text=True, check=True).stdout
        snap = self.pc.read_snapshot(out, 5.0)
        self.assertEqual(snap["jobs"], [{"id": "j1", "state": "done", "lane": ""},
                                        {"id": "j2", "state": "running", "lane": "test"},
                                        {"id": "j3", "state": "queued", "lane": ""},
                                        {"id": "j4", "state": "unsent", "lane": ""},
                                        {"id": "j5", "state": "cancelling", "lane": ""}])
        self.assertEqual(snap["holds"], {"runner-test": "2026-12-09T20:30:00-05:00 paused until 01:00"})
        self.assertEqual(snap["pause"], 1893456000.0)
        self.assertEqual(snap["at"], 5.0)

    @SH_ONLY
    def test_sh_snapshot_of_an_empty_pc(self):
        Path(self.pc.ROOT).mkdir()
        out = subprocess.run(["bash", "-c", self.pc.op_snapshot()[1]], capture_output=True, text=True, check=True).stdout
        self.assertEqual(self.pc.read_snapshot(out, 1.0)["jobs"], [])

    def test_windows_lines_with_cr_and_a_half_written_status(self):
        snap = self.pc.read_snapshot("job\tdone\t\tj1\r\njob\t\t\tj2\r\nrunner\t2026-12-09T20:30:00.1-05:00 paused\r\n"
                                     "pause\t1764728100\r\n", 1.0)
        self.assertEqual([j["state"] for j in snap["jobs"]], ["done", "unread"])
        self.assertEqual(snap["holds"], {"runner": "2026-12-09T20:30:00.1-05:00 paused"})
        self.assertEqual((snap["pause"], snap["lane_pause"]), (1764728100.0, {}))
        snap = self.pc.read_snapshot("pause\t5\r\npause-main\t7\r\npause-test\tx\r\n", 1.0)
        self.assertEqual((snap["pause"], snap["lane_pause"], snap["holds"]), (5.0, {"main": 7.0}, {}))

    def test_one_read_of_the_pc_serves_every_waiter(self):
        calls = []
        self.pc.on_pc = lambda op, *a, **k: calls.append(op) or "job\tqueued\t\tj1\n"
        a = self.pc.snapshot(15)
        b = self.pc.snapshot(15)
        self.assertEqual(len(calls), 1)
        self.assertEqual(a, b)
        old = json.loads(self.pc.SNAPSHOT.read_text())
        old["at"] -= 30
        self.pc.SNAPSHOT.write_text(json.dumps(old))
        self.pc.snapshot(60)   # 30 s old is new enough for a waiter that looks every 60 s
        self.assertEqual(len(calls), 1)
        self.pc.snapshot(15)
        self.assertEqual(len(calls), 2)
        self.pc.ROOT = "D:/render"   # another work folder (or PC) never reuses it
        self.pc.snapshot(15)
        self.assertEqual(len(calls), 3)
        self.pc.SNAPSHOT.write_text("{not json")
        self.pc.snapshot(15)
        self.assertEqual(len(calls), 4)

    def test_view_counts_jobs_ahead_in_the_same_lane(self):
        snap = {"jobs": [{"id": "a", "state": "running", "lane": ""}, {"id": "b", "state": "running", "lane": "test"},
                         {"id": "c", "state": "done", "lane": ""}, {"id": "d", "state": "queued", "lane": ""},
                         {"id": "me", "state": "queued", "lane": ""}, {"id": "e", "state": "queued", "lane": ""}],
                "holds": {"runner-test": "x why"}, "pause": None}
        self.assertEqual(self.pc.wait_view(snap, "me"), ("queued", 2, "", 0.0))
        self.assertEqual(self.pc.wait_view(snap, "b"), ("running", 0, "x why", 0.0))
        self.assertEqual(self.pc.wait_view(snap, "gone"), (None, 0, "", 0.0))
        snap["pause"] = time.time() + 600
        self.assertTrue(self.pc.wait_view(snap, "me")[3])
        snap["pause"] = time.time() - 600   # a passed pause holds nothing
        self.assertFalse(self.pc.wait_view(snap, "me")[3])
        end = time.time() + 900   # the main line held alone
        snap["lane_pause"] = {"main": end}
        self.assertEqual((self.pc.wait_view(snap, "me")[3], self.pc.wait_view(snap, "b")[3]), (end, 0.0))
        snap["pause"] = end + 60   # and a longer pause of every line beside it
        self.assertEqual((self.pc.wait_view(snap, "me")[3], self.pc.wait_view(snap, "b")[3]), (end + 60, end + 60))


class Wait(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.saved = {k: getattr(self.pc, k) for k in ("status", "snapshot", "on_pc", "time", "random")}
        self.slept, self.status_calls, self.snap_ages = [], 0, []
        pc = self

        class Clock:   # time.sleep moves the clock; nothing really waits
            now = 1000.0

            @staticmethod
            def time():
                return Clock.now

            @staticmethod
            def sleep(s):
                pc.slept.append(round(s))
                Clock.now += s

        class Even:
            @staticmethod
            def uniform(a, b):
                return 1.0

        self.pc.time, self.pc.random = Clock, Even
        self.pc.on_pc = lambda op, *a, **k: "err tail"

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)

    def run_wait(self, statuses, snaps, max_s=7200):
        statuses, snaps = list(statuses), list(snaps)

        def status(job_id):
            self.status_calls += 1
            return statuses.pop(0)

        def snapshot(max_age):
            self.snap_ages.append(max_age)
            jobs, hold, pause = snaps.pop(0)
            return {"jobs": jobs, "holds": {"runner": hold} if hold else {}, "pause": pause, "at": self.pc.time.time()}

        self.pc.status, self.pc.snapshot = status, snapshot
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            st = self.pc.cmd_wait(argparse.Namespace(id="me", max=max_s, queue_max=3 * 3600, lane=""))
        return st, out.getvalue()

    @staticmethod
    def q(state, ahead=0):
        return [{"id": f"o{i}", "state": "running" if i == 0 else "queued", "lane": ""} for i in range(ahead)] + \
               [{"id": "me", "state": state, "lane": ""}]

    def test_looks_rarely_behind_others_often_while_it_runs_and_reads_the_end_itself(self):
        st, out = self.run_wait(
            [{"state": "queued"}, {"state": "done", "error": ""}],
            [(self.q("queued", 2), "", None),    # the first label's ahead count
             (self.q("queued", 1), "", None),    # after 60 s
             (self.q("queued", 0), "", None),    # after 60 s
             (self.q("running"), "", None),      # after 20 s: it is next
             (self.q("running"), "", None),      # after 15 s
             (self.q("done"), "", None)])        # after 15 s: its own status says how it ended
        self.assertEqual(st["state"], "done")
        self.assertEqual(self.slept, [60, 60, 20, 15, 15])
        self.assertEqual(self.status_calls, 2)
        self.assertIn("me: queued, 2 job(s) ahead on the PC", out)
        self.assertIn("me: running", out)

    def test_a_held_queue_is_looked_at_least(self):
        hold = "2026-12-09T20:30:00.1-05:00 paused until 2026-12-10 01:00"
        st, out = self.run_wait(
            [{"state": "queued", "held": hold}, {"state": "cancelled"}],
            [(self.q("queued"), hold, None), (self.q("queued"), hold, None), (self.q("queued"), "", time.time() + 3600),
             (self.q("cancelled"), "", None)])
        self.assertEqual(self.slept, [150, 150, 150])
        self.assertIn("held since 20:30: paused until 2026-12-10 01:00", out)
        self.assertEqual(st["state"], "cancelled")

    def test_a_running_job_seen_queued_for_a_moment_is_still_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as e:
            self.run_wait([{"state": "running"}],
                          [(self.q("queued"), "", None), (self.q("unread"), "", None)] + [(self.q("running"), "", None)] * 5,
                          max_s=40)
        # the run limit counts from the first look (1000 s): it ends at the third look (1045 s), not 40 s after the blip
        self.assertEqual(self.slept, [15, 15, 15])
        self.assertIn("40s of running", str(e.exception.code))

    def test_a_job_the_snapshot_does_not_list_asks_its_own_status(self):
        st, _ = self.run_wait([{"state": "queued"}, {"state": "missing"}],
                              [(self.q("queued"), "", None), ([], "", None)])
        self.assertEqual((st["state"], self.status_calls), ("missing", 2))

    def test_gives_up_on_a_run_limit(self):
        with self.assertRaises(SystemExit) as e:
            self.run_wait([{"state": "running"}], [(self.q("running"), "", None)] * 10, max_s=40)
        self.assertIn("gave up waiting after 40s of running", str(e.exception.code))


class Folders(unittest.TestCase):
    """config.json pc_jobs / pc_media / pc_runner_dir: a Windows PC whose jobs and media live on another drive than
    its work folder (2026-12-09, the Kiln's C: emptied: tools on M:, jobs on D:)."""
    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = {k: getattr(self.pc, k) for k in ("ROOT", "JOBS", "MEDIA", "RUNNER_DIR")}
        self.pc.ROOT, self.pc.JOBS = str(self.tmp / "root"), str(self.tmp / "big" / "jobs")
        self.pc.MEDIA, self.pc.RUNNER_DIR = str(self.tmp / "big" / "media"), str(self.tmp / "c" / "runner")

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.pc, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sh(self, op, *args):
        return subprocess.run(["bash", "-c", op(*args)[1]], capture_output=True, text=True, check=True).stdout

    def test_every_op_names_the_moved_folders(self):
        for op, args in ((self.pc.op_status, ("j1",)), (self.pc.op_mkdir_job, ("j1",)), (self.pc.op_snapshot, ()),
                         (self.pc.op_mark_ready, ("j1", 60)), (self.pc.op_list_jobs, ("",)), (self.pc.op_log, ("j1",)),
                         (self.pc.op_has_media, ("a.mp4",)), (self.pc.op_mkdir_media, ()), (self.pc.op_mkdir_runner, ()),
                         (self.pc.op_move_runner, ("runner.ps1",))):
            for text in op(*args):
                self.assertNotIn(str(self.tmp / "root" / "jobs"), text, op.__name__)
                self.assertNotIn(str(self.tmp / "root" / "media"), text, op.__name__)
                # heartbeats and holds (runner.hold, runner-<lane>.hold) live in the work folder; the runner folder is
                # root/runner/ (2026-12-12: a lane hold, root/runner-' + $ln + '.hold, read as the runner folder)
                self.assertNotIn(str(self.tmp / "root" / "runner") + "/", text, op.__name__)
                self.assertNotIn(str(self.tmp / "root" / "runner") + "'", text, op.__name__)

    @SH_ONLY
    def test_a_job_sent_to_the_moved_jobs_folder_is_seen_there(self):
        (self.tmp / "root").mkdir()
        self.sh(self.pc.op_mkdir_job, "j1")
        self.sh(self.pc.op_mark_ready, "j1", 60)
        self.assertTrue((self.tmp / "big" / "jobs" / "j1" / "ready").exists())
        self.assertEqual(json.loads(self.sh(self.pc.op_status, "j1")), {"state": "queued"})
        snap = self.pc.read_snapshot(self.sh(self.pc.op_snapshot), 1.0)
        self.assertEqual(snap["jobs"], [{"id": "j1", "state": "queued", "lane": ""}])


if __name__ == "__main__":
    unittest.main()
