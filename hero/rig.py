# rig.py - auto-rig a standing image-to-3D character mesh (Lazy Link hero recipe, run by hero.py on the PC's Blender).
# blender -b --factory-startup --python-exit-code 1 -P rig.py -- IN.glb OUT_DIR [--no-poses]
# Writes OUT_DIR/rigged.glb (skinned, height 1, feet at 0, facing +Z in three.js / glTF), joints.json, gate-back.png and
# gate-front.png (flat texture colour, transparent, for hero.py's back gate) and, unless --no-poses, test-pose renders.
# Bones: hip (root), neck, legL/kneeL/ankleL, legR/kneeR/ankleR, armL/elbowL, armR/elbowR ("L" = the character's own
# left, +X). Joints come from the mesh's own shape (horizontal slices); weights are Blender's heat weights on a welded
# copy (image-to-3D meshes are split at their UV seams), copied back by nearest vertex.
import bpy, sys, os, json, math, random
from mathutils import Vector, Matrix
from mathutils.kdtree import KDTree

argv = sys.argv[sys.argv.index('--') + 1:]
SRC, OUT = argv[0], argv[1]
POSES = '--no-poses' not in argv
os.makedirs(OUT, exist_ok=True)
info = {'blender': bpy.app.version_string}
def say(*a):
    print('RIG', *a, flush=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=SRC)
meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
for o in meshes:
    mw = o.matrix_world.copy()
    o.parent = None
    o.matrix_world = mw
for o in list(bpy.context.scene.objects):
    if o.type != 'MESH':
        bpy.data.objects.remove(o)
bpy.ops.object.select_all(action='DESELECT')
for o in meshes:
    o.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
body = bpy.context.view_layer.objects.active
body.name = 'Body'
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# Normalise: height 1, feet at z 0, centred on x/y (Blender: z up, front -y, the figure's left +x).
vs = [v.co for v in body.data.vertices]
lo = Vector((min(v.x for v in vs), min(v.y for v in vs), min(v.z for v in vs)))
hi = Vector((max(v.x for v in vs), max(v.y for v in vs), max(v.z for v in vs)))
H = hi.z - lo.z
c = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
for v in body.data.vertices:
    v.co = (v.co - c) / H
body.data.update()
info['src_height'] = H
info['verts'] = len(body.data.vertices)
info['tris'] = sum(len(p.vertices) - 2 for p in body.data.polygons)

# Surface samples (vertices are sparse on big flat facets).
pts = []
me = body.data
me.calc_loop_triangles()
rnd = random.Random(1)
for t in me.loop_triangles:
    a, b, cc = (me.vertices[i].co for i in t.vertices)
    area = t.area
    n = max(1, min(60, int(area / 0.00004)))
    for _ in range(n):
        u, w = rnd.random(), rnd.random()
        if u + w > 1:
            u, w = 1 - u, 1 - w
        pts.append(a + (b - a) * u + (cc - a) * w)
pts += [v.co.copy() for v in me.vertices]
info['samples'] = len(pts)

def band(z, h=0.006, xmin=-9, xmax=9):
    return [p for p in pts if abs(p.z - z) <= h and xmin <= p.x <= xmax]

def clusters(ps, gap=0.012):
    xs = sorted(ps, key=lambda p: p.x)
    gs = []
    for p in xs:
        if gs and p.x - gs[-1][-1].x <= gap:
            gs[-1].append(p)
        else:
            gs.append([p])
    gs = [g for g in gs if len(g) >= 4]
    return [{'x0': g[0].x, 'x1': g[-1].x, 'x': sum(p.x for p in g) / len(g), 'y': sum(p.y for p in g) / len(g), 'n': len(g)} for g in gs]

# Crotch: lowest z above the feet where the middle (|x| < 0.012) has surface.
crotch = None
z = 0.06
while z < 0.5:
    if any(abs(p.x) < 0.012 for p in band(z, 0.004)):
        crotch = z
        break
    z += 0.004
crotch = crotch if crotch is not None else 0.27
# Legs: the two clusters at a third of the crotch height and at two thirds.
def leg_at(zz):
    cs = clusters(band(zz, 0.01, -0.25, 0.25))
    L = [g for g in cs if g['x'] > 0]
    R = [g for g in cs if g['x'] < 0]
    pick = lambda gs: max(gs, key=lambda g: g['n']) if gs else None
    return pick(L), pick(R)
