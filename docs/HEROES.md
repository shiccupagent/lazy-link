# Game heroes from one picture

`hero/hero.py` turns a picture of a character into a rigged, game-size `.glb` that your game animates with the skeleton it already has.
All the heavy steps run on the PC; this computer only compares two small pictures and writes a sheet.

```bash
hero/hero.py make hero/examples/hero.json --out out/explorer/     # the whole recipe, about 7 min of PC time a seed
hero/hero.py rig out/a__mesh.glb out/b__mesh.glb --out out/rigs/   # rig meshes you already have (seconds each)
hero/hero.py gate out/rigs/a out/explorer/pictures/explorer-back__klein3-cutout.png   # score one rig's back
```

## What it does

1. **Front picture.** Your own cutout (`"front"`), or painted with FLUX Klein (`"front_ask"`, references allowed).
   The character faces you with the arms a little away from the body, so the rig can tell arms from sides.
2. **Back picture.** Klein paints the same character from behind, with the front as its reference (`"back_prompt"`).
   It is never turned into the mesh: it is the answer key for step 5.
3. **Mesh.** `imagegen.py make mesh` once per seed (`"seeds"`), at `"faces"` triangles and a `"texture"` px colour map.
   The mesh model sees only the front, so each seed guesses the back differently.
4. **Rig.** One PC job runs Blender on every mesh (`hero/rig.py`): it finds the crotch, armpits, neck, knees, elbows and
   ankles from the mesh's own shape, builds 12 bones, weights the skin and renders the back and front in flat colour.
5. **Back gate.** Each rig's back render is compared with the back picture: how much the outlines overlap, and on the
   body band (40-70% of the height, where a backpack or cape sits) the worst colour gap and how much of the picture's
   colour is left. Limits are `GATE` at the top of hero.py. On the first character, one seed grew a black, broken
   backpack (colour kept 0.21: fail) and the other a clean one (0.83: pass).
6. **Shrink.** The most colourful passing seed is shrunk (`imagegen/shrink_glb.py`, JPEG textures at `"px"`).

Output in `--out`: `<name>.glb`, `hero.json` (seed, gate numbers, joint heights, bytes, timings) and `sheet.png` (every
seed's back and front beside the pictures). Look at the sheet before you ship: the gate catches the bad backs we have
seen, not every possible one.

## Bones and driving them

Bones: `hip` (root), `neck`, `legL` `kneeL` `ankleL`, `legR` `kneeR` `ankleR`, `armL` `elbowL`, `armR` `elbowR`. The mesh
faces +Z, feet at 0.

If your game already animates a skeleton with the same joints (a procedural figure, say), you do not need new
animations: each frame, turn every bone by as much as your joint turned from its rest pose, measured from the same
top node:

```
target = (jointNow * inverse(jointRest)) * boneRest       // rotations relative to the character's top node
bone.quaternion = inverse(parentNow) * target              // back into the bone's parent space
```

and move the hip bone by the hip joint's offset from rest, divided by the mesh's scale. A death can bake the posed skin
into one piece per bone (the bone that weighs most on each triangle) and throw the pieces.

## Light it like your other characters

The mesh model's material says the character is partly metal (glTF's metallic factor is 1 and the map's blue channel
averaged 0.45 on the first character). Metal takes almost no diffuse light, so in a game the side away from the sun
goes near black, even with a clean texture. `hero.py make` writes its `.glb` matte (metal 0, roughness 0.82, no AO
map; `matte()` in hero.py). A file made another way needs the same, or your game's character material in its place. The back gate cannot catch this, because it renders flat colour: look at a game shot from behind too.

## Numbers from the first character (2026-12-06, RTX 3090)

| step | time |
|---|---|
| back picture (Klein, first job loads the model) | 23-80 s |
| mesh, 5000 faces, 2048 px texture | about 340 s a seed |
| rig + renders | about 6 s a mesh |
| shrink | about 1 s |

A 5000-triangle hero with a 2048 px texture came to about 2 MB; with a 1024 px texture about 0.9 MB.
