"""The `3mf` frontend: .3mf packages -> asset/part records (frontend contract, see common.py).

Per package: one `asset`; one `object` part per resource object (display name
from the slicer config when present; component objects contained by their
parent); one `mesh` per mesh-bearing object with printability stats in mm; one
`material` per base material / color; one `build_item` per build item; one
`plate` per slicer plate; one `print_profile` per slicer settings block.
"""

from __future__ import annotations

import json
import sys
import traceback

import numpy as np

from ..threed.edit_3mf import sources_of
from ..threed.threemf_io import ThreeMF, format_transform, mesh_stats
from .common import Emitter, files, parse_args

PROFILE_KEYS = {
    "layer_height": ["layer_height"],
    "infill": ["sparse_infill_density", "fill_density"],
    "printer": ["printer_model", "printer_settings_id", "printer_notes"],
    "filament": ["filament_type", "filament_settings_id"],
}


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def profile_typed(settings: dict) -> dict:
    out = {}
    for col, keys in PROFILE_KEYS.items():
        for k in keys:
            if settings.get(k) not in (None, ""):
                out[col] = _first(settings[k])
                break
    if "layer_height" in out:
        try:
            out["layer_height"] = float(out["layer_height"])
        except (TypeError, ValueError):
            out.pop("layer_height")
    for c in ("infill", "printer", "filament"):
        if c in out:
            out[c] = str(out[c]).split(";")[0].strip()
    return out


