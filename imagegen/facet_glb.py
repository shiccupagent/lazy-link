#!/usr/bin/env python3
"""facet_glb.py IN.glb OUT.glb [--colors K] [--cells N] [--keep-texture] - low-poly faceted copy of a generated model,
for props that must match flat-shaded, faceted key art. Every triangle gets its own flat normal, and by default one
flat colour sampled from the model's colour map (averaged in linear light), so the copy needs no texture at all.
  --colors K      snap the face colours to K shared colours (k-means, weighted by face area): a painted-palette look
  --cells N       chunkier shape: merge corners that share a cell of an N-cells-wide grid (vertex clustering),
                  e.g. 16-40; the face count drops with it. Without it the shape is the generator's own
                  (ask the mesh recipe for faces 1000-3000 for a low-poly start).
  --keep-texture  keep the colour map (and UVs) instead of flat face colours; the normals are still flat
The normal map, tangents and metal/roughness map are dropped (they would smooth the facets back out), and the
material is matte and non-metal. Needs numpy and Pillow on this computer; nothing else.
Also used by `imagegen.py facet GLB... --out DIR`."""
import argparse, io, json, struct
import numpy as np
from PIL import Image

COMP = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_glb(path):
    b = open(path, "rb").read()
    if b[:4] != b"glTF":
        raise ValueError(f"{path}: not a binary glTF (.glb)")
    jl = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20:20 + jl])
    at = 20 + jl
    binary = b[at + 8:at + 8 + struct.unpack("<I", b[at:at + 4])[0]] if len(b) > at + 8 else b""
    return j, binary


def accessor(j, binary, i):
    a = j["accessors"][i]
    v = j["bufferViews"][a["bufferView"]]
    dt, n, w = np.dtype(COMP[a["componentType"]]), a["count"], WIDTH[a["type"]]
    start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
    stride = v.get("byteStride") or dt.itemsize * w
    raw = np.frombuffer(binary, np.uint8, count=stride * (n - 1) + dt.itemsize * w, offset=start)
    out = np.lib.stride_tricks.as_strided(raw, (n, w * dt.itemsize), (stride, 1)).copy().view(dt).reshape(n, w)
    if a.get("normalized"):
        out = out.astype(np.float32) / np.iinfo(dt).max
    return out if w > 1 else out[:, 0]


def image(j, binary, tex_index):
    src = j["images"][j["textures"][tex_index]["source"]]
    v = j["bufferViews"][src["bufferView"]]
    data = binary[v.get("byteOffset", 0):v.get("byteOffset", 0) + v["byteLength"]]
    return data, src.get("mimeType", "image/png")


def to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def to_srgb(c):
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


def face_colours(pix, uv, tris):
    """Linear RGB per triangle: the colour map at the centroid and three points between it and each corner
    (never the corners themselves, which sit on UV seams and pick up the neighbour island's colour)."""
    h, w = pix.shape[:2]
    c = uv[tris]                                    # F x 3 x 2
    mid = c.mean(1, keepdims=True)
    pts = np.concatenate([mid, mid + (c - mid) * 0.5], 1)  # F x 4 x 2
    x = np.clip((pts[..., 0] % 1.0) * w, 0, w - 1).astype(np.int64)
    y = np.clip((pts[..., 1] % 1.0) * h, 0, h - 1).astype(np.int64)
    return to_linear(pix[y, x]).mean(1)


