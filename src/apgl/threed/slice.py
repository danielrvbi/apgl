"""Slice a .3mf with the Bambu Studio CLI and report filament mass, print time and the effective settings.

Bambu's CLI does not resolve a system preset's `inherits` chain when it is passed with
`--load-settings` (filament density reads 0, so the mass comes out as 0 g), and it ignores the
package's own project settings once presets are given. So the printer/process/filament presets
are flattened here from the slicer's profile tree, the package's stamped keys (wall_loops,
sparse_infill_density, enable_support, …) are overlaid onto them, and the flattened files are
what the CLI loads. The output (G-code + result.json) goes to `apg/.trans/slice/`, never the tree.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from .. import paths


class SliceError(RuntimeError):
    pass


IDENTITY = {"name", "inherits", "from", "setting_id", "instantiation", "type", "version", "filament_id",
            "printer_settings_id", "print_settings_id", "filament_settings_id", "compatible_printers",
            "compatible_printers_condition", "compatible_prints", "compatible_prints_condition", "printer_model",
            "printer_variant", "default_print_profile", "default_filament_profile"}
MAC_APP = "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"


def _cfg(root: Path | None) -> dict:
    if root is None:
        return {}
    try:
        return json.loads((root / paths.CONFIG).read_text())
    except (FileNotFoundError, ValueError):
        return {}


def slicer_exe(root: Path | None) -> str | None:
    """APGL_SLICER env, then config `slicer`, then `bambu-studio`/`BambuStudio` on PATH, then the macOS app bundle."""
    for c in [paths.env("SLICER"), _cfg(root).get("slicer")]:
        if c and Path(c).expanduser().exists():
            return str(Path(c).expanduser())
    for n in ("bambu-studio", "BambuStudio"):
        if shutil.which(n):
            return shutil.which(n)
    return MAC_APP if Path(MAC_APP).exists() else None


def profiles_dir(exe: str, root: Path | None) -> Path | None:
    """APGL_SLICER_PROFILES / config `slicer_profiles`, else the vendor tree next to the binary (`…/profiles/BBL`)."""
    for c in [paths.env("SLICER_PROFILES"), _cfg(root).get("slicer_profiles")]:
        if c and Path(c).expanduser().is_dir():
            return Path(c).expanduser()
    e = Path(exe).resolve()
    for cand in (e.parent.parent / "Resources/profiles/BBL", e.parent / "resources/profiles/BBL",
                 e.parent.parent / "share/BambuStudio/profiles/BBL"):
        if cand.is_dir():
            return cand
    return None


USER_PRESETS = "~/Library/Application Support/BambuStudio/user"


def user_preset_dirs() -> list[Path]:
    """Bambu Studio's saved user presets (`<dir>/<account>/{machine,process,filament}/*.json`):
    APGL_SLICER_USER_PROFILES, else the macOS default location."""
    base = Path(paths.env("SLICER_USER_PROFILES") or USER_PRESETS).expanduser()
    return sorted(d for d in base.glob("*") if d.is_dir()) if base.is_dir() else []


def preset_file(pdir: Path, kind: str, name: str) -> Path:
    """A system preset, else a user preset of that name (which inherits from a system one)."""
    f = pdir / kind / f"{name}.json"
    if f.exists():
        return f
    for d in user_preset_dirs():
        if (d / kind / f"{name}.json").exists():
            return d / kind / f"{name}.json"
    return f


def flatten(pdir: Path, kind: str, name: str, _seen: tuple = ()) -> dict:
    f = preset_file(pdir, kind, name)
    if not f.exists():
        near = sorted(p.stem for p in (pdir / kind).glob("*.json") if name.split(" @")[0].lower() in p.stem.lower())[:8]
        raise SliceError(f"no {kind} preset {name!r} in {pdir / kind}" + (f"; close: {near}" if near else ""))
    if name in _seen:
        raise SliceError(f"{kind} preset inheritance cycle at {name!r}")
    d = json.loads(f.read_text())
    if d.get("inherits"):
        base = flatten(pdir, kind, d["inherits"], _seen + (name,))
        base.update(d)
        d = base
    d.pop("inherits", None)
    return d


def package_settings(f: Path) -> dict:
    with zipfile.ZipFile(f) as z:
        if "Metadata/project_settings.config" not in z.namelist():
            return {}
        try:
            return json.loads(z.read("Metadata/project_settings.config"))
        except ValueError:
            return {}


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def _short(printer_model: str | None) -> str | None:
    return printer_model.replace("Bambu Lab ", "", 1) if printer_model else None


def choose(pdir: Path, pkg: dict, printer: str | None, process: str | None, filament: str | None) -> tuple[str, str, str]:
    """Preset names: explicit args, else the package's `*_settings_id`, else names derived from its printer/layer height."""
    short = _short(_first(pkg.get("printer_model")))
    printer = printer or _first(pkg.get("printer_settings_id")) or (
        f"Bambu Lab {short} {_first(pkg.get('nozzle_diameter')) or '0.4'} nozzle" if short else None)
    if not printer:
        raise SliceError("no printer preset: pass `printer` (e.g. 'Bambu Lab A1 0.4 nozzle') or stamp printer_model")
    if not short:
        short = _short(flatten(pdir, "machine", printer).get("printer_model"))
    lh = _first(pkg.get("layer_height"))
    process = process or _first(pkg.get("print_settings_id")) or (
        f"{float(lh):.2f}mm Standard @BBL {short}" if lh else f"0.20mm Standard @BBL {short}")
    fil = filament or _first(pkg.get("filament_settings_id"))
    if not fil:
        ftype = _first(pkg.get("filament_type")) or "PLA"
        fil = f"Bambu {ftype} Basic"
    if not preset_file(pdir, "filament", fil).exists() and preset_file(pdir, "filament", f"{fil} @BBL {short}").exists():
        fil = f"{fil} @BBL {short}"
    return printer, process, fil


