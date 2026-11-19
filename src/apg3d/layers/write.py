"""Durable layer mutations (port of apg `src/layers/write.rs` + the node/edge commands' core).

Each op assembles the post-mutation node set, validates it (node rules, edge
matrix, pairing, acyclic contains, event targets), and only then writes the
touched node files — both halves of an authored-to-authored edge. Returns the
repo-relative paths written or removed.
"""

from __future__ import annotations

from pathlib import Path

from .. import paths
from .catalog import fqn, is_authored, parse_fqn
from .node_file import NodeFile, load_all, node_path
from .validate import ModelError, validate_model


class Change:
    def __init__(self, root: Path):
        self.root = root
        self.nodes = {n.fqn: n for n in load_all(root)}
        self.touched: set[str] = set()
        self.removed: set[str] = set()
        self.rels: list[str] = []

    def get(self, f: str) -> NodeFile:
        n = self.nodes.get(f)
        if n is None:
            raise ModelError(f"no node `{f}`")
        return n

    def commit(self) -> list[str]:
        validate_model(list(self.nodes.values()))
        out = []
        for f in sorted(self.touched):
            if f in self.nodes:
                n = self.nodes[f]
                p = node_path(self.root, n.layer, n.type, n.name)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(n.to_json())
                out.append(paths.rel(self.root, p))
        for f in sorted(self.removed):
            l, t, nm = parse_fqn(f)
            p = node_path(self.root, l, t, nm)
            if p.exists():
                p.unlink()
            out.append(paths.rel(self.root, p))
        return out


def _props(pairs: dict | None) -> dict:
    return {str(k): str(v) for k, v in (pairs or {}).items()}


def add_node(root: Path, layer: str, node_type: str, name: str, body: str = "", properties: dict | None = None) -> Change:
    ch = Change(root)
    f = fqn(layer, node_type, name)
    if f in ch.nodes:
        raise ModelError(f"`{f}` already exists — use `apg3d node update` to change it or `apg3d node rm` to remove it")
    ch.nodes[f] = NodeFile(layer, node_type, name, body, _props(properties))
    ch.touched.add(f)
    ch.rels.append(paths.rel(root, node_path(root, layer, node_type, name)))
    return ch


def update_node(root: Path, f: str, body: str | None = None, set_props: dict | None = None,
                unset: list[str] | None = None) -> Change:
    ch = Change(root)
    n = ch.get(f)
    if body is not None:
        n.body = body
    n.properties.update(_props(set_props))
    for k in unset or []:
        n.properties.pop(k, None)
    ch.touched.add(f)
    ch.rels.append(paths.rel(root, node_path(root, n.layer, n.type, n.name)))
    return ch


def rm_node(root: Path, f: str) -> Change:
    ch = Change(root)
    n = ch.get(f)
    for e in n.out:
        t = ch.nodes.get(e["target"])
        if t is not None:
            t.in_ = [ie for ie in t.in_ if not (ie["kind"] == e["kind"] and ie["source"] == f)]
            ch.touched.add(t.fqn)
    for e in n.in_:
        s = ch.nodes.get(e["source"])
        if s is not None:
            s.out = [oe for oe in s.out if not (oe["kind"] == e["kind"] and oe["target"] == f)]
            ch.touched.add(s.fqn)
    del ch.nodes[f]
    ch.removed.add(f)
    ch.rels.append(paths.rel(root, node_path(root, n.layer, n.type, n.name)))
    return ch


def _edge_change(root: Path, kind: str, src: str, dst: str, props: dict | None, mode: str) -> Change:
    ch = Change(root)
    s = ch.get(src)
    props = _props(props)
    existing = [e for e in s.out if e["kind"] == kind and e["target"] == dst]
    if mode == "add" and existing:
        raise ModelError(f"edge `{kind}` `{src}` -> `{dst}` already exists — use `apg3d edge update` or `apg3d edge rm`")
    if mode in ("update", "rm") and not existing:
        raise ModelError(f"no edge `{kind}` `{src}` -> `{dst}`")
    s.out = [e for e in s.out if not (e["kind"] == kind and e["target"] == dst)]
    if mode != "rm":
        merged = dict(existing[0]["properties"]) if existing else {}
        merged.update(props)
        s.out.append({"kind": kind, "target": dst, "properties": merged})
    ch.touched.add(src)
    if is_authored(dst):
        t = ch.get(dst)
        t.in_ = [e for e in t.in_ if not (e["kind"] == kind and e["source"] == src)]
        if mode != "rm":
            t.in_.append({"kind": kind, "source": src, "properties": dict(s.out[-1]["properties"])})
        ch.touched.add(dst)
    ch.rels += [paths.rel(root, node_path(root, *parse_fqn(x))) for x in sorted(ch.touched)]
    return ch


def add_edge(root, kind, src, dst, props=None) -> Change:
    return _edge_change(root, kind, src, dst, props, "add")


def update_edge(root, kind, src, dst, props=None) -> Change:
    return _edge_change(root, kind, src, dst, props, "update")


def rm_edge(root, kind, src, dst) -> Change:
    return _edge_change(root, kind, src, dst, None, "rm")
