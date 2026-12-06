"""opencode tools (3d bundle): 3D generation/editing (.blend via headless Blender, .3mf pure Python,
parametric .cad.json via build123d) and print / geometry checks.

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
      "Scenes created by apgl are in millimetres (1 unit = 1 mm). Example code: "
      "\"ob=bpy.data.objects['Bracket']; m=ob.modifiers.new('Fillet','BEVEL'); m.width=2; m.segments=3\"",
      {"file": s(".blend path (absolute or project-relative)", True), "code": s("inline bpy code"),
       "script": s("path to a .py script"), "saveAs": s("save to this .blend instead of in place"),
       "noSave": s('"true" to run without saving (dry run / inspection)'), "args": arr("ARGS passed to the script")},
      fs_paths=["file", "saveAs"], timeout_ms=1_200_000, bundle="3d")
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
      fs_paths=["file"], timeout_ms=1_200_000, bundle="3d")
def apg_blend_new(c: Call):
    from ..threed import blend_ops
    f = _p(c, "file")
    if f.exists():
        raise ToolError(f"{f} already exists (use apg_blend_run)")
    rep = blend_ops.run_script(None, code=c.get("code") or "pass", save_as=f, new=True, mm=True, root=c.root)
    return blend_ops.render_report(rep)


@tool("apg_blend_export", "Export the evaluated (modifiers applied), world-space meshes of a .blend to a .3mf in mm. "
      "`into` updates an existing slicer project instead (keeps its plates/settings, replaces same-named objects). "
      "Records apgl:source so the graph links the 3MF Asset -[DerivedFrom]-> the .blend.",
      {"file": s(".blend path", True), "out": s(".3mf path to write", True), "objects": arr("object names (default: all visible meshes)"),
       "into": s("existing .3mf to update")}, fs_paths=["out"], timeout_ms=1_200_000, bundle="3d")
def apg_blend_export(c: Call):
    from ..threed import blend_ops
    into = c.get("into")
    return blend_ops.export_3mf(_p(c, "file"), _p(c, "out"), c.get("objects") or [], c.root,
                                base=(c.root / into) if into else None)


OPS = ["inspect", "new", "set-printer", "set-metadata", "set-profile", "transform", "set-printable", "set-material", "add-object",
       "remove-object", "rename", "merge", "bambu-layout"]


@tool("apg_3mf_edit",
      "Inspect or edit a .3mf package (unknown parts/thumbnails/slicer data are preserved). `op` + `args` mirror "
      "`apgl 3mf <op> <file> <args>`: inspect | new [--unit U] [preset flags] | set-printer --printer P --process Q "
      "--filament 'A[,B]' [--color '#RRGGBB[,…]'] [--bed-type T] [k=v overrides] (a complete Bambu project_settings.config from "
      "the installed stock presets, e.g. 'Bambu Lab A1 0.4 nozzle' / '0.16mm High Quality @BBL A1' / 'Bambu PLA Basic @BBL A1'; "
      "needs Bambu Studio) | set-metadata k=v... | set-profile k=v... (slicer settings, e.g. "
      "layer_height=0.2 sparse_infill_density=25%) | transform --object N|--item I [--translate x,y,z] [--rotate-z deg] [--scale s|sx,sy,sz] "
      "[--set '12 numbers'] [--drop] [--center x,y] | set-printable 0|1 --object N | set-material --object N --name PLA [--color #RRGGBB] "
      "[--extruder 2] | add-object --name N (--stl f.stl | --from other.3mf [--from-object M]) [--translate x,y,z] | "
      "remove-object --object N | rename --object N --to M | merge (file = output; args = input .3mf paths) | "
      "bambu-layout (file = output) --from src.3mf [--objects A,B] [--rename A=Name] [--extruder A=2] [--axis x|y] [--gap mm] "
      "[--title T] [preset flags as set-printer] [k=v]: a ready-to-print Bambu Studio project (objects in a row centred on "
      "the bed, plate 1, per-object filament slot), keeping apgl:source. Lengths in mm.",
      {"file": s(".3mf path (the output for new/merge)", True), "op": s("operation", True, enum=OPS),
       "args": arr("remaining CLI arguments")}, fs_paths=["file"], bundle="3d")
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
    if op == "bambu-layout":
        rest = list(c.get("args") or [])
        if "--from" in rest and rest.index("--from") + 1 < len(rest):
            i = rest.index("--from") + 1
            rest[i] = rest[i] if Path(rest[i]).is_absolute() else str(c.root / rest[i])
        args = [op, str(_p(c, "file")), *rest]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = threemf_cmd.main(args, c.root)
        except SystemExit as e:
            raise ToolError(f"bad arguments for {op}: {buf.getvalue()}") from e
    return buf.getvalue().strip() + ("" if rc == 0 else f"\n(exit {rc})")


@tool("apg_mesh_check", "Printability check of a .3mf, .blend, .cad.json or .step/.brep read fresh from disk: manifold/watertight, "
      "degenerate triangles, volume, overhang % (beyond `angle`, default 45), on-bed and fits-build-volume (from the slicer "
      "profile, printer model or `bed`); for CAD/STEP also B-Rep validity, closed shells, solid count, parameter bounds and "
      "a part's declared `expect` {solids, max_dims, min_dims}.",
      {"file": s("asset path", True), "objects": arr("only these object names"), "angle": s("overhang angle in degrees"),
       "bed": s("build volume x,y,z in mm"), "json": s('"true" for the full JSON report')}, timeout_ms=1_200_000, bundle="3d")
def apg_mesh_check(c: Call):
    from ..threed.checks import check, render
    bed = tuple(float(x) for x in c.get("bed").split(",")) if c.get("bed") else None
    rep = check(_p(c, "file"), c.get("objects"), float(c.get("angle", 45)), bed, c.root)
    return json.dumps(rep, indent=2) if c.get("json") == "true" else render(rep)


@tool("apg_slice", "Slice a .3mf with the Bambu Studio CLI (headless) and report the real filament mass (g), print time and the "
      "effective layer height / walls / infill / supports. Presets default to the package's stamped printer/process/filament "
      "(flattened from the slicer's system or user profiles, with the package's own keys such as wall_loops overlaid); every "
      "filament slot of the project is loaded, and grams per filament, filament changes and a warning when an object's "
      "filament assignment was not used are reported. Output (G-code + result.json, paths returned) stays in "
      "apg/.trans/slice. Says `unavailable` when no slicer is installed — then mass/time stay unverified.",
      {"file": s(".3mf path", True), "printer": s("printer preset, e.g. 'Bambu Lab A1 0.4 nozzle'"),
       "process": s("process preset, e.g. '0.20mm Standard @BBL A1'"), "filament": s("filament preset(s), comma-separated per slot, e.g. 'Bambu PLA Basic @BBL A1'"),
       "json": s('"true" for the full JSON report')}, timeout_ms=1_200_000, bundle="3d")
def apg_slice(c: Call):
    from ..threed.slice import SliceError, render, slice_3mf
    try:
        rep = slice_3mf(_p(c, "file"), c.root, c.get("printer"), c.get("process"), c.get("filament"))
    except SliceError as e:
        raise ToolError(str(e)) from None
    return json.dumps(rep, indent=2) if c.get("json") == "true" else render(rep)


@tool("apg_measure", "Measure a .3mf, .blend, .cad.json or .step/.brep in world (build-plate) mm, read fresh from disk. "
      "op ray: every surface a ray from `at` along `dir` (dx,dy,dz or +z/-x/...) crosses and the material spans — the first "
      "span is the wall thickness (start inside a cavity to measure the wall around it). op section: the closed outline "
      "around `at` in a `plane` (xy|xz|yz) cut — a hole, pocket or boss's width x height. op pocket: a pocket's opening "
      "width x height x depth, `at` on the rim plane inside the opening, `normal` pointing out of it (default +z). "
      "op fit (from sliced G-code, `apg_slice` gives the paths): `file` = the hole's G-code, `at` = x,y[,z] inside the hole, "
      "`plug` = the plug's G-code, `plug_at` = x,y inside it, `pairs` = hole:plug axes (default x:x,y:y; x:x,z:y for a "
      "side-wall pocket filled by a flat-printed plug) -> printed sizes (edge = centreline ± width/2, z from the layer run) "
      "and clearance per side; the bed layer is listed apart (elephant-foot compensation).",
      {"file": s("asset path (op fit: the hole's G-code)", True),
       "op": s("ray | section | pocket | fit", True, enum=["ray", "section", "pocket", "fit"]),
       "at": s("x,y,z in mm (fit: x,y[,z] in bed coordinates)", True), "plug": s("fit: the plug's G-code"),
       "plug_at": s("fit: x,y[,z] inside the plug"), "pairs": s("fit: hole:plug axis pairs, e.g. x:x,z:y"), "dir": s("ray direction"), "plane": s("section plane: xy | xz | yz"),
       "normal": s("pocket normal axis, e.g. +z"), "objects": arr("only these object names"),
       "json": s('"true" for the full JSON report')}, timeout_ms=1_200_000, bundle="3d")
def apg_measure(c: Call):
    from ..threed.measure import MeasureError, measure, render, vec
    if c.need("op") == "fit":
        from ..threed import gcode_fit as G
        try:
            at, pat = c.need("at"), c.need("plug_at")
            rep = G.fit(_p(c, "file"), vec(at, len(at.split(","))), _p(c, "plug"), vec(pat, len(pat.split(","))),
                        c.get("pairs") or "x:x,y:y")
        except (G.FitError, MeasureError) as e:
            raise ToolError(str(e)) from None
        return json.dumps(rep, indent=2) if c.get("json") == "true" else G.render(rep)
    try:
        rep = measure(_p(c, "file"), c.need("op"), c.need("at"), along=c.get("dir"), plane=c.get("plane"),
                      normal=c.get("normal"), objects=c.get("objects"), root=c.root)
    except MeasureError as e:
        raise ToolError(str(e)) from None
    return json.dumps(rep, indent=2) if c.get("json") == "true" else render(rep)


@tool("apg_render", "Render a .cad.json, .3mf, .step/.brep or .blend to PNG views (orthographic, shaded: front, right, top, iso, "
      "back, left; or `views`) in apg/.trans/render/<stem>/, plus sheet.png with every view — `read` the PNG to look at the model. "
      "Returns each view's extent in mm and mm/px.",
      {"file": s("asset path", True), "views": arr("views: front|back|left|right|top|bottom|iso"),
       "size": s("pixels per view (default 512)"), "objects": arr("only these objects/parts")}, timeout_ms=1_200_000, bundle="3d")
def apg_render(c: Call):
    from ..threed.render import render, render_text
    try:
        rep = render(_p(c, "file"), c.root, c.get("views"), int(c.get("size", 512)), c.get("objects"))
    except ValueError as e:
        raise ToolError(str(e)) from None
    return render_text(rep)


@tool("apg_render_compare", "Compare a model's silhouette in one view with a reference image (photo, drawing, logo): the image's "
      "foreground (alpha, else Otsu threshold) and the model's projection are cropped to their bboxes and the reference scaled to "
      "the model's height. Returns IoU, aspect ratios, a 3x3 grid of missing/extra material and a diff PNG. Shape only — scale "
      "comes from the spec, never the image.",
      {"file": s("model path (.cad.json, .3mf, .step, .blend)", True), "image": s("reference image path (refs/…)", True),
       "view": s("model view matching the image: front|back|left|right|top|bottom|iso", True),
       "threshold": s("0-255 foreground threshold (default Otsu)"), "invert": s('"true" if the object is lighter than the background '
                                                                               'and auto-detection picks the wrong side'),
       "holes": s('"true" to keep through-holes on both sides (drawings, logos, cut-outs); default compares outer silhouettes '
                  '(photos)'),
       "objects": arr("only these objects/parts"), "json": s('"true" for JSON')}, timeout_ms=1_200_000, bundle="3d")
def apg_render_compare(c: Call):
    from ..threed.image_ref import compare_file, compare_text
    try:
        rep = compare_file(_p(c, "file"), _p(c, "image"), c.need("view"), c.root,
                           float(c.get("threshold")) if c.get("threshold") else None, c.get("invert") == "true", c.get("objects"),
                           holes=c.get("holes") == "true")
    except ValueError as e:
        raise ToolError(str(e)) from None
    return json.dumps(rep, indent=2) if c.get("json") == "true" else compare_text(rep)


@tool("apg_image_trace", "Trace a logo / silhouette image into .cad.json extrude features (polygon profiles, holes as through "
      "subtracts, islands kept) scaled to `width_mm` (and `height_mm`, else proportional), centred on the origin, height = the "
      "`thickness` parameter. Writes apg/.trans/trace/<stem>.json for apg_cad_edit; edits nothing.",
      {"image": s("image path (refs/…)", True), "width_mm": s("traced width in mm (the scale anchor)", True),
       "height_mm": s("traced height in mm (default: keep the aspect ratio)"), "threshold": s("0-255 threshold (default Otsu)"),
       "invert": s('"true" to trace the light part'), "simplify_px": s("Douglas–Peucker tolerance in image px (default 1)"),
       "min_area_mm2": s("drop contours smaller than this (default 0.5)")}, timeout_ms=600_000, bundle="3d")
def apg_image_trace(c: Call):
    from ..threed.trace import trace_file, trace_text
    try:
        rep = trace_file(_p(c, "image"), c.root, width_mm=float(c.need("width_mm")),
                         height_mm=float(c.get("height_mm")) if c.get("height_mm") else None,
                         threshold=float(c.get("threshold")) if c.get("threshold") else None, invert=c.get("invert") == "true",
                         simplify_px=float(c.get("simplify_px", 1.0)), min_area_mm2=float(c.get("min_area_mm2", 0.5)))
    except ValueError as e:
        raise ToolError(str(e)) from None
    return trace_text(rep)


# ----------------------------------------------------------- parametric CAD

CAD_OPS = ["inspect", "impact", "new", "set-param", "add-param", "rm-param", "add-part", "rm-part", "set-expect", "add-feature",
           "update-feature", "rm-feature", "add-export", "batch"]


def _cad_cli(c: Call, args: list[str]) -> str:
    import contextlib
    import io
    from ..threed import cad_cmd
    from ..threed.cad_model import CadError
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = cad_cmd.main(args, c.root)
        except SystemExit as e:
            raise ToolError(f"bad arguments: {buf.getvalue()}") from e
        except CadError as e:  # a refused edit: nothing was written
            raise ToolError(f"refused (nothing written): {e}") from e
    return buf.getvalue().strip() + ("" if rc == 0 else f"\n(exit {rc})")


@tool("apg_cad_edit",
      "Inspect or edit a parametric CAD source (.cad.json, evaluated with build123d). The .cad.json is the source of "
      "truth for CAD parts; meshes, STEP and 3MF are derived. Every edit is validated (nothing is written if the model "
      "would become invalid) and then regenerates incrementally: only parts whose resolved inputs changed rebuild, only "
      "exports holding a changed part are rewritten. `op` + `args` mirror `apgl cad <op> <file> <args>`: "
      "inspect | impact <param>... | new [--param k=v] | set-param k=v... | add-param <name> <value|expr> [--min N] "
      "[--max N] | rm-param <name> | add-part <name> [--material PLA --color #RRGGBB] | rm-part <name> | "
      "set-expect <part> '{\"solids\": N, \"max_dims\": [x,y,z], \"min_dims\": [x,y,z]}' (mesh-check targets; '{}' clears) | "
      "add-feature <part> '<json>' [--before id] | update-feature <part> <id> '<json patch>' | rm-feature <part> <id> | "
      "add-export <out.3mf|.step|.brep|.stl> [--parts A,B] [--into template.3mf] | batch '[[\"<op>\", <args>...], ...]' "
      "(several edits validated once, written once, all-or-nothing). Add `--no-build` to skip regeneration. "
      "Feature ops (strings are expressions over parameter names): box{size:[x,y,z]} cylinder{radius,height} "
      "sphere{radius} cone{radius1,radius2,height} extrude{profile:{kind:rect,size}|{kind:circle,radius}|"
      "{kind:polygon,points},height} — primitives sit centred on z=0, then at:[x,y,z] rotate:[rx,ry,rz] "
      "mode:add|subtract|intersect; hole{radius,at:[x,y],depth?} fillet{radius,select?} chamfer{length,select?} "
      "(select all|edges|X|edges|Y|edges|Z|>Z|<Z|>X|<X|>Y|<Y) shell{thickness,select?} mirror{plane:XY|YZ|XZ} "
      "union|subtract|intersect{part} import{file:.step|.brep} script{code,inputs:{params,parts,files}} (opaque: sees "
      "only its declared inputs as P/PARTS/FILES and `current`, sets `result`). "
      "Example: add-feature Case '{\"op\":\"fillet\",\"radius\":\"wall/2\",\"select\":\"edges|Z\"}'",
      {"file": s(".cad.json path", True), "op": s("operation", True, enum=CAD_OPS), "args": arr("remaining CLI arguments")},
      fs_paths=["file"], timeout_ms=1_200_000, bundle="3d")
def apg_cad_edit(c: Call):
    op = c.need("op")
    if op not in CAD_OPS:
        raise ToolError(f"op must be one of {CAD_OPS}")
    return _cad_cli(c, [op, str(_p(c, "file")), *(c.get("args") or [])])


@tool("apg_cad_build",
      "Regenerate a .cad.json: builds every part (or `parts`) with build123d, reusing cached B-Rep for parts whose "
      "inputs did not change, and rewrites its declared exports (3MF/STEP/BREP/STL) that hold a changed part. Reports "
      "built vs cached parts, B-Rep stats (solids, valid, closed, volume, dims) and parameter bound violations. "
      "Rescan (apg_scan) after committing.",
      {"file": s(".cad.json path", True), "parts": arr("only these parts (and what they depend on)"),
       "force": s('"true" to rewrite every export'), "json": s('"true" for the JSON report')},
      fs_paths=["file"], timeout_ms=1_200_000, bundle="3d")
def apg_cad_build(c: Call):
    from ..threed.cad_build import build
    from ..threed.cad_model import CadError
    try:
        rep = build(_p(c, "file"), c.root, parts=c.get("parts"), force_exports=c.get("force") == "true")
    except CadError as e:
        raise ToolError(str(e)) from e
    return json.dumps(rep.as_dict(), indent=2) if c.get("json") == "true" else rep.render()


@tool("apg_cad_export",
      "Export parts of a .cad.json (default: all) to .3mf (tessellated in mm; `into` updates an existing slicer project, "
      "e.g. a Bambu Studio template, keeping its plates/settings and other objects), .step/.stp, .brep or .stl. 3MF "
      "exports record apgl:source per package and per object, so the graph links Asset and Object -[DerivedFrom]-> the CAD "
      "source. Prefer declaring exports (apg_cad_edit add-export) so regeneration keeps them current.",
      {"file": s(".cad.json path", True), "out": s("output path", True), "parts": arr("part names"),
       "into": s("existing .3mf to update")}, fs_paths=["out"], timeout_ms=1_200_000, bundle="3d")
def apg_cad_export(c: Call):
    from ..threed import cad_model
    from ..threed.cad_build import Evaluator, export
    into = c.get("into")
    try:
        m = cad_model.load(_p(c, "file"))
        return export(Evaluator(m, c.root), m, c.get("parts") or m.part_order(), _p(c, "out"),
                      into=(c.root / into) if into else None)
    except cad_model.CadError as e:
        raise ToolError(str(e)) from e