def scan_file(path, emit: Emitter) -> None:
    m = ThreeMF.load(path)
    s = m.scale_mm()
    aid = emit.id("a")
    emit({"type": "asset", "id": aid, "path": str(path), "format": "3mf", "units": m.unit,
          "generator": m.producer or m.metadata.get("Application"), "size_bytes": path.stat().st_size,
          "properties": {"metadata": m.metadata, "root_part": m.root_part}})
    obj_ids: dict[tuple[str, str], str] = {}
    mat_ids: dict[tuple[str, int], str] = {}
    for mat in m.materials:
        mid = emit.id("m")
        mat_ids[(mat.group_id, mat.index)] = mid
        emit({"type": "part", "id": mid, "asset": aid, "kind": "material", "key": f"material:{mat.name}",
              "name": mat.name, "color": mat.color, "properties": {"group": mat.group_id, "kind": mat.kind}})
        emit({"type": "contains", "from": aid, "to": mid})
    # objects
    child_keys = {(c.path or o.part, c.objectid) for o in m.objects.values() for c in o.components}
    for key, o in m.objects.items():
        oid = emit.id("o")
        obj_ids[key] = oid
        wv, wt = m.world_mesh(o)
        st = mesh_stats(wv * s, wt) if len(wv) else None
        name = m.display_name(o)
        props = {"id": o.id, "part": o.part, "metadata": o.metadata,
                 "settings": m.object_settings.get(o.id, {}) if o.part == m.root_part else {},
                 "components": len(o.components)}
        rec = {"type": "part", "id": oid, "asset": aid, "kind": "object", "key": name, "name": name,
               "obj_type": o.type, "properties": props}
        if st:
            rec.update(dims_x=st.dims[0], dims_y=st.dims[1], dims_z=st.dims[2])
            props.update(bbox_min=st.bbox_min, bbox_max=st.bbox_max, triangles=st.triangles)
        emit(rec)
        if key not in child_keys:
            emit({"type": "contains", "from": aid, "to": oid})
        if o.verts is not None and len(o.verts):
            ms = mesh_stats(o.verts * s, o.tris)
            mid = emit.id("mesh")
            emit({"type": "part", "id": mid, "asset": aid, "kind": "mesh", "key": f"mesh:{name}",
                  "name": name, "vertices": ms.vertices, "triangles": ms.triangles, "dims_x": ms.dims[0],
                  "dims_y": ms.dims[1], "dims_z": ms.dims[2], "volume": ms.volume, "manifold": ms.manifold,
                  "watertight": ms.watertight,
                  "properties": {"bbox_min": ms.bbox_min, "bbox_max": ms.bbox_max,
                                 "non_manifold_edges": ms.non_manifold_edges,
                                 "boundary_edges": ms.boundary_edges,
                                 "degenerate_triangles": ms.degenerate_triangles, "units": "mm"}})
            emit({"type": "contains", "from": aid, "to": mid})
            emit({"type": "has_mesh", "from": oid, "to": mid})
        mat = m.material_of(o)
        if mat is not None and (mat.group_id, mat.index) in mat_ids:
            emit({"type": "uses_material", "from": oid, "to": mat_ids[(mat.group_id, mat.index)]})
    for key, o in m.objects.items():
        for c in o.components:
            ck = (c.path or o.part, c.objectid)
            if ck in obj_ids:
                emit({"type": "contains", "from": obj_ids[key], "to": obj_ids[ck],
                      "properties": {"transform": format_transform(c.transform)}})
    # plates
    plate_ids: dict[str, list[str]] = {}
    for pl in m.plates:
        pid = emit.id("pl")
        emit({"type": "part", "id": pid, "asset": aid, "kind": "plate", "key": f"plate:{pl.number}",
              "name": pl.name, "number": pl.number, "properties": pl.metadata})
        emit({"type": "contains", "from": aid, "to": pid})
        for ob in pl.objects:
            plate_ids.setdefault(ob, []).append(pid)
    # build items
    for i, (it, o) in enumerate(m.item_objects()):
        bid = emit.id("b")
        world = it.transform.copy()
        world[:3, 3] *= s
        rec = {"type": "part", "id": bid, "asset": aid, "kind": "build_item", "key": f"build:{i}",
               "name": f"build:{i} {m.display_name(o) if o else it.objectid}", "printable": it.printable,
               "transform": format_transform(world),
               "properties": {"objectid": it.objectid, "partnumber": it.partnumber, "path": it.path}}
        if o is not None:
            wv, wt = m.world_mesh(o, it.transform)
            if len(wv):
                st = mesh_stats(wv * s, wt)
                rec["properties"].update(world_bbox_min=st.bbox_min, world_bbox_max=st.bbox_max)
        emit(rec)
        emit({"type": "contains", "from": aid, "to": bid})
        if o is not None:
            emit({"type": "builds", "from": bid, "to": obj_ids[o.key]})
        for pid in plate_ids.get(it.objectid, []):
            emit({"type": "on_plate", "from": bid, "to": pid})
    # profiles
    for name, settings in m.profiles.items():
        pid = emit.id("pp")
        emit({"type": "part", "id": pid, "asset": aid, "kind": "print_profile", "key": f"profile:{name}",
              "name": name, **profile_typed(settings), "properties": settings})
        emit({"type": "contains", "from": aid, "to": pid})
        emit({"type": "configured_by", "from": aid, "to": pid})
    # Derived representations: the package from each source asset (Blender, CAD),
    # each exported object from its source object (`<asset>::<object>`).
    try:
        digests = json.loads(m.metadata.get("apgl:source_digests") or "{}")
    except ValueError:
        digests = {}
    for src in sources_of(m):
        rec = {"type": "derived_from", "from": aid, "to": src}
        if digests.get(src):
            rec["properties"] = {"source_digest": digests[src]}
        emit(rec)
    for key, o in m.objects.items():
        if o.metadata.get("apgl:source"):
            emit({"type": "derived_from", "from": obj_ids[key], "to": o.metadata["apgl:source"]})


def main(argv=None) -> int:
    args = parse_args(argv)
    emit = Emitter(args.id_prefix)
    failed = 0
    for f in files(args, (".3mf",)):
        try:
            scan_file(f, emit)
        except Exception as e:
            failed += 1
            print(f"3mf: {f}: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
