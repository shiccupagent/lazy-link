"""fluid_sim - the liquid in Lazy Link's fluid videos (video/fluid.py): an MLS-MPM fluid on the graphics card (NVIDIA
Warp, Apache-2.0) and its surface as one triangle mesh per frame (splashsurf, MIT). fluid_run.py calls simulate() and
mesh_all() on the PC; both also run on a CPU (slowly), which is how video/test_fluid.py checks them.

Units are metres and seconds, Z up (Blender's axes). The maze is a list of boxes (an exact distance field); the
floor is the plane z = 0; the character is a triangle mesh with one set of vertex positions per video frame,
moved and refitted every substep.

The method (Hu et al. 2018, "A moving least squares material point method"): particles carry position, velocity,
an affine velocity matrix C and a volume ratio J. Each substep spreads mass and momentum to a grid (P2G), adds
gravity and the solids on the grid, and reads the new velocity back (G2P). The liquid is weakly compressible:
pressure = K (1 - J), with K = rho c^2 from a sound speed c a few times faster than the liquid ever moves, plus a
viscous stress mu (C + C^T). Pulling (negative pressure) is scaled down by `tension` so splashes break into drops
instead of clumping. The time step is the smaller of the sound-speed CFL limit and the viscous limit.
"""
import json
import math
import os
import sys
import time

import numpy as np
import warp as wp

from fluid_emit import block_points, capacity, layer_points, place, substeps
from fluid_pieces import drop_small_pieces

wp.config.quiet = True


# ----- solids -----------------------------------------------------------------------------------------------------

@wp.func
def box_sdf_n(p: wp.vec3, lo: wp.vec3, hi: wp.vec3):
    """Signed distance to an axis-aligned box (negative inside) in w, its outward normal in xyz."""
    c = (lo + hi) * 0.5
    h = (hi - lo) * 0.5
    d = p - c
    q = wp.vec3(wp.abs(d[0]) - h[0], wp.abs(d[1]) - h[1], wp.abs(d[2]) - h[2])
    qo = wp.vec3(wp.max(q[0], 0.0), wp.max(q[1], 0.0), wp.max(q[2], 0.0))
    lo_len = wp.length(qo)
    sx = wp.where(d[0] < 0.0, -1.0, 1.0)
    sy = wp.where(d[1] < 0.0, -1.0, 1.0)
    sz = wp.where(d[2] < 0.0, -1.0, 1.0)
    if lo_len > 0.0:
        n = wp.vec3(qo[0] * sx, qo[1] * sy, qo[2] * sz) / lo_len
        return wp.vec4(n[0], n[1], n[2], lo_len)
    # inside: leave by the nearest face
    if q[0] >= q[1] and q[0] >= q[2]:
        return wp.vec4(sx, 0.0, 0.0, q[0])
    if q[1] >= q[2]:
        return wp.vec4(0.0, sy, 0.0, q[1])
    return wp.vec4(0.0, 0.0, sz, q[2])


@wp.func
def static_sdf_n(p: wp.vec3, blo: wp.array(dtype=wp.vec3), bhi: wp.array(dtype=wp.vec3), nbox: int, z_floor: float):
    """The maze boxes and the floor plane as one distance field (union = nearest)."""
    best = wp.vec4(0.0, 0.0, 1.0, p[2] - z_floor)
    for b in range(nbox):
        s = box_sdf_n(p, blo[b], bhi[b])
        if s[3] < best[3]:
            best = s
    return best


@wp.func
def collide(v: wp.vec3, n: wp.vec3, vs: wp.vec3, friction: float):
    """Velocity after touching a solid with outward normal n moving at vs: the part going into it is removed
    (the liquid may leave freely), and Coulomb friction slows the sliding part."""
    vr = v - vs
    vn = wp.dot(vr, n)
    if vn < 0.0:
        vt = vr - vn * n
        lt = wp.length(vt)
        if lt > 1.0e-9:
            vt = vt * wp.max(0.0, 1.0 + friction * vn / lt)
        vr = vt
    return vr + vs


