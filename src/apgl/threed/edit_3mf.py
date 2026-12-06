"""3MF edit operations (pure Python). Every op loads, mutates the XML in place
and saves through `ThreeMF.save`, which keeps every untouched zip entry
(thumbnails, slicer extensions, unknown parts) byte-for-byte.

Lengths given to these ops are millimetres; they are converted to the package's
`unit` before being written.
"""

from __future__ import annotations

import io
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from .threemf_io import (IDENTITY, Item, ThreeMF, add_mesh_object, format_transform, mesh_stats, new_model, q,
                         read_stl)


class EditError(ValueError):
    pass


# ------------------------------------------------------------------ lookups

def find_object(m: ThreeMF, name: str):
    root_objs = [o for (part, _), o in m.objects.items() if part == m.root_part]
    hits = [o for o in root_objs if m.display_name(o) == name or o.name == name or o.id == name]
    if not hits:
        names = sorted({m.display_name(o) for o in root_objs})
        raise EditError(f"no object {name!r} in {m.path.name}; objects: {', '.join(names)}")
    if len(hits) > 1:
        raise EditError(f"object name {name!r} is ambiguous in {m.path.name}; use its id ({', '.join(o.id for o in hits)})")
    return hits[0]


def items_for(m: ThreeMF, obj=None, index: int | None = None) -> list[tuple[int, Item]]:
    if index is not None:
        if not 0 <= index < len(m.items):
            raise EditError(f"build item index {index} out of range (0..{len(m.items) - 1})")
        return [(index, m.items[index])]
    out = [(i, it) for i, it in enumerate(m.items) if it.objectid == obj.id and (it.path in (None, m.root_part))]
    if not out:
        raise EditError(f"object {m.display_name(obj)!r} has no build item (add one with add-object/--build)")
    return out


# ---------------------------------------------------------------- settings

def _settings_tree(m: ThreeMF) -> ET.Element | None:
    raw = m.entries.get("Metadata/model_settings.config")
    return ET.fromstring(raw) if raw else None


def _store_settings(m: ThreeMF, root: ET.Element) -> None:
    buf = io.BytesIO()
    ET.ElementTree(root).write(buf, encoding="UTF-8", xml_declaration=True)
    m.entries["Metadata/model_settings.config"] = buf.getvalue()


def set_object_setting(m: ThreeMF, obj, key: str, value: str) -> bool:
    root = _settings_tree(m)
    if root is None:
        return False
    for o in root.findall("object"):
        if o.get("id") == obj.id:
            for md in o.findall("metadata"):
                if md.get("key") == key:
                    md.set("value", value)
                    break
            else:
                ET.SubElement(o, "metadata", {"key": key, "value": value})
            _store_settings(m, root)
            return True
    return False


# --------------------------------------------------------------------- ops

def op_set_metadata(m: ThreeMF, pairs: dict) -> str:
    model = m.trees[m.root_part].getroot()
    for k, v in pairs.items():
        el = next((e for e in model.findall(q("metadata")) if e.get("name") == k), None)
        if el is None:
            el = ET.Element(q("metadata"), {"name": k})
            model.insert(0, el)
        el.text = str(v)
        m.metadata[k] = str(v)
    return f"set metadata {', '.join(pairs)}"


