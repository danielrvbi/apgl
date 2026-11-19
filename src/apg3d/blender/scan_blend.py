"""Runs INSIDE Blender (`blender -b --factory-startup --python scan_blend.py -- --out F --prefix P files...`).

Writes apg3d frontend records (JSONL) for each .blend to --out. Stats are taken
from the *evaluated* mesh (modifiers applied, world transform applied) since that
is what gets exported and printed; lengths are converted to millimetres using the
scene's unit scale.
"""

import argparse
import json
import sys
import traceback

import bmesh
import bpy


def args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--prefix", default="")
    p.add_argument("files", nargs="*")
    return p.parse_args(argv)


class Emit:
    def __init__(self, fh, prefix):
        self.fh, self.prefix, self.n = fh, prefix, 0

    def id(self, tag):
        self.n += 1
        return f"{self.prefix}{tag}{self.n}"

    def __call__(self, rec):
        self.fh.write(json.dumps(rec, separators=(",", ":"), default=str) + "\n")


def mm_scale(scene):
    return scene.unit_settings.scale_length * 1000.0


def rnd(v, n=4):
    return [round(float(x), n) for x in v]


def mod_params(mod):
    out = {}
    for p in mod.bl_rna.properties:
        if p.identifier in ("rna_type", "name", "type", "show_expanded") or p.type in ("POINTER", "COLLECTION"):
            continue
        try:
            v = getattr(mod, p.identifier)
        except Exception:
            continue
        if hasattr(v, "__len__") and not isinstance(v, str):
            try:
                v = [float(x) for x in v]
            except Exception:
                continue
        if isinstance(v, (bool, int, float, str)) or isinstance(v, list):
            out[p.identifier] = v
    for p in ("object", "target", "offset_object", "mirror_object"):
        o = getattr(mod, p, None)
        if o is not None and hasattr(o, "name"):
            out[p] = o.name
    return out


def mesh_stats(obj, depsgraph, scale):
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    try:
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.transform(obj.matrix_world)
        if scale != 1.0:
            bmesh.ops.scale(bm, vec=(scale, scale, scale), verts=bm.verts)
        tris = sum(len(f.verts) - 2 for f in bm.faces)
        boundary = sum(1 for e in bm.edges if e.is_boundary)
        non_manifold = sum(1 for e in bm.edges if not e.is_manifold and not e.is_boundary)
        loose = sum(1 for e in bm.edges if e.is_wire)
        manifold = boundary == 0 and non_manifold == 0 and loose == 0 and len(bm.faces) > 0
        contiguous = all(e.is_contiguous for e in bm.edges if e.is_manifold)
        if bm.verts:
            xs = [v.co.x for v in bm.verts]; ys = [v.co.y for v in bm.verts]; zs = [v.co.z for v in bm.verts]
            bmin, bmax = [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]
        else:
            bmin = bmax = [0.0, 0.0, 0.0]
        vol = abs(bm.calc_volume(signed=True)) if manifold else 0.0
        out = {
            "vertices": len(bm.verts), "triangles": tris, "faces": len(bm.faces),
            "dims": [round(b - a, 4) for a, b in zip(bmin, bmax)], "bbox_min": rnd(bmin), "bbox_max": rnd(bmax),
            "volume": round(vol, 4), "manifold": manifold, "watertight": manifold and contiguous,
            "boundary_edges": boundary, "non_manifold_edges": non_manifold, "loose_edges": loose,
            "base_vertices": len(obj.data.vertices) if obj.type == "MESH" else None,
            "base_polygons": len(obj.data.polygons) if obj.type == "MESH" else None,
        }
        bm.free()
        return out
    finally:
        ev.to_mesh_clear()


