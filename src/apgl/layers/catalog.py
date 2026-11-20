"""Layer/type catalog and authored-node identities (port of apg `src/layers/catalog.rs`).

A durable node lives at `apg/layers/<layer>/<type>/<name>.json`; its FQN is
`<layer>.<type>.<name>`. The implementation layer holds only attach-only notes
and constraints — its real nodes are the scanned code and 3D assets.
"""

from __future__ import annotations

import re

LAYERS: dict[str, list[str]] = {
    "requirements": ["stakeholder", "user", "requirement", "constraint"],
    "domain": ["group", "actor", "entity", "value", "service", "constraint"],
    "solution": ["system", "container", "component", "person", "role", "constraint"],
    "implementation": ["note", "constraint"],
    "global": ["constraint"],
}
LADDER = ["requirements", "domain", "solution", "implementation", "global"]
TIERS = ["requirements", "domain", "solution"]
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# wire record `type` per node type (the ingestor's spelling)
RECORD_TYPE = {t: t for ts in LAYERS.values() for t in ts}


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


def fqn(layer: str, node_type: str, name: str) -> str:
    return f"{layer}.{node_type}.{name}"


class FqnError(ValueError):
    pass


def parse_fqn(f: str) -> tuple[str, str, str]:
    parts = f.split(".")
    if len(parts) != 3:
        raise FqnError(f"`{f}` is not a node FQN of the form <layer>.<type>.<name>")
    if parts[0] not in LAYERS:
        raise FqnError(f"`{f}` names unknown layer `{parts[0]}`")
    return parts[0], parts[1], parts[2]


def is_authored(f: str) -> bool:
    try:
        parse_fqn(f)
        return True
    except FqnError:
        return False


def tier_index(layer: str) -> int:
    return LADDER.index(layer)
