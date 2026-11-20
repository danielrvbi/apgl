"""The transient store (port of apg `src/specs.rs`): plans and feedback live in
gitignored JSONL under the checkout's `apg/.trans/` and die with the branch.

  apg/.trans/plans/<project>.jsonl      plan, phases, tasks, planned nodes, task edges, plan feedback
  apg/.trans/<layer>/<project>.jsonl    feedback on durable layer nodes (and implementation = code/3D)
"""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from pathlib import Path

from . import paths
from .layers.catalog import LAYERS

MIRROR_LAYERS = list(LAYERS)  # requirements, domain, solution, implementation, global


def plan_path(root: Path, project: str) -> Path:
    return root / paths.PLANS / f"{project}.jsonl"


def mirror_path(root: Path, layer: str, project: str) -> Path:
    return root / paths.TRANS / layer / f"{project}.jsonl"


def project_files(root: Path, project: str) -> list[Path]:
    return [plan_path(root, project)] + [mirror_path(root, l, project) for l in MIRROR_LAYERS]


def read_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for i, line in enumerate(p.read_text().splitlines(), 1):
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{p}:{i}: bad record: {e}") from None
    return out


def write_jsonl(p: Path, recs: list[dict]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in recs))
    tmp.replace(p)


def all_files(root: Path) -> list[Path]:
    out = sorted((root / paths.PLANS).glob("*.jsonl"))
    for l in MIRROR_LAYERS:
        out += sorted((root / paths.TRANS / l).glob("*.jsonl"))
    return out


def transient_records(root: Path) -> list[dict]:
    recs: list[dict] = []
    for f in all_files(root):
        recs.extend(read_jsonl(f))
    return recs


@contextmanager
def store_lock(root: Path):
    p = root / paths.TRANS / "specs.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
