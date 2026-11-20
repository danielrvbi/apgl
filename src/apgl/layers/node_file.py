"""Node-file I/O (port of apg `src/layers/node_file.rs`).

    {"layer","type","name","body","properties":{str:str},
     "out":[{"kind","target","properties"}], "in":[{"kind","source","properties"}]}

Both halves of an authored-to-authored edge are stored, one in each endpoint's
file; an edge to code/3D (implemented-by, details, applies-to) has only the
spec-side half.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths
from .catalog import LAYERS, FqnError, fqn, valid_name


@dataclass
class NodeFile:
    layer: str
    type: str
    name: str
    body: str = ""
    properties: dict = field(default_factory=dict)
    out: list = field(default_factory=list)  # [{"kind","target","properties"}]
    in_: list = field(default_factory=list)  # [{"kind","source","properties"}]

    @property
    def fqn(self) -> str:
        return fqn(self.layer, self.type, self.name)

    def to_json(self) -> str:
        d = {"layer": self.layer, "type": self.type, "name": self.name, "body": self.body,
             "properties": dict(sorted(self.properties.items())),
             "out": sorted(self.out, key=lambda e: (e["kind"], e["target"])),
             "in": sorted(self.in_, key=lambda e: (e["kind"], e["source"]))}
        return json.dumps(d, indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, d: dict) -> "NodeFile":
        norm = lambda es, end: [{"kind": e["kind"], end: e[end], "properties": dict(e.get("properties") or {})}
                                for e in es or []]
        return cls(d["layer"], d["type"], d["name"], d.get("body", ""), dict(d.get("properties") or {}),
                   norm(d.get("out"), "target"), norm(d.get("in"), "source"))


def node_path(root: Path, layer: str, node_type: str, name: str) -> Path:
    return root / paths.LAYERS / layer / node_type / f"{name}.json"


def read_node(root: Path, layer: str, node_type: str, name: str) -> NodeFile:
    p = node_path(root, layer, node_type, name)
    try:
        return NodeFile.from_dict(json.loads(p.read_text()))
    except FileNotFoundError:
        raise FileNotFoundError(f"no node file at {paths.rel(root, p)}") from None


def write_node(root: Path, n: NodeFile) -> Path:
    if n.layer not in LAYERS:
        raise FqnError(f"unknown layer `{n.layer}`")
    if not valid_name(n.name):
        raise ValueError(f"node name `{n.name}` is invalid — the name allowlist is [a-z0-9][a-z0-9-]* (refused, never sanitized)")
    p = node_path(root, n.layer, n.type, n.name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(n.to_json())
    return p


def load_all(root: Path) -> list[NodeFile]:
    out = []
    base = root / paths.LAYERS
    for layer, types in LAYERS.items():
        for t in types:
            d = base / layer / t
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.json")):
                try:
                    nf = NodeFile.from_dict(json.loads(f.read_text()))
                except (json.JSONDecodeError, KeyError) as e:
                    raise ValueError(f"{paths.rel(root, f)}: bad node file: {e}") from None
                if (nf.layer, nf.type, nf.name) != (layer, t, f.stem):
                    raise ValueError(f"node file {paths.rel(root, f)}: layer/type/name fields must match the path segments")
                out.append(nf)
    return out
