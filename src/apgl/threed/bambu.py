"""Bambu Studio project settings from the installed stock presets.

A complete Bambu `project_settings.config` has 600+ keys, many of them per-filament or
per-extruder-variant arrays whose shape only the slicer knows. Rather than re-derive that, the
slicer CLI itself is asked: the printer/process/filament presets are flattened (the CLI does not
resolve a system preset's `inherits` chain, see `slice.flatten`), loaded onto a generated bare
cube (a reused package would carry its old filament slots over) and exported with `--export-3mf`;
its `project_settings.config` is the stamp. Results are cached under `apg/.trans/bambu/`.

The CLI does not size a few identity arrays to the filament count (`filament_colour`,
`filament_map`, …); `stamp` pads those, sets colours, bed type and deliberate overrides, and
refuses `flush_multiplier` 0 (Bambu Studio warns "Partial purging volume set to 0").
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

from .. import paths
from .slice import SliceError, _short, flatten, preset_file, profiles_dir, slicer_exe

# identity arrays the CLI leaves at one entry however many filaments are loaded, sized per filament the way the
# app saves them. (`filament_nozzle_map` / `filament_volume_map` look alike but are per nozzle: padding them makes
# the CLI's G-code export fail without a message.)
PAD_PER_FILAMENT = ("default_filament_colour", "filament_colour", "filament_colour_type", "filament_is_mixed",
                    "filament_map", "filament_map_2", "filament_mixed_components", "filament_mixed_gradient",
                    "filament_mixed_gradient_curve", "filament_mixed_gradient_per_part", "filament_mixed_gradient_range",
                    "filament_mixed_sublayer_ratios", "filament_multi_colour", "filament_retract_length_toolchange",
                    "filament_retract_restart_extra_toolchange")
DEFAULT_COLOUR = "#00AE42"  # Bambu Studio's default filament colour


def locate(root: Path | None) -> tuple[str, Path]:
    exe = slicer_exe(root)
    if not exe:
        raise SliceError("unavailable: no Bambu Studio executable (set APGL_SLICER or `slicer` in apg/config.json)")
    pdir = profiles_dir(exe, root)
    if pdir is None:
        raise SliceError("unavailable: no slicer profile tree (set APGL_SLICER_PROFILES or `slicer_profiles`)")
    return exe, pdir


def split_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def filament_name(pdir: Path, name: str, short: str | None) -> str:
    """`Bambu PLA Basic` -> `Bambu PLA Basic @BBL A1` when only the printer-specific preset exists."""
    if preset_file(pdir, "filament", name).exists() or not short:
        return name
    alt = f"{name} @BBL {short}"
    return alt if preset_file(pdir, "filament", alt).exists() else name


def flat_presets(pdir: Path, printer: str, process: str, filaments: list[str]) -> dict:
    """{'machine': {...}, 'process': {...}, 'filaments': [{...}, ...], 'names': {...}} — flattened system presets."""
    if not filaments:
        raise SliceError("need at least one filament preset")
    machine = flatten(pdir, "machine", printer)
    short = _short(machine.get("printer_model") if isinstance(machine.get("printer_model"), str)
                   else (machine.get("printer_model") or [None])[0])
    names = [filament_name(pdir, f, short) for f in filaments]
    return {"machine": machine, "process": flatten(pdir, "process", process),
            "filaments": [flatten(pdir, "filament", n) for n in names],
            "names": {"printer": printer, "process": process, "filaments": names}}


def write_presets(presets: dict, out: Path) -> list[str]:
    """Writes the flattened presets as JSON files and returns the CLI's `--load-settings/--load-filaments` args."""
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    names = presets.get("names") or {}
    for k, label in (("machine", "printer"), ("process", "process")):
        d = dict(presets[k], **{"from": "system"})
        if names.get(label):
            d["name"] = names[label]
        files[k] = out / f"{k}.json"
        files[k].write_text(json.dumps(d))
    fils = []
    for i, d in enumerate(presets["filaments"], start=1):
        f = out / f"filament_{i}.json"
        d = dict(d, **{"from": "system"})
        if i <= len(names.get("filaments") or []):
            d["name"] = names["filaments"][i - 1]
        f.write_text(json.dumps(d))
        fils.append(str(f))
    return ["--load-settings", f"{files['machine']};{files['process']}", "--load-filaments", ";".join(fils)]


