"""A copy of a character .glb/.gltf without its custom vertex attributes (glTF's application-specific "_NAME" ones),
for Blender. Blender 5.1.1's glTF importer stacks a mesh's custom attributes into one array and fails when they have
different widths (2026-11-30: a page-exported Barnaby with _CHARAO, 1 number, and _SMOOTHNORMAL, 3, stopped a fluid
job with "all the input array dimensions except for the concatenation axis must match exactly"). The renders use the
file's materials, never these attributes. Plain Python (no bpy), so the tests on the Mac load it too."""
import json
import struct


def drop_custom(doc):
    """Removes every "_" attribute from the glTF document's mesh primitives (and their morph targets); returns how
    many it removed. The accessors stay, unused, so no index moves."""
    n = 0
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            for attrs in [prim.get("attributes", {}), *prim.get("targets", [])]:
                for key in [k for k in attrs if k.startswith("_")]:
                    del attrs[key]
                    n += 1
    return n


def plain_copy(path):
    """(path to load, attributes dropped): the file itself when it has no custom attributes (or is not glTF), else a
    copy beside it named <name>.plain.glb / .plain.gltf (a .gltf's relative buffer and image paths still resolve)."""
    low = path.lower()
    if low.endswith(".glb"):
        with open(path, "rb") as f:
            data = f.read()
        if len(data) < 20 or data[:4] != b"glTF":
            return path, 0
        version = struct.unpack_from("<I", data, 4)[0]
        size, kind = struct.unpack_from("<I4s", data, 12)
        if kind != b"JSON":
            return path, 0
        doc = json.loads(data[20:20 + size].decode("utf-8"))
        n = drop_custom(doc)
        if not n:
            return path, 0
        text = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        text += b" " * (-len(text) % 4)   # chunks stay 4-byte aligned; the JSON chunk pads with spaces
        rest = data[20 + size:]
        out = (struct.pack("<4sII", b"glTF", version, 12 + 8 + len(text) + len(rest))
               + struct.pack("<I4s", len(text), b"JSON") + text + rest)
        dst = path[:-4] + ".plain.glb"
        with open(dst, "wb") as f:
            f.write(out)
        return dst, n
    if low.endswith(".gltf"):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        n = drop_custom(doc)
        if not n:
            return path, 0
        dst = path[:-5] + ".plain.gltf"
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return dst, n
    return path, 0
