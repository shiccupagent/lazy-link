"""Short jobs between the long ones, the Mac's half: `pcjob first --top`, the limits small batches get, and the one resend
when such a limit proves too short. The runner's half is in pc/test-runner-short.ps1. Run: python3 -m unittest test_short_jobs"""
import argparse
import contextlib
import io
import json
import unittest
from unittest import mock

import imagegen
from test_pcjob_priority import Base
from test_pcjob_release import REPO


def quiet(fn, *a, **k):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = fn(*a, **k)
    return r, out.getvalue()


class Top(Base):
    def first(self, said, **k):
        self.sent = []
        self.pc.on_pc = lambda op, *a, **kw: self.sent.append(op(*a)) or said
        return quiet(self.pc.cmd_first, argparse.Namespace(id="20261229-080000-film", **k))[1]

    def test_first_is_as_before(self):
        self.assertIn("film: first", self.first("first\n"))
        self.assertNotIn("/top'", self.sent[0][0])
        self.assertIn("/first' x", self.sent[0][0])

    def test_top_writes_both_marks_with_the_pcs_own_time(self):
        self.assertIn("film: top", self.first("top\n", top=True))
        win, sh = self.sent[0]
        self.assertIn("/top' ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds())", win)
        self.assertLess(win.index("/top' ("), win.index("/first' x"))
        self.assertEqual(sh, "echo 'old runner'")

    def test_an_old_runner_or_a_wrong_id_says_so(self):
        for said, why in (("old runner", "push-runner"), ("not there", "no such waiting job")):
            with self.assertRaisesRegex(SystemExit, why):
                self.first(said, top=True)

    def test_the_runner_has_what_top_looks_for(self):
        self.first("top", top=True)
        self.assertIn("-SimpleMatch 'Get-TopMark'", self.sent[0][0])
        self.assertIn("function Get-TopMark", (REPO / "pc/runner.ps1").read_text())


class Limits(unittest.TestCase):
    def setUp(self):
        self.posix = False
        p = mock.patch.object(imagegen, "load_pcjob", lambda: argparse.Namespace(POSIX=self.posix))
        p.start()
        self.addCleanup(p.stop)

    def test_the_two_sides_agree(self):
        r = (REPO / "pc/runner.ps1").read_text()
        self.assertIn(f"$ShortMax = {imagegen.QUICK_S} ", r)
        self.assertIn(f'"{imagegen.TOO_LONG}: ', r)

    def test_small_is_short_big_is_long(self):
        q = imagegen.quick_limit(1, 20, 7200)
        self.assertEqual((q, q.long), (320, 7200))
        self.assertEqual(imagegen.quick_limit(15, 20, 7200), 600)
        self.assertEqual(imagegen.quick_limit(16, 20, 7200), 7200)
        self.assertEqual(json.dumps({"timeout_s": q}), '{"timeout_s": 320}')   # job.json gets a plain number

    def test_a_pc_without_short_jobs_keeps_the_long_limit(self):
        self.posix = True
        self.assertEqual(imagegen.quick_limit(1, 20, 7200), 7200)

    def test_sounds_and_a_given_limit(self):
        s = imagegen.MODELS["recipes"]["sfx"]["quick_s"]
        self.assertEqual(imagegen.job_timeout(None, 3, 0, "asks", s), 330)
        self.assertEqual(imagegen.job_timeout(None, 40, 0, "asks", s), 3600)
        self.assertEqual(imagegen.job_timeout(900, 3, 0, "asks", s), 900)
        self.assertNotIsInstance(imagegen.job_timeout(900, 3, 0, "asks", s), imagegen.Quick)

    def test_pictures_by_number_and_size(self):
        def limit(n, keys=("klein3",), **k):
            got = []
            with mock.patch.object(imagegen, "send", lambda *a, **kw: got.append(a[5]) or (_ for _ in ()).throw(KeyboardInterrupt)):
                with self.assertRaises(KeyboardInterrupt):
                    quiet(imagegen.run, [{"name": f"p{i}", "prompt": "x", **k} for i in range(n)], list(keys), "/tmp/short-jobs-none", None)
            return got[0]
        self.assertEqual(limit(3), 390)
        self.assertEqual(limit(10), 600)
        self.assertEqual(limit(5, ("klein3", "krea2")), 600)
        self.assertEqual(limit(11), 3600)
        self.assertEqual(limit(3, w=2048, h=2048), 3600)
        self.assertEqual(limit(2, w=2048, h=2048), 540)
        self.assertEqual(limit(3, w=512, h=512), 390)


class Resend(unittest.TestCase):
    def go(self, timeout, *ends):
        seen, ends = [], list(ends)

        def job(limit):
            seen.append(int(limit))
            end = ends.pop(0)
            if end:
                raise SystemExit(end)
            return "ok"
        try:
            return seen, quiet(imagegen.with_limit, job, timeout)[0]
        except SystemExit as e:
            return seen, str(e.code)

    def setUp(self):
        self.q = imagegen.Quick(330)
        self.q.long = 3600
        self.late = "pcjob: j1 timeout: too long for short: it was not done after 330 s."

    def test_sent_again_once_as_a_long_job(self):
        self.assertEqual(self.go(self.q, self.late, None), ([330, 3600], "ok"))
        self.assertEqual(self.go(self.q, self.late, "pcjob: j2 timeout"), ([330, 3600], "pcjob: j2 timeout"))

    def test_nothing_else_is_sent_again(self):
        self.assertEqual(self.go(self.q, None), ([330], "ok"))
        self.assertEqual(self.go(self.q, "pcjob: j1 failed"), ([330], "pcjob: j1 failed"))
        self.assertEqual(self.go(330, self.late), ([330], self.late))      # the caller chose this limit


if __name__ == "__main__":
    unittest.main()