def _bare_cube(path: Path) -> None:
    v = [(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0), (0, 0, 10), (10, 0, 10), (10, 10, 10), (0, 10, 10)]
    t = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
         (3, 0, 4), (3, 4, 7)]
    ns = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
    mesh = ("<mesh><vertices>" + "".join(f'<vertex x="{a}" y="{b}" z="{c}"/>' for a, b, c in v) + "</vertices><triangles>"
            + "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in t) + "</triangles></mesh>")
    model = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="{ns}"><resources>'
             f'<object id="1" type="model" name="stamp">{mesh}</object></resources>'
             '<build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 128 128 0"/></build></model>')
    from .threemf_io import CONTENT_TYPES, ROOT_RELS
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("3D/3dmodel.model", model)


def _cache_key(exe: str, pdir: Path, names: dict) -> str:
    try:
        st = Path(exe).resolve().stat()
        exe_id = f"{Path(exe).resolve()}:{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        exe_id = exe
    raw = json.dumps({"exe": exe_id, "profiles": str(pdir), **names}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def export_project_settings(printer: str, process: str, filaments: list[str], root: Path | None,
                            timeout: int = 300) -> dict:
    """The full project_settings.config Bambu Studio writes for these stock presets (cached)."""
    exe, pdir = locate(root)
    presets = flat_presets(pdir, printer, process, filaments)
    cache = None
    if root is not None:
        cache = root / paths.TRANS / "bambu" / f"settings-{_cache_key(exe, pdir, presets['names'])}.json"
        if cache.exists():
            try:
                return json.loads(cache.read_text())
            except ValueError:
                pass
    with tempfile.TemporaryDirectory(prefix="apgl-stamp-") as td:
        tdp = Path(td)
        cube = tdp / "cube.3mf"
        _bare_cube(cube)
        cmd = [exe, "--export-3mf", "stamp.3mf", "--outputdir", str(tdp), *write_presets(presets, tdp / "presets"),
               str(cube)]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=tdp)
        except subprocess.TimeoutExpired as e:
            raise SliceError(f"slicer export timed out after {timeout}s") from e
        out = tdp / "stamp.3mf"
        if not out.exists():
            tail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-15:])
            raise SliceError(f"slicer settings export failed (exit {p.returncode}):\n{tail}")
        with zipfile.ZipFile(out) as z:
            settings = json.loads(z.read("Metadata/project_settings.config"))
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(settings))
    return settings


def _hex(c: str) -> str:
    c = c.strip()
    if not c.startswith("#"):
        c = "#" + c
    if len(c) not in (7, 9) or any(ch not in "0123456789abcdefABCDEF" for ch in c[1:]):
        raise SliceError(f"colour must be #RRGGBB, got {c!r}")
    return c[:7].upper()


def flush_matrix(cur: list | None, n: int) -> list[str]:
    """`flush_volumes_matrix` sized n x n (the CLI refuses another size: "Flush volumes matrix do not match to the
    correct size!"). The exported matrix is 4 x 4; its top-left block is kept, new cells take its largest
    off-diagonal purge (conservative; Bambu Studio recomputes from colours when the project is opened)."""
    import math
    cur = [str(x) for x in (cur or [])]
    k = math.isqrt(len(cur)) if cur and math.isqrt(len(cur)) ** 2 == len(cur) else 0
    off = [float(cur[i * k + j]) for i in range(k) for j in range(k) if i != j] if k else []
    fill = (str(int(max(off))) if max(off).is_integer() else str(max(off))) if off else "280"
    return [("0" if i == j else (cur[i * k + j] if i < k and j < k else fill)) for i in range(n) for j in range(n)]


def stamp(settings: dict, n_filaments: int, colours: list[str] | None = None, bed_type: str | None = None,
          overrides: dict | None = None) -> tuple[dict, list[str]]:
    """Pads per-filament identity arrays to `n_filaments`, sets colours/bed type and deliberate overrides
    (a scalar for a list key fills every entry). Returns (settings, overridden keys)."""
    s = json.loads(json.dumps(settings))
    for k in PAD_PER_FILAMENT:
        v = s.get(k)
        if isinstance(v, list) and v and len(v) < n_filaments:
            s[k] = v + [v[-1]] * (n_filaments - len(v))
    if "flush_volumes_matrix" in s:
        s["flush_volumes_matrix"] = flush_matrix(s.get("flush_volumes_matrix"), n_filaments)
    if colours:
        cs = [_hex(c) for c in colours]
        if len(cs) > n_filaments:
            raise SliceError(f"{len(cs)} colours for {n_filaments} filament(s)")
        cur = list(s.get("filament_colour") or [DEFAULT_COLOUR] * n_filaments)
        cur[:len(cs)] = cs
        s["filament_colour"] = cur
        if isinstance(s.get("filament_multi_colour"), list):
            s["filament_multi_colour"] = list(cur)
    changed = []
    if bed_type:
        s["curr_bed_type"] = bed_type
        changed.append("curr_bed_type")
    for k, v in (overrides or {}).items():
        cur = s.get(k)
        if isinstance(cur, list) and not isinstance(v, list):
            v = [str(v)] * max(1, len(cur))
        elif not isinstance(v, list):
            v = str(v)
        if k == "flush_multiplier" and any(float(x or 0) == 0 for x in (v if isinstance(v, list) else [v])):
            raise SliceError("flush_multiplier 0 makes Bambu Studio warn 'Partial purging volume set to 0'; "
                             "keep the preset's value")
        s[k] = v
        changed.append(k)
    return s, changed


