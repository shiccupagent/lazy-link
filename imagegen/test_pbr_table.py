"""Tests for pbr_table.py (presets from the researched PBR table) and for the pbr_materials.json it wrote.
Run from imagegen/: python3 -m unittest test_pbr_table"""
import json
import tempfile
import unittest
from pathlib import Path

import pbr_table

TABLE = """# PBR materials

| Type | Albedo sRGB | Roughness | Metal | Physical extras (High/Ultra) | Notes | Status |
|---|---|---|---|---|---|---|
| stone | 42-189 [PH, SPECDB] | 0.067-1 [PH, JPL] | 0 [FILMAT] | IOR 1.5 [RI] | Slate 42 to rock 189. | in use |
| metal-bare | 180-247 [PB2] | 0.05-0.5 [PB2, MTLX] | 1 [PB2, S1] | - | Iron 192. | in use |
| metal-painted | 30-240 [LOOK] | 0.3-0.5 [MTLX] | 0 [PB2] | IOR 1.5 [FIL] | Paint. | in use |
| wood-lacquered | 101-213 [DON14] | 0.2-0.2 [MTLX] | 0 [FILMAT] | IOR 1.5 [FIL]; clearcoat 1 at 0.2 [FILMAT] | Varnish. | in use |
| skin | 84-238 [S4] | 0.5-0.7 [RES] | 0 [VQ] | IOR 1.4 [S3]; sheen 0.2 at 0.85, #ffe6d5 [RES] | Skin. | in use (authored) |
| metal-rusty | - | - | - | - | - | waits for its research |

## Sources

- PH: Poly Haven scans (CC0): https://polyhaven.com/textures
- JPL: JPL library: https://speclib.jpl.nasa.gov/
- PB2: Physically Based v2: https://api.physicallybased.info/v2/materials
- MTLX: MaterialX examples: https://github.com/AcademySoftwareFoundation/MaterialX
- RES: The owner's research notes (a local file)
"""

OLD = {"version": 2, "presets": {
    "stone": {"version": 1, "row": "stone", "rough": 0.8, "var": 0.15, "metal": 0},
    "chrome": {"version": 1, "row": "metal-bare", "rough": 0.08, "var": 0.03, "metal": 1,
               "pick": 0.05, "pick_why": "polished"},
    "steel_painted": {"version": 1, "row": "metal-painted", "rough": 0.5, "var": 0.2, "metal": "edges"},
    "wood_lacquer": {"version": 1, "row": "wood-lacquered", "rough": 0.2, "var": 0.15, "metal": 0},
    "clay": {"version": 1, "row": None, "rough": 0.75, "var": 0.1, "metal": 0},
}}


class Parse(unittest.TestCase):
    def test_rows_and_sources(self):
        rows, sources = pbr_table.parse_table(TABLE)
        self.assertEqual(sorted(rows), ["metal-bare", "metal-painted", "skin", "stone", "wood-lacquered"])
        self.assertEqual(rows["stone"], {"albedo": [42, 189], "rough_range": [0.067, 1], "src": ["PH", "JPL"],
                                         "metal": 0, "ior": 1.5, "basis": "measured"})
        self.assertEqual(rows["metal-bare"]["metal"], 1)
        self.assertNotIn("ior", rows["metal-bare"])
        self.assertEqual(rows["wood-lacquered"]["clearcoat"], {"amount": 1, "roughness": 0.2})
        self.assertEqual(rows["skin"]["sheen"], {"amount": 0.2, "roughness": 0.85, "color": "#ffe6d5"})
        self.assertIn("polyhaven.com", sources["PH"])
        self.assertEqual((rows["stone"]["basis"], rows["skin"]["basis"]), ("measured", "authored"))

    def test_bad_cell_fails_loudly(self):
        with self.assertRaisesRegex(ValueError, "stone roughness"):
            pbr_table.parse_table(TABLE.replace("0.067-1 [PH, JPL]", "rough [PH]"))


