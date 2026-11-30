"""fluid_blender - the Blender half of Lazy Link's fluid videos (video/fluid.py). fluid_run.py starts Blender with this
script three ways, chosen by the environment variable FLUID_STAGE:

  save_char  after a character's own build script ran in the same Blender (-P build.py -P fluid_blender.py):
             save what it made to FLUID_SAVE, so the scene stage can take the character from it.
  scene      the set from options.json (FLUID_OPT): a glossy maze on a slab, ground, sky and sun, the character
             (appended from a .blend or imported from a .glb, scaled, placed and animated), the camera; writes
             FLUID_WORK/scene.blend, FLUID_WORK/colliders.npz (the character's triangles and its vertices at every
             frame, for the liquid) and FLUID_WORK/scene_info.json.
  render     opens scene.blend, puts the liquid surface of each frame (FLUID_WORK/frames/m_NNNN.npz) in, and renders
             it with Cycles on the graphics card (OptiX when there is one), denoised, to FLUID_WORK/render/f_NNNN.png.
             FLUID_FRAMES="0,45,89" renders only those frames; FLUID_NO_LIQUID=1 leaves the liquid out (a layout check).

Every line meant for the log starts with "FLUID ". Units: metres, Z up. Video frame f (0-based) is Blender frame f+2
(time (f+1)/fps, the end of the liquid's f-th step); the character's collision vertices are taken at Blender frames
1..F+1.
"""
import json
import math
import os
import sys
import time

import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # Blender's -P leaves the script's folder off the path
from glb_plain import plain_copy  # noqa: E402

STAGE = os.environ.get("FLUID_STAGE", "")
WORK = os.environ.get("FLUID_WORK", ".")


def log(msg):
    print(f"FLUID {msg}", flush=True)


def linear(hexcol):
    h = hexcol.lstrip("#")
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c] + [1.0]


def setin(node, name, value):
    if name in node.inputs:
        node.inputs[name].default_value = value


# ----- save_char ---------------------------------------------------------------------------------------------------

def stage_save_char():
    path = os.environ["FLUID_SAVE"]
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=False)
    log(f"saved the built character ({len(bpy.data.objects)} objects) to {os.path.basename(path)}")


# ----- materials ---------------------------------------------------------------------------------------------------

def principled(name, colour, rough=0.3, **extra):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    setin(p, "Base Color", linear(colour))
    setin(p, "Roughness", rough)
    for k, val in extra.items():
        setin(p, k.replace("_", " "), val)
    return m, p


def mat_plastic(name, colour, gloss):
    """The maze: glossy, like the painted blocks in the reference clips (gloss 0..1 = roughness 0.5..0.05, with a
    clear coat on top)."""
    m, _ = principled(name, colour, rough=0.5 - 0.45 * gloss, **{"Coat_Weight": 0.6 * gloss, "Coat_Roughness": 0.05})
    return m


def mat_liquid(liq):
    m, p = principled("Liquid", liq["colour"], rough=liq.get("roughness", 0.05))
    setin(p, "IOR", liq.get("ior", 1.34))
    if liq.get("subsurface", 0) > 0:
        setin(p, "Subsurface Weight", liq["subsurface"])
        setin(p, "Subsurface Radius", tuple(liq.get("subsurface_radius", [1.0, 0.8, 0.6])))
        setin(p, "Subsurface Scale", liq.get("subsurface_scale", 0.005))
    if liq.get("transmission", 0) > 0:
        setin(p, "Transmission Weight", liq["transmission"])
    if liq.get("coat", 0) > 0:
        setin(p, "Coat Weight", liq["coat"])
        setin(p, "Coat Roughness", 0.03)
    if liq.get("glow", 0) > 0:   # a little light of its own in the liquid's colour, so shade can't turn it sky-blue
        setin(p, "Emission Color", linear(liq["colour"]))
        setin(p, "Emission Strength", liq["glow"])
    if liq.get("absorption", 0) > 0:   # coloured see-through liquids (honey, juice): colour grows with thickness
        nt = m.node_tree
        vol = nt.nodes.new("ShaderNodeVolumeAbsorption")
        vol.inputs["Color"].default_value = linear(liq["colour"])
        vol.inputs["Density"].default_value = liq["absorption"]
        nt.links.new(vol.outputs[0], nt.nodes["Material Output"].inputs["Volume"])
        setin(p, "Base Color", (1, 1, 1, 1))
    return m