def op_transform(m: ThreeMF, obj_name: str | None = None, item: int | None = None, translate=None, rotate_z=None,
                 scale=None, matrix: str | None = None, drop: bool = False, center=None) -> str:
    obj = find_object(m, obj_name) if obj_name else None
    k = 1.0 / m.scale_mm()
    msgs = []
    for i, it in items_for(m, obj, item):
        cur = it.transform
        if matrix:
            from .threemf_io import parse_transform
            cur = parse_transform(matrix)
        if scale is not None:
            sv = [float(scale)] * 3 if not isinstance(scale, (list, tuple)) else [float(x) for x in scale]
            S = np.diag([*sv, 1.0])
            c = cur[:3, 3].copy()
            cur = S @ cur
            cur[:3, 3] = c
        if rotate_z is not None:
            t = math.radians(float(rotate_z))
            R = IDENTITY.copy()
            R[:2, :2] = [[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]]
            c = cur[:3, 3].copy()
            cur = R @ cur
            cur[:3, 3] = c
        if translate is not None:
            cur = cur.copy()
            cur[:3, 3] += np.array([float(x) for x in translate]) * k
        target = m.resolve(it.objectid, it.path)
        if (drop or center is not None) and target is not None:
            wv, wt = m.world_mesh(target, cur)
            if len(wv):
                lo, hi = wv.min(axis=0), wv.max(axis=0)
                cur = cur.copy()
                if drop:
                    cur[2, 3] -= lo[2]
                if center is not None:
                    cx, cy = (float(center[0]) * k, float(center[1]) * k)
                    cur[0, 3] += cx - (lo[0] + hi[0]) / 2
                    cur[1, 3] += cy - (lo[1] + hi[1]) / 2
        it.transform = cur
        it.elem.set("transform", format_transform(cur))
        msgs.append(f"item {i} -> {format_transform(cur)}")
    return "; ".join(msgs)


def op_set_printable(m: ThreeMF, printable: bool, obj_name: str | None = None, item: int | None = None) -> str:
    obj = find_object(m, obj_name) if obj_name else None
    for i, it in items_for(m, obj, item):
        it.printable = printable
        it.elem.set("printable", "1" if printable else "0")
    return f"printable={printable}"


def op_set_material(m: ThreeMF, obj_name: str, name: str, color: str | None = None, extruder: str | None = None) -> str:
    obj = find_object(m, obj_name)
    res = m.trees[m.root_part].getroot().find(q("resources"))
    group = res.find(q("basematerials"))
    if group is None:
        ids = [int(e.get("id")) for e in res if e.get("id", "").isdigit()]
        group = ET.Element(q("basematerials"), {"id": str(max(ids, default=0) + 1)})
        res.insert(0, group)
    bases = group.findall(q("base"))
    idx = next((i for i, b in enumerate(bases) if b.get("name") == name), None)
    if idx is None:
        attrs = {"name": name}
        if color:
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", color):
                raise EditError("color must be #RRGGBB or #RRGGBBAA")
            attrs["displaycolor"] = color.upper() if len(color) == 9 else color.upper() + "FF"
        ET.SubElement(group, q("base"), attrs)
        idx = len(bases)
    elif color:
        bases[idx].set("displaycolor", color.upper() if len(color) == 9 else color.upper() + "FF")
    obj.elem.set("pid", group.get("id"))
    obj.elem.set("pindex", str(idx))
    extra = ""
    if extruder is not None:
        extra = " (extruder set)" if set_object_setting(m, obj, "extruder", str(extruder)) else " (no slicer settings to set extruder in)"
    return f"{m.display_name(obj)} -> material {name!r}{extra}"


def op_set_profile(m: ThreeMF, pairs: dict) -> str:
    key = "Metadata/project_settings.config"
    if key in m.entries or not any(n in m.entries for n in ("Metadata/Slic3r_PE.config", "Metadata/PrusaSlicer.config")):
        d = json.loads(m.entries[key]) if key in m.entries else {}
        for k, v in pairs.items():
            cur = d.get(k)
            if isinstance(cur, list) and not isinstance(v, list):
                d[k] = [str(v)] * max(1, len(cur))
            else:
                d[k] = v if isinstance(v, list) else str(v)
        m.entries[key] = json.dumps(d, indent=4).encode()
        return f"project settings: {', '.join(f'{k}={v}' for k, v in pairs.items())}"
    name = "Metadata/Slic3r_PE.config" if "Metadata/Slic3r_PE.config" in m.entries else "Metadata/PrusaSlicer.config"
    lines = m.entries[name].decode().splitlines()
    for k, v in pairs.items():
        pat = re.compile(rf"^;\s*{re.escape(k)}\s*=")
        for i, l in enumerate(lines):
            if pat.match(l):
                lines[i] = f"; {k} = {v}"
                break
        else:
            lines.append(f"; {k} = {v}")
    m.entries[name] = ("\n".join(lines) + "\n").encode()
    return f"{name}: {', '.join(pairs)}"


