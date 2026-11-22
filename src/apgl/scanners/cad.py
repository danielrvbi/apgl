"""The `cad` frontend (3d bundle): parametric `.cad.json` sources and STEP/BREP
exchange files -> asset/part records (frontend contract, see common.py).

`.cad.json`: one `asset` (format cad); one `parameter` per parameter (resolved
value, expr, bounds) with `uses_parameter` edges between them; one `object`
(obj_type cad_part) per part, its ordered `feature`s (`has_feature`,
`uses_parameter`, `depends_on` -> referenced part / imported asset), and — built
with build123d — its `solid` (B-Rep stats) and `mesh` (tessellated, mm). A part
that fails to build is still emitted, with `status: error` and the message, so
the graph shows the broken feature instead of dropping the part. Declared
non-3MF exports get `derived_from` edges (3MF exports carry their own sources).

`.step`/`.stp`/`.brep`: one asset (format step|brep), one object + solid + mesh per solid.
"""

from __future__ import annotations

import hashlib
import sys
import traceback
from pathlib import Path

from ..threed import cad_model
from ..threed.cad_model import CadError
from ..threed.threemf_io import mesh_stats
from .common import Emitter, files, parse_args

EXTS = (".json", ".step", ".stp", ".brep")


def project_root(d: str) -> Path | None:
    from .. import paths
    try:
        return paths.find_root(Path(d))
    except Exception:
        return None


def _geometry(emit: Emitter, aid: str, oid: str, name: str, shape, rec: dict) -> None:
    from ..threed.cad_build import brep_stats, tessellate
    st = brep_stats(shape)
    rec.update(dims_x=st["dims"][0], dims_y=st["dims"][1], dims_z=st["dims"][2])
    rec["properties"].update(bbox_min=st["bbox_min"], bbox_max=st["bbox_max"])
    sid = emit.id("s")
    emit({"type": "part", "id": sid, "asset": aid, "kind": "solid", "key": f"solid:{name}", "name": name,
          **{k: st[k] for k in ("solids", "faces", "edges", "volume", "area", "valid", "closed")},
          "properties": {"bbox_min": st["bbox_min"], "bbox_max": st["bbox_max"], "units": "mm"}})
    emit({"type": "contains", "from": aid, "to": sid})
    emit({"type": "has_solid", "from": oid, "to": sid})
    v, t = tessellate(shape)
    if len(t):
        ms = mesh_stats(v, t)
        mid = emit.id("mesh")
        emit({"type": "part", "id": mid, "asset": aid, "kind": "mesh", "key": f"mesh:{name}", "name": name,
              "vertices": ms.vertices, "triangles": ms.triangles, "dims_x": ms.dims[0], "dims_y": ms.dims[1],
              "dims_z": ms.dims[2], "volume": ms.volume, "manifold": ms.manifold, "watertight": ms.watertight,
              "properties": {"bbox_min": ms.bbox_min, "bbox_max": ms.bbox_max,
                             "non_manifold_edges": ms.non_manifold_edges, "boundary_edges": ms.boundary_edges,
                             "degenerate_triangles": ms.degenerate_triangles, "units": "mm", "derived": "tessellation"}})
        emit({"type": "contains", "from": aid, "to": mid})
        emit({"type": "has_mesh", "from": oid, "to": mid})


