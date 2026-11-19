"""`apg3d spec lint [--tier requirements|domain|solution]` (port of apg `src/spec_lint.rs`).

Blocking: the per-node rules, the edge matrix, pairing, the whole-model
cardinalities (lint context), note confinement, R3 (a node holds at most one
note), R4 (a note `details` exactly one code identity) and the tier-1-3 body
budget. Advisory (R1/R5): negation / future / time-relative wording in tier-1-3
bodies other than constraints.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .layers.catalog import LADDER, TIERS, is_authored, parse_fqn, tier_index
from .layers.node_file import NodeFile, load_all
from .layers.validate import ModelError, validate_cardinalities, validate_model

WORDING_ADVISORY = ("wording a reviewer is likely to reject (negation, future/obligation or time-relative words) — "
                    "write one timeless present-tense sentence; negative rules belong in a constraint")
NEGATION = {"not", "never", "no", "without"}
FUTURE = {"will", "shall", "must", "should", "would"}
TIME = {"today", "now", "currently", "was", "previously"}
BODY_BUDGET = 244


def wording_warning(body: str) -> str | None:
    for w in body.lower().split():
        tok = re.sub(r"^[^\w]+|[^\w]+$", "", w)
        if tok in NEGATION or tok in FUTURE or tok in TIME:
            return WORDING_ADVISORY
    return None


def tier_body_warning(layer: str, node_type: str, body: str) -> str | None:
    if layer in TIERS and node_type != "constraint":
        return wording_warning(body)
    return None


def lint(root: Path, tier: str | None = None, merge_strength: bool = False) -> tuple[list[str], list[str]]:
    nodes = load_all(root)
    errors: list[str] = []
    try:
        validate_model(nodes)
    except ModelError as e:
        errors.append(str(e))
    errors += validate_cardinalities(nodes, scope=tier, merge_strength=merge_strength)
    lim = tier_index(tier) if tier else len(LADDER)
    sel = [n for n in nodes if tier_index(n.layer) <= lim]
    notes_on: dict[str, list[str]] = defaultdict(list)
    for n in sel:
        if n.type == "note" and n.layer != "implementation":
            errors.append(f"note `{n.fqn}` is in layer `{n.layer}` — a note attaches only to implementation-layer code")
        if n.type == "note":
            det = [e["target"] for e in n.out if e["kind"] == "details"]
            if len(det) != 1:
                errors.append(f"R4: note `{n.fqn}` has {len(det)} `details` edge(s) — a note's details edge names exactly one code FQN")
            elif is_authored(det[0]):
                errors.append(f"R4: note `{n.fqn}` details authored node `{det[0]}` — a note's details edge names exactly one code FQN")
            for t in det:
                notes_on[t].append(n.fqn)
        if n.layer in TIERS and len(n.body) > BODY_BUDGET:
            errors.append(f"body budget: `{n.fqn}` body is {len(n.body)} characters — an authored tier-1-3 body is one "
                          f"sentence of at most {BODY_BUDGET} characters")
    for t, ns in sorted(notes_on.items()):
        if len(ns) > 1:
            errors.append(f"R3: node `{t}` holds {len(ns)} notes ({', '.join(sorted(ns))}) — a node holds at most one note")
    advisories = [f"{n.fqn}: {w}" for n in sel if (w := tier_body_warning(n.layer, n.type, n.body))]
    return errors, advisories


def main(argv: list[str], root: Path) -> int:
    if not argv or argv[0] != "lint":
        print("usage: apg3d spec lint [--tier requirements|domain|solution]")
        return 2
    tier = None
    if "--tier" in argv:
        tier = argv[argv.index("--tier") + 1]
        if tier not in TIERS:
            raise ValueError(f"--tier must be one of {', '.join(TIERS)} (implementation/global are always in scope)")
    errors, adv = lint(root, tier)
    for e in errors:
        print(f"error: {e}")
    for a in adv:
        print(f"advisory: {a}")
    if errors:
        raise RuntimeError(f"spec lint found {len(errors)} violation(s)")
    print(f"spec lint: ok ({len(adv)} advisories)")
    return 0
