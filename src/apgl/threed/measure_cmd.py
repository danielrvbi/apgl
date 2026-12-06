"""`apgl measure ray|section|pocket <file> --at x,y,z ...` — distances and feature sizes on a model;
`apgl measure fit --hole a.gcode --hole-at x,y --plug b.gcode --plug-at x,y` — printed clearance from G-code."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import measure as M


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apgl measure")
    sub = p.add_subparsers(dest="op", required=True)
    for op, hlp in (("ray", "surfaces and material spans (wall thickness) along a ray from --at along --dir"),
                    ("section", "size of the closed outline around --at in a --plane cross-section"),
                    ("pocket", "opening width x height and depth of a pocket whose rim is at --at")):
        x = sub.add_parser(op, help=hlp)
        x.add_argument("file")
        x.add_argument("--at", required=True, help="x,y,z in mm (world / build-plate coordinates)")
        x.add_argument("--object", action="append", default=[], help="only these objects (repeatable)")
        x.add_argument("--json", action="store_true")
        if op == "ray":
            x.add_argument("--dir", required=True, help="dx,dy,dz or an axis: +z, -x, ...")
        if op == "section":
            x.add_argument("--plane", default="xy", choices=sorted(M.PLANES))
        if op == "pocket":
            x.add_argument("--normal", default="+z", help="axis pointing out of the pocket (default +z)")
    x = sub.add_parser("fit", help="printed clearance between a hole and the plug that fills it, from sliced G-code")
    x.add_argument("--hole", required=True, help="G-code with the hole (apg_slice gives the path)")
    x.add_argument("--hole-at", required=True, help="x,y[,z] inside the hole, in bed coordinates")
    x.add_argument("--plug", required=True, help="G-code with the plug")
    x.add_argument("--plug-at", required=True, help="x,y[,z] inside the plug")
    x.add_argument("--pairs", default="x:x,y:y", help="hole axis:plug axis, e.g. x:x,z:y for a side-wall pocket")
    x.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    if a.op == "fit":
        from . import gcode_fit as G
        rep = G.fit(Path(a.hole), M.vec(a.hole_at, len(a.hole_at.split(","))), Path(a.plug),
                    M.vec(a.plug_at, len(a.plug_at.split(","))), a.pairs)
        print(json.dumps(rep, indent=2) if a.json else G.render(rep))
        return 0
    rep = M.measure(Path(a.file), a.op, a.at, along=getattr(a, "dir", None), plane=getattr(a, "plane", None),
                    normal=getattr(a, "normal", None), objects=a.object, root=root)
    print(json.dumps(rep, indent=2) if a.json else M.render(rep))
    return 0
