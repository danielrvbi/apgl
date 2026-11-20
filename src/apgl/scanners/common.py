"""Shared frontend-contract plumbing for the built-in Python scanners.

Contract (identical to apg's frontends, so apg executables plug in unchanged):
    <scanner> <abs project dir> [--module M]* [--id-prefix P] [--stream S]
              [--targets FILE] [--cache-dir D] [--cache-key K] [exclude-glob ...]
stdout: one JSON record per line. stderr: diagnostics. Non-zero exit: the stream is skipped.
A targets file lists absolute paths, one per line; absent or empty = every file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..config import matches_glob

SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".venv", "venv"}


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("dir")
    p.add_argument("--module", action="append", default=[])
    p.add_argument("--id-prefix", default="")
    p.add_argument("--stream", default="")
    p.add_argument("--targets")
    p.add_argument("--cache-dir")
    p.add_argument("--cache-key")
    p.add_argument("excludes", nargs="*")
    return p.parse_args(argv)


def files(args, exts: tuple[str, ...]) -> list[Path]:
    root = Path(args.dir).resolve()
    if args.targets and Path(args.targets).exists():
        listed = [Path(l.strip()) for l in Path(args.targets).read_text().splitlines() if l.strip()]
        if listed:
            return sorted(p for p in listed if p.suffix.lower() in exts and p.is_file())
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            p = Path(dirpath) / f
            rel = p.relative_to(root).as_posix()
            if p.suffix.lower() in exts and not any(matches_glob(g, rel) for g in args.excludes):
                out.append(p)
    return sorted(out)


class Emitter:
    def __init__(self, prefix: str = "", out=None):
        self.prefix = prefix
        self.n = 0
        self.out = out or sys.stdout

    def id(self, tag: str = "n") -> str:
        self.n += 1
        return f"{self.prefix}{tag}{self.n}"

    def __call__(self, rec: dict) -> None:
        self.out.write(json.dumps(rec, separators=(",", ":"), default=_default) + "\n")


def _default(o):
    try:
        import numpy as np
        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except ImportError:
        pass
    raise TypeError(type(o))
