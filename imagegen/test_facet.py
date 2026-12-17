#!/usr/bin/env python3
"""Tests for facet_glb.py: low-poly faceted copies of generated models for the key-art look match (2026-12-04).
Each face gets one flat normal and the colour map's colour under it, in linear light."""
import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

import facet_glb as fg


def textured_glb(path, metallic=1.0):
    """Two triangles of a unit square folded 90 degrees along x = 1 (so their normals differ), sharing two corners
    (indexed), with a 2x1 colour map: left half red, right half blue. The first face samples red, the second blue."""
    pos = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [1, 0, -1], [1, 1, -1]], np.float32)
    uv = np.array([[0.0, 0.5], [0.45, 0.5], [0.45, 0.4], [0.9, 0.5], [0.9, 0.4]], np.float32)
    idx = np.array([0, 1, 2, 1, 3, 4, 1, 4, 2], np.uint32)
    buf = io.BytesIO()
    im = Image.new("RGB", (2, 1)); im.putpixel((0, 0), (255, 0, 0)); im.putpixel((1, 0), (0, 0, 255))
    im.save(buf, "PNG")
    png = buf.getvalue()
    blobs = [pos.tobytes(), uv.tobytes(), idx.tobytes(), png]
    out, views = bytearray(), []
    for b in blobs:
        while len(out) % 4:
            out.append(0)
        views.append({"buffer": 0, "byteOffset": len(out), "byteLength": len(b)})
        out += b
    while len(out) % 4:
        out.append(0)
    j = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
         "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2, "material": 0}]}],
         "materials": [{"pbrMetallicRoughness": {"metallicFactor": metallic, "baseColorTexture": {"index": 0}},
                        "normalTexture": {"index": 0}}],
         "textures": [{"source": 0}], "images": [{"bufferView": 3, "mimeType": "image/png"}],
         "accessors": [{"bufferView": 0, "componentType": 5126, "count": 5, "type": "VEC3",
                        "min": [0, 0, -1], "max": [1, 1, 0]},
                       {"bufferView": 1, "componentType": 5126, "count": 5, "type": "VEC2"},
                       {"bufferView": 2, "componentType": 5125, "count": 9, "type": "SCALAR"}],
         "bufferViews": views, "buffers": [{"byteLength": len(out)}]}
    js = json.dumps(j).encode(); js += b" " * (-len(js) % 4)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, 28 + len(js) + len(out)))
        f.write(struct.pack("<II", len(js), 0x4E4F534A)); f.write(js)
        f.write(struct.pack("<II", len(out), 0x004E4942)); f.write(out)


class Facet(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.src = self.d / "in.glb"
        textured_glb(self.src)

    def load(self, path):
        j, b = fg.read_glb(path)
        prim = j["meshes"][0]["primitives"][0]
        return j, {k: fg.accessor(j, b, v) for k, v in prim["attributes"].items()}

    def test_each_face_is_flat_and_takes_the_colour_under_it(self):
        faces, _ = fg.facet(self.src, self.d / "out.glb")
        self.assertEqual(faces, 3)
        j, a = self.load(self.d / "out.glb")
        n = a["NORMAL"].reshape(-1, 3, 3)
        self.assertTrue(np.allclose(n, n[:, :1]), "the three corners of a face share its normal")
        self.assertTrue(np.allclose(n[0, 0], [0, 0, 1]))
        self.assertTrue(np.allclose(np.abs(n[1, 0]), [1, 0, 0]))
        c = a["COLOR_0"].reshape(-1, 3, 4)
        self.assertTrue(np.allclose(c[0, :, :3], [1, 0, 0], atol=0.01), c[0])   # red half
        self.assertTrue(np.allclose(c[1, :, :3], [0, 0, 1], atol=0.01), c[1])   # blue half
        self.assertEqual(len(a["POSITION"]), 9, "corners are no longer shared")

    def test_the_material_is_matte_with_no_maps_that_smooth_the_facets(self):
        fg.facet(self.src, self.d / "out.glb")
        j, _ = self.load(self.d / "out.glb")
        m = j["materials"][0]
        self.assertEqual(m["pbrMetallicRoughness"]["metallicFactor"], 0.0)
        self.assertNotIn("normalTexture", m)
        self.assertNotIn("images", j)

    def test_colours_average_in_linear_light(self):
        self.assertAlmostEqual(float(fg.to_linear(np.array(0.5))), 0.214, places=3)
        self.assertAlmostEqual(float(fg.to_srgb(fg.to_linear(np.array(0.3)))), 0.3, places=6)

    def test_one_colour_palette(self):
        fg.facet(self.src, self.d / "out.glb", colors=1)
        _, a = self.load(self.d / "out.glb")
        self.assertEqual(len(np.unique(a["COLOR_0"], axis=0)), 1)

    def test_keep_texture_keeps_the_map_and_flat_normals(self):
        fg.facet(self.src, self.d / "out.glb", keep_texture=True)
        j, a = self.load(self.d / "out.glb")
        self.assertIn("TEXCOORD_0", a)
        self.assertNotIn("COLOR_0", a)
        self.assertEqual(len(j["images"]), 1)

    def test_cells_merge_corners_and_drop_flat_faces(self):
        pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0.01, 0.01, 0], [1, 1, 0]], float)
        tris = np.array([[0, 1, 2], [0, 3, 1], [1, 4, 2]])
        p, t, origin = fg.cluster(pos, tris, 4)
        self.assertEqual(len(p), 4, "corners 0 and 3 share a cell")
        self.assertEqual(origin.tolist(), [0, 2], "the face between 0 and 3 is gone")

    def test_cells_with_keep_texture_is_refused(self):
        with self.assertRaises(ValueError):
            fg.facet(self.src, self.d / "out.glb", cells=8, keep_texture=True)


