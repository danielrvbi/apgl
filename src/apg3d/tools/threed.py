"""opencode tools: 3D generation/editing (.blend via headless Blender, .3mf pure Python) and print checks.

Every writing tool lists its output paths in `fs_paths`, so the TS shim asserts
them against opencode's permission engine (the acting agent's edit grants)
before anything runs. Rescan the target (apg_scan) after committing an edit.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import Call, ToolError, arr, s, tool


def _p(c: Call, key: str) -> Path:
    v = c.need(key)
    p = Path(v)
    return p if p.is_absolute() else (c.root / p)


@tool("apg_blend_run",
      "Run a bpy (Blender Python) script headlessly against an existing .blend and save it (in place, or to saveAs). "
      "Give `code` (inline Python; `bpy`, `ARGS` and a `report` dict are in scope) or `script` (a .py path). "
      "Returns objects before/after (dims in mm), created/removed/changed names, stdout and any traceback (nothing is saved on error). "
      "Scenes created by apg3d are in millimetres (1 unit = 1 mm). Example code: "
      "\"ob=bpy.data.objects['Bracket']; m=ob.modifiers.new('Fillet','BEVEL'); m.width=2; m.segments=3\"",
      {"file": s(".blend path (absolute or project-relative)", True), "code": s("inline bpy code"),
       "script": s("path to a .py script"), "saveAs": s("save to this .blend instead of in place"),
       "noSave": s('"true" to run without saving (dry run / inspection)'), "args": arr("ARGS passed to the script")},
      fs_paths=["file", "saveAs"], timeout_ms=1_200_000)
def apg_blend_run(c: Call):
    from ..threed import blend_ops
    f = _p(c, "file")
    if not f.exists():
        raise ToolError(f"{f} does not exist (use apg_blend_new)")
    rep = blend_ops.run_script(f, script=c.get("script"), code=c.get("code"),
                               save_as=Path(c.root / c.get("saveAs")) if c.get("saveAs") else None,
                               no_save=c.get("noSave") == "true", args=c.get("args"), root=c.root)
    return blend_ops.render_report(rep)


@tool("apg_blend_new", "Create a new .blend (empty scene, metric, millimetres) and optionally build it with inline bpy `code`.",
      {"file": s(".blend path to create", True), "code": s("inline bpy code that builds the model")},
      fs_paths=["file"], timeout_ms=1_200_000)
def apg_blend_new(c: Call):
    from ..threed import blend_ops
    f = _p(c, "file")
    if f.exists():
        raise ToolError(f"{f} already exists (use apg_blend_run)")
    rep = blend_ops.run_script(None, code=c.get("code") or "pass", save_as=f, new=True, mm=True, root=c.root)
    return blend_ops.render_report(rep)


@tool("apg_blend_export", "Export the evaluated (modifiers applied), world-space meshes of a .blend to a .3mf in mm. "
      "`into` updates an existing slicer project instead (keeps its plates/settings, replaces same-named objects). "
      "Records apg3d:source so the graph links the 3MF Asset -[DerivedFrom]-> the .blend.",
      {"file": s(".blend path", True), "out": s(".3mf path to write", True), "objects": arr("object names (default: all visible meshes)"),
       "into": s("existing .3mf to update")}, fs_paths=["out"], timeout_ms=1_200_000)
def apg_blend_export(c: Call):
    from ..threed import blend_ops
    into = c.get("into")
    return blend_ops.export_3mf(_p(c, "file"), _p(c, "out"), c.get("objects") or [], c.root,
                                base=(c.root / into) if into else None)


OPS = ["inspect", "new", "set-metadata", "set-profile", "transform", "set-printable", "set-material", "add-object",
       "remove-object", "rename", "merge"]


@tool("apg_3mf_edit",
      "Inspect or edit a .3mf package (unknown parts/thumbnails/slicer data are preserved). `op` + `args` mirror "
      "`apg3d 3mf <op> <file> <args>`: inspect | new [--unit U] | set-metadata k=v... | set-profile k=v... (slicer settings, e.g. "
      "layer_height=0.2 sparse_infill_density=25%) | transform --object N|--item I [--translate x,y,z] [--rotate-z deg] [--scale s|sx,sy,sz] "
      "[--set '12 numbers'] [--drop] [--center x,y] | set-printable 0|1 --object N | set-material --object N --name PLA [--color #RRGGBB] "
      "[--extruder 2] | add-object --name N (--stl f.stl | --from other.3mf [--from-object M]) [--translate x,y,z] | "
      "remove-object --object N | rename --object N --to M | merge (file = output; args = input .3mf paths). Lengths in mm.",
      {"file": s(".3mf path (the output for new/merge)", True), "op": s("operation", True, enum=OPS),
       "args": arr("remaining CLI arguments")}, fs_paths=["file"])
def apg_3mf_edit(c: Call):
    import contextlib
    import io
    from ..threed import threemf_cmd
    op = c.need("op")
    if op not in OPS:
        raise ToolError(f"op must be one of {OPS}")
    args = [op, str(_p(c, "file")), *(c.get("args") or [])]
    if op == "merge":
        args = [op, str(_p(c, "file")), *[str(c.root / a) if not Path(a).is_absolute() else a for a in c.get("args") or []]]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = threemf_cmd.main(args, c.root)
        except SystemExit as e:
            raise ToolError(f"bad arguments for {op}: {buf.getvalue()}") from e
    return buf.getvalue().strip() + ("" if rc == 0 else f"\n(exit {rc})")


@tool("apg_mesh_check", "Printability check of a .3mf or .blend read fresh from disk: manifold/watertight, degenerate triangles, "
      "volume, overhang % (beyond `angle`, default 45), on-bed and fits-build-volume (from the slicer profile, printer model or `bed`).",
      {"file": s("asset path", True), "objects": arr("only these object names"), "angle": s("overhang angle in degrees"),
       "bed": s("build volume x,y,z in mm"), "json": s('"true" for the full JSON report')}, timeout_ms=1_200_000)
def apg_mesh_check(c: Call):
    from ..threed.checks import check, render
    bed = tuple(float(x) for x in c.get("bed").split(",")) if c.get("bed") else None
    rep = check(_p(c, "file"), c.get("objects"), float(c.get("angle", 45)), bed, c.root)
    return json.dumps(rep, indent=2) if c.get("json") == "true" else render(rep)