@wp.func
def char_sdf_n(p: wp.vec3, mid: wp.uint64, maxd: float):
    """Signed distance to the character mesh (winding number: robust for meshes that are not closed) in w, outward
    normal in xyz, and its surface velocity in the second vec4's xyz (w = 1 when found)."""
    q = wp.mesh_query_point_sign_winding_number(mid, p, maxd)
    if not q.result:
        return wp.vec4(0.0, 0.0, 1.0, 1.0e6), wp.vec4(0.0, 0.0, 0.0, 0.0)
    c = wp.mesh_eval_position(mid, q.face, q.u, q.v)
    vs = wp.mesh_eval_velocity(mid, q.face, q.u, q.v)
    dv = p - c
    dl = wp.length(dv)
    n = wp.mesh_eval_face_normal(mid, q.face)
    if dl > 1.0e-7:
        n = dv / dl * q.sign
    return wp.vec4(n[0], n[1], n[2], dl * q.sign), wp.vec4(vs[0], vs[1], vs[2], 1.0)


# ----- the three MPM passes ----------------------------------------------------------------------------------------

@wp.func
def pick(w0: wp.vec3, w1: wp.vec3, w2: wp.vec3, i: int):
    if i == 0:
        return w0
    if i == 1:
        return w1
    return w2


@wp.kernel
def p2g(x: wp.array(dtype=wp.vec3), v: wp.array(dtype=wp.vec3), C: wp.array(dtype=wp.mat33),
        J: wp.array(dtype=float), alive: wp.array(dtype=wp.int32),
        gmv: wp.array3d(dtype=wp.vec3), gm: wp.array3d(dtype=float),
        origin: wp.vec3, inv_dx: float, dx: float, dt: float, p_vol: float, p_mass: float,
        K: float, mu: float, tension: float):
    p = wp.tid()
    if alive[p] == 0:
        return
    xp = (x[p] - origin) * inv_dx
    bi = int(wp.floor(xp[0] - 0.5))
    bj = int(wp.floor(xp[1] - 0.5))
    bk = int(wp.floor(xp[2] - 0.5))
    fx = xp - wp.vec3(float(bi), float(bj), float(bk))
    a = wp.vec3(1.5) - fx
    b = fx - wp.vec3(1.0)
    c = fx - wp.vec3(0.5)
    w0 = 0.5 * wp.cw_mul(a, a)
    w1 = wp.vec3(0.75) - wp.cw_mul(b, b)
    w2 = 0.5 * wp.cw_mul(c, c)
    pr = K * (1.0 - J[p])
    if pr < 0.0:
        pr = pr * tension
    Cp = C[p]
    stress = wp.diag(wp.vec3(-pr)) + mu * (Cp + wp.transpose(Cp))
    affine = (-dt * p_vol * 4.0 * inv_dx * inv_dx) * stress + p_mass * Cp
    mvp = p_mass * v[p]
    for ii in range(3):
        wi = pick(w0, w1, w2, ii)[0]
        for jj in range(3):
            wj = pick(w0, w1, w2, jj)[1]
            for kk in range(3):
                wk = pick(w0, w1, w2, kk)[2]
                weight = wi * wj * wk
                dpos = (wp.vec3(float(ii), float(jj), float(kk)) - fx) * dx
                wp.atomic_add(gmv, bi + ii, bj + jj, bk + kk, weight * (mvp + affine @ dpos))
                wp.atomic_add(gm, bi + ii, bj + jj, bk + kk, weight * p_mass)


@wp.kernel
def grid_update(gmv: wp.array3d(dtype=wp.vec3), gm: wp.array3d(dtype=float), gv: wp.array3d(dtype=wp.vec3),
                origin: wp.vec3, dx: float, dt: float, gravity: wp.vec3,
                blo: wp.array(dtype=wp.vec3), bhi: wp.array(dtype=wp.vec3), nbox: int, z_floor: float,
                char_id: wp.uint64, has_char: int, char_lo: wp.vec3, char_hi: wp.vec3,
                band: float, friction: float, top: int):
    i, j, k = wp.tid()
    m = gm[i, j, k]
    if m <= 0.0:
        gv[i, j, k] = wp.vec3(0.0)
        return
    v = gmv[i, j, k] / m + gravity * dt
    p = origin + wp.vec3(float(i), float(j), float(k)) * dx
    s = static_sdf_n(p, blo, bhi, nbox, z_floor)
    if s[3] < band:
        v = collide(v, wp.vec3(s[0], s[1], s[2]), wp.vec3(0.0), friction)
    if has_char != 0:
        if p[0] > char_lo[0] and p[1] > char_lo[1] and p[2] > char_lo[2] and \
           p[0] < char_hi[0] and p[1] < char_hi[1] and p[2] < char_hi[2]:
            cs, cv = char_sdf_n(p, char_id, band * 2.0)
            if cv[3] > 0.0 and cs[3] < band:
                v = collide(v, wp.vec3(cs[0], cs[1], cs[2]), wp.vec3(cv[0], cv[1], cv[2]), friction)
    if k >= top and v[2] > 0.0:
        v = wp.vec3(v[0], v[1], 0.0)
    gv[i, j, k] = v


