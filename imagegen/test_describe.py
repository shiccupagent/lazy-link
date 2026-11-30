"""voice/describe.py without the PC: argument handling, the lines file, the spoken forms, the redo rounds and the
report shape (what Whisper heard, pass or fail, round, said again). Run: python3 -m unittest test_describe"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

VOICE = Path(__file__).resolve().parent.parent / "voice"
sys.path.insert(0, str(VOICE))
import describe  # noqa: E402


class Args(unittest.TestCase):
    def test_defaults_and_modes(self):
        a = describe.parser().parse_args(["lines.json", "--out", "x"])
        self.assertEqual((a.rounds, a.respell, a.out, a.check_only), (4, "auto", "x", None))
        b = describe.parser().parse_args(["lines.json", "--check-only", "y", "--rounds", "2"])
        self.assertEqual((b.check_only, b.rounds, b.out), ("y", 2, None))

    def test_out_and_check_only_refuse_together(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            describe.parser().parse_args(["lines.json", "--out", "x", "--check-only", "y"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            describe.parser().parse_args(["lines.json"])


class Lines(unittest.TestCase):
    def write(self, data):
        f = Path(tempfile.mkdtemp()) / "lines.json"
        f.write_text(json.dumps(data), encoding="utf-8")
        return f

    def test_list_and_voice_map(self):
        f = self.write({"voices": {"host": "a bright young woman"},
                        "lines": [{"id": "a", "text": "Hello there.", "voice": "host"}]})
        lines = describe.load(f)
        self.assertEqual(lines, [{"id": "a", "text": "Hello there.", "voice": "a bright young woman"}])

    def test_refuses_missing_fields_and_duplicate_ids(self):
        with self.assertRaises(SystemExit):
            describe.load(self.write([{"id": "a", "text": "Hi"}]))
        with self.assertRaises(SystemExit):
            describe.load(self.write([{"id": "a", "text": "Hi", "voice": "v"}, {"id": "a", "text": "Yo", "voice": "v"}]))


class Spoken(unittest.TestCase):
    def setUp(self):
        self.lex = describe.lexicon(self.write_lex())

    def write_lex(self):
        f = Path(tempfile.mkdtemp()) / "lexicon.json"
        f.write_text(json.dumps({"words": [{"write": "Claude", "say": "Clawd"}]}), encoding="utf-8")
        return f

    def line(self, text):
        return {"id": "a", "text": text, "voice": "v"}

    def test_never_and_always_and_auto(self):
        ln = self.line("Claude runs.")
        self.assertEqual(describe.make_jobs([ln], self.lex, "never")[0]["says"], ["Claude runs."])
        self.assertEqual(describe.make_jobs([ln], self.lex, "always")[0]["says"], ["Clawd runs."])
        self.assertEqual(describe.make_jobs([ln], self.lex, "auto")[0]["says"], ["Claude runs.", "Clawd runs."])
        plain = describe.make_jobs([self.line("Plain words.")], self.lex, "auto")[0]
        self.assertEqual(plain["says"], ["Plain words."])
        self.assertEqual(plain["key"], "a")


class Rounds(unittest.TestCase):
    def test_next_round(self):
        self.assertEqual(describe.next_round({}), 1)
        self.assertEqual(describe.next_round({"a": {"round": 2}, "b": {"round": 0}}), 3)

    def test_a_report_from_before_the_check_has_no_rounds(self):
        old = {"a": {"id": "a", "text": "One.", "voice": "v", "seconds": 1.2, "audio_s": 0.8}}
        self.assertEqual(describe.next_round(old), 1)
        lines = [{"id": "a", "text": "One.", "voice": "v"}]
        rep = describe.build_report(lines, [{"key": "a", "round": 0, "score": 1.0, "said": "One.", "exact": True}],
                                    {"rounds": []}, 4, True, 1, old)
        self.assertEqual((rep["lines"][0]["round"], rep["passed"]), (0, 1))


class Report(unittest.TestCase):
    lines = [{"id": "a", "text": "One.", "voice": "v"}, {"id": "b", "text": "Two.", "voice": "v"}]

    def test_fresh_run_redoes_only_what_round_zero_missed(self):
        best = [{"key": "a", "round": 0, "score": 1.0, "said": "One.", "exact": True, "spoken": False},
                {"key": "b", "round": 1, "score": 1.0, "said": "Two.", "exact": True, "spoken": False}]
        timing = {"load_s": 40.0, "peak_vram_gb": 3.1,
                  "rounds": [{"round": 0, "ids": ["a", "b"], "seconds": {"a": 9.0, "b": 8.0}, "audio_s": {"a": 1.1, "b": 1.2}},
                             {"round": 1, "ids": ["b"], "seconds": {"b": 7.0}, "audio_s": {"b": 1.3}}]}
        rep = describe.build_report(self.lines, best, timing, 2, False, 0)
        self.assertEqual((rep["passed"], rep["redone"], rep["failed"]), (2, 1, []))
        b = rep["lines"][1]
        self.assertEqual((b["round"], b["heard"], b["pass"], b["redone"], b["seconds"]), (1, "Two.", True, True, 7.0))
        self.assertFalse(rep["lines"][0]["redone"])

    def test_failure_is_named(self):
        best = [{"key": "a", "round": 0, "score": 1.0, "said": "One.", "exact": True, "spoken": False},
                {"key": "b", "round": 0, "score": 0.62, "said": "To", "exact": False, "spoken": False}]
        timing = {"rounds": [{"round": 0, "ids": ["a", "b"], "seconds": {}, "audio_s": {}},
                             {"round": 1, "ids": ["b"], "seconds": {}, "audio_s": {}}]}
        rep = describe.build_report(self.lines, best, timing, 2, False, 0)
        self.assertEqual(rep["failed"], ["b"])
        self.assertEqual(rep["passed"], 1)
        self.assertEqual(set(rep["lines"][1]), {"id", "text", "voice", "round", "score", "heard", "pass", "redone"})

    def test_check_only_keeps_old_round_for_lines_that_pass(self):
        prev = {"a": {"id": "a", "round": 2}, "b": {"id": "b", "round": 1}}
        best = [{"key": "a", "round": 0, "score": 1.0, "said": "One.", "exact": True, "spoken": False},
                {"key": "b", "round": 3, "score": 1.0, "said": "Two.", "exact": True, "spoken": False}]
        timing = {"rounds": [{"round": 3, "ids": ["b"], "seconds": {"b": 5.0}, "audio_s": {"b": 1.0}}]}
        rep = describe.build_report(self.lines, best, timing, 2, True, 3, prev)
        self.assertEqual(rep["lines"][0]["round"], 2)   # not said again: its old round stays
        self.assertEqual(rep["lines"][1]["round"], 3)   # said again on round 3
        self.assertEqual((rep["passed"], rep["redone"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
