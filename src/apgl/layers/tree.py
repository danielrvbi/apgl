"""Layer tree -> ingest records (port of apg `src/layers/tree.rs`).

Out-edges are canonical for graph assembly; pairing and the assembled rules are
verified first so a scan can never ingest a violating model.
"""

from __future__ import annotations

from pathlib import Path

from .node_file import NodeFile, load_all
from .validate import check_edge_pairing, validate_assembled_rules


def node_record(n: NodeFile) -> dict:
    r = {"type": n.type, "fqn": n.fqn, "name": n.name, "body": n.body, "properties": dict(n.properties)}
    if n.type == "requirement":
        r.update(id=n.properties.get("id", ""), title=n.name, feature=n.properties.get("feature", ""))
    elif n.type == "note":
        r = {"type": "note", "fqn": n.fqn, "body": n.body, "kind": n.properties.get("kind", ""),
             "properties": dict(n.properties)}
    elif n.type == "group":
        r.update(attribute=n.properties.get("attribute", ""), root=n.properties.get("root", ""))
    elif n.type == "container":
        r.update(kind=n.properties.get("kind", ""))
    return r


def records_for_nodes(nodes: list[NodeFile]) -> list[dict]:
    recs = []
    for n in sorted(nodes, key=lambda n: (n.layer, n.type, n.name)):
        recs.append(node_record(n))
        for e in n.out:
            recs.append({"type": e["kind"], "from": n.fqn, "to": e["target"], "properties": dict(e["properties"])})
    return recs


def ingest_tree(root: Path) -> list[dict]:
    nodes = load_all(root)
    if not nodes:
        return []
    check_edge_pairing(nodes)
    validate_assembled_rules(nodes)
    return records_for_nodes(nodes)
