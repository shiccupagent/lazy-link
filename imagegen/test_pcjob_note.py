"""What pcjob tells about a job: mac/sent/<id>.json on this computer and about.json beside the job on the PC (what, for
and count, there before 'ready'), so a program on either side can say "12 pictures for ..." instead of a job number.
Run: python3 -m unittest test_pcjob_note"""
import argparse
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pcjob_release import load_pcjob


class Note(unittest.TestCase):
    def setUp(self):
        self.pc = load_pcjob()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / "job"
        self.src.mkdir()
        (self.src / "job.ps1").write_text("exit 0\n")
        self.did = []

    def send(self, who=None):
        """cmd_run with a stand-in PC -> (about.json as it got there or None, the note kept here)"""
        pc, got = self.pc, {}

        def scp(src, dst, timeout=3600):
            files = [src] if isinstance(src, str) else src
            self.did.append(("copy", sorted(Path(f).name for f in files), dst))
            got.update({Path(f).name: Path(f).read_bytes() for f in files})
        fakes = {"OS_NAME": "windows", "POSIX": False, "HOST": "pc", "JOBS": "C:/x/jobs", "SENT": self.tmp / "sent", "scp": scp,
                 "on_pc": lambda op, *a, **k: self.did.append((op.__name__, a[0])) or "", "wake": lambda: False,
                 "runner_alive": lambda: (True, 1), "wait_quiet_clear": lambda: None, "wait_for_cheap": lambda on: None,
                 "quiet_until": lambda: None, "claim_id": lambda name: "20270101-000000-" + name}
        env = {k: v for k, v in os.environ.items() if k != "PCJOB_FOR"} | ({"PCJOB_FOR": who} if who else {})
        a = argparse.Namespace(dir=str(self.src), name="art", lane=None, timeout=60, wait=False, fetch=None)
        with mock.patch.multiple(pc, **fakes), mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            job = pc.cmd_run(a)
        return (json.loads(got["about.json"]) if "about.json" in got else None), json.loads((self.tmp / "sent" / f"{job}.json").read_text())

    def test_pictures_for_a_game(self):
        (self.src / "asks.json").write_text(json.dumps([{"name": f"p{n}", "prompt": "a secret prompt"} for n in range(12)]))
        about, kept = self.send("a game: caf\u00e9 signs")
        self.assertEqual(about, {"for": "a game: caf\u00e9 signs", "count": 12})   # no prompts, no folders
        self.assertEqual((kept["count"], len(kept["items"]), kept["what"]), (12, 12, None))
        self.assertEqual([d[0] for d in self.did], ["op_mkdir_job", "copy", "op_mark_ready"])   # there before 'ready'
        self.assertEqual(self.did[1][1:], (["about.json", "in.tar"], "pc:C:/x/jobs/20270101-000000-art/"))

    def test_the_folders_own_note(self):
        (self.src / "about.json").write_text(json.dumps({"what": "one film", "for": "someone", "count": 3}))
        self.assertEqual(self.send()[0], {"what": "one film", "for": "someone", "count": 3})
        self.assertEqual(self.send("someone else")[0]["for"], "someone else")

    def test_nothing_known_or_broken_never_stops_a_job(self):
        self.assertIsNone(self.send()[0])
        self.assertEqual(self.did[1][1], ["in.tar"])
        for bad in ("{", "[1]", '{"what": null, "count": "many"}'):
            (self.src / "about.json").write_text(bad)
            (self.src / "asks.json").write_text(bad if bad != "[1]" else "7")
            self.assertIsNone(self.send()[0], bad)
        with mock.patch.object(self.pc, "job_note", side_effect=RuntimeError("odd")), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(self.send()[0])
        self.assertIn("could not read what", err.getvalue())


if __name__ == "__main__":
    unittest.main()
