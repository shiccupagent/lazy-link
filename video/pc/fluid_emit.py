"""fluid_emit - where the liquid comes from, and how fine the steps are: the numpy half of fluid_sim, shared with the
small computer's video/fluid.py (which plans a scene before anything is sent, and has no NVIDIA Warp).

Inflows add one layer of particles (a disk or a rectangle on a square lattice of spacing h = dx/2) each time the
liquid has moved h out of the mouth; blocks drop a box of particles in at their start time (a dam to break, a pool).
New particles are only placed where the floor and the maze walls leave room.
"""
import math

import numpy as np


def boxes_sdf_np(p, boxes, z_floor=0.0):
    """numpy twin of static_sdf_n's distance (no normal), for placing new particles outside the solids."""
    d = p[:, 2] - z_floor
    for b in boxes:
        lo, hi = np.array(b[:3]), np.array(b[3:])
        c, h = (lo + hi) / 2, (hi - lo) / 2
        q = np.abs(p - c) - h
        out = np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
        d = np.minimum(d, out)
    return d


def _axes(direction):
    d = np.asarray(direction, float)
    d = d / np.linalg.norm(d)
    up = np.array([0.0, 0.0, 1.0]) if abs(d[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(d, up)
    u /= np.linalg.norm(u)
    w = np.cross(u, d)
    return d, u, w


def layer_points(e, h, rng):
    """One layer of an inflow's particles (its cross-section on a square lattice of spacing h), relative to nothing:
    world positions at the emitter's mouth. A disk takes `radius`; a rect takes `size` [width, height]."""
    d, u, w = _axes(e["velocity"])
    if e.get("shape", "disk") == "rect":
        wd, ht = e["size"]
        a = np.arange(-wd / 2 + h / 2, wd / 2, h)
        b = np.arange(-ht / 2 + h / 2, ht / 2, h)
        A, B = np.meshgrid(a, b)
    else:
        r = e["radius"]
        a = np.arange(-r + h / 2, r, h)
        A, B = np.meshgrid(a, a)
        keep = A ** 2 + B ** 2 <= r * r
        A, B = A[keep], B[keep]
    A, B = A.ravel(), B.ravel()
    pts = np.asarray(e["at"], float) + np.outer(A, u) + np.outer(B, w)
    return pts + rng.uniform(-0.08 * h, 0.08 * h, pts.shape)


def block_points(e, h, rng):
    lo, hi = np.asarray(e["min"], float), np.asarray(e["max"], float)
    axes = [np.arange(lo[i] + h / 2, hi[i], h) for i in range(3)]
    g = np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3)
    return g + rng.uniform(-0.08 * h, 0.08 * h, g.shape)


def place(pts, boxes, h):
    """Only the points that are clear of the floor and the maze walls."""
    if len(pts) == 0:
        return pts
    return pts[boxes_sdf_np(pts, boxes) > 0.5 * h]


def _count(lo, hi, h):
    """How many points np.arange(lo + h/2, hi, h) holds, without making them (numpy's own length rule)."""
    return max(0, math.ceil((hi - (lo + h / 2)) / h))


def layer_count(e, h):
    """len(layer_points(e, h, rng)) without making the layer: a rect is a product; a disk is counted row by row, so the
    memory is one row however big the disk is."""
    if e.get("shape", "disk") == "rect":
        wd, ht = e["size"]
        return _count(-wd / 2, wd / 2, h) * _count(-ht / 2, ht / 2, h)
    r = e["radius"]
    a = np.arange(-r + h / 2, r, h)
    return int(sum(int((ai ** 2 + a ** 2 <= r * r).sum()) for ai in a))


def capacity(opt):
    """Most particles this scene can ever hold (every inflow at full flow, every block), with 10% spare. Counted, never
    built: the small computer plans with this, and a big pool is tens of millions of particles (building them to count
    them took 8.5 GB on a Mac, 2026-11-29)."""
    h = opt["dx"] / 2
    n = 0
    for e in opt["emitters"]:
        if e["type"] == "block":
            n += math.prod(_count(e["min"][i], e["max"][i], h) for i in range(3))
        else:
            speed = float(np.linalg.norm(e["velocity"]))
            layers = math.ceil(speed * (e["end"] - e["start"]) / h) + 1
            n += layers * layer_count(e, h)
    return int(n * 1.1) + 1024



def substeps(opt):
    """(substeps per frame, dt): the sound-speed CFL limit and the viscous limit, whichever is smaller."""
    dx, fps = opt["dx"], opt["fps"]
    dt = opt["cfl"] * dx / opt["sound_speed"]
    mu, rho = opt["liquid"]["viscosity"], opt["liquid"]["density"]
    if mu > 0:
        dt = min(dt, 0.15 * rho * dx * dx / mu)
    n = max(1, math.ceil((1.0 / fps) / dt))
    return n, (1.0 / fps) / n
