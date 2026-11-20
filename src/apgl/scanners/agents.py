"""The `agent` frontend (port of apg `agentfrontend`): `.opencode/agents/*.md` definitions.

One `module` (`.opencode/agents`), and per definition one `file` + one `agent`
record (extension-stripped stem, line span). The ingestor renders `agent.<stem>`.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .common import Emitter, parse_args

DIR = ".opencode/agents"


def main(argv=None) -> int:
    a = parse_args(argv)
    root = Path(a.dir).resolve()
    if a.targets and Path(a.targets).exists():
        cands = [Path(l.strip()) for l in Path(a.targets).read_text().splitlines() if l.strip()]
    else:
        cands = sorted((root / DIR).glob("*.md"))
    defs = []
    for p in cands:
        try:
            rel = p.resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        name = rel[len(DIR) + 1:] if rel.startswith(DIR + "/") else None
        if not name or "/" in name or not p.is_file():
            continue
        lines = max(1, len(p.read_text(errors="replace").splitlines()))
        defs.append((rel, p.stem, lines))
    if not defs:
        return 0
    emit = Emitter(a.id_prefix)
    emit({"type": "module", "fqn": DIR})
    for rel, stem, lines in sorted(defs):
        emit({"type": "file", "path": rel, "parent": DIR, "start_line": 1, "end_line": lines})
        emit({"type": "agent", "name": stem, "path": rel, "start_line": 1, "end_line": lines})
    return 0


if __name__ == "__main__":
    sys.exit(main())
