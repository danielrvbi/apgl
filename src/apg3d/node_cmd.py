"""`apg3d node add|update|rm <layer> <type> <name> [--body B] [--prop k=v]... [--unset k]...`
   `apg3d edge add|update|rm <kind> <from-fqn> <to-fqn> [--prop k=v]...`

Durable layer mutations (port of apg `src/node_cmd.rs`). Each requires a live
session in a project worktree, is validated against the whole post-mutation
model, is journaled for the session's single save commit, and is re-projected
into every built target graph.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from . import session
from .layers import write
from .layers.catalog import fqn
from .layers.sync import resync
from .spec_lint import tier_body_warning


def _kv(items: list[str]) -> dict:
    out = {}
    for kv in items or []:
        if "=" not in kv:
            raise ValueError(f"--prop expects key=value, got {kv!r}")
        k, v = kv.split("=", 1)
        out[k] = v
    return out


def apply(root: Path, change: write.Change) -> list[str]:
    with session.mutation(root) as rec:
        rels = change.commit()
        rec.extend(rels)
    resync(root)
    return rels


def main(argv: list[str], root: Path) -> int:
    which, rest = argv[0], argv[1:]
    p = argparse.ArgumentParser(prog=f"apg3d {which}")
    p.add_argument("action", choices=["add", "update", "rm"])
    if which == "node":
        p.add_argument("layer")
        p.add_argument("type")
        p.add_argument("name")
        p.add_argument("--body")
        p.add_argument("--unset", action="append", default=[])
    else:
        p.add_argument("kind")
        p.add_argument("source")
        p.add_argument("target")
    p.add_argument("--prop", action="append", default=[])
    a = p.parse_args(rest)
    if which == "node":
        f = fqn(a.layer, a.type, a.name)
        if a.action == "add":
            ch = write.add_node(root, a.layer, a.type, a.name, a.body or "", _kv(a.prop))
        elif a.action == "update":
            ch = write.update_node(root, f, a.body, _kv(a.prop), a.unset)
        else:
            ch = write.rm_node(root, f)
        rels = apply(root, ch)
        print(f"{a.action} {f}: {', '.join(rels)}")
        if a.action != "rm":
            n = ch.nodes[f]
            w = tier_body_warning(n.layer, n.type, n.body)
            if w:
                print(f"advisory: {f}: {w}")
    else:
        if a.action == "add":
            ch = write.add_edge(root, a.kind, a.source, a.target, _kv(a.prop))
        elif a.action == "update":
            ch = write.update_edge(root, a.kind, a.source, a.target, _kv(a.prop))
        else:
            ch = write.rm_edge(root, a.kind, a.source, a.target)
        rels = apply(root, ch)
        print(f"{a.action} {a.kind} {a.source} -> {a.target}: {', '.join(rels)}")
    return 0
