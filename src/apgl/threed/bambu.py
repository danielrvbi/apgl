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
from .slice import SliceError, _short, flatten, profiles_dir, slicer_exe

# identity arrays the CLI leaves at one entry however many filaments are loaded
PAD_PER_FILAMENT = ("default_filament_colour", "filament_colour", "filament_is_mixed", "filament_map", "filament_map_2",
                    "filament_mixed_components", "filament_mixed_gradient", "filament_mixed_gradient_curve",
                    "filament_mixed_gradient_per_part", "filament_mixed_gradient_range",
                    "filament_mixed_sublayer_ratios", "filament_nozzle_map", "filament_retract_length_toolchange",
                    "filament_retract_restart_extra_toolchange", "filament_volume_map")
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
    if (pdir / "filament" / f"{name}.json").exists() or not short:
        return name
    alt = f"{name} @BBL {short}"
    return alt if (pdir / "filament" / f"{alt}.json").exists() else name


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
    for k in ("machine", "process"):
        d = dict(presets[k], **{"from": "system"})
        files[k] = out / f"{k}.json"
        files[k].write_text(json.dumps(d))
    fils = []
    for i, d in enumerate(presets["filaments"], start=1):
        f = out / f"filament_{i}.json"
        f.write_text(json.dumps(dict(d, **{"from": "system"})))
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


def stamp(settings: dict, n_filaments: int, colours: list[str] | None = None, bed_type: str | None = None,
          overrides: dict | None = None) -> tuple[dict, list[str]]:
    """Pads per-filament identity arrays to `n_filaments`, sets colours/bed type and deliberate overrides
    (a scalar for a list key fills every entry). Returns (settings, overridden keys)."""
    s = json.loads(json.dumps(settings))
    for k in PAD_PER_FILAMENT:
        v = s.get(k)
        if isinstance(v, list) and v and len(v) < n_filaments:
            s[k] = v + [v[-1]] * (n_filaments - len(v))
    if colours:
        cs = [_hex(c) for c in colours]
        if len(cs) > n_filaments:
            raise SliceError(f"{len(cs)} colours for {n_filaments} filament(s)")
        cur = list(s.get("filament_colour") or [DEFAULT_COLOUR] * n_filaments)
        cur[:len(cs)] = cs
        s["filament_colour"] = cur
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