def project_settings(printer: str, process: str, filaments: list[str], root: Path | None,
                     colours: list[str] | None = None, bed_type: str | None = None,
                     overrides: dict | None = None) -> tuple[dict, list[str]]:
    if not (printer and process and filaments):
        raise SliceError("need --printer, --process and --filament presets "
                         "(e.g. 'Bambu Lab A1 0.4 nozzle', '0.16mm High Quality @BBL A1', 'Bambu PLA Basic @BBL A1')")
    base = export_project_settings(printer, process, filaments, root)
    return stamp(base, len(filaments), colours, bed_type, overrides)


# ------------------------------------------------------------ project layout

BED_CENTRE = (128.0, 128.0)
_MODEL_NS = ('xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
             'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p"')
_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_MODEL_REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
    ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
    ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
    ' <Default Extension="png" ContentType="image/png"/>\n'
    ' <Default Extension="gcode" ContentType="text/x.gcode"/>\n</Types>\n')


def bed_centre(settings: dict | None) -> tuple[float, float]:
    """Centre of the stamped `printable_area` (["0x0", "256x0", ...]); the A1's 128,128 otherwise."""
    try:
        pts = [tuple(float(c) for c in p.split("x")) for p in (settings or {})["printable_area"]]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    except (KeyError, TypeError, ValueError, IndexError):
        return BED_CENTRE


def _f(x: float) -> str:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _uuid(n: int, tail: str) -> str:
    return f"{n:08x}-{tail}"