def scan(path, emit):
    bpy.ops.wm.open_mainfile(filepath=path)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    import os
    aid = emit.id("a")
    scene0 = bpy.context.scene
    us = scene0.unit_settings
    emit({"type": "asset", "id": aid, "path": path, "format": "blend",
          "units": f"{us.system.lower()}:{us.length_unit.lower()}:scale={us.scale_length:.6g}",
          "generator": f"Blender {bpy.app.version_string}", "size_bytes": os.path.getsize(path),
          "properties": {"file_version": list(bpy.data.version), "scenes": [s.name for s in bpy.data.scenes],
                         "active_scene": scene0.name, "frame": scene0.frame_current}})
    obj_ids, mat_ids, coll_ids = {}, {}, {}
    for mat in bpy.data.materials:
        if mat.users == 0:
            continue
        mid = emit.id("m")
        mat_ids[mat.name] = mid
        col = None
        if mat.diffuse_color is not None:
            c = mat.diffuse_color
            col = "#%02X%02X%02X%02X" % tuple(int(max(0, min(1, x)) * 255) for x in c)
        emit({"type": "part", "id": mid, "asset": aid, "kind": "material", "key": f"material:{mat.name}",
              "name": mat.name, "color": col, "properties": {"users": mat.users}})
        emit({"type": "contains", "from": aid, "to": mid})
    for sc in bpy.data.scenes:
        scale = mm_scale(sc)
        sid = emit.id("s")
        emit({"type": "part", "id": sid, "asset": aid, "kind": "scene", "key": f"scene:{sc.name}",
              "name": sc.name, "properties": {"unit_system": sc.unit_settings.system,
                                              "length_unit": sc.unit_settings.length_unit,
                                              "scale_length": sc.unit_settings.scale_length,
                                              "mm_per_unit": scale}})
        emit({"type": "contains", "from": aid, "to": sid})

        def walk(coll, parent_id, prefix):
            for child in coll.children:
                key = f"collection:{prefix}{child.name}"
                cid = coll_ids.get(child.name)
                if cid is None:
                    cid = emit.id("c")
                    coll_ids[child.name] = cid
                    emit({"type": "part", "id": cid, "asset": aid, "kind": "collection", "key": key,
                          "name": child.name, "properties": {"hide_render": child.hide_render,
                                                             "objects": len(child.objects)}})
                emit({"type": "contains", "from": parent_id, "to": cid})
                walk(child, cid, f"{prefix}{child.name}/")
        walk(sc.collection, sid, "")
        for ob in sc.objects:
            if ob.name in obj_ids:
                continue
            oid = emit.id("o")
            obj_ids[ob.name] = oid
            dims = [round(d * scale, 4) for d in ob.dimensions]
            props = {"location_mm": rnd([x * scale for x in ob.matrix_world.translation]),
                     "rotation_euler": rnd(ob.rotation_euler), "scale": rnd(ob.scale),
                     "parent": ob.parent.name if ob.parent else None, "data": ob.data.name if ob.data else None,
                     "hide_render": ob.hide_render, "collections": [c.name for c in ob.users_collection],
                     "custom": {k: (v if isinstance(v, (int, float, str, bool)) else str(v))
                                for k, v in ob.items() if not k.startswith("_")}}
            emit({"type": "part", "id": oid, "asset": aid, "kind": "object", "key": ob.name, "name": ob.name,
                  "obj_type": ob.type.lower(), "dims_x": dims[0], "dims_y": dims[1], "dims_z": dims[2],
                  "properties": props})
            for i, mod in enumerate(ob.modifiers):
                mid = emit.id("mod")
                emit({"type": "part", "id": mid, "asset": aid, "kind": "modifier", "key": f"{ob.name}#{mod.name}",
                      "name": mod.name, "mod_type": mod.type.lower(), "position": i,
                      "properties": {"show_viewport": mod.show_viewport, "show_render": mod.show_render,
                                     "params": mod_params(mod)}})
                emit({"type": "has_modifier", "from": oid, "to": mid})
            for slot in getattr(ob, "material_slots", []):
                if slot.material and slot.material.name in mat_ids:
                    emit({"type": "uses_material", "from": oid, "to": mat_ids[slot.material.name]})
            if ob.type in ("MESH", "CURVE", "SURFACE", "META", "FONT"):
                try:
                    st = mesh_stats(ob, depsgraph, scale)
                except Exception as e:
                    print(f"scan_blend: mesh stats failed for {ob.name}: {e}", file=sys.stderr)
                    st = None
                if st:
                    mid = emit.id("mesh")
                    emit({"type": "part", "id": mid, "asset": aid, "kind": "mesh", "key": f"mesh:{ob.name}",
                          "name": ob.data.name if ob.data else ob.name, "vertices": st["vertices"],
                          "triangles": st["triangles"], "dims_x": st["dims"][0], "dims_y": st["dims"][1],
                          "dims_z": st["dims"][2], "volume": st["volume"], "manifold": st["manifold"],
                          "watertight": st["watertight"],
                          "properties": {k: st[k] for k in ("bbox_min", "bbox_max", "boundary_edges",
                                                            "non_manifold_edges", "loose_edges", "faces",
                                                            "base_vertices", "base_polygons")}
                          | {"evaluated": True, "space": "world", "units": "mm"}})
                    emit({"type": "contains", "from": aid, "to": mid})
                    emit({"type": "has_mesh", "from": oid, "to": mid})
        for ob in sc.objects:
            oid = obj_ids[ob.name]
            if ob.parent and ob.parent.name in obj_ids:
                emit({"type": "contains", "from": obj_ids[ob.parent.name], "to": oid})
            else:
                homes = [c for c in ob.users_collection if c.name in coll_ids]
                if homes:
                    for c in homes:
                        emit({"type": "contains", "from": coll_ids[c.name], "to": oid})
                else:
                    emit({"type": "contains", "from": sid, "to": oid})


def main():
    a = args()
    with open(a.out, "w") as fh:
        emit = Emit(fh, a.prefix)
        for f in a.files:
            try:
                scan(f, emit)
            except Exception:
                print(f"scan_blend: {f} failed", file=sys.stderr)
                traceback.print_exc()
            fh.flush()


main()