def partial_settings(settings: dict | None) -> dict:
    """Keys a package set deliberately (`set-profile`, an apgl export) — not a full slicer stamp, whose values
    belong to its old presets. These carry over as overrides when stock presets are stamped."""
    if not settings or "print_settings_id" in settings:
        return {}
    from .slice import IDENTITY as PRESET_IDENTITY
    return {k: v for k, v in settings.items() if k not in PRESET_IDENTITY}


def op_set_printer(m: ThreeMF, printer: str, process: str, filaments: list[str], root: Path | None = None,
                   colours: list[str] | None = None, bed_type: str | None = None, overrides: dict | None = None) -> str:
    """Stamps a complete Bambu `project_settings.config` built from the installed stock presets
    (see `bambu.export_project_settings`); deliberate `overrides` win over the preset values."""
    from . import bambu
    overrides = {**partial_settings(m.profiles.get("project")), **(overrides or {})}
    settings, changed = bambu.project_settings(printer, process, filaments, root, colours, bed_type, overrides)
    m.entries["Metadata/project_settings.config"] = json.dumps(settings, indent=4).encode()
    m.profiles["project"] = settings
    return (f"stamped {len(settings)} settings: printer {printer!r}, process {process!r}, "
            f"filament(s) {', '.join(map(repr, settings.get('filament_settings_id') or filaments))}"
            + (f"; overrides {', '.join(changed)}" if changed else ""))


def op_add_object(m: ThreeMF, name: str, stl: str | None = None, from_3mf: str | None = None,
                  from_object: str | None = None, translate=None, build: bool = True) -> str:
    if stl:
        v, t = read_stl(stl)
    elif from_3mf:
        src = ThreeMF.load(from_3mf)
        so = find_object(src, from_object) if from_object else next(
            o for (part, _), o in src.objects.items() if part == src.root_part)
        v, t = src.world_mesh(so)
        v = v * src.scale_mm()
    else:
        raise EditError("add-object needs --stl or --from")
    v = v / m.scale_mm()
    tf = None
    if translate is not None:
        tf = IDENTITY.copy()
        tf[:3, 3] = np.array([float(x) for x in translate]) / m.scale_mm()
    oid = add_mesh_object(m, name, v, t, transform=tf, build=build)
    st = mesh_stats(v * m.scale_mm(), t)
    return f"added object {name!r} id={oid}: {st.triangles} triangles, dims {st.dims} mm, manifold={st.manifold}"


def op_remove_object(m: ThreeMF, name: str) -> str:
    obj = find_object(m, name)
    model = m.trees[m.root_part].getroot()
    res = model.find(q("resources"))
    for o in list(res):
        if o.get("id") == obj.id and o.tag == q("object"):
            res.remove(o)
    users = [o for o in res.findall(q("object")) for c in o.iter(q("component")) if c.get("objectid") == obj.id]
    if users:
        raise EditError(f"object {name!r} is a component of other objects; remove those first")
    build = model.find(q("build"))
    for it in list(build):
        if it.get("objectid") == obj.id:
            build.remove(it)
    m.items = [it for it in m.items if it.objectid != obj.id]
    del m.objects[obj.key]
    root = _settings_tree(m)
    if root is not None:
        for o in root.findall("object"):
            if o.get("id") == obj.id:
                root.remove(o)
        _store_settings(m, root)
    return f"removed {name!r}"


def op_rename(m: ThreeMF, name: str, new: str) -> str:
    obj = find_object(m, name)
    obj.elem.set("name", new)
    obj.name = new
    set_object_setting(m, obj, "name", new)
    m.object_settings.setdefault(obj.id, {})["name"] = new
    return f"renamed {name!r} -> {new!r}"


