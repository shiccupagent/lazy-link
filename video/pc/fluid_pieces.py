"""Small loose pieces out of a liquid surface. splashsurf draws every particle that flew off on its own as a little
round blob, so spray reads as white sugar and drops resting on the character's hat as beads (2026-11-30, a Warp milk
clip). drop_small_pieces() removes every piece of the frame's mesh smaller across than a few particle radii; the
simulation keeps those particles, only the picture loses them. Plain numpy (the PC's fluid Python has no scipy),
so the tests on the Mac load it too."""
import numpy as np


def piece_labels(faces, nverts):
    """One label per vertex: the smallest vertex index in its connected piece. Hooks each piece onto the smaller
    label across any edge, then jumps pointers until every vertex names its root; repeats while edges still cross
    pieces. Labels only ever point to a smaller index, so this ends."""
    lab = np.arange(nverts, dtype=np.int64)
    if len(faces) == 0:
        return lab
    f = np.asarray(faces, np.int64)
    a, b = f.ravel(), f[:, [1, 2, 0]].ravel()
    while len(a):
        la, lb = lab[a], lab[b]
        cross = la != lb
        if not cross.any():
            break
        a, b, la, lb = a[cross], b[cross], la[cross], lb[cross]   # an edge inside one piece stays inside it
        np.minimum.at(lab, np.maximum(la, lb), np.minimum(la, lb))
        while True:
            nxt = lab[lab]
            if np.array_equal(nxt, lab):
                break
            lab = nxt
    return lab


def _pieces(verts, faces):
    """(piece of each vertex, each piece's size across = bounding box diagonal, which pieces have triangles)."""
    roots, inv = np.unique(piece_labels(faces, len(verts)), return_inverse=True)
    lo = np.full((len(roots), 3), np.inf, np.float32)
    hi = np.full((len(roots), 3), -np.inf, np.float32)
    np.minimum.at(lo, inv, verts)
    np.maximum.at(hi, inv, verts)
    used = np.zeros(len(roots), bool)
    used[inv[faces[:, 0]]] = True
    return inv, np.linalg.norm(hi - lo, axis=1), used


def drop_small_pieces(verts, faces, min_size):
    """(verts, faces, pieces dropped, triangles dropped): the mesh without the pieces whose bounding box is shorter
    across (its diagonal) than min_size, in the units of verts. Vertices no triangle uses go too."""
    verts = np.asarray(verts, np.float32)
    faces = np.asarray(faces, np.int32)
    if min_size <= 0 or len(faces) == 0:
        return verts, faces, 0, 0
    inv, size, used = _pieces(verts, faces)
    small = size < min_size
    keep_v = np.zeros(len(verts), bool)
    keep_v[faces.ravel()] = True
    keep_v &= ~small[inv]
    keep_f = keep_v[faces[:, 0]]
    if keep_v.all():
        return verts, faces, 0, 0
    index = np.cumsum(keep_v) - 1
    return (verts[keep_v], index[faces[keep_f]].astype(np.int32), int((small & used).sum()),
            int((~keep_f).sum()))


def piece_sizes(verts, faces):
    """Each piece's size across (bounding box diagonal), largest first: for choosing min_size."""
    verts = np.asarray(verts, np.float32)
    faces = np.asarray(faces, np.int32)
    if len(faces) == 0:
        return np.zeros(0, np.float32)
    _, size, used = _pieces(verts, faces)
    return np.sort(size[used])[::-1]