@wp.kernel
def g2p(x: wp.array(dtype=wp.vec3), v: wp.array(dtype=wp.vec3), C: wp.array(dtype=wp.mat33),
        J: wp.array(dtype=float), alive: wp.array(dtype=wp.int32), gv: wp.array3d(dtype=wp.vec3),
        origin: wp.vec3, inv_dx: float, dx: float, dt: float, vmax: float,
        blo: wp.array(dtype=wp.vec3), bhi: wp.array(dtype=wp.vec3), nbox: int, z_floor: float,
        char_id: wp.uint64, has_char: int, char_lo: wp.vec3, char_hi: wp.vec3,
        keep_lo: wp.vec3, keep_hi: wp.vec3):
    p = wp.tid()
    if alive[p] == 0:
        return
    xp = (x[p] - origin) * inv_dx
    bi = int(wp.floor(xp[0] - 0.5))
    bj = int(wp.floor(xp[1] - 0.5))
    bk = int(wp.floor(xp[2] - 0.5))
    fx = xp - wp.vec3(float(bi), float(bj), float(bk))
    a = wp.vec3(1.5) - fx
    b = fx - wp.vec3(1.0)
    c = fx - wp.vec3(0.5)
    w0 = 0.5 * wp.cw_mul(a, a)
    w1 = wp.vec3(0.75) - wp.cw_mul(b, b)
    w2 = 0.5 * wp.cw_mul(c, c)
    nv = wp.vec3(0.0)
    nC = wp.mat33(0.0)
    for ii in range(3):
        wi = pick(w0, w1, w2, ii)[0]
        for jj in range(3):
            wj = pick(w0, w1, w2, jj)[1]
            for kk in range(3):
                wk = pick(w0, w1, w2, kk)[2]
                weight = wi * wj * wk
                dpos = (wp.vec3(float(ii), float(jj), float(kk)) - fx) * dx
                g = gv[bi + ii, bj + jj, bk + kk]
                nv = nv + weight * g
                nC = nC + (4.0 * inv_dx * inv_dx * weight) * wp.outer(g, dpos)
    sp = wp.length(nv)
    if sp > vmax:
        nv = nv * (vmax / sp)
    Jn = J[p] * (1.0 + dt * (nC[0, 0] + nC[1, 1] + nC[2, 2]))
    Jn = wp.clamp(Jn, 0.6, 1.6)
    xn = x[p] + dt * nv
    # a particle that slipped into a solid goes back out, and loses the part of its speed going in
    s = static_sdf_n(xn, blo, bhi, nbox, z_floor)
    if s[3] < 0.0:
        n = wp.vec3(s[0], s[1], s[2])
        xn = xn + n * (-s[3] + 0.05 * dx)
        vn = wp.dot(nv, n)
        if vn < 0.0:
            nv = nv - vn * n
    if has_char != 0:
        if xn[0] > char_lo[0] and xn[1] > char_lo[1] and xn[2] > char_lo[2] and \
           xn[0] < char_hi[0] and xn[1] < char_hi[1] and xn[2] < char_hi[2]:
            cs, cv = char_sdf_n(xn, char_id, 3.0 * dx)
            if cv[3] > 0.0 and cs[3] < 0.0:
                n = wp.vec3(cs[0], cs[1], cs[2])
                xn = xn + n * (-cs[3] + 0.05 * dx)
                vs = wp.vec3(cv[0], cv[1], cv[2])
                vr = nv - vs
                vn = wp.dot(vr, n)
                if vn < 0.0:
                    nv = nv - vn * n
    # off the edge of the kept region: gone (it fell off the table, or left the picture)
    if xn[0] < keep_lo[0] or xn[1] < keep_lo[1] or xn[2] < keep_lo[2] or \
       xn[0] > keep_hi[0] or xn[1] > keep_hi[1]:
        alive[p] = 0
    if xn[2] > keep_hi[2]:
        xn = wp.vec3(xn[0], xn[1], keep_hi[2])
        if nv[2] > 0.0:
            nv = wp.vec3(nv[0], nv[1], 0.0)
    x[p] = xn
    v[p] = nv
    C[p] = nC
    J[p] = Jn