gl, gr = leg_at(crotch * 0.55)
legX = (gl['x'] - gr['x']) / 2 if gl and gr else 0.08
legY = (gl['y'] + gr['y']) / 2 if gl and gr else 0.0
ankle = min(0.075, crotch * 0.3)
# The legs turn inside the shorts, a little over the gap between the legs.
hipJ = crotch + 0.06
knee = (hipJ + ankle) / 2 + 0.008
# Toe: the front-most (most -y) point on the feet.
feet = [p for p in pts if p.z < 0.06]
toeY = min(p.y for p in feet) if feet else legY - 0.08

# Arms: from the top down, the first height where the slice splits into three (arm, body, arm) is the armpit.
def three_at(zz):
    cs = clusters(band(zz, 0.006))
    return cs if len(cs) >= 3 else None
armpit = None
z = 0.62
while z > crotch:
    cs = three_at(z)
    if cs:
        armpit = z
        break
    z -= 0.004
armpit = armpit if armpit is not None else 0.44
# Hands: the lowest surface that is still outside the body's width under the armpit.
cs = three_at(armpit - 0.03) or three_at(armpit - 0.06) or three_at(armpit - 0.01)
bodyHalf = (cs[-2]['x1'] - cs[1]['x0']) / 2 if cs else 0.16
armL0, armR0 = (cs[-1], cs[0]) if cs else ({'x': 0.22, 'y': 0}, {'x': -0.22, 'y': 0})
outer = [p for p in pts if abs(p.x) > bodyHalf + 0.004 and crotch + 0.02 < p.z < armpit]
hand = min(p.z for p in outer) if outer else crotch
def arm_at(zz, side):
    cs2 = clusters(band(zz, 0.008))
    if not cs2:
        return None
    g = cs2[-1] if side > 0 else cs2[0]
    return g if abs(g['x']) > bodyHalf * 0.8 else None
# Neck: the narrowest slice between the armpit and 0.66.
best = None
z = armpit + 0.02
while z < 0.66:
    cs2 = clusters(band(z, 0.005), gap=0.02)
    if cs2:
        w = max(g['x1'] for g in cs2) - min(g['x0'] for g in cs2)
        if best is None or w < best[1]:
            best = (z, w)
    z += 0.004
neck = best[0] if best else 0.52
neck = min(max(neck, armpit + 0.08), 0.6)
# The shoulder pivot sits near the top of the sleeve: the arm often touches the body well under it.
shoulder = max(armpit + 0.045, neck - 0.1)
elbow = (shoulder + hand) / 2 + 0.01
eL, eR = arm_at(elbow, 1) or armL0, arm_at(elbow, -1) or armR0
hL, hR = arm_at(hand + 0.03, 1) or eL, arm_at(hand + 0.03, -1) or eR
torsoY = sum(p.y for p in band((crotch + neck) / 2, 0.02)) / max(1, len(band((crotch + neck) / 2, 0.02)))
info['joints'] = {k: round(v, 4) for k, v in dict(crotch=crotch, hipJ=hipJ, knee=knee, ankle=ankle, legX=legX, armpit=armpit, shoulder=shoulder,
    elbow=elbow, hand=hand, neck=neck, bodyHalf=bodyHalf, armLx=armL0['x'], armRx=armR0['x'], elbowLx=eL['x'], elbowRx=eR['x']).items()}
say('joints', json.dumps(info['joints']))

# Armature (bone names = the Swishi figure's JOINT names).
arm_data = bpy.data.armatures.new('Rig')
rig = bpy.data.objects.new('Rig', arm_data)
bpy.context.scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode='EDIT')
eb = arm_data.edit_bones
def bone(name, h, t, parent=None, conn=False):
    b = eb.new(name)
    b.head, b.tail = Vector(h), Vector(t)
    b.roll = 0
    if parent:
        b.parent = eb[parent]
        b.use_connect = conn
    return b
bone('hip', (0, torsoY, hipJ), (0, torsoY, neck))
bone('neck', (0, torsoY, neck), (0, torsoY, 1.0), 'hip', True)
for s, nm in ((1, 'L'), (-1, 'R')):
    x = s * legX
    bone('leg' + nm, (x, legY, hipJ), (x, legY, knee), 'hip')
    bone('knee' + nm, (x, legY, knee), (x, legY, ankle), 'leg' + nm, True)
    bone('ankle' + nm, (x, legY, ankle), (x, toeY + 0.02, 0.02), 'knee' + nm, True)
    a0 = armL0 if s > 0 else armR0
    e0 = eL if s > 0 else eR
    h0 = hL if s > 0 else hR
    sx = s * max(abs(a0['x']) - 0.01, bodyHalf * 0.85)
    bone('arm' + nm, (sx, a0['y'], shoulder), (e0['x'], e0['y'], elbow), 'hip')
    bone('elbow' + nm, (e0['x'], e0['y'], elbow), (h0['x'], h0['y'], hand), 'arm' + nm, True)
