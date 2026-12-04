#!/usr/bin/env python3
"""Tests for facet_glb.py: low-poly faceted copies of generated models for the key-art look match (2026-12-04).
Each face gets one flat normal and the colour map's colour under it, in linear light."""
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