@wp.kernel
def emit(x: wp.array(dtype=wp.vec3), v: wp.array(dtype=wp.vec3), C: wp.array(dtype=wp.mat33),
         J: wp.array(dtype=float), alive: wp.array(dtype=wp.int32), start: int,
         pts: wp.array(dtype=wp.vec3), offset: wp.vec3, vel: wp.vec3):
    i = wp.tid()
    p = start + i
    x[p] = pts[i] + offset
    v[p] = vel
    C[p] = wp.mat33(0.0)
    J[p] = 1.0
    alive[p] = 1


@wp.kernel
def lerp_points(a: wp.array(dtype=wp.vec3), b: wp.array(dtype=wp.vec3), t: float, out: wp.array(dtype=wp.vec3)):
    i = wp.tid()
    out[i] = a[i] * (1.0 - t) + b[i] * t


# ----- the simulation ----------------------------------------------------------------------------------------------

def simulate(opt, colliders, frames_dir, log=print, device=None, on_frame=None):
    """Runs the scene in opt (fluid.py's resolved options) and writes frames_dir/p_NNNN.npy (float32 positions of the
    live particles at the end of each video frame). colliders: None, or a dict with char_faces (K,3) int32 and
    char_frames (F+1, N, 3) float32, the character's vertices at each frame's start (and one past the last).
    on_frame(f) is called once frame f's file is written (the surface maker starts on it while the sim goes on).
    Returns stats."""
    wp.init()
    device = device or ("cuda:0" if wp.get_cuda_device_count() > 0 else "cpu")
    t_start = time.time()
    dx = opt["dx"]
    h = dx / 2
    inv_dx = 1.0 / dx
    p_vol = h ** 3
    rho = opt["liquid"]["density"]
    p_mass = rho * p_vol
    K = rho * opt["sound_speed"] ** 2
    mu = opt["liquid"]["viscosity"]
    tension = opt["liquid"]["tension"]
    friction = opt["liquid"]["friction"]
    fps, F = opt["fps"], opt["frames"]
    nsub, dt = substeps(opt)
    origin = np.asarray(opt["grid"]["origin"], np.float32)
    shape = tuple(opt["grid"]["shape"])
    boxes = opt["boxes"] + [s["min"] + s["max"] for s in opt.get("solids", [])]   # maze walls and floating solids
    keep_lo, keep_hi = np.asarray(opt["keep"][0], np.float32), np.asarray(opt["keep"][1], np.float32)
    cap = capacity(opt)
    log(f"sim: {device}, grid {shape[0]}x{shape[1]}x{shape[2]} at {dx * 1000:.1f} mm, up to {cap:,} particles, "
        f"{nsub} substeps per frame (dt {dt * 1000:.3f} ms), {F} frames")

    with wp.ScopedDevice(device):
        x = wp.zeros(cap, dtype=wp.vec3)
        v = wp.zeros(cap, dtype=wp.vec3)
        C = wp.zeros(cap, dtype=wp.mat33)
        J = wp.ones(cap, dtype=float)
        alive = wp.zeros(cap, dtype=wp.int32)
        gmv = wp.zeros(shape, dtype=wp.vec3)
        gm = wp.zeros(shape, dtype=float)
        gv = wp.zeros(shape, dtype=wp.vec3)
        nb = max(1, len(boxes))
        bl = np.array([b[:3] for b in boxes] or [[1e6] * 3], np.float32)
        bh = np.array([b[3:] for b in boxes] or [[1e6 + 1] * 3], np.float32)
        blo, bhi = wp.array(bl, dtype=wp.vec3), wp.array(bh, dtype=wp.vec3)
        nbox = len(boxes)

        has_char = colliders is not None and len(colliders.get("char_faces", [])) > 0
        char_mesh = None
        if has_char:
            cf = colliders["char_frames"]
            faces = np.ascontiguousarray(colliders["char_faces"].astype(np.int32).ravel())
            pa = wp.array(cf[0], dtype=wp.vec3)
            pb = wp.array(cf[1], dtype=wp.vec3)
            char_mesh = wp.Mesh(points=wp.array(cf[0], dtype=wp.vec3), indices=wp.array(faces, dtype=int),
                                velocities=wp.zeros(cf.shape[1], dtype=wp.vec3), support_winding_number=True)
        char_id = char_mesh.id if char_mesh else wp.uint64(0)
        pad = 3 * dx

        rng = np.random.default_rng(opt.get("seed", 1))
        count = 0
        layer_cache = {}
        travelled = [0.0] * len(opt["emitters"])
        blocks_done = set()
        grav = wp.vec3(0.0, 0.0, -9.81)
        top = shape[2] - 4
        vmax = 0.9 * dx / dt
        band = 0.75 * dx
        o = wp.vec3(*origin)
        stats = {"device": device, "substeps_per_frame": nsub, "dt_ms": round(dt * 1000, 4), "capacity": cap,
                 "grid": list(shape), "particles": []}

        def spawn(pts, offset, vel):
            """pts: numpy (sent each time) or a device array already holding an inflow's layer."""
            nonlocal count
            n = len(pts)
            if n == 0:
                return
            if count + n > cap:
                raise SystemExit(f"sim: more particles than planned ({count + n} > {cap}); this is a bug in capacity()")
            if isinstance(pts, np.ndarray):
                pts = wp.array(pts.astype(np.float32), dtype=wp.vec3)
            wp.launch(emit, n, inputs=[x, v, C, J, alive, count, pts, wp.vec3(*offset), wp.vec3(*vel)])
            count += n

        sim_t = 0.0
        tick = time.time()
        for f in range(F):
            if has_char:
                pa.assign(cf[f])
                pb.assign(cf[f + 1])
                char_mesh.velocities.assign(((cf[f + 1] - cf[f]) * fps).astype(np.float32))
                both = np.concatenate([cf[f], cf[f + 1]])
                c_lo = wp.vec3(*(both.min(0) - pad))
                c_hi = wp.vec3(*(both.max(0) + pad))
            else:
                c_lo = c_hi = wp.vec3(0.0)
            for s in range(nsub):
                t = sim_t
                for ei, e in enumerate(opt["emitters"]):
                    if e["type"] == "block":
                        if ei not in blocks_done and t >= e["start"]:
                            blocks_done.add(ei)
                            spawn(place(block_points(e, h, rng), boxes, h), (0, 0, 0), e.get("velocity", (0, 0, 0)))
                        continue
                    if not (e["start"] <= t < e["end"]):
                        continue
                    speed = float(np.linalg.norm(e["velocity"]))
                    travelled[ei] += speed * dt
                    d = np.asarray(e["velocity"], float) / speed
                    if ei not in layer_cache:
                        lp = place(layer_points(e, h, rng), boxes, h)
                        layer_cache[ei] = wp.array(lp.astype(np.float32), dtype=wp.vec3) if len(lp) else lp
                    while travelled[ei] >= h:
                        travelled[ei] -= h
                        spawn(layer_cache[ei], d * travelled[ei], e["velocity"])
                if has_char:
                    wp.launch(lerp_points, len(cf[f]), inputs=[pa, pb, (s + 1) / nsub, char_mesh.points])
                    char_mesh.refit()
                if count:
                    gmv.zero_()
                    gm.zero_()
                    wp.launch(p2g, count, inputs=[x, v, C, J, alive, gmv, gm, o, inv_dx, dx, dt, p_vol, p_mass,
                                                  K, mu, tension])
                    wp.launch(grid_update, shape, inputs=[gmv, gm, gv, o, dx, dt, grav, blo, bhi, nbox, 0.0,
                                                          char_id, int(has_char), c_lo, c_hi, band, friction, top])
                    wp.launch(g2p, count, inputs=[x, v, C, J, alive, gv, o, inv_dx, dx, dt, vmax, blo, bhi, nbox,
                                                  0.0, char_id, int(has_char), c_lo, c_hi,
                                                  wp.vec3(*keep_lo), wp.vec3(*keep_hi)])
                sim_t += dt
            live = alive.numpy()[:count] == 1
            pos = x.numpy()[:count][live]
            if not np.isfinite(pos).all():
                raise SystemExit(f"sim: the liquid blew up at frame {f} (non-finite positions); "
                                 f"try a bigger sound_speed or a smaller cfl")
            np.save(os.path.join(frames_dir, f"p_{f:04d}.npy"), np.ascontiguousarray(pos, dtype=np.float32))
            stats["particles"].append(int(live.sum()))
            if on_frame:
                on_frame(f)
            if f % 30 == 29 or f == F - 1:
                el = time.time() - tick
                log(f"sim: frame {f + 1}/{F}, {int(live.sum()):,} particles, {el:.1f} s since the last report")
                tick = time.time()
        wp.synchronize()
    stats["seconds"] = round(time.time() - t_start, 1)
    stats["max_particles"] = max(stats["particles"] or [0])
    return stats


