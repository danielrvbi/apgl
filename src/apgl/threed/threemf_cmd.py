"""`apgl 3mf <op> ...` — inspect and edit .3mf packages."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import edit_3mf as E
from .threemf_io import ThreeMF, format_transform, mesh_stats, new_model


def _xyz(s: str | None):
    if s is None:
        return None
    v = [float(x) for x in s.replace(" ", "").split(",")]
    if len(v) not in (2, 3):
        raise ValueError("expected x,y[,z]")
    return v + [0.0] * (3 - len(v))


def _pairs(items: list[str]) -> dict:
    out = {}
    for kv in items:
        if "=" not in kv:
            raise ValueError(f"expected key=value, got {kv!r}")
        k, v = kv.split("=", 1)
        try:
            v = json.loads(v) if v.startswith("[") else v
        except json.JSONDecodeError:
            pass
        out[k] = v
    return out


def inspect(path: Path) -> dict:
    m = ThreeMF.load(path)
    s = m.scale_mm()
    objs = []
    for (part, _), o in m.objects.items():
        if part != m.root_part:
            continue
        v, t = m.world_mesh(o)
        st = mesh_stats(v * s, t)
        mat = m.material_of(o)
        objs.append({"id": o.id, "name": m.display_name(o), "type": o.type, "triangles": st.triangles,
                     "dims_mm": st.dims, "volume_mm3": st.volume, "manifold": st.manifold,
                     "material": mat.name if mat else None, "components": len(o.components)})
    items = [{"index": i, "object": m.display_name(o) if o else it.objectid, "printable": it.printable,
              "transform": format_transform(it.transform)} for i, (it, o) in enumerate(m.item_objects())]
    return {"file": str(path), "unit": m.unit, "producer": m.producer, "metadata": m.metadata, "objects": objs,
            "build": items, "plates": [{"number": p.number, "name": p.name, "objects": p.objects} for p in m.plates],
            "profile_keys": {k: len(v) for k, v in m.profiles.items()}}


def _preset_args(x) -> None:
    x.add_argument("--printer", help="printer preset, e.g. 'Bambu Lab A1 0.4 nozzle'")
    x.add_argument("--process", help="process preset, e.g. '0.16mm High Quality @BBL A1'")
    x.add_argument("--filament", help="filament preset(s), comma-separated, one per slot")
    x.add_argument("--color", help="filament colour(s) #RRGGBB, comma-separated, one per slot")
    x.add_argument("--bed-type", help="e.g. 'Textured PEI Plate' (default: the preset's)")


def _stamp(m, a, root: Path, pairs: list[str] | None = None) -> str:
    from .bambu import split_list
    return E.op_set_printer(m, a.printer, a.process, split_list(a.filament), root, split_list(a.color) or None,
                            a.bed_type, _pairs(pairs or []))


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apgl 3mf")
    sub = p.add_subparsers(dest="op", required=True)
    x = sub.add_parser("inspect"); x.add_argument("file")
    x = sub.add_parser("new"); x.add_argument("file"); x.add_argument("--unit", default="millimeter"); _preset_args(x)
    x = sub.add_parser("set-printer"); x.add_argument("file"); _preset_args(x); x.add_argument("pairs", nargs="*")
    x = sub.add_parser("set-metadata"); x.add_argument("file"); x.add_argument("pairs", nargs="+")
    x = sub.add_parser("set-profile"); x.add_argument("file"); x.add_argument("pairs", nargs="+")
    x = sub.add_parser("transform"); x.add_argument("file"); x.add_argument("--object"); x.add_argument("--item", type=int)
    x.add_argument("--translate"); x.add_argument("--rotate-z", type=float); x.add_argument("--scale")
    x.add_argument("--set", dest="matrix"); x.add_argument("--drop", action="store_true"); x.add_argument("--center")
    x = sub.add_parser("set-printable"); x.add_argument("file"); x.add_argument("value", choices=["0", "1"])
    x.add_argument("--object"); x.add_argument("--item", type=int)
    x = sub.add_parser("set-material"); x.add_argument("file"); x.add_argument("--object", required=True)
    x.add_argument("--name", required=True); x.add_argument("--color"); x.add_argument("--extruder")
    x = sub.add_parser("add-object"); x.add_argument("file"); x.add_argument("--name", required=True)
    x.add_argument("--stl"); x.add_argument("--from", dest="from_3mf"); x.add_argument("--from-object")
    x.add_argument("--translate"); x.add_argument("--no-build", action="store_true")
    x = sub.add_parser("remove-object"); x.add_argument("file"); x.add_argument("--object", required=True)
    x = sub.add_parser("rename"); x.add_argument("file"); x.add_argument("--object", required=True); x.add_argument("--to", required=True)
    x = sub.add_parser("bambu-layout"); x.add_argument("file"); x.add_argument("--from", dest="src", required=True)
    x.add_argument("--objects", help="comma-separated, in layout order (default: every placed object)")
    x.add_argument("--rename", action="append", default=[], help="Source=New name (repeatable)")
    x.add_argument("--extruder", action="append", default=[], help="Object=N filament slot (repeatable)")
    x.add_argument("--axis", choices=["x", "y"], default="x"); x.add_argument("--gap", type=float, default=6.0)
    x.add_argument("--title"); _preset_args(x); x.add_argument("pairs", nargs="*")
    x = sub.add_parser("merge"); x.add_argument("out"); x.add_argument("inputs", nargs="+")
    a = p.parse_args(argv)

    if a.op == "inspect":
        print(json.dumps(inspect(Path(a.file)), indent=2))
        return 0
    if a.op == "new":
        if Path(a.file).exists():
            raise FileExistsError(f"{a.file} exists")
        m = new_model(a.file, unit=a.unit)
        msg = ""
        if a.printer or a.process or a.filament:
            try:
                msg = "; " + _stamp(m, a, root)
            except Exception:
                Path(a.file).unlink(missing_ok=True)
                raise
            m.save()
        print(f"created {a.file}{msg}")
        return 0
    if a.op == "bambu-layout":
        from .bambu import split_list
        print(E.op_bambu_layout(a.file, a.src, split_list(a.objects) or None, _pairs(a.rename),
                                0 if a.axis == "x" else 1, a.gap, _pairs(a.extruder), a.title, a.printer, a.process,
                                split_list(a.filament), split_list(a.color) or None, a.bed_type, _pairs(a.pairs), root))
        return 0
    if a.op == "merge":
        print(E.op_merge(a.out, a.inputs))
        return 0
    m = ThreeMF.load(a.file)
    if a.op == "set-metadata":
        msg = E.op_set_metadata(m, _pairs(a.pairs))
    elif a.op == "set-printer":
        msg = _stamp(m, a, root, a.pairs)
    elif a.op == "set-profile":
        msg = E.op_set_profile(m, _pairs(a.pairs))
    elif a.op == "transform":
        sc = None
        if a.scale:
            sv = [float(v) for v in a.scale.split(",")]
            sc = sv[0] if len(sv) == 1 else sv
        msg = E.op_transform(m, a.object, a.item, translate=_xyz(a.translate), rotate_z=a.rotate_z, scale=sc,
                             matrix=a.matrix, drop=a.drop, center=_xyz(a.center))
    elif a.op == "set-printable":
        msg = E.op_set_printable(m, a.value == "1", a.object, a.item)
    elif a.op == "set-material":
        msg = E.op_set_material(m, a.object, a.name, a.color, a.extruder)
    elif a.op == "add-object":
        msg = E.op_add_object(m, a.name, stl=a.stl, from_3mf=a.from_3mf, from_object=a.from_object,
                              translate=_xyz(a.translate), build=not a.no_build)
    elif a.op == "remove-object":
        msg = E.op_remove_object(m, a.object)
    elif a.op == "rename":
        msg = E.op_rename(m, a.object, a.to)
    else:
        return 2
    m.save()
    print(f"{a.file}: {msg}")
    return 0
