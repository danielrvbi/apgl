"""`apg3d blend run|new|export-3mf|inspect|dump`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import blend_ops


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apg3d blend")
    sub = p.add_subparsers(dest="op", required=True)
    r = sub.add_parser("run", help="run a bpy script against a .blend (saved in place unless --no-save/--save-as)")
    r.add_argument("file")
    r.add_argument("script", nargs="?")
    r.add_argument("--code", help="inline python instead of a script file")
    r.add_argument("--save-as")
    r.add_argument("--no-save", action="store_true")
    r.add_argument("--json", action="store_true")
    r.add_argument("args", nargs="*")
    n = sub.add_parser("new", help="create a new .blend (millimetre scene), optionally built by a script")
    n.add_argument("file")
    n.add_argument("script", nargs="?")
    n.add_argument("--code")
    n.add_argument("--json", action="store_true")
    e = sub.add_parser("export-3mf", help="export evaluated meshes to a .3mf (records apg3d:source)")
    e.add_argument("file")
    e.add_argument("out")
    e.add_argument("--objects", default="")
    e.add_argument("--into", help="update this existing .3mf (keeps its plates/settings) instead of a fresh one")
    i = sub.add_parser("inspect", help="scanner records for one .blend as a summary")
    i.add_argument("file")
    a = p.parse_args(argv)

    if a.op in ("run", "new"):
        f = Path(a.file)
        if a.op == "run" and not f.exists():
            raise FileNotFoundError(f"{f} does not exist (use `apg3d blend new`)")
        if a.op == "new" and f.exists():
            raise FileExistsError(f"{f} already exists (use `apg3d blend run`)")
        if not (a.script or a.code) and a.op == "new":
            a.code = "pass"
        rep = blend_ops.run_script(f if a.op == "run" else None, script=a.script, code=a.code,
                                   save_as=Path(a.save_as) if a.op == "run" and a.save_as else (f if a.op == "new" else None),
                                   no_save=getattr(a, "no_save", False), new=a.op == "new", mm=a.op == "new",
                                   args=getattr(a, "args", None), root=root)
        print(json.dumps(rep, indent=2) if a.json else blend_ops.render_report(rep))
        return 0 if rep["ok"] else 3
    if a.op == "export-3mf":
        objs = [x for x in a.objects.split(",") if x]
        print(blend_ops.export_3mf(Path(a.file), Path(a.out), objs, root, base=Path(a.into) if a.into else None))
        return 0
    if a.op == "inspect":
        from ..scanners import blend as sb
        import io
        import contextlib
        buf = io.StringIO()
        tf = Path(root / "apg/.trans/inspect.targets")
        tf.parent.mkdir(parents=True, exist_ok=True)
        tf.write_text(str(Path(a.file).resolve()) + "\n")
        with contextlib.redirect_stdout(buf):
            rc = sb.main([str(root), "--targets", str(tf)])
        tf.unlink(missing_ok=True)
        for line in buf.getvalue().splitlines():
            rec = json.loads(line)
            if rec["type"] == "part":
                extra = {k: rec[k] for k in ("obj_type", "dims_x", "dims_y", "dims_z", "triangles", "manifold",
                                             "volume", "mod_type") if k in rec}
                print(f"{rec['kind']:<10} {rec['key']:<40} {extra}")
        return rc
    return 2