# ----- the surface -------------------------------------------------------------------------------------------------

def mesh_frame(job):
    """One frame's particles -> its surface (m_NNNN.npz: verts float32 (V,3), faces int32 (T,3)), without the pieces
    smaller across than settings "min_piece" particle radii (lone drops; fluid_pieces.py). job is (particles .npy,
    output .npz, particle radius, settings); module-level so a process pool can call it."""
    src, dst, radius, s = job
    import pysplashsurf
    p = np.ascontiguousarray(np.load(src), dtype=np.float32)   # splashsurf misreads arrays that are not C-contiguous
    t = time.time()
    if len(p) < 8:
        verts, faces = np.zeros((0, 3), np.float32), np.zeros((0, 3), np.int32)
    else:
        mwd, _ = pysplashsurf.reconstruction_pipeline(
            p, particle_radius=radius, rest_density=1000.0, smoothing_length=s["smoothing_length"],
            cube_size=s["cube_size"], iso_surface_threshold=s["iso"], mesh_cleanup=True,
            mesh_smoothing_weights=True, mesh_smoothing_iters=s["smoothing_iters"], subdomain_grid=True)
        verts = np.asarray(mwd.mesh.vertices, np.float32)
        faces = np.asarray(mwd.mesh.triangles).astype(np.int32)
    verts, faces, pieces, dropped = drop_small_pieces(verts, faces, s.get("min_piece", 0) * radius)
    np.savez(dst, verts=verts, faces=faces)
    if s.get("drop_particles"):
        os.remove(src)
    return {"frame": dst, "tris": int(len(faces)), "seconds": round(time.time() - t, 2), "pieces_dropped": pieces,
            "tris_dropped": dropped}