def mat_ground(g):
    """Pebbles: Voronoi cells, each its own shade between two colours, with a bump at the cell edges."""
    m = bpy.data.materials.new("Ground")
    m.use_nodes = True
    nt = m.node_tree
    p = nt.nodes["Principled BSDF"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    vor = nt.nodes.new("ShaderNodeTexVoronoi")
    vor.inputs["Scale"].default_value = g.get("pebbles_per_m", 70)
    nt.links.new(tc.outputs["Object"], vor.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = linear(g.get("colour", "#6f6a60"))
    ramp.color_ramp.elements[1].color = linear(g.get("colour2", "#b3a998"))
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(vor.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs[0], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], p.inputs["Base Color"])
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.8
    nt.links.new(vor.outputs["Distance"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], p.inputs["Normal"])
    setin(p, "Roughness", 0.75)
    return m


# ----- the set -----------------------------------------------------------------------------------------------------

def mesh_object(name, verts, faces, mat=None, coll=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.update()
    o = bpy.data.objects.new(name, me)
    (coll or bpy.context.scene.collection).objects.link(o)
    if mat:
        me.materials.append(mat)
    return o


def box_mesh(lo, hi):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return v, f


def wall_mesh(opt):
    """The maze walls as one closed surface: a top square for every wall cell and a side wherever a wall cell meets
    an open one, so neighbouring blocks merge with no seam (the bevel then rounds only the real edges)."""
    mz = opt["maze"]
    rows, cell, hgt = mz["rows"], mz["cell"], mz["wall_height"]
    nr, nc = len(rows), len(rows[0])
    x0, y1 = -nc * cell / 2, nr * cell / 2

    def wall(r, c):
        return 0 <= r < nr and 0 <= c < nc and rows[r][c] == "#"

    vid, verts, faces = {}, [], []

    def V(x, y, z):
        k = (round(x, 6), round(y, 6), round(z, 6))
        if k not in vid:
            vid[k] = len(verts)
            verts.append(k)
        return vid[k]

    for r in range(nr):
        for c in range(nc):
            if not wall(r, c):
                continue
            xa, xb = x0 + c * cell, x0 + (c + 1) * cell
            ya, yb = y1 - (r + 1) * cell, y1 - r * cell
            faces.append((V(xa, ya, hgt), V(xb, ya, hgt), V(xb, yb, hgt), V(xa, yb, hgt)))
            if not wall(r + 1, c):   # front (-y)
                faces.append((V(xa, ya, 0), V(xb, ya, 0), V(xb, ya, hgt), V(xa, ya, hgt)))
            if not wall(r - 1, c):   # back (+y)
                faces.append((V(xb, yb, 0), V(xa, yb, 0), V(xa, yb, hgt), V(xb, yb, hgt)))
            if not wall(r, c - 1):   # left (-x)
                faces.append((V(xa, yb, 0), V(xa, ya, 0), V(xa, ya, hgt), V(xa, yb, hgt)))
            if not wall(r, c + 1):   # right (+x)
                faces.append((V(xb, ya, 0), V(xb, yb, 0), V(xb, yb, hgt), V(xb, ya, hgt)))
    return verts, faces


def bevel(o, width, segments=4):
    if width <= 0:
        return
    b = o.modifiers.new("Bevel", "BEVEL")
    b.width = width
    b.segments = segments
    b.limit_method = "ANGLE"
    b.angle_limit = math.radians(30)
    b.harden_normals = True
    o.data.shade_smooth()


def build_set(opt):
    sc = bpy.context.scene
    mz = opt["maze"]
    set_coll = bpy.data.collections.new("Set")
    sc.collection.children.link(set_coll)
    green = mat_plastic("Maze", mz["colour"], mz["gloss"])
    v, f = wall_mesh(opt)
    if f:
        walls = mesh_object("Walls", v, f, green, set_coll)
        bevel(walls, mz["bevel"])
    lo, hi = opt["slab"]
    sv, sf = box_mesh(lo, hi)
    slab = mesh_object("Slab", sv, sf, mat_plastic("Slab", mz.get("slab_colour", mz["colour"]), mz["gloss"]), set_coll)
    bevel(slab, mz["bevel"] * 2)
    for i, s in enumerate(opt.get("solids", [])):   # floating boxes (a shelf, a honeycomb), each in its own colour
        if not s.get("show", True):   # an unseen wall: the liquid still meets it
            continue
        v, f = box_mesh(s["min"], s["max"])
        o = mesh_object(f"Solid{i}", v, f, mat_plastic(f"Solid{i}", s["colour"], s["gloss"]), set_coll)
        bevel(o, s["bevel"])
    g = opt["ground"]
    if g.get("show", True):
        s = 30.0
        gz = lo[2]
        mesh_object("Ground", [(-s, -s, gz), (s, -s, gz), (s, s, gz), (-s, s, gz)], [(0, 1, 2, 3)], mat_ground(g), set_coll)
    return set_coll


def build_world(opt):
    sc = bpy.context.scene
    li = opt["light"]
    w = bpy.data.worlds.new("Sky")
    sc.world = w
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    sky = nt.nodes.new("ShaderNodeTexSky")
    for t in ("MULTIPLE_SCATTERING", "SINGLE_SCATTERING", "NISHITA", "HOSEK_WILKIE"):
        try:
            sky.sky_type = t
            break
        except TypeError:
            continue
    az, el = li["sun"]
    for k, val in (("sun_elevation", math.radians(el)), ("sun_rotation", math.radians(az)), ("sun_disc", False),
                   ("altitude", 200.0)):
        try:
            setattr(sky, k, val)
        except (AttributeError, TypeError):
            pass
    nt.links.new(sky.outputs[0], bg.inputs["Color"])
    bg.inputs["Strength"].default_value = li["sky"]
    sun_d = bpy.data.lights.new("Sun", "SUN")
    sun_d.energy = li["strength"]
    sun_d.color = linear(li.get("colour", "#ffffff"))[:3]
    sun_d.angle = math.radians(li.get("softness_deg", 3.0))
    sun = bpy.data.objects.new("Sun", sun_d)
    sc.collection.objects.link(sun)
    # the sun shines FROM azimuth az (degrees from +y, turning toward +x) and elevation el
    sun.rotation_euler = Euler((math.radians(90 - el), 0, math.radians(180 - az)), "XYZ")


# ----- the character -------------------------------------------------------------------------------------------------

def load_character(ch):
    """Brings the character's objects into a 'Character' collection. A .blend is appended (lights, cameras and
    objects named in "exclude" are left behind); a .glb/.gltf is imported."""
    sc = bpy.context.scene
    coll = bpy.data.collections.new("Character")
    sc.collection.children.link(coll)
    path = ch["path"]
    excl = [e.lower() for e in ch.get("exclude", [])]
    keep_types = {"MESH", "CURVES", "CURVE", "ARMATURE", "EMPTY"}
    if path.lower().endswith(".blend"):
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            dst.objects = list(src.objects)
        objs = []
        for o in dst.objects:
            if o is None:
                continue
            if o.type not in keep_types or any(e in o.name.lower() for e in excl):
                bpy.data.objects.remove(o)
                continue
            coll.objects.link(o)
            objs.append(o)
    else:
        before = set(bpy.data.objects)
        path, dropped = plain_copy(path)   # Blender 5.1.1 fails on custom attributes of mixed widths (glb_plain.py)
        if dropped:
            log(f"character: left out {dropped} custom vertex attribute(s) Blender cannot import ({os.path.basename(path)})")
        bpy.ops.import_scene.gltf(filepath=path)
        objs = [o for o in bpy.data.objects if o not in before]
        for o in objs:
            for c in list(o.users_collection):
                c.objects.unlink(o)
            if o.type not in keep_types or any(e in o.name.lower() for e in excl):
                bpy.data.objects.remove(o)
                continue
            coll.objects.link(o)
        objs = [o for o in coll.objects]
    if not objs:
        raise SystemExit("fluid: the character file has no objects to use")
    return coll, objs


def world_bbox(objs):
    deps = bpy.context.evaluated_depsgraph_get()
    lo, hi = Vector((1e9, 1e9, 1e9)), Vector((-1e9, -1e9, -1e9))
    for o in objs:
        if o.type != "MESH":
            continue
        oe = o.evaluated_get(deps)
        for c in oe.bound_box:
            p = oe.matrix_world @ Vector(c)
            lo = Vector(map(min, lo, p))
            hi = Vector(map(max, hi, p))
    return lo, hi


def place_character(opt, objs):
    """Parents the character to an empty at its feet: scaled to its height, standing on its spot, turned to face
    `facing` degrees (0 = the way the file faces)."""
    ch = opt["character"]
    sc = bpy.context.scene
    sc.frame_set(1)
    lo, hi = world_bbox(objs)
    if hi.z <= lo.z:
        raise SystemExit("fluid: the character has no mesh to measure")
    scale = ch["height"] / (hi.z - lo.z)
    feet = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    root = bpy.data.objects.new("CharacterRoot", None)
    sc.collection.objects.link(root)
    for o in objs:
        if o.parent is None:
            o.parent = root
            o.matrix_parent_inverse = Matrix.Translation(-feet)
    root.location = Vector(ch["at"])
    root.rotation_euler = Euler((0, 0, math.radians(ch.get("facing", 0))), "XYZ")
    root.scale = (scale, scale, scale)
    return root, scale, (lo, hi)


def animate(opt, root, objs):
    """Keys from the scene's "motion" (looped over the clip): root offsets (metres, degrees; pivot at the feet) and
    bone rotations (degrees, XYZ Euler in each bone's own axes). A file's own action plays when "action" names it."""
    ch = opt["character"]
    sc = bpy.context.scene
    fps, F = opt["fps"], opt["frames"]
    arm = next((o for o in objs if o.type == "ARMATURE"), None)
    act = ch.get("action")
    if act:
        a = bpy.data.actions.get(act)
        if a is None:
            raise SystemExit(f"fluid: no action named {act!r} in the character file "
                             f"(it has: {[x.name for x in bpy.data.actions]})")
        target = arm or objs[0]
        target.animation_data_create()
        target.animation_data.action = a
        log(f"character plays its action {act!r}")
    mo = ch.get("motion")
    if not mo:
        return
    keys, loop = mo["keys"], mo.get("loop")
    base_loc, base_rot = root.location.copy(), root.rotation_euler.copy()
    missing = set()
    if arm is not None:
        for pb in arm.pose.bones:
            pb.rotation_mode = "XYZ"
    t_end = (F + 2) / fps
    reps = 1 if not loop else int(math.ceil(t_end / loop)) + 1
    for r in range(reps):
        for k in keys:
            t = k["t"] + (r * loop if loop else 0)
            if t > t_end + (loop or 0):
                continue
            frame = 1 + t * fps
            rk = k.get("root", {})
            root.location = base_loc + Vector(rk.get("loc", (0, 0, 0)))
            rr = rk.get("rot", (0, 0, 0))
            root.rotation_euler = Euler((base_rot.x + math.radians(rr[0]), base_rot.y + math.radians(rr[1]),
                                         base_rot.z + math.radians(rr[2])), "XYZ")
            root.keyframe_insert("location", frame=frame)
            root.keyframe_insert("rotation_euler", frame=frame)
            for bone, rot in k.get("bones", {}).items():
                pb = arm.pose.bones.get(bone) if arm else None
                if pb is None:
                    missing.add(bone)
                    continue
                pb.rotation_euler = Euler([math.radians(a) for a in rot], "XYZ")
                pb.keyframe_insert("rotation_euler", frame=frame)
    if missing:
        log(f"WARNING motion names bones the character does not have: {sorted(missing)}")
    log(f"character motion: {len(keys)} keys" + (f", looping every {loop} s" if loop else ""))


def export_colliders(opt, objs, path):
    """The character's triangles (one list) and the world position of every vertex at Blender frames 1..F+1."""
    ch = opt["character"]
    nc = [e.lower() for e in ch.get("no_collide", [])]
    sc = bpy.context.scene
    meshes = [o for o in objs if o.type == "MESH" and not any(e in o.name.lower() for e in nc)]
    F = opt["frames"]
    faces, frames, counts = None, [], None
    t = time.time()
    for fr in range(1, F + 2):
        sc.frame_set(fr)
        deps = bpy.context.evaluated_depsgraph_get()
        vs, fs, cnt, off = [], [], [], 0
        for o in meshes:
            oe = o.evaluated_get(deps)
            me = oe.to_mesh()
            me.calc_loop_triangles()
            n = len(me.vertices)
            co = np.empty(n * 3, np.float32)
            me.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            M = np.array(oe.matrix_world, np.float32)
            co = co @ M[:3, :3].T + M[:3, 3]
            vs.append(co)
            cnt.append(n)
            if faces is None:
                tri = np.empty(len(me.loop_triangles) * 3, np.int32)
                me.loop_triangles.foreach_get("vertices", tri)
                fs.append(tri.reshape(-1, 3) + off)
            off += n
            oe.to_mesh_clear()
        if counts is None:
            counts = cnt
            faces = np.concatenate(fs) if fs else np.zeros((0, 3), np.int32)
        elif cnt != counts:
            raise SystemExit("fluid: the character's mesh changes its vertex count while it moves; "
                             "the liquid needs a fixed mesh (no remesh or particles in its modifiers)")
        frames.append(np.concatenate(vs) if vs else np.zeros((0, 3), np.float32))
    np.savez(path, char_faces=faces.astype(np.int32), char_frames=np.stack(frames).astype(np.float32))
    log(f"collision mesh: {len(meshes)} objects, {len(faces):,} triangles, {F + 1} frames in {time.time() - t:.1f} s")
    return {"collide_objects": [o.name for o in meshes], "triangles": int(len(faces)),
            "vertices": int(frames[0].shape[0]) if frames else 0}


# ----- camera and render settings ----------------------------------------------------------------------------------

def build_camera(opt):
    sc = bpy.context.scene
    cam = opt["camera"]
    cd = bpy.data.cameras.new("Camera")
    cd.lens = cam["lens"]
    cd.sensor_fit = "AUTO"
    co = bpy.data.objects.new("Camera", cd)
    sc.collection.objects.link(co)
    tgt = bpy.data.objects.new("CameraTarget", None)
    sc.collection.objects.link(tgt)
    tr = co.constraints.new("TRACK_TO")
    tr.target = tgt
    tr.track_axis = "TRACK_NEGATIVE_Z"
    tr.up_axis = "UP_Y"
    for k in cam["keys"]:
        frame = 1 + k["t"] * opt["fps"]
        co.location = Vector(k["from"])
        tgt.location = Vector(k["to"])
        co.keyframe_insert("location", frame=frame)
        tgt.keyframe_insert("location", frame=frame)
        if "lens" in k:
            cd.lens = k["lens"]
            cd.keyframe_insert("lens", frame=frame)
    if cam.get("fstop"):
        cd.dof.use_dof = True
        if isinstance(cam.get("focus"), (int, float)):   # metres from the camera; else the point it looks at
            cd.dof.focus_distance = cam["focus"]
        else:
            cd.dof.focus_object = tgt
        cd.dof.aperture_fstop = cam["fstop"]
    sc.camera = co


def gpu_setup():
    sc = bpy.context.scene
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for kind in ("OPTIX", "CUDA", "METAL", "HIP", "ONEAPI"):
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.get_devices()
        devs = [d for d in prefs.devices if d.type == kind]
        if devs:
            for d in prefs.devices:
                d.use = d.type == kind
            sc.cycles.device = "GPU"
            return kind, [d.name for d in devs]
    sc.cycles.device = "CPU"
    return "CPU", []


def eevee_setup(r):
    """EEVEE: rasterised, screen-space ray tracing for reflections and global light, soft sun shadows. Minutes, not
    hours, for a clip; it draws on the graphics card the display uses."""
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    ee = sc.eevee
    ee.taa_render_samples = r.get("eevee_samples", 64)
    ee.use_shadows = True
    ee.shadow_ray_count, ee.shadow_step_count = 2, 8
    ee.use_raytracing = True
    ee.ray_tracing_method = "SCREEN"
    try:
        ee.ray_tracing_options.resolution_scale = "1"
        ee.ray_tracing_options.trace_max_roughness = 0.6
    except (TypeError, AttributeError):
        pass
    ee.use_fast_gi = True
    ee.fast_gi_method = "GLOBAL_ILLUMINATION"
    return "EEVEE", [bpy.app.version_string]


def render_setup(opt):
    sc = bpy.context.scene
    r = opt["render"]
    if r.get("engine") == "eevee":
        kind, names = eevee_setup(r)
    else:
        sc.render.engine = "CYCLES"
        kind, names = gpu_setup()
        cycles_setup(r)
    sc.render.resolution_x, sc.render.resolution_y = opt["size"]
    sc.render.resolution_percentage = r.get("percent", 100)
    sc.render.fps = opt["fps"]
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.image_settings.color_depth = "8"
    sc.view_settings.view_transform = "AgX"
    for look in ("AgX - Medium High Contrast", "Medium High Contrast"):
        try:
            sc.view_settings.look = look
            break
        except TypeError:
            continue
    sc.view_settings.exposure = opt["light"].get("exposure", 0.0)
    sc.frame_start, sc.frame_end = 1, opt["frames"] + 1
    return kind, names


def cycles_setup(r):
    sc = bpy.context.scene
    cy = sc.cycles
    cy.samples = r["samples"]
    cy.use_adaptive_sampling = True
    cy.adaptive_threshold = r.get("noise", 0.02)
    cy.use_denoising = True
    for d in ("OPENIMAGEDENOISE", "OPTIX"):
        try:
            cy.denoiser = d
            break
        except TypeError:
            continue
    try:
        cy.denoising_use_gpu = True
    except AttributeError:
        pass
    cy.max_bounces, cy.diffuse_bounces, cy.glossy_bounces = 8, 3, 4
    cy.transmission_bounces, cy.transparent_max_bounces = 8, 8
    cy.caustics_reflective = cy.caustics_refractive = False
    cy.blur_glossy = 1.0
    sc.render.use_persistent_data = True


# ----- stages ------------------------------------------------------------------------------------------------------

def stage_scene(opt):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    t0 = time.time()
    build_set(opt)
    build_world(opt)
    info = {"character": None}
    if opt.get("character"):
        coll, objs = load_character(opt["character"])
        root, scale, (lo, hi) = place_character(opt, objs)
        animate(opt, root, objs)
        info["character"] = {"objects": [o.name for o in objs], "scale": round(scale, 5),
                             "file_height_m": round(hi.z - lo.z, 4)}
        info["character"].update(export_colliders(opt, objs, os.path.join(WORK, "colliders.npz")))
        log(f"character: {len(objs)} objects, scaled x{scale:.3f} to {opt['character']['height']} m tall")
    build_camera(opt)
    kind, names = render_setup(opt)
    info["device"] = [kind, names]
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(WORK, "scene.blend"), compress=False)
    info["seconds"] = round(time.time() - t0, 1)
    json.dump(info, open(os.path.join(WORK, "scene_info.json"), "w"), indent=1)
    log(f"scene ready in {info['seconds']} s; renders on {kind} {names}")


def set_mesh(me, v, f):
    me.clear_geometry()
    if len(f) == 0:
        return
    me.vertices.add(len(v))
    me.vertices.foreach_set("co", np.ascontiguousarray(v, np.float32).ravel())
    me.loops.add(f.size)
    me.loops.foreach_set("vertex_index", np.ascontiguousarray(f, np.int32).ravel())
    me.polygons.add(len(f))
    me.polygons.foreach_set("loop_start", np.arange(0, f.size, 3, dtype=np.int32))
    me.update(calc_edges=True)
    me.shade_smooth()


def stage_render(opt):
    bpy.ops.wm.open_mainfile(filepath=os.path.join(WORK, "scene.blend"))
    sc = bpy.context.scene
    kind, names = render_setup(opt)
    F = opt["frames"]
    only = os.environ.get("FLUID_FRAMES", "")
    frames = [int(x) for x in only.split(",") if x != ""] if only else list(range(F))
    no_liquid = os.environ.get("FLUID_NO_LIQUID") == "1"
    outdir = os.path.join(WORK, os.environ.get("FLUID_RENDER_DIR", "render"))
    os.makedirs(outdir, exist_ok=True)
    me = bpy.data.meshes.new("Liquid")
    liq = bpy.data.objects.new("Liquid", me)
    sc.collection.objects.link(liq)
    me.materials.append(mat_liquid(opt["liquid"]))
    times = []
    log(f"rendering {len(frames)} frames at {sc.render.resolution_x}x{sc.render.resolution_y} "
        f"({sc.render.resolution_percentage}%), {sc.cycles.samples if sc.render.engine == 'CYCLES' else sc.eevee.taa_render_samples} samples, on {kind} {names}")
    t_all = time.time()
    for i, f in enumerate(frames):
        t = time.time()
        if not no_liquid:
            d = np.load(os.path.join(WORK, "frames", f"m_{f:04d}.npz"))
            set_mesh(me, d["verts"], d["faces"])
        sc.frame_set(f + 2)
        sc.render.filepath = os.path.join(outdir, f"f_{f:04d}.png")
        bpy.ops.render.render(write_still=True)
        times.append(time.time() - t)
        if i % 30 == 29 or i == len(frames) - 1:
            log(f"rendered {i + 1}/{len(frames)} frames, {np.mean(times[-30:]):.2f} s per frame lately")
    st = {"frames": len(frames), "seconds": round(time.time() - t_all, 1),
          "per_frame_s": round(float(np.mean(times)), 2) if times else 0, "device": [kind, names]}
    json.dump(st, open(os.path.join(WORK, "render_info.json"), "w"), indent=1)


def main():
    if STAGE == "save_char":
        stage_save_char()
        return
    opt = json.load(open(os.environ["FLUID_OPT"]))
    if STAGE == "scene":
        stage_scene(opt)
    elif STAGE == "render":
        stage_render(opt)
    else:
        raise SystemExit(f"fluid_blender: unknown FLUID_STAGE {STAGE!r}")


main()