bpy.ops.object.mode_set(mode='OBJECT')

# Weights: heat weighting on a welded copy (the image-to-3D mesh is split at its UV seams), copied back by nearest vertex.
weld = body.copy()
weld.data = body.data.copy()
bpy.context.scene.collection.objects.link(weld)
bpy.ops.object.select_all(action='DESELECT')
bpy.context.view_layer.objects.active = weld
weld.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.remove_doubles(threshold=0.0005)
bpy.ops.object.mode_set(mode='OBJECT')
info['weld_verts'] = len(weld.data.vertices)
bpy.ops.object.select_all(action='DESELECT')
weld.select_set(True)
rig.select_set(True)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.parent_set(type='ARMATURE_AUTO')
bones = [b.name for b in arm_data.bones]
gidx = {g.index: g.name for g in weld.vertex_groups}
# Fallback for any vertex heat left empty: the nearest bone segment.
def seg_dist(p, b):
    h, t = b.head_local, b.tail_local
    d = t - h
    k = max(0.0, min(1.0, (p - h).dot(d) / max(1e-9, d.length_squared)))
    return (h + d * k - p).length
empty = 0
for v in weld.data.vertices:
    tot = sum(g.weight for g in v.groups)
    if tot < 1e-4:
        empty += 1
        nb = min(arm_data.bones, key=lambda b: seg_dist(v.co, b))
        weld.vertex_groups[nb.name].add([v.index], 1.0, 'REPLACE')
info['heat_empty_verts'] = empty
bpy.ops.object.select_all(action='DESELECT')
bpy.context.view_layer.objects.active = weld
weld.select_set(True)
bpy.ops.object.mode_set(mode='WEIGHT_PAINT')
bpy.ops.object.vertex_group_smooth(group_select_mode='ALL', factor=0.5, repeat=2)
bpy.ops.object.vertex_group_limit_total(group_select_mode='ALL', limit=4)
bpy.ops.object.vertex_group_normalize_all(group_select_mode='ALL', lock_active=False)
bpy.ops.object.mode_set(mode='OBJECT')

for b in bones:
    body.vertex_groups.new(name=b)
kd = KDTree(len(weld.data.vertices))
for v in weld.data.vertices:
    kd.insert(v.co, v.index)
kd.balance()
wnames = {g.index: g.name for g in weld.vertex_groups}
for v in body.data.vertices:
    _, j, _ = kd.find(v.co)
    for g in weld.data.vertices[j].groups:
        if g.weight > 1e-4:
            body.vertex_groups[wnames[g.group]].add([v.index], g.weight, 'REPLACE')
bpy.data.objects.remove(weld)
body.parent = rig
mod = body.modifiers.new('Armature', 'ARMATURE')
mod.object = rig
# Per-bone share of the vertices, for the report.
share = {b: 0 for b in bones}
for v in body.data.vertices:
    if v.groups:
        g = max(v.groups, key=lambda g: g.weight)
        share[body.vertex_groups[g.group].name] += 1
info['verts_by_bone'] = share
say('weights', json.dumps(share), 'heat-empty', empty)

# Export the skinned mesh in its rest pose.
bpy.ops.object.select_all(action='DESELECT')
body.select_set(True)
rig.select_set(True)
glb = os.path.join(OUT, 'rigged.glb')
kw = dict(filepath=glb, export_format='GLB', use_selection=True, export_skins=True, export_yup=True)
try:
    bpy.ops.export_scene.gltf(export_animations=False, **kw)
except TypeError:
    bpy.ops.export_scene.gltf(**kw)
info['glb_bytes'] = os.path.getsize(glb)
say('exported', glb, info['glb_bytes'])

# Test poses, rendered front and side (Workbench, the mesh's own texture), plus a bone-colour view.
scn = bpy.context.scene
scn.render.engine = 'BLENDER_WORKBENCH'
scn.display.shading.light = 'STUDIO'
scn.display.shading.color_type = 'TEXTURE'
scn.render.resolution_x = scn.render.resolution_y = 768
scn.render.film_transparent = True
cam = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam'))
scn.collection.objects.link(cam)
scn.camera = cam
cam.data.type = 'ORTHO'
cam.data.ortho_scale = 1.2
def shoot(name, view):
    if view == 'front':
        cam.location, cam.rotation_euler = (0, -4, 0.5), (math.radians(90), 0, 0)
    elif view == 'side':
        cam.location, cam.rotation_euler = (4, 0, 0.5), (math.radians(90), 0, math.radians(90))
    elif view == 'three':
        cam.location, cam.rotation_euler = (2.8, -2.8, 0.5), (math.radians(90), 0, math.radians(45))
    scn.render.filepath = os.path.join(OUT, f'{name}-{view}.png')
    bpy.ops.render.render(write_still=True)