def layout_project(meshes: list[dict], settings: dict | None, *, axis: int = 0, gap: float = 6.0,
                   centre: tuple[float, float] | None = None, title: str | None = None,
                   package_metadata: dict | None = None, version: str | None = None) -> dict[str, bytes]:
    """Zip entries of a ready-to-open Bambu Studio project, Bambu's own structure: one mesh part per object
    in `3D/Objects/object_N.model`, a wrapper object with a `p:path` component in the root model, a build
    item placed on the bed, and `Metadata/model_settings.config` (name + extruder per object, plate 1
    instances, assemble items). `meshes`: [{name, vertices (mm, print orientation), triangles,
    extruder?, metadata?}]; objects are laid out in a row along `axis` (0 = X, 1 = Y), centred on the bed
    with `gap` mm between them, each dropped to z = 0."""
    import numpy as np
    from xml.sax.saxutils import escape, quoteattr

    if not meshes:
        raise SliceError("nothing to lay out")
    cx, cy = centre or bed_centre(settings)
    version = version or (settings or {}).get("version") or "02.09.00.00"
    vs = [np.asarray(m["vertices"], dtype=float).reshape(-1, 3) for m in meshes]
    sizes = [v.max(0) - v.min(0) for v in vs]
    total = sum(s[axis] for s in sizes) + gap * (len(meshes) - 1)
    cursor = (cx, cy)[axis] - total / 2
    entries: dict[str, str | bytes] = {}
    wrappers, items, cfg, inst, asm, rels = [], [], [], [], [], []
    for idx, (m, v, size) in enumerate(zip(meshes, vs, sizes), start=1):
        t = np.asarray(m["triangles"], dtype=np.int64).reshape(-1, 3)
        lo, hi = v.min(0), v.max(0)
        place = [cx, cy, (hi[2] - lo[2]) / 2]
        place[axis] = cursor + size[axis] / 2
        cursor += size[axis] + gap
        pid, wid = 2 * idx - 1, 2 * idx
        sub = f"3D/Objects/object_{idx}.model"
        rels.append(sub)
        local = v - (lo + hi) / 2
        verts = "\n".join(f'     <vertex x="{_f(x)}" y="{_f(y)}" z="{_f(z)}"/>' for x, y, z in local)
        tris = "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in t)
        entries[sub] = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {_MODEL_NS}>\n'
                        ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n'
                        f'  <object id="{pid}" p:UUID="{_uuid(pid, "81cb-4c03-9d28-80fed5dfa1dc")}" type="model">\n'
                        f"   <mesh>\n    <vertices>\n{verts}\n    </vertices>\n    <triangles>\n{tris}\n    </triangles>\n"
                        "   </mesh>\n  </object>\n </resources>\n <build/>\n</model>\n")
        md = "".join(f'    <metadata name={quoteattr(k)}>{escape(str(val))}</metadata>\n'
                     for k, val in (m.get("metadata") or {}).items())
        wrappers.append(f'  <object id="{wid}" p:UUID="{_uuid(wid, "61cb-4c03-9d28-80fed5dfa1dc")}" type="model">\n'
                        + (f"   <metadatagroup>\n{md}   </metadatagroup>\n" if md else "")
                        + f'   <components>\n    <component p:path="/{sub}" objectid="{pid}" '
                        f'p:UUID="{pid:04x}0000-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
                        "   </components>\n  </object>")
        tf = "1 0 0 0 1 0 0 0 1 " + " ".join(_f(round(c, 4)) for c in place)
        items.append(f'  <item objectid="{wid}" p:UUID="{_uuid(wid, "b1ec-4553-aec9-835e5b724bb4")}" '
                     f'transform="{tf}" printable="1"/>')
        name = quoteattr(m["name"])
        cfg.append(f'  <object id="{wid}">\n    <metadata key="name" value={name}/>\n'
                   f'    <metadata key="extruder" value="{int(m.get("extruder") or 1)}"/>\n'
                   f'    <metadata face_count="{len(t)}"/>\n    <part id="{pid}" subtype="normal_part">\n'
                   f'      <metadata key="name" value={name}/>\n'
                   '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
                   f'      <mesh_stat face_count="{len(t)}" edges_fixed="0" degenerate_facets="0" facets_removed="0" '
                   'facets_reversed="0" backwards_edges="0"/>\n    </part>\n  </object>')
        inst.append(f'    <model_instance>\n      <metadata key="object_id" value="{wid}"/>\n'
                    '      <metadata key="instance_id" value="0"/>\n'
                    f'      <metadata key="identify_id" value="{100 + wid}"/>\n    </model_instance>')
        asm.append(f'   <assemble_item object_id="{wid}" instance_id="0" transform="{tf}" offset="0 0 0"/>')
    meta = {"Application": f"BambuStudio-{version}", "BambuStudio:3mfVersion": "1"}
    if title:
        meta["Title"] = title
    meta.update(package_metadata or {})
    entries["3D/3dmodel.model"] = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {_MODEL_NS}>\n'
        + "".join(f" <metadata name={quoteattr(k)}>{escape(str(v))}</metadata>\n" for k, v in meta.items())
        + " <resources>\n" + "\n".join(wrappers) + "\n </resources>\n"
        + ' <build p:UUID="2c7c17d8-22b5-4d84-8835-1976022ea369">\n' + "\n".join(items) + "\n </build>\n</model>\n")
    entries["3D/_rels/3dmodel.model.rels"] = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="{_RELS_NS}">\n'
        + "".join(f' <Relationship Target="/{r}" Id="rel-{i}" Type="{_MODEL_REL}"/>\n' for i, r in enumerate(rels, 1))
        + "</Relationships>\n")
    entries["_rels/.rels"] = (f'<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="{_RELS_NS}">\n'
                              f' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="{_MODEL_REL}"/>\n'
                              "</Relationships>\n")
    entries["[Content_Types].xml"] = _CONTENT_TYPES
    entries["Metadata/model_settings.config"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + "\n".join(cfg) + "\n"
        '  <plate>\n    <metadata key="plater_id" value="1"/>\n    <metadata key="plater_name" value=""/>\n'
        '    <metadata key="locked" value="false"/>\n' + "\n".join(inst) + "\n  </plate>\n  <assemble>\n"
        + "\n".join(asm) + "\n  </assemble>\n</config>\n")
    if settings:
        entries["Metadata/project_settings.config"] = json.dumps(settings, indent=4)
    entries["Metadata/slice_info.config"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n'
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        f'    <header_item key="X-BBL-Client-Version" value="{escape(version)}"/>\n  </header>\n</config>\n')
    return {k: v.encode() if isinstance(v, str) else v for k, v in entries.items()}


def write_zip(out: Path, entries: dict[str, bytes]) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    first = ["[Content_Types].xml", "_rels/.rels"]
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for n in first + [n for n in entries if n not in first]:
            z.writestr(n, entries[n])
    tmp.replace(out)
    return out
