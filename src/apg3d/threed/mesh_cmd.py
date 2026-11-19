"""`apg3d mesh check <file> [--object N]... [--angle 45] [--bed X,Y,Z] [--json]`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .checks import check, render


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apg3d mesh")
    sub = p.add_subparsers(dest="op", required=True)
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--object", action="append", default=[])
    c.add_argument("--angle", type=float, default=45.0)
    c.add_argument("--bed")
    c.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    bed = tuple(float(x) for x in a.bed.split(",")) if a.bed else None
    rep = check(Path(a.file), a.object or None, a.angle, bed, root)
    print(json.dumps(rep, indent=2) if a.json else render(rep))
    return 0 if rep["ok"] else 4