def rest():
    for pb in rig.pose.bones:
        pb.matrix_basis = Matrix.Identity(4)
    bpy.context.view_layer.update()
def rot(name, axis, deg):
    bpy.context.view_layer.update()
    pb = rig.pose.bones[name]
    M = pb.matrix.copy()
    h = M.to_translation()
    pb.matrix = Matrix.Translation(h) @ Matrix.Rotation(math.radians(deg), 4, axis) @ Matrix.Translation(-h) @ M
    bpy.context.view_layer.update()
# Blender: front is -y. About X, a hanging limb swings forward with a negative angle; a standing body leans forward with a positive one.
POSE_SET = {
    'rest': [],
    'walk': [('hip', 'Z', 6), ('legL', 'X', -35), ('kneeL', 'X', 10), ('legR', 'X', 30), ('kneeR', 'X', 45), ('ankleR', 'X', -15),
             ('armL', 'X', 28), ('elbowL', 'X', -15), ('armR', 'X', -32), ('elbowR', 'X', -35)],
    'run': [('hip', 'X', 12), ('legL', 'X', -60), ('kneeL', 'X', 40), ('legR', 'X', 40), ('kneeR', 'X', 85),
            ('armL', 'X', 55), ('elbowL', 'X', -70), ('armR', 'X', -60), ('elbowR', 'X', -80)],
    'jump': [('legL', 'X', -55), ('kneeL', 'X', 85), ('legR', 'X', -40), ('kneeR', 'X', 70), ('armL', 'Y', -110), ('armR', 'Y', 110), ('neck', 'X', -10)],
    'grab': [('hip', 'X', 14), ('armR', 'X', -85), ('elbowR', 'X', -15), ('armL', 'X', -40), ('elbowL', 'X', -60), ('legL', 'X', -15), ('kneeR', 'X', 20)],
    'arms-up': [('armL', 'Y', -165), ('armR', 'Y', 165), ('neck', 'Z', 25)],
}
# The back gate's pictures: rest pose, flat texture colour (no lighting), transparent.
scn.display.shading.light = 'FLAT'
for view in ('back', 'front'):
    if view == 'back':
        cam.location, cam.rotation_euler = (0, 4, 0.5), (math.radians(90), 0, math.radians(180))
    else:
        cam.location, cam.rotation_euler = (0, -4, 0.5), (math.radians(90), 0, 0)
    scn.render.filepath = os.path.join(OUT, f'gate-{view}.png')
    bpy.ops.render.render(write_still=True)
scn.display.shading.light = 'STUDIO'
for pose, ops in (POSE_SET.items() if POSES else []):
    rest()
    for b, ax, d in ops:
        rot(b, ax, d)
    for view in (('front', 'side', 'three') if pose != 'arms-up' else ('front', 'three')):
        shoot(pose, view)
rest()
# Bone colours: each vertex painted by its strongest bone.
pal = {'hip': (0.9, 0.85, 0.2), 'neck': (0.95, 0.4, 0.6), 'legL': (0.2, 0.5, 0.95), 'kneeL': (0.1, 0.8, 0.9), 'ankleL': (0.6, 0.3, 0.9),
       'legR': (0.95, 0.5, 0.1), 'kneeR': (0.9, 0.2, 0.2), 'ankleR': (0.5, 0.25, 0.1), 'armL': (0.2, 0.8, 0.3), 'elbowL': (0.6, 0.95, 0.5),
       'armR': (0.85, 0.3, 0.85), 'elbowR': (0.95, 0.75, 0.9)}
ca = body.data.color_attributes.new('bones', 'BYTE_COLOR', 'POINT')
for v in body.data.vertices:
    col = (0.5, 0.5, 0.5)
    if v.groups:
        g = max(v.groups, key=lambda g: g.weight)
        col = pal.get(body.vertex_groups[g.group].name, col)
    ca.data[v.index].color = (*col, 1.0)
body.data.color_attributes.active_color = ca
scn.display.shading.color_type = 'VERTEX'
shoot('bones', 'front')
shoot('bones', 'three')
with open(os.path.join(OUT, 'joints.json'), 'w') as f:
    json.dump(info, f, indent=1)
say('done')
