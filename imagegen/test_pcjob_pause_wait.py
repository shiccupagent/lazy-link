"""A `pcjob pause` does not use up a queued job's --queue-max. 2026-12-24: a speed measurement paused the PC, and a short
page check queued with a 20-minute limit gave up behind it though nothing was wrong. The PC and the clock are stand-ins.
Run: python3 -m unittest test_pcjob_pause_wait"""
import argparse
import contextlib
import io
import time
import unittest
from unittest import mock

from test_pcjob_release import load_pcjob

QUEUE_MAX, RUN_MAX = 1200, 900


class PausedWait(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pc = load_pcjob()

    def wait(self, starts, pause=None, lifted=None, hold="", run=60, queue_max=QUEUE_MAX):
        """Wait for a job that starts `starts` min in. pause: (from, until) in min; lifted: when it is really lifted.
        -> (minutes waited, error or '', what was printed)"""
        t0 = 1_800_000_000.0
        now = [t0]

        def at():
            return (now[0] - t0) / 60

        def paused():
            return bool(pause) and pause[0] <= at() < (lifted if lifted is not None else pause[1])

        def state():
            return "queued" if at() < starts else "running" if at() < starts + run / 60 else "done"

        def snap(_max_age):
            return {"jobs": [{"id": "j", "state": state(), "lane": "test"}], "holds": {"runner-test": hold} if hold else {},
                    "pause": t0 + pause[1] * 60 if paused() else None}

        clock = mock.Mock(wraps=time)
        clock.time = lambda: now[0]
        clock.sleep = lambda s: now.__setitem__(0, now[0] + s)
        out, err = io.StringIO(), ""
        with mock.patch.multiple(self.pc, time=clock, status=lambda _i: {"state": state()}, snapshot=snap,
                                 patient=lambda f, *a: f(*a), on_pc=lambda *a, **k: ""), contextlib.redirect_stdout(out):
            try:
                self.pc.cmd_wait(argparse.Namespace(id="j", max=RUN_MAX, queue_max=queue_max))
            except SystemExit as e:
                err = str(e)
        return at(), err, out.getvalue()

    def test_a_10_minute_pause(self):
        mins, err, out = self.wait(starts=10.5, pause=(0, 10))
        self.assertEqual(err, "")
        self.assertEqual(out.count("this wait doesn't count"), 1)

    def test_a_35_minute_pause(self):
        mins, err, out = self.wait(starts=36, pause=(0, 35))
        self.assertEqual(err, "")
        self.assertRegex(out, r"the PC is paused until \d\d:\d\d; this wait doesn't count")

    def test_after_the_pause_the_job_still_has_its_20_minutes_and_no_more(self):
        mins, err, _ = self.wait(starts=999, pause=(0, 35))
        self.assertIn("1200s in the queue", err)
        self.assertIn("not counted", err)
        self.assertTrue(54 <= mins <= 59, mins)

    def test_minutes_waited_before_the_pause_count(self):
        mins, err, _ = self.wait(starts=999, pause=(12, 40))
        self.assertTrue(45 <= mins <= 52, mins)   # 20 + 28, less what passed before a look saw the pause

    def test_a_pause_lifted_early(self):
        mins, err, _ = self.wait(starts=999, pause=(0, 60), lifted=10)
        self.assertTrue(29 <= mins <= 35, mins)

    def test_a_forgotten_pause_ends_after_two_hours_more(self):
        mins, err, _ = self.wait(starts=9999, pause=(0, 6000))
        self.assertIn("gave up waiting", err)
        self.assertTrue(139 <= mins <= 144, mins)

    def test_no_pause_still_gives_up_at_20_minutes(self):
        mins, err, out = self.wait(starts=999)
        self.assertIn("gave up waiting after 1200s in the queue;", err)
        self.assertTrue(19.9 <= mins <= 21.5, mins)
        self.assertNotIn("doesn't count", out)

    def test_a_full_graphics_card_still_counts(self):
        mins, err, out = self.wait(starts=999, hold="2026-12-24T12:00:00-06:00 the graphics card has 2 GB free")
        self.assertTrue(19.9 <= mins <= 24, mins)
        self.assertNotIn("doesn't count", out)

    FILM = "2026-12-24T12:00:00-06:00 a film render runs (f); j starts after it, or at 12:30 at the latest"

    def test_a_wait_for_a_film_render_does_not_count(self):
        mins, err, out = self.wait(starts=30, hold=self.FILM)
        self.assertEqual(err, "")
        self.assertEqual(out.count("lets another job end first; this wait doesn't count"), 1)

    def test_a_film_hold_that_never_ends_stops_after_two_hours_more(self):
        mins, err, _ = self.wait(starts=9999, hold=self.FILM)
        self.assertTrue(139 <= mins <= 144, mins)

    def test_start_now_or_never_does_not_wait_for_a_film_render(self):
        mins, err, out = self.wait(starts=30, hold=self.FILM, queue_max=30)
        self.assertIn("gave up waiting after 30s in the queue;", err)
        self.assertNotIn("doesn't count", out)

    def test_start_now_or_never_still_gives_up_at_once(self):
        """A 30 s limit is how two tools say "else I run it elsewhere": they must not sit through the pause."""
        mins, err, out = self.wait(starts=36, pause=(0, 35), queue_max=30)
        self.assertIn("gave up waiting after 30s in the queue;", err)
        self.assertLessEqual(mins, 3)
        self.assertNotIn("doesn't count", out)

    def test_the_pause_line_is_not_read_as_the_jobs_state(self):
        """refresh-kit takes every "<job>: ..." line as where the job is; `refresh queue list` shows it."""
        _, _, out = self.wait(starts=10.5, pause=(0, 10))
        line = next(x for x in out.splitlines() if "doesn't count" in x)
        self.assertTrue(line.startswith("pcjob: the PC is paused until "), line)
        self.assertTrue(line.endswith("(j)"), line)

    def test_the_run_limit_is_untouched_by_a_pause(self):
        mins, err, _ = self.wait(starts=5, pause=(0, 60), run=99999)
        self.assertIn("900s of running", err)
        self.assertTrue(19 <= mins <= 24, mins)


if __name__ == "__main__":
    unittest.main()