class Build(unittest.TestCase):
    def setUp(self):
        self.rows, self.sources = pbr_table.parse_table(TABLE)

    def build(self, old=OLD):
        return pbr_table.build(self.rows, self.sources, json.loads(json.dumps(old)))

    def test_middle_pick_edges_and_null_row(self):
        p = self.build()["presets"]
        self.assertEqual(p["stone"]["rough"], 0.533)                  # middle of 0.067-1
        self.assertEqual(p["chrome"]["rough"], 0.05)                  # its pick, inside 0.05-0.5
        self.assertEqual(p["steel_painted"]["metal"], "edges")        # ours, kept
        self.assertEqual(p["steel_painted"]["rough"], 0.4)
        self.assertEqual(p["clay"], OLD["presets"]["clay"])           # no row yet: untouched
        self.assertEqual(p["wood_lacquer"]["clearcoat"], {"amount": 1, "roughness": 0.2})

    def test_version_moves_only_when_rough_or_metal_does(self):
        p = self.build()["presets"]
        self.assertEqual(p["stone"]["version"], pbr_table.FILE_VERSION)
        self.assertEqual(p["wood_lacquer"]["version"], 1)             # 0.2 before and after
        again = self.build({"presets": p})["presets"]
        self.assertEqual(again, p)                                    # a second run changes nothing

    def test_a_row_no_preset_follows_gets_one(self):
        p = self.build()["presets"]
        self.assertEqual(p["skin"]["row"], "skin")
        self.assertEqual((p["skin"]["rough"], p["skin"]["var"]), (0.6, pbr_table.NEW_VAR))
        self.assertNotIn("metal_rusty", p)                            # waits for research: no preset

    def test_sources_keep_links_only(self):
        s = self.build()["sources"]
        self.assertIn("https://", s["PH"])
        self.assertEqual(s["RES"], "our own research notes (not public)")

    def test_refusals(self):
        bad = json.loads(json.dumps(OLD))
        bad["presets"]["chrome"]["pick"] = 0.6
        with self.assertRaisesRegex(ValueError, "outside its row's range"):
            self.build(bad)
        bad = json.loads(json.dumps(OLD))
        del bad["presets"]["stone"]["row"]
        with self.assertRaisesRegex(ValueError, "has no \"row\""):
            self.build(bad)
        bad = json.loads(json.dumps(OLD))
        bad["presets"]["stone"]["row"] = "lava"
        with self.assertRaisesRegex(ValueError, "no row for"):
            self.build(bad)

    def test_check_mode(self):
        with tempfile.TemporaryDirectory() as d:
            table, out = Path(d) / "t.md", Path(d) / "p.json"
            table.write_text(TABLE, encoding="utf-8")
            out.write_text(json.dumps(OLD), encoding="utf-8")
            self.assertEqual(pbr_table.main([str(table), "--out", str(out), "--check"]), 1)
            self.assertEqual(pbr_table.main([str(table), "--out", str(out)]), 0)
            self.assertEqual(pbr_table.main([str(table), "--out", str(out), "--check"]), 0)


class ShippedFile(unittest.TestCase):
    """The pbr_materials.json in this repo agrees with itself (the table is not in the repo, so this is what can be
    checked without it)."""

    def test_every_row_preset_sits_on_its_range(self):
        data = json.loads(pbr_table.OUT.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], pbr_table.FILE_VERSION)
        for name, p in data["presets"].items():
            if p["row"] is None:
                continue
            lo, hi = p["rough_range"]
            want = p["pick"] if "pick" in p else round((lo + hi) / 2, 3)
            self.assertEqual(p["rough"], want, name)
            self.assertTrue(lo <= p["rough"] <= hi, name)
            for sid in p["src"]:
                self.assertIn(sid, data["sources"], name)

    def test_file_is_what_dumps_writes(self):
        text = pbr_table.OUT.read_text(encoding="utf-8")
        self.assertEqual(pbr_table.dumps(json.loads(text)), text)


if __name__ == "__main__":
    unittest.main()