def cluster(pos, tris, cells):
    """Vertex clustering: corners in the same cell of a cells-wide grid become one corner (the cell's mean).
    Returns the new positions, the surviving triangles and, for each, the index of the triangle it came from."""
    lo, hi = pos.min(0), pos.max(0)
    size = max(float((hi - lo).max()), 1e-9) / cells
    key = np.floor((pos - lo) / size).astype(np.int64)
    _, cid = np.unique(key, axis=0, return_inverse=True)
    cid = cid.reshape(-1)
    k = cid.max() + 1
    newpos = np.zeros((k, 3)); np.add.at(newpos, cid, pos)
    newpos /= np.bincount(cid, minlength=k)[:, None]
    t = cid[tris]
    keep = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])
    src = np.nonzero(keep)[0]
    t = t[keep]
    # two faces over the same three corners (either winding) are one face
    _, first = np.unique(np.sort(t, 1), axis=0, return_index=True)
    first.sort()
    return newpos, t[first], src[first]


def kmeans(cols, weight, k, rounds=12, seed=7):
    """Area-weighted k-means in linear RGB; returns each colour's palette entry."""
    k = min(k, len(cols))
    rng = np.random.default_rng(seed)
    centres = cols[rng.choice(len(cols), k, replace=False, p=weight / weight.sum())]
    for _ in range(rounds):
        lab = ((cols[:, None, :] - centres[None]) ** 2).sum(2).argmin(1)
        for i in range(k):
            m = lab == i
            if m.any():
                centres[i] = (cols[m] * weight[m, None]).sum(0) / weight[m].sum()
    return centres[lab]