def scan_cad(path: Path, emit: Emitter, root: Path | None, geometry: bool) -> None:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    aid = emit.id("a")
    asset = {"type": "asset", "id": aid, "path": str(path), "format": "cad", "units": "mm", "generator": "apgl-cad",
             "size_bytes": path.stat().st_size, "properties": {"digest": digest}}
    try:
        m = cad_model.load(path, strict=False)
    except CadError as e:
        asset.update(status="error", properties={"digest": digest, "errors": [str(e)]})
        emit(asset)
        return
    try:
        values = m.values()
    except CadError:
        values = {}
    asset["properties"].update(exports=m.exports(), errors=m.errors, violations=m.violations(values) if values else [])
    if m.errors:
        asset["status"] = "error"
    emit(asset)

    # parameters
    pids: dict[str, str] = {}
    for n, p in m.params().items():
        pid = emit.id("p")
        pids[n] = pid
        emit({"type": "part", "id": pid, "asset": aid, "kind": "parameter", "key": f"param:{n}", "name": n,
              "value": values.get(n), "expr": p.expr, "min": p.min, "max": p.max,
              "properties": {k: v for k, v in (p.raw.items() if isinstance(p.raw, dict) else [])
                             if k not in ("value", "expr", "min", "max")}})
        emit({"type": "contains", "from": aid, "to": pid})
    for n, deps in m.param_deps().items():
        for d in sorted(deps):
            if d in pids:
                emit({"type": "uses_parameter", "from": pids[n], "to": pids[d]})

    # parts, materials and the feature tree
    oids: dict[str, str] = {}
    objs: dict[str, dict] = {}
    for name, part in m.parts().items():
        oid = emit.id("o")
        oids[name] = oid
        objs[name] = {"type": "part", "id": oid, "asset": aid, "kind": "object", "key": name, "name": name,
                      "obj_type": "cad_part", "properties": {"features": len(part.get("features") or [])}}
    pending_edges = []
    for name, part in m.parts().items():
        oid = oids[name]
        mat = part.get("material")
        if mat:
            mid = emit.id("m")
            emit({"type": "part", "id": mid, "asset": aid, "kind": "material", "key": f"material:{mat.get('name')}",
                  "name": mat.get("name"), "color": mat.get("color"), "properties": {}})
            emit({"type": "contains", "from": aid, "to": mid})
            pending_edges.append({"type": "uses_material", "from": oid, "to": mid})
        for i, f in enumerate(part.get("features") or []):
            fid = emit.id("f")
            spec = {k: v for k, v in f.items() if k not in ("id", "op", "mode")}
            emit({"type": "part", "id": fid, "asset": aid, "kind": "feature", "key": f"{name}#{f.get('id')}",
                  "name": f.get("id"), "op": f.get("op"), "position": i,
                  "mode": f.get("mode") or {"subtract": "subtract", "intersect": "intersect"}.get(f.get("op"), "add"),
                  "properties": {"spec": spec, "opaque": f.get("op") == "script"}})
            emit({"type": "contains", "from": aid, "to": fid})
            pending_edges.append({"type": "has_feature", "from": oid, "to": fid, "properties": {"position": i}})
            try:
                ps, qs, fs = m.feature_refs(f)
            except CadError:
                continue
            for p in sorted(ps):
                if p in pids:
                    pending_edges.append({"type": "uses_parameter", "from": fid, "to": pids[p]})
            for q in sorted(qs):
                if q in oids:
                    pending_edges.append({"type": "depends_on", "from": fid, "to": oids[q],
                                          "properties": {"kind": "part"}})
            for x in sorted(fs):
                pending_edges.append({"type": "depends_on", "from": fid, "to": x, "properties": {"kind": "import"}})

    # geometry (the derived B-Rep and mesh)
    if geometry and not m.errors:
        from ..threed.cad_build import Evaluator
        ev = Evaluator(m, root)
        for name in m.part_order():
            r = ev.part(name)
            rec = objs[name]
            rec["properties"]["cache_key"] = r.key
            if r.error:
                rec["status"] = "error"
                rec["properties"]["error"] = r.error
                emit(rec)
                continue
            try:
                _geometry(emit, aid, oids[name], name, r.shape, rec)
            except Exception as e:  # stats/tessellation failure: keep the part
                rec["status"] = "error"
                rec["properties"]["error"] = f"{type(e).__name__}: {e}"
            emit(rec)
    else:
        for name, rec in objs.items():
            if not geometry:
                rec["properties"]["note"] = "geometry not built (build123d unavailable)"
            emit(rec)
    for name, oid in oids.items():
        emit({"type": "contains", "from": aid, "to": oid})
    for e in pending_edges:
        emit(e)
    for e in m.exports():
        if not str(e.get("path", "")).lower().endswith(".3mf"):
            emit({"type": "derived_from", "from": e["path"], "to": aid, "properties": {"source_digest": digest}})


def scan_brep(path: Path, emit: Emitter) -> None:
    from ..threed.cad_build import load_brep_file
    aid = emit.id("a")
    fmt = "step" if path.suffix.lower() in (".step", ".stp") else "brep"
    solids = load_brep_file(path)
    emit({"type": "asset", "id": aid, "path": str(path), "format": fmt, "units": "mm", "generator": None,
          "size_bytes": path.stat().st_size, "properties": {"solids": len(solids)}})
    for name, shape in solids:
        oid = emit.id("o")
        rec = {"type": "part", "id": oid, "asset": aid, "kind": "object", "key": name, "name": name,
               "obj_type": "solid", "properties": {}}
        _geometry(emit, aid, oid, name, shape, rec)
        emit(rec)
        emit({"type": "contains", "from": aid, "to": oid})


def main(argv=None) -> int:
    args = parse_args(argv)
    emit = Emitter(args.id_prefix)
    root = project_root(args.dir)
    from ..threed.cad_build import isolate
    isolate(root)
    try:
        import build123d  # noqa: F401
        geometry = True
    except ImportError:
        geometry = False
        print("cad: build123d is not installed (uv add --dev 'apgl[3d]'); CAD geometry is skipped", file=sys.stderr)
    for f in files(args, EXTS):
        low = f.name.lower()
        if low.endswith(".json") and not low.endswith(cad_model.SUFFIX):
            continue
        try:
            if low.endswith(cad_model.SUFFIX):
                scan_cad(f, emit, root, geometry)
            elif geometry:
                scan_brep(f, emit)
        except Exception as e:
            print(f"cad: {f}: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
