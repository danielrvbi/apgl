"""Headless-Blender operations: run an agent script, create a file, dump meshes, export 3MF."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from .. import paths
from ..config import ApgConfig
from ..scanners.blend import run_blender, script_path


class BlenderError(RuntimeError):
    pass


def exe_for(root: Path | None) -> str:
    cfg = ApgConfig.load(root) if root else ApgConfig.from_dict({})
    exe = cfg.blender_exe()
    if not exe:
        raise BlenderError("no Blender executable: set APGL_BLENDER or `blender` in apg/config.json")
    return exe


def run_script(blend: Path | None, script: str | None = None, code: str | None = None, save_as: Path | None = None,
               no_save: bool = False, new: bool = False, mm: bool = False, args: list[str] | None = None,
               root: Path | None = None, timeout: int = 900) -> dict:
    if not (script or code):
        raise BlenderError("need a script path or inline code")
    with tempfile.TemporaryDirectory(prefix="apgl-run-") as td:
        rep = Path(td) / "report.json"
        sargs = ["--report", str(rep)]
        if code is not None:
            cf = Path(td) / "agent_script.py"
            cf.write_text(code)
            sargs += ["--code-file", str(cf)]
        else:
            sargs += ["--script", str(Path(script).resolve())]
        if new:
            sargs.append("--new")
        if mm:
            sargs.append("--mm")
        if no_save:
            sargs.append("--no-save")
        if save_as:
            sargs += ["--save-as", str(Path(save_as).resolve())]
            Path(save_as).parent.mkdir(parents=True, exist_ok=True)
        if args:
            sargs += ["--", *args]
        proc = run_blender(exe_for(root), script_path("run_script.py"), sargs,
                           blend=str(blend) if blend and not new else None, timeout=timeout, project_dir=root)
        if rep.exists():
            out = json.loads(rep.read_text())
        else:
            raise BlenderError(f"blender failed (exit {proc.returncode}):\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")
    return out


def dump_meshes(blend: Path, objects: list[str], root: Path | None) -> dict:
    with tempfile.TemporaryDirectory(prefix="apgl-dump-") as td:
        out = Path(td) / "mesh.json"
        sargs = ["--out", str(out)]
        if objects:
            sargs += ["--objects", ",".join(objects)]
        proc = run_blender(exe_for(root), script_path("export_mesh.py"), sargs, blend=str(blend), project_dir=root)
        if proc.returncode != 0 or not out.exists():
            raise BlenderError(f"mesh export failed (exit {proc.returncode}): {proc.stderr[-2000:]}")
        return json.loads(out.read_text())


def export_3mf(blend: Path, out: Path, objects: list[str] | None, root: Path | None, base: Path | None = None) -> str:
    from .edit_3mf import from_mesh_dump
    dump = dump_meshes(blend, objects or [], root)
    if not dump["objects"]:
        raise BlenderError("nothing to export (no visible mesh objects)")
    src = paths.rel(root, blend) if root else str(blend)
    for ob in dump["objects"]:
        ob.setdefault("source", f"{src}::{ob['name']}")
    return from_mesh_dump(str(out), dump, src, base=str(base) if base else None)


def render_report(rep: dict) -> str:
    lines = [f"ok={rep['ok']} saved={rep.get('saved')}"]
    for k in ("created", "removed", "changed"):
        if rep.get(k):
            lines.append(f"{k}: {', '.join(rep[k])}")
    for name, o in sorted(rep.get("objects", {}).items()):
        lines.append(f"  {name} [{o['type']}] dims {o['dims_mm']} mm at {o['location_mm']}"
                     + (f" mods {o['modifiers']}" if o["modifiers"] else "")
                     + (f" mats {o['materials']}" if o["materials"] else ""))
    if rep.get("notes"):
        lines.append("notes: " + "; ".join(map(str, rep["notes"])))
    if rep.get("output"):
        lines.append("output:\n" + rep["output"].rstrip())
    if rep.get("error"):
        lines.append("ERROR:\n" + rep["error"].rstrip())
    return "\n".join(lines)
