"""Runs INSIDE Blender: dump evaluated, world-space, triangulated meshes in mm.

    blender -b file.blend --factory-startup --python export_mesh.py -- --out OUT.json [--objects A,B] [--include-hidden]

OUT.json: {"source": <blend path>, "objects": [{"name", "vertices": [[x,y,z]...],
"triangles": [[a,b,c]...], "material": <first material name or null>}]}
"""

import argparse
import json
import sys

import bmesh
import bpy

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
p = argparse.ArgumentParser()
p.add_argument("--out", required=True)
p.add_argument("--objects", default="")
p.add_argument("--include-hidden", action="store_true")
a = p.parse_args(argv)

want = [x for x in a.objects.split(",") if x]
dg = bpy.context.evaluated_depsgraph_get()
s = bpy.context.scene.unit_settings.scale_length * 1000.0
out = {"source": bpy.data.filepath, "objects": []}
missing = [w for w in want if w not in bpy.data.objects]
if missing:
    print(f"export_mesh: no such objects: {missing}", file=sys.stderr)
    sys.exit(3)
for ob in bpy.context.scene.objects:
    if want and ob.name not in want:
        continue
    if ob.type not in ("MESH", "CURVE", "SURFACE", "META", "FONT"):
        continue
    if not want and not a.include_hidden and (ob.hide_render or ob.hide_get()):
        continue
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.transform(ob.matrix_world)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bm.verts.index_update()
    verts = [[round(v.co.x * s, 6), round(v.co.y * s, 6), round(v.co.z * s, 6)] for v in bm.verts]
    tris = [[f.verts[0].index, f.verts[1].index, f.verts[2].index] for f in bm.faces]
    bm.free()
    ev.to_mesh_clear()
    mat = None
    for sl in getattr(ob, "material_slots", []):
        if sl.material:
            mat = {"name": sl.material.name,
                   "color": "#%02X%02X%02X" % tuple(int(max(0, min(1, x)) * 255) for x in sl.material.diffuse_color[:3])}
            break
    out["objects"].append({"name": ob.name, "vertices": verts, "triangles": tris, "material": mat})
with open(a.out, "w") as fh:
    json.dump(out, fh)