def _overlay(preset: dict, pkg: dict) -> list[str]:
    applied = []
    for k, v in pkg.items():
        if k in IDENTITY or k not in preset:
            continue
        cur = preset[k]
        if isinstance(cur, list) and not isinstance(v, list):
            v = [v] * max(1, len(cur))
        if cur != v:
            preset[k] = v
            applied.append(k)
    return applied


def slice_3mf(f: Path, root: Path | None, printer: str | None = None, process: str | None = None,
              filament: str | None = None, timeout: int = 900) -> dict:
    if f.suffix.lower() != ".3mf" or not f.exists():
        raise SliceError(f"{f} is not an existing .3mf")
    exe = slicer_exe(root)
    if not exe:
        raise SliceError("unavailable: no Bambu Studio executable (set APGL_SLICER or `slicer` in apg/config.json)")
    pdir = profiles_dir(exe, root)
    if pdir is None:
        raise SliceError("unavailable: no slicer profile tree (set APGL_SLICER_PROFILES or `slicer_profiles`)")
    pkg = package_settings(f)
    names = choose(pdir, pkg, printer, process, filament)
    presets = {k: flatten(pdir, k, n) for k, n in zip(("machine", "process", "filament"), names)}
    overridden = _overlay(presets["process"], pkg) + _overlay(presets["filament"], pkg)
    out = (root or f.parent) / paths.TRANS / "slice" / f"{f.stem}-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for k, d in presets.items():
        d["from"] = "system"
        files[k] = out / f"{k}.json"
        files[k].write_text(json.dumps(d))
    cmd = [exe, "--slice", "0", "--outputdir", str(out),
           "--load-settings", f"{files['machine']};{files['process']}", "--load-filaments", str(files["filament"]),
           str(f.resolve())]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=out)
    except subprocess.TimeoutExpired as e:
        raise SliceError(f"slicer timed out after {timeout}s") from e
    res = out / "result.json"
    if not res.exists():
        tail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-15:])
        raise SliceError(f"slicer failed (exit {p.returncode}), no result.json:\n{tail}")
    r = json.loads(res.read_text())
    if r.get("return_code", 0) != 0:
        raise SliceError(f"slicer error {r.get('return_code')}: {r.get('error_string')}")
    plates = []
    for pl in r.get("sliced_plates", []):
        plates.append({"plate": pl.get("id"), "minutes": round(pl.get("total_predication", 0) / 60, 1),
                       "grams": round(sum(x.get("total_used_g", 0) for x in pl.get("filaments", [])), 2),
                       "objects": [o.get("name") for o in pl.get("objects", [])],
                       "warning": pl.get("warning_message") or ""})
    proc = presets["process"]
    return {
        "file": paths.rel(root, f) if root else str(f),
        "presets": dict(zip(("printer", "process", "filament"), names)),
        "package_overrides": sorted(overridden),
        "settings": {"layer_height": _first(proc.get("layer_height")), "wall_loops": _first(proc.get("wall_loops")),
                     "sparse_infill_density": _first(proc.get("sparse_infill_density")),
                     "enable_support": _first(proc.get("enable_support")),
                     "filament_density": _first(presets["filament"].get("filament_density"))},
        "plates": plates,
        "total_grams": round(sum(x["grams"] for x in plates), 2),
        "total_minutes": round(sum(x["minutes"] for x in plates), 1),
        "output": paths.rel(root, out) if root else str(out),
    }


def render(rep: dict) -> str:
    s = rep["settings"]
    lines = [f"sliced {rep['file']} — {rep['total_grams']} g, {rep['total_minutes']} min "
             f"({int(rep['total_minutes'] // 60)} h {int(rep['total_minutes'] % 60)} m)",
             f"presets: printer {rep['presets']['printer']!r}, process {rep['presets']['process']!r}, "
             f"filament {rep['presets']['filament']!r}",
             f"settings: layer {s['layer_height']} mm, walls {s['wall_loops']}, infill {s['sparse_infill_density']}, "
             f"supports {'on' if str(s['enable_support']) == '1' else 'off'}, density {s['filament_density']} g/cm³",
             f"package overrides applied: {', '.join(rep['package_overrides']) or 'none'}"]
    for p in rep["plates"]:
        lines.append(f"plate {p['plate']}: {p['grams']} g, {p['minutes']} min, objects {', '.join(map(str, p['objects']))}"
                     + (f" — warning: {p['warning']}" if p["warning"] else ""))
    lines.append(f"output: {rep['output']} (G-code + result.json; transient)")
    return "\n".join(lines)
