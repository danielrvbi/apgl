"""Layout version gate (port of apg `src/version_gate.rs`).

`apg/config.json` carries a tool-managed `version`. Layout-touching operations
(`scan`, `project start`) refuse a layout whose major.minor differs from the
installed apg3d in either direction, or that declares no version. The gate
blocks — it never warns. `apg3d init` is the upgrade act.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import VERSION, paths

FIELD = "version"
UPGRADE_DOC = "apg/migration-guide.md"


class VersionBlocked(RuntimeError):
    pass


def parse_major_minor(v: str) -> tuple[int, int] | None:
    parts = v.strip().split(".")
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return None


def check_version(tool_version: str, layout_version: str | None) -> str | None:
    """None to proceed, else the block kind: unversioned | malformed | older | newer."""
    if layout_version is None:
        return "unversioned"
    mm = parse_major_minor(layout_version)
    if mm is None:
        return "malformed"
    tool = parse_major_minor(tool_version)
    if mm == tool:
        return None
    return "newer" if mm > tool else "older"


def config_version(root: Path) -> str | None:
    try:
        v = json.loads((root / paths.CONFIG).read_text()).get(FIELD)
    except (FileNotFoundError, json.JSONDecodeError, AttributeError):
        return None
    return v if isinstance(v, str) else None


def require_layout_version(root: Path, retry: str) -> None:
    p = root / paths.CONFIG
    if not p.exists():
        raise VersionBlocked(f"refused: {p} does not exist. Fix: run `uv run apg3d init`, then {retry}.")
    lv = config_version(root)
    kind = check_version(VERSION, lv)
    if kind is None:
        return
    msg = {
        "unversioned": f"refused: {p} declares no layout version. Fix: run `uv run apg3d init`, then {retry}.",
        "malformed": f"refused: {p} declares layout version `{lv}`, which is not a valid version. Fix: run `uv run apg3d init`, then {retry}.",
        "older": f"refused: {p} declares layout version {lv}, but this apg3d is {VERSION}; the layout predates this apg3d line. Fix: re-run `uv run apg3d init` (idempotent), then {retry}.",
        "newer": f"refused: {p} declares layout version {lv}, but this apg3d is {VERSION}; the layout was written by a NEWER apg3d. Fix: `uv lock --upgrade-package apg3d && uv sync`, then re-run `uv run apg3d init`, then {retry}.",
    }[kind]
    raise VersionBlocked(f"{msg} See {UPGRADE_DOC}.")


def ensure_config_version(root: Path, version: str = VERSION) -> bool:
    p = root / paths.CONFIG
    d = json.loads(p.read_text())
    if not isinstance(d, dict):
        raise ValueError(f"{p} must be a JSON object")
    if d.get(FIELD) == version:
        return False
    d[FIELD] = version
    p.write_text(json.dumps(d, indent=2) + "\n")
    return True