class Mesher:
    """Makes each frame's surface in worker processes while the simulation is still running (splashsurf uses the
    CPU, the simulation the graphics card), and deletes the particle file once its surface is written."""

    def __init__(self, opt, frames_dir, workers=2):
        from concurrent.futures import ProcessPoolExecutor
        self.radius = opt["mesh"]["radius_of_spacing"] * opt["dx"] / 2
        self.s = opt["mesh"]
        self.dir = frames_dir
        self.workers = max(1, workers)
        self.ex = ProcessPoolExecutor(max_workers=self.workers) if self.workers > 1 else None
        self.futs, self.done = [], []
        self.t0 = time.time()

    def submit(self, f):
        job = (os.path.join(self.dir, f"p_{f:04d}.npy"), os.path.join(self.dir, f"m_{f:04d}.npz"), self.radius, self.s)
        if self.ex:
            self.futs.append(self.ex.submit(mesh_frame, job))
        else:
            self.done.append(mesh_frame(job))

    def finish(self, log=print):
        out = self.done + [fu.result() for fu in self.futs]
        if self.ex:
            self.ex.shutdown()
        tris = [o["tris"] for o in out]
        st = {"frames": len(out), "wall_s": round(time.time() - self.t0, 1),
              "tris_mean": int(np.mean(tris)) if tris else 0, "tris_max": max(tris or [0]),
              "per_frame_s": round(float(np.mean([o["seconds"] for o in out])), 2) if out else 0,
              "pieces_dropped_mean": int(np.mean([o.get("pieces_dropped", 0) for o in out])) if out else 0}
        log(f"mesh: {len(out)} surfaces, {st['tris_mean']:,} triangles on average, {st['per_frame_s']} s each, "
            f"{st['pieces_dropped_mean']:,} small pieces left out of each")
        return st


def mesh_all(opt, frames_dir, workers=2, log=print):
    m = Mesher(opt, frames_dir, workers)
    for f in range(opt["frames"]):
        m.submit(f)
    return m.finish(log)


if __name__ == "__main__":
    # python fluid_sim.py options.json colliders.npz|- FRAMES_DIR : sim + surface, for trying it by hand
    o = json.load(open(sys.argv[1]))
    col = None if sys.argv[2] == "-" else dict(np.load(sys.argv[2]))
    os.makedirs(sys.argv[3], exist_ok=True)
    print(json.dumps(simulate(o, col, sys.argv[3]), indent=1)[:2000])
    print(json.dumps(mesh_all(o, sys.argv[3], workers=1)))