class MakeFacet(unittest.TestCase):
    """make mesh asks may carry "facet": the faceted copy is written beside each returned .glb, never sent to the PC."""
    def setUp(self):
        import imagegen
        self.ig = imagegen
        self.r = imagegen.MODELS["recipes"]["mesh"]
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def errs(self, facet, key="mesh"):
        return self.ig.ask_errors(key, self.ig.MODELS["recipes"][key], [{"name": "a", "image": "a.png", "facet": facet}])

    def test_good_and_bad_facet_asks(self):
        self.assertEqual(self.errs(True), [])
        self.assertEqual(self.errs({"colors": 12, "cells": 24}), [])
        self.assertEqual(self.errs({"colors": 12, "keep_texture": True}), [])
        self.assertTrue(any("no option 'cell'" in e for e in self.errs({"cell": 3})))
        self.assertTrue(any("colors is a whole number" in e for e in self.errs({"colors": True})))
        self.assertTrue(any("colors is a whole number" in e for e in self.errs({"colors": 500})))
        self.assertTrue(any("cannot keep_texture" in e for e in self.errs({"cells": 8, "keep_texture": True})))
        self.assertTrue(any("not 'yes'" in e for e in self.errs("yes")))
        self.assertTrue(any("makes no 3D model" in e for e in self.ig.ask_errors(
            "music3", self.ig.MODELS["recipes"]["music3"], [{"name": "m", "params": {"prompt": "x"}, "facet": True}])))

    def test_make_refuses_a_recipe_that_loads_a_blocked_model(self):
        asks = self.d / "asks.json"
        asks.write_text(json.dumps([{"name": "crate", "image": "crate.png"}]))
        files = {**self.ig.MODELS["files"]}
        files[self.r["files"][0]] = {**files[self.r["files"][0]], "blocked": "test licence stop"}
        with mock.patch.dict(self.ig.MODELS, {"files": files}), \
                mock.patch.object(self.ig, "send", lambda *a, **k: self.fail("a blocked recipe was sent")), \
                self.assertRaises(SystemExit) as e:
            self.ig.make("mesh", asks, self.d / "out", None)
        self.assertIn("refused, nothing sent", str(e.exception.code))
        self.assertIn("test licence stop", str(e.exception.code))

    def test_make_strips_facet_then_facets_what_comes_back(self):
        asks = self.d / "asks.json"
        asks.write_text(json.dumps([{"name": "crate", "image": "crate.png", "facet": {"colors": 4}},
                                    {"name": "lamp", "image": "lamp.png"}]))
        for n in ("crate.png", "lamp.png"): (self.d / n).write_bytes(b"png")   # make checks every input picture exists
        out = self.d / "out"
        sent = {}

        def fake_send(files, ps1, want, name, o, timeout, **kw):
            sent["asks"] = json.loads(Path(files[2]).read_text())
            o.mkdir(parents=True, exist_ok=True)
            textured_glb(o / "crate__mesh.glb"); textured_glb(o / "lamp__mesh.glb")
            (o / "timings.json").write_text(json.dumps({"comfy_boot_s": 1, "runs": [
                {"ask": "crate", "seconds": 1, "files": 1, "cold": True}, {"ask": "lamp", "seconds": 1, "files": 1, "cold": False}]}))
        unblocked = {f: {k: v for k, v in m.items() if k != "blocked"} for f, m in self.ig.MODELS["files"].items()}
        with mock.patch.dict(self.ig.MODELS, {"files": unblocked}), mock.patch.object(self.ig, "send", fake_send), \
                contextlib.redirect_stdout(io.StringIO()):
            self.ig.make("mesh", asks, out, None)
        self.assertNotIn("facet", json.dumps(sent["asks"]))
        self.assertTrue((out / "crate__mesh-facet.glb").exists())
        self.assertFalse((out / "lamp__mesh-facet.glb").exists(), "only the asks that want it")
        j, b = fg.read_glb(out / "crate__mesh-facet.glb")
        self.assertIn("COLOR_0", j["meshes"][0]["primitives"][0]["attributes"])

    def test_a_missing_or_bad_model_is_named_and_the_rest_still_made(self):
        textured_glb(self.d / "a__mesh.glb")
        (self.d / "a__mesh-1.glb").write_bytes(b"not a model")
        with contextlib.redirect_stdout(io.StringIO()):
            failed = self.ig.facet_outputs("mesh", {"a": True, "gone": True}, self.d)
        self.assertTrue((self.d / "a__mesh-facet.glb").exists())
        self.assertEqual(len(failed), 2, failed)
        self.assertTrue(any(f.startswith("a__mesh-1.glb") for f in failed))
        self.assertTrue(any(f.startswith("gone:") for f in failed))
        with contextlib.redirect_stdout(io.StringIO()):   # a second pass never facets a -facet copy
            self.ig.facet_outputs("mesh", {"a": True}, self.d)
        self.assertFalse((self.d / "a__mesh-facet-facet.glb").exists())


if __name__ == "__main__":
    unittest.main()
