"""Runs INSIDE Blender: execute an agent-authored bpy script against a .blend.

    blender -b [file.blend] --factory-startup --python run_script.py -- \
        --report R.json (--script S.py | --code-file C.py) [--new] [--mm] \
        [--save | --no-save] [--save-as OUT.blend] [-- user args...]

The script runs with globals {bpy, ARGS, report}. `report` is a dict the script
may fill (report["notes"].append(...)). The JSON report records the objects
before/after (name, type, dims in mm), what was created/removed/changed, the
script's stdout, and whether/where the file was saved. On an exception the file
is NOT saved and the traceback is reported (exit code 3).
"""

import argparse
import contextlib
import io
import json
import sys
import traceback

import bpy

raw = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
user_args = []
if "--" in raw:
    i = raw.index("--")
    raw, user_args = raw[:i], raw[i + 1:]
p = argparse.ArgumentParser()
p.add_argument("--report", required=True)
p.add_argument("--script")
p.add_argument("--code-file")
p.add_argument("--new", action="store_true")
p.add_argument("--mm", action="store_true")
p.add_argument("--save", action="store_true")
p.add_argument("--no-save", action="store_true")
p.add_argument("--save-as")
a = p.parse_args(raw)


def mm():
    return bpy.context.scene.unit_settings.scale_length * 1000.0


def snapshot():
    s = mm()
    out = {}
    for ob in bpy.data.objects:
        out[ob.name] = {"type": ob.type.lower(), "dims_mm": [round(d * s, 4) for d in ob.dimensions],
                        "location_mm": [round(x * s, 4) for x in ob.matrix_world.translation],
                        "modifiers": [f"{m.name}:{m.type.lower()}" for m in ob.modifiers],
                        "materials": [sl.material.name for sl in getattr(ob, "material_slots", []) if sl.material]}
    return out


if a.new:
    bpy.ops.wm.read_factory_settings(use_empty=True)
if a.mm or a.new:
    us = bpy.context.scene.unit_settings
    if a.mm or a.new:
        us.system, us.length_unit, us.scale_length = "METRIC", "MILLIMETERS", 0.001

report = {"ok": False, "notes": [], "file": bpy.data.filepath or None}
before = snapshot()
src_path = a.script or a.code_file
src = open(src_path).read()
buf = io.StringIO()
ok = True
try:
    with contextlib.redirect_stdout(buf):
        exec(compile(src, src_path, "exec"), {"bpy": bpy, "ARGS": user_args, "report": report, "__name__": "__main__"})
    bpy.context.view_layer.update()
except Exception:
    ok = False
    report["error"] = traceback.format_exc()
after = snapshot()
report["output"] = buf.getvalue()[-20000:]
report["created"] = sorted(set(after) - set(before))
report["removed"] = sorted(set(before) - set(after))
report["changed"] = sorted(k for k in set(after) & set(before) if after[k] != before[k])
report["objects"] = after
report["mm_per_unit"] = mm()
saved = None
if ok and not a.no_save:
    target = a.save_as or bpy.data.filepath
    if target:
        bpy.ops.wm.save_as_mainfile(filepath=target, compress=False)
        saved = target
    elif a.save:
        report["error"] = "no file path to save to (use --save-as)"
        ok = False
report["saved"] = saved
report["ok"] = ok
with open(a.report, "w") as fh:
    json.dump(report, fh, indent=2, default=str)
sys.exit(0 if ok else 3)