def facet(src, dst, colors=0, cells=0, keep_texture=False):
    """Writes the faceted copy to dst; returns (faces, MB)."""
    j, binary = read_glb(src)
    pos_all, tri_all, uv_all, col_all, img = [], [], [], [], None
    base = 0
    mats = j.get("materials", [])
    for node in j.get("nodes", []):
        if "mesh" not in node:
            continue
        m = np.eye(4)
        if "matrix" in node:
            m = np.array(node["matrix"], float).reshape(4, 4).T
        elif any(k in node for k in ("translation", "rotation", "scale")):
            tx = np.eye(4); tx[:3, 3] = node.get("translation", [0, 0, 0])
            qx, qy, qz, qw = node.get("rotation", [0, 0, 0, 1])
            r = np.array([[1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
                          [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
                          [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)]])
            rs = np.eye(4); rs[:3, :3] = r * np.array(node.get("scale", [1, 1, 1]))
            m = tx @ rs
        for prim in j["meshes"][node["mesh"]]["primitives"]:
            if prim.get("mode", 4) != 4:
                continue
            p = accessor(j, binary, prim["attributes"]["POSITION"]).astype(np.float64)
            p = p @ m[:3, :3].T + m[:3, 3]
            t = (accessor(j, binary, prim["indices"]).astype(np.int64).reshape(-1, 3) if "indices" in prim
                 else np.arange(len(p)).reshape(-1, 3))
            mat = mats[prim["material"]] if "material" in prim and prim["material"] < len(mats) else {}
            pbr = mat.get("pbrMetallicRoughness", {})
            factor = np.array(pbr.get("baseColorFactor", [1, 1, 1, 1])[:3])
            tex = pbr.get("baseColorTexture")
            if tex is not None and "TEXCOORD_%d" % tex.get("texCoord", 0) in prim["attributes"]:
                uv = accessor(j, binary, prim["attributes"]["TEXCOORD_%d" % tex.get("texCoord", 0)]).astype(np.float64)
                data, mime = image(j, binary, tex["index"])
                pix = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), np.float64) / 255.0
                col = face_colours(pix, uv, t) * factor
                if img is None:
                    img = (data, mime)
            else:
                uv = np.zeros((len(p), 2))
                col = np.tile(factor, (len(t), 1))
            pos_all.append(p); tri_all.append(t + base); uv_all.append(uv); col_all.append(col)
            base += len(p)
    if not tri_all:
        raise ValueError(f"{src}: no triangle mesh in this file")
    pos, tris, uv, col = np.concatenate(pos_all), np.concatenate(tri_all), np.concatenate(uv_all), np.concatenate(col_all)
    if cells:
        if keep_texture:
            raise ValueError("--cells moves the corners off their UVs; use it with flat colours, not --keep-texture")
        pos, tris, origin = cluster(pos, tris, cells)
        col = col[origin]
    corners = pos[tris]                                         # F x 3 x 3
    n = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    area = np.linalg.norm(n, axis=1)
    ok = area > 1e-12
    tris, corners, n, area, col = tris[ok], corners[ok], n[ok], area[ok], col[ok]
    n /= area[:, None]
    if colors and not keep_texture:
        col = kmeans(col, area + 1e-12, colors)
    f = len(tris)
    P = corners.reshape(-1, 3).astype(np.float32)
    N = np.repeat(n, 3, 0).astype(np.float32)
    out, views, accs = bytearray(), [], []

    def add(arr, typ, comp, target=None, normalized=False, minmax=False):
        while len(out) % 4:
            out.append(0)
        data = arr.tobytes()
        view = {"buffer": 0, "byteOffset": len(out), "byteLength": len(data)}
        if target:
            view["target"] = target
        views.append(view)
        out.extend(data)
        a = {"bufferView": len(views) - 1, "componentType": comp, "count": len(arr), "type": typ}
        if normalized:
            a["normalized"] = True
        if minmax:
            a["min"], a["max"] = arr.min(0).tolist(), arr.max(0).tolist()
        accs.append(a)
        return len(accs) - 1

    attrs = {"POSITION": add(P, "VEC3", 5126, 34962, minmax=True), "NORMAL": add(N, "VEC3", 5126, 34962)}
    material = {"pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1], "metallicFactor": 0.0, "roughnessFactor": 0.9},
                "doubleSided": True}
    gl = {"asset": {"version": "2.0", "generator": "lazy-link facet_glb.py"}, "scene": 0, "scenes": [{"nodes": [0]}],
          "nodes": [{"mesh": 0}]}
    if keep_texture and img is not None:
        attrs["TEXCOORD_0"] = add(uv[tris].reshape(-1, 2).astype(np.float32), "VEC2", 5126, 34962)
        while len(out) % 4:
            out.append(0)
        views.append({"buffer": 0, "byteOffset": len(out), "byteLength": len(img[0])})
        out.extend(img[0])
        gl["images"] = [{"bufferView": len(views) - 1, "mimeType": img[1]}]
        gl["samplers"] = [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}]
        gl["textures"] = [{"source": 0, "sampler": 0}]
        material["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    else:
        rgba = np.concatenate([col, np.ones((f, 1))], 1)        # COLOR_0 is linear in glTF
        attrs["COLOR_0"] = add(np.repeat(np.round(np.clip(rgba, 0, 1) * 255), 3, 0).astype(np.uint8),
                               "VEC4", 5121, 34962, normalized=True)
    while len(out) % 4:
        out.append(0)
    gl.update({"meshes": [{"primitives": [{"attributes": attrs, "mode": 4, "material": 0}]}], "materials": [material],
               "accessors": accs, "bufferViews": views, "buffers": [{"byteLength": len(out)}]})
    js = json.dumps(gl, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(out)
    with open(dst, "wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, total))
        fh.write(struct.pack("<II", len(js), 0x4E4F534A)); fh.write(js)
        fh.write(struct.pack("<II", len(out), 0x004E4942)); fh.write(out)
    return f, total / 1e6


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src"); ap.add_argument("dst")
    ap.add_argument("--colors", type=int, default=0, help="snap face colours to K shared colours (0 = off)")
    ap.add_argument("--cells", type=int, default=0, help="vertex-cluster on an N-cells-wide grid (0 = off)")
    ap.add_argument("--keep-texture", action="store_true", help="keep the colour map instead of flat face colours")
    a = ap.parse_args()
    faces, mb = facet(a.src, a.dst, a.colors, a.cells, a.keep_texture)
    print(f"facet: {a.dst} ({faces} faces, {mb:.2f} MB)")


if __name__ == "__main__":
    main()
