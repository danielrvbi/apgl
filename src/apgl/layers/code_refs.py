"""Spec-drift check: `implemented-by` / `details` targets must name scanned (or
planned) implementation nodes (port of apg `src/layers/code_refs.rs`, made
target-aware).

A ref absent from the graph being built may live in another target's graph:
it is drift only when no target graph holds it once every target is built;
while some target is unbuilt it is reported as unverified, not an error.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .. import paths
from ..graph import Graph
from .catalog import is_authored
from .node_file import load_all


class SpecDrift(RuntimeError):
    pass


def code_refs(root: Path) -> list[tuple[str, str, str]]:
    out = []
    for n in load_all(root):
        for e in n.out:
            if e["kind"] in ("implemented-by", "details") and not is_authored(e["target"]):
                out.append((n.fqn, e["kind"], e["target"]))
    return out


def _in_other_targets(root: Path, current: str | None, fqns: set[str]) -> tuple[set[str], bool]:
    from ..config import ApgConfig
    import ladybug as lb
    found: set[str] = set()
    all_built = True
    for t in ApgConfig.load(root).targets:
        if t.name == current:
            continue
        p = paths.db_path(root, t.name)
        if not p.exists():
            all_built = False
            continue
        try:
            from ..lbdb import database
            db = database(p, read_only=True)
            c = lb.Connection(db)
            r = c.execute("MATCH (n) WHERE n.fqn IN $f RETURN n.fqn", {"f": sorted(fqns)})
            while r.has_next():
                found.add(r.get_next()[0])
            del c, db
        except Exception:
            all_built = False
    return found, all_built


def validate_code_refs(root: Path, g: Graph, current: str | None = None) -> list[str]:
    refs = code_refs(root)
    missing = {t for _, _, t in refs if t not in g.nodes}
    if not missing:
        return []
    elsewhere, all_built = _in_other_targets(root, current, missing)
    drift = sorted(missing - elsewhere)
    if not drift:
        return []
    lines = [f"{src} {kind} `{t}`" for src, kind, t in refs if t in drift]
    if all_built:
        raise SpecDrift("spec drift: authored edges name implementation nodes no target graph contains:\n  "
                        + "\n  ".join(lines) + "\nFix: restore/rename the code or asset, or update the edge (apg_edge).")
    print("apgl: unverified spec refs (not in this target; some targets are unbuilt — `apgl scan --all`):\n  "
          + "\n  ".join(lines), file=sys.stderr)
    return lines
