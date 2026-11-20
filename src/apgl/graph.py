"""In-memory graph assembled by the ingestor and written by the loader.

`nodes`: fqn -> {"label": <table>, <column>: value, ...}
`edges`: rel table -> {(from_fqn, to_fqn): {"properties": {...}, <extra col>: value}}
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .schema import model


@dataclass
class Graph:
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: dict[str, dict[tuple[str, str], dict]] = field(default_factory=dict)

    def add_node(self, fqn: str, label: str, **cols) -> None:
        prev = self.nodes.get(fqn)
        if prev is not None and prev["label"] != label:
            raise ValueError(f"FQN collision: `{fqn}` is both {prev['label']} and {label}")
        if prev is not None:
            prev.update({k: v for k, v in cols.items() if v is not None})
            return
        self.nodes[fqn] = {"label": label, **cols}

    def add_edge(self, rel: str, a: str, b: str, **cols) -> None:
        if rel not in model.REL_TABLES:
            raise ValueError(f"unknown rel table {rel}")
        self.edges.setdefault(rel, {})[(a, b)] = cols

    def label(self, fqn: str) -> str | None:
        n = self.nodes.get(fqn)
        return n["label"] if n else None

    def remove_node(self, fqn: str) -> None:
        self.nodes.pop(fqn, None)

    def prune_edges(self) -> int:
        """Drops every edge with a missing endpoint or a (label, label) pair its
        table does not declare. Returns the number dropped."""
        dropped = 0
        for rel, es in self.edges.items():
            for (a, b) in list(es):
                la, lb = self.label(a), self.label(b)
                if la is None or lb is None or not model.valid_pair(rel, la, lb):
                    del es[(a, b)]
                    dropped += 1
        return dropped

    def count(self, label: str | None = None) -> int:
        if label is None:
            return len(self.nodes)
        return sum(1 for n in self.nodes.values() if n["label"] == label)

    def edge_count(self) -> int:
        return sum(len(v) for v in self.edges.values())
