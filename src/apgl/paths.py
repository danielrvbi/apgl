"""Layout constants and project-root discovery.

Everything apgl owns lives under the project: the committed `apg/` layout
(config + layer files), the gitignored transient `apg/.trans/` (graph DBs,
plans, feedback, session socket), `apg/.worktrees/` (project worktrees) and
`apg/.scratch/` (research notes). Nothing is ever read from or written to the
user's home directory.
"""

from __future__ import annotations

import os
from pathlib import Path

APG = "apg"
CONFIG = "apg/config.json"
LAYERS = "apg/layers"
TRANS = "apg/.trans"
WORKTREES = "apg/.worktrees"
SCRATCH = "apg/.scratch"
GRAPHS = "apg/.trans/graphs"
PLANS = "apg/.trans/plans"
MIGRATION_GUIDE = "apg/migration-guide.md"
MANIFEST = ".opencode/apgl-manifest.json"
LEGACY_MANIFEST = ".opencode/apg3d-manifest.json"  # pre-rename installs (apg3d 0.1)

GITIGNORE_ENTRIES = ["apg/.trans/", "apg/.worktrees/", "apg/.scratch/"]


def env(name: str, default: str | None = None) -> str | None:
    """`APGL_<name>`, falling back to the pre-rename `APG3D_<name>`."""
    return os.environ.get(f"APGL_{name}") or os.environ.get(f"APG3D_{name}") or default


class NoProject(RuntimeError):
    pass


def find_root(start: str | os.PathLike | None = None) -> Path:
    """Walks up from `start` (default cwd) to the nearest dir holding `apg/config.json`."""
    d = Path(start or os.getcwd()).resolve()
    for cand in [d, *d.parents]:
        if (cand / CONFIG).is_file():
            return cand
    raise NoProject(
        f"no apgl project at or above {d} (no {CONFIG}). Fix: run `uv run apgl init` in the project root."
    )


def graph_dir(root: Path, target: str) -> Path:
    return root / GRAPHS / target


def db_path(root: Path, target: str) -> Path:
    return graph_dir(root, target) / "db.lbug"


def rel(root: Path, p: str | os.PathLike) -> str:
    """Repo-relative POSIX spelling of `p` (absolute or relative to root)."""
    pp = Path(p)
    if not pp.is_absolute():
        pp = root / pp
    try:
        return pp.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return pp.as_posix()