def op_merge(out: str, inputs: list[str], unit: str = "millimeter") -> str:
    dst = new_model(out, unit=unit, metadata={"apgl:merged_from": ",".join(Path(i).name for i in inputs)})
    n = 0
    for p in inputs:
        src = ThreeMF.load(p)
        for it, o in src.item_objects():
            if o is None:
                continue
            v, t = src.world_mesh(o, it.transform)
            add_mesh_object(dst, src.display_name(o), v * src.scale_mm() / dst.scale_mm(), t)
            n += 1
    dst.save()
    return f"merged {n} build items from {len(inputs)} packages into {out}"


def set_object_metadata(m: ThreeMF, oid: str, key: str, value: str) -> None:
    """3MF core object metadata (`<metadatagroup>` is the object's first child)."""
    o = m.objects[(m.root_part, oid)]
    grp = o.elem.find(q("metadatagroup"))
    if grp is None:
        grp = ET.Element(q("metadatagroup"))
        o.elem.insert(0, grp)
    el = next((e for e in grp.findall(q("metadata")) if e.get("name") == key), None)
    if el is None:
        el = ET.SubElement(grp, q("metadata"), {"name": key})
    el.text = value
    o.metadata[key] = value


SOURCE_KEYS = ("apgl:source", "apg3d:source")  # legacy pre-rename exports


def sources_of(m: ThreeMF) -> list[str]:
    """The source assets a package was exported from (a set, comma-separated)."""
    out: list[str] = []
    for k in SOURCE_KEYS:
        for s in (m.metadata.get(k) or "").split(","):
            if s.strip() and s.strip() not in out:
                out.append(s.strip())
    return out


def from_mesh_dump(out: str, dump: dict, source_rel: str | None, base: str | None = None,
                   source_digest: str | None = None, prune_source: bool = False) -> str:
    """Builds/updates a 3MF from a mesh dump (mm, world space): export_mesh.py
    output for Blender, `cad_build.mesh_dump` for CAD. With `base`, objects are
    replaced in (or added to) that existing package so its slicer settings,
    plates, thumbnails and other-source objects are kept. Every object records
    its source object (`apgl:source` object metadata = `<asset>::<object>`), the
    package the union of its source assets, so the graph links both levels."""
    kept_material: dict[str, tuple[str, str]] = {}
    if base and Path(base).exists():
        m = ThreeMF.load(base)
        m.path = Path(out)
        names = {m.display_name(o): o for (part, _), o in m.objects.items() if part == m.root_part}
        for ob in dump["objects"]:
            if ob["name"] in names:
                el = names[ob["name"]].elem
                if el.get("pid") is not None:  # a material assigned in the package survives the replacement
                    kept_material[ob["name"]] = (el.get("pid"), el.get("pindex") or "0")
                op_remove_object(m, ob["name"])
        if prune_source and source_rel:  # re-export into itself: drop this source's objects it no longer exports
            keep = {ob["name"] for ob in dump["objects"]}
            stale = [m.display_name(o) for (part, _), o in m.objects.items() if part == m.root_part
                     and m.display_name(o) not in keep
                     and any((o.metadata.get(k) or "").startswith(f"{source_rel}::") for k in SOURCE_KEYS)]
            for n in stale:
                op_remove_object(m, n)
    else:
        m = new_model(out)
    for ob in dump["objects"]:
        v = np.array(ob["vertices"], dtype=float).reshape(-1, 3)
        t = np.array(ob["triangles"], dtype=np.int64).reshape(-1, 3)
        tf = None
        if ob.get("transform") is not None:  # build-item placement (mm), keeps the mesh in model coordinates
            tf = np.array(ob["transform"], dtype=float).reshape(4, 4)
            tf[:3, 3] /= m.scale_mm()
        oid = add_mesh_object(m, ob["name"], v / m.scale_mm(), t, transform=tf)
        src_obj = ob.get("source") or (f"{source_rel}::{ob['name']}" if source_rel else None)
        if src_obj:
            set_object_metadata(m, oid, "apgl:source", src_obj)
        if ob.get("material"):
            op_set_material(m, ob["name"], ob["material"]["name"], ob["material"]["color"])
        elif ob["name"] in kept_material:
            el = m.objects[(m.root_part, oid)].elem
            el.set("pid", kept_material[ob["name"]][0])
            el.set("pindex", kept_material[ob["name"]][1])
    if source_rel:
        srcs = sources_of(m)
        if source_rel not in srcs:
            srcs.append(source_rel)
        meta = {"apgl:source": ",".join(srcs)}
        if source_digest:
            try:
                digests = json.loads(m.metadata.get("apgl:source_digests") or "{}")
            except ValueError:
                digests = {}
            digests[source_rel] = source_digest
            meta["apgl:source_digests"] = json.dumps(digests, sort_keys=True, separators=(",", ":"))
        op_set_metadata(m, meta)
    m.save(out)
    return f"wrote {len(dump['objects'])} objects to {out}" + (f" (source {source_rel})" if source_rel else "")


