"""Printability checks (`apgl mesh check`).

Works from the file itself (fresh, not the possibly-stale graph): .3mf via the
pure-Python reader, .blend via Blender's evaluated-mesh dump. Per object:
manifold / watertight / degenerate triangles / volume, overhang area (faces
steeper than the threshold that are not resting on the bed), on-bed (3MF build
items: lowest point at z=0) and fits-build-volume (from the slicer profile's
printable_area/printable_height, a known printer model, or --bed).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .threemf_io import ThreeMF, mesh_stats

PRINTERS = {  # printer model substring -> build volume mm
    "A1 mini": (180, 180, 180), "Bambu Lab A1": (256, 256, 256), "X1": (256, 256, 256), "P1": (256, 256, 256),
    "H2D": (325, 320, 325), "MK4": (250, 210, 220), "MK3": (250, 210, 210), "MINI": (180, 180, 180),
    "XL": (360, 360, 360), "Ender-3": (220, 220, 250), "Voron 2.4 350": (350, 350, 340),
}


@dataclass
class ObjectReport:
    name: str
    triangles: int
    dims_mm: list
    volume_mm3: float
    manifold: bool
    watertight: bool
    boundary_edges: int
    non_manifold_edges: int
    degenerate_triangles: int
    overhang_area_mm2: float
    overhang_pct: float
    min_z_mm: float | None = None
    on_bed: bool | None = None
    fits: bool | None = None
    issues: list = field(default_factory=list)
    brep: dict | None = None  # B-Rep stats for CAD/STEP solids


def overhang(verts: np.ndarray, tris: np.ndarray, angle_deg: float, bed_z: float, tol=0.05) -> tuple[float, float]:
    if len(tris) == 0:
        return 0.0, 0.0
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    n = np.cross(b - a, c - a)
    area2 = np.linalg.norm(n, axis=1)
    area = area2 / 2
    nz = np.divide(n[:, 2], area2, out=np.zeros_like(area2), where=area2 > 0)
    face_minz = np.minimum(np.minimum(a[:, 2], b[:, 2]), c[:, 2])
    face_maxz = np.maximum(np.maximum(a[:, 2], b[:, 2]), c[:, 2])
    on_bed = (face_maxz - bed_z) < tol
    down = nz < -np.cos(np.radians(angle_deg))
    ov = float(area[down & ~on_bed].sum())
    total = float(area.sum()) or 1.0
    return round(ov, 3), round(100 * ov / total, 2)


def build_volume(profile: dict | None, bed: tuple | None) -> tuple | None:
    if bed:
        return tuple(float(x) for x in bed)
    if not profile:
        return None
    area = profile.get("printable_area")
    h = profile.get("printable_height")
    if isinstance(area, list) and area and h:
        pts = [tuple(float(v) for v in p.split("x")) for p in area]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (max(xs) - min(xs), max(ys) - min(ys), float(h))
    if profile.get("bed_shape") and profile.get("max_print_height"):
        pts = [tuple(float(v) for v in p.split("x")) for p in profile["bed_shape"].split(",")]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (max(xs) - min(xs), max(ys) - min(ys), float(profile["max_print_height"]))
    model = str(profile.get("printer_model") or profile.get("printer_settings_id") or profile.get("printer_model_id") or "")
    for key, vol in PRINTERS.items():
        if key.lower() in model.lower():
            return vol
    return None


def _report(name, v, t, angle, vol, bed_items: bool) -> ObjectReport:
    st = mesh_stats(v, t)
    minz = float(v[:, 2].min()) if len(v) else None
    ov, pct = overhang(v, t, angle, minz if minz is not None else 0.0)
    r = ObjectReport(name, st.triangles, st.dims, st.volume, st.manifold, st.watertight, st.boundary_edges,
                     st.non_manifold_edges, st.degenerate_triangles, ov, pct)
    if bed_items and minz is not None:
        r.min_z_mm = round(minz, 4)
        r.on_bed = abs(minz) < 0.01
        if not r.on_bed:
            r.issues.append(f"not on the bed (lowest point z={minz:.3f} mm; use `3mf transform --drop`)")
    if vol and len(v):
        r.fits = all(d <= b + 1e-6 for d, b in zip(st.dims, vol))
        if not r.fits:
            r.issues.append(f"exceeds build volume {vol} mm (dims {st.dims})")
    if not st.manifold:
        r.issues.append(f"not manifold ({st.boundary_edges} boundary / {st.non_manifold_edges} non-manifold edges)")
    elif not st.watertight:
        r.issues.append("inconsistent face orientation (recalculate normals)")
    if st.degenerate_triangles:
        r.issues.append(f"{st.degenerate_triangles} degenerate triangles")
    if st.manifold and st.volume <= 0:
        r.issues.append("zero volume")
    if pct > 30:
        r.issues.append(f"{pct}% of the surface overhangs beyond {angle}° (supports or reorientation needed)")
    return r


def check_3mf(path: Path, objects: list[str] | None, angle: float, bed: tuple | None) -> dict:
    m = ThreeMF.load(path)
    s = m.scale_mm()
    vol = build_volume(m.profiles.get("project"), bed)
    reports = []
    for i, (it, o) in enumerate(m.item_objects()):
        if o is None:
            continue
        name = m.display_name(o)
        if objects and name not in objects:
            continue
        v, t = m.world_mesh(o, it.transform)
        r = _report(name, v * s, t, angle, vol, bed_items=True)
        if not it.printable:
            r.issues.append("build item is marked non-printable")
        reports.append(r)
    return {"asset": str(path), "build_volume_mm": vol, "objects": [asdict(r) for r in reports]}


def check_blend(path: Path, objects: list[str] | None, angle: float, bed: tuple | None, root: Path | None) -> dict:
    from .blend_ops import dump_meshes
    dump = dump_meshes(path, objects or [], root)
    reports = []
    for ob in dump["objects"]:
        v = np.array(ob["vertices"], dtype=float).reshape(-1, 3)
        t = np.array(ob["triangles"], dtype=np.int64).reshape(-1, 3)
        reports.append(_report(ob["name"], v, t, angle, build_volume(None, bed), bed_items=False))
    return {"asset": str(path), "build_volume_mm": bed, "objects": [asdict(r) for r in reports]}


def _brep_issues(r: ObjectReport, st: dict, expect: dict | None) -> None:
    r.brep = {k: st[k] for k in ("solids", "faces", "edges", "volume", "area", "valid", "closed")}
    if not st["valid"]:
        r.issues.append("B-Rep is not valid (BRepCheck failed: self-intersection or broken topology)")
    if not st["closed"]:
        r.issues.append("B-Rep has open shells (not a closed solid)")
    want = (expect or {}).get("solids", 1)
    if st["solids"] != want:
        r.issues.append(f"{st['solids']} solids (expected {want}; disjoint bodies or a failed boolean)")
    if st["volume"] <= 0:
        r.issues.append("B-Rep volume is zero")
    lim = (expect or {}).get("max_dims")
    if lim and any(d > float(m) + 1e-6 for d, m in zip(st["dims"], lim)):
        r.issues.append(f"dims {st['dims']} mm exceed expected max_dims {lim}")
    lo = (expect or {}).get("min_dims")
    if lo and any(d < float(m) - 1e-6 for d, m in zip(st["dims"], lo)):
        r.issues.append(f"dims {st['dims']} mm are below expected min_dims {lo}")


def _solid_report(name, shape, angle, vol, expect) -> ObjectReport:
    from .cad_build import brep_stats, tessellate
    v, t = tessellate(shape)
    r = _report(name, v, t, angle, vol, bed_items=False)
    _brep_issues(r, brep_stats(shape), expect)
    return r


def check_cad(path: Path, objects: list[str] | None, angle: float, bed: tuple | None, root: Path | None) -> dict:
    """Builds the parametric model (cache-aware) and checks every part as a B-Rep
    (validity, closed shells, solid count, volume, declared dims) and as the
    tessellated mesh it exports (manifold, watertight, overhang, bed fit)."""
    from . import cad_model
    from .cad_build import Evaluator
    m = cad_model.load(path, strict=False)
    out = {"asset": str(path), "build_volume_mm": bed, "objects": [], "issues": list(m.errors)}
    if m.errors:
        return out
    ev = Evaluator(m, root)
    out["issues"] += m.violations(ev.values)
    vol = build_volume(None, bed)
    for name in m.part_order():
        if objects and name not in objects:
            continue
        res = ev.part(name)
        expect = m.parts()[name].get("expect")
        if res.shape is None:
            r = ObjectReport(name, 0, [0, 0, 0], 0.0, False, False, 0, 0, 0, 0.0, 0.0)
            r.issues.append(f"build failed: {res.error}")
        else:
            r = _solid_report(name, res.shape, angle, vol, expect)
        out["objects"].append(asdict(r))
    return out


def check_brep_file(path: Path, objects: list[str] | None, angle: float, bed: tuple | None) -> dict:
    from .cad_build import load_brep_file
    vol = build_volume(None, bed)
    reps = [asdict(_solid_report(n, s, angle, vol, None)) for n, s in load_brep_file(path)
            if not objects or n in objects]
    return {"asset": str(path), "build_volume_mm": bed, "objects": reps}


def meshes_of(path: Path, objects: list[str] | None = None, root: Path | None = None) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """(name, vertices mm world space, triangles) per object of a .3mf (placed build items), .blend
    (evaluated), .cad.json (each part's tessellated B-Rep) or .step/.brep (each solid)."""
    low = path.name.lower()
    out = []
    if low.endswith(".3mf"):
        m = ThreeMF.load(path)
        s = m.scale_mm()
        for it, o in m.item_objects():
            if o is None or (objects and m.display_name(o) not in objects):
                continue
            v, t = m.world_mesh(o, it.transform)
            out.append((m.display_name(o), v * s, t))
    elif low.endswith(".blend"):
        from .blend_ops import dump_meshes
        for ob in dump_meshes(path, objects or [], root)["objects"]:
            out.append((ob["name"], np.array(ob["vertices"], dtype=float).reshape(-1, 3),
                        np.array(ob["triangles"], dtype=np.int64).reshape(-1, 3)))
    elif low.endswith(".cad.json"):
        from . import cad_model
        from .cad_build import Evaluator, tessellate
        m = cad_model.load(path, strict=False)
        if m.errors:
            raise ValueError("; ".join(m.errors))
        ev = Evaluator(m, root)
        for name in m.part_order():
            if objects and name not in objects:
                continue
            res = ev.part(name)
            if res.shape is None:
                raise ValueError(f"part {name} failed: {res.error}")
            out.append((name, *tessellate(res.shape)))
    elif low.endswith((".step", ".stp", ".brep")):
        from .cad_build import load_brep_file, tessellate
        out = [(n, *tessellate(s)) for n, s in load_brep_file(path) if not objects or n in objects]
    else:
        raise ValueError("supported: .3mf, .blend, .cad.json, .step/.stp, .brep")
    return out


def check(path: Path, objects: list[str] | None = None, angle: float = 45.0, bed: tuple | None = None,
          root: Path | None = None) -> dict:
    low = path.name.lower()
    if low.endswith(".3mf"):
        out = check_3mf(path, objects, angle, bed)
    elif low.endswith(".blend"):
        out = check_blend(path, objects, angle, bed, root)
    elif low.endswith(".cad.json"):
        out = check_cad(path, objects, angle, bed, root)
    elif low.endswith((".step", ".stp", ".brep")):
        out = check_brep_file(path, objects, angle, bed)
    else:
        raise ValueError("mesh check supports .3mf, .blend, .cad.json, .step/.stp and .brep")
    out["ok"] = all(not o["issues"] for o in out["objects"]) and bool(out["objects"]) and not out.get("issues")
    if not out["objects"]:
        out["issues"] = (out.get("issues") or []) + ["no printable objects found"]
    return out


def render(rep: dict) -> str:
    lines = [f"{rep['asset']}: {'OK' if rep['ok'] else 'ISSUES'} (build volume {rep.get('build_volume_mm') or 'unknown'})"]
    for o in rep["objects"]:
        status = "ok" if not o["issues"] else "; ".join(o["issues"])
        brep = (f", B-Rep {o['brep']['solids']} solid(s) valid={o['brep']['valid']} closed={o['brep']['closed']}"
                if o.get("brep") else "")
        lines.append(f"  {o['name']}: {o['triangles']} tris, {o['dims_mm']} mm, {o['volume_mm3']} mm3, "
                     f"overhang {o['overhang_pct']}%{brep} -> {status}")
    for i in rep.get("issues", []):
        lines.append(f"  {i}")
    return "\n".join(lines)