def op_bambu_layout(out: str, src: str, objects: list[str] | None = None, rename: dict | None = None,
                    axis: int = 0, gap: float = 6.0, extruders: dict | None = None, title: str | None = None,
                    printer: str | None = None, process: str | None = None, filaments: list[str] | None = None,
                    colours: list[str] | None = None, bed_type: str | None = None, overrides: dict | None = None,
                    root: Path | None = None) -> str:
    """Writes a ready-to-print Bambu Studio project at `out` from the build objects of `src` (indexed meshes,
    placed, in mm; never through STL). Settings: stamped from stock presets when given (the source's own
    deliberate keys, then `overrides`, win), else the source's full Bambu settings. `apgl:source` object and
    package metadata are kept so the graph's DerivedFrom links survive."""
    from . import bambu
    m = ThreeMF.load(src)
    s = m.scale_mm()
    rename, extruders = rename or {}, extruders or {}
    found: dict[str, dict] = {}
    for it, o in m.item_objects():
        if o is None:
            continue
        name = m.display_name(o)
        if objects and name not in objects:
            continue
        if name in found:
            raise EditError(f"object name {name!r} is placed twice in {src}; lay out unique objects")
        v, t = m.world_mesh(o, it.transform)
        meta = {k: o.metadata[k] for k in SOURCE_KEYS if o.metadata.get(k)}
        found[name] = {"name": rename.get(name, name), "vertices": v * s, "triangles": t,
                       "extruder": int(extruders.get(name, extruders.get(rename.get(name, name), 1))), "metadata": meta}
    missing = [n for n in (objects or []) if n not in found]
    if missing:
        raise EditError(f"no placed object(s) {', '.join(map(repr, missing))} in {src}; objects: "
                        f"{', '.join(sorted(m.display_name(o) for _, o in m.item_objects() if o))}")
    order = objects or list(found)
    meshes = [found[n] for n in order]
    if printer or process or filaments:
        over = {**partial_settings(m.profiles.get("project")), **(overrides or {})}
        settings, _ = bambu.project_settings(printer, process, filaments or [], root, colours, bed_type, over)
    else:
        settings = m.profiles.get("project")
        if not settings or "print_settings_id" not in settings:
            raise EditError(f"{src} has no full Bambu settings: pass --printer/--process/--filament to stamp stock presets")
        settings, _ = bambu.stamp(settings, len(settings.get("filament_settings_id") or [1]), colours, bed_type, overrides)
    n_fil = len(settings.get("filament_settings_id") or [1])
    bad = {mm["name"]: mm["extruder"] for mm in meshes if not 1 <= mm["extruder"] <= n_fil}
    if bad:
        raise EditError(f"extruder out of range 1..{n_fil}: {bad}")
    pkg = {k: m.metadata[k] for k in ("apgl:source", "apgl:source_digests") if m.metadata.get(k)}
    entries = bambu.layout_project(meshes, settings, axis=axis, gap=gap, title=title, package_metadata=pkg)
    bambu.write_zip(Path(out), entries)
    return (f"wrote {out}: {len(meshes)} object(s) ({', '.join(mm['name'] for mm in meshes)}) on plate 1 along "
            f"{'XY'[axis]} with {gap:g} mm gaps; {len(settings)} settings, {n_fil} filament(s)")
