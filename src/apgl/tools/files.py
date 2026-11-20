"""opencode tools: path-scoped delete/move/copy (ports of apg_rm/apg_mv/apg_cp).

The TS shim asserts every path (source AND destination) against opencode's
permission engine as an `edit` before calling here, so an implementer's
worktree-rooted edit grants decide what it may remove/move/copy. This side
refuses anything outside the project root or inside the graph-state paths.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .. import paths
from . import Call, ToolError, s, tool

PROTECTED = (paths.TRANS, paths.LAYERS, ".git")


def _safe(c: Call, key: str) -> Path:
    p = Path(c.need(key))
    p = (p if p.is_absolute() else c.root / p).resolve()
    try:
        rel = p.relative_to(c.root.resolve()).as_posix()
    except ValueError:
        raise ToolError(f"{p} is outside the project {c.root}") from None
    if any(rel == x or rel.startswith(x + "/") for x in PROTECTED):
        raise ToolError(f"{rel} is graph state (or git) — never touched by the fs tools")
    return p


@tool("apg_rm", "Delete a file or directory inside the project (a `deletes` task). Paths are asserted against your edit grants.",
      {"path": s("path to delete", True)}, fs_paths=["path"])
def apg_rm(c: Call):
    p = _safe(c, "path")
    if not p.exists():
        raise ToolError(f"{p} does not exist")
    shutil.rmtree(p) if p.is_dir() else p.unlink()
    return f"removed {paths.rel(c.root, p)}"


@tool("apg_mv", "Move/rename a file or directory inside the project (a `moves`/`renames` task). Source and destination are both asserted.",
      {"source": s("source path", True), "destination": s("destination path", True)}, fs_paths=["source", "destination"])
def apg_mv(c: Call):
    a, b = _safe(c, "source"), _safe(c, "destination")
    if not a.exists():
        raise ToolError(f"{a} does not exist")
    if b.exists():
        raise ToolError(f"{b} exists — refusing to overwrite")
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(a), str(b))
    return f"moved {paths.rel(c.root, a)} -> {paths.rel(c.root, b)}"


@tool("apg_cp", "Copy a file or directory inside the project. Source and destination are both asserted.",
      {"source": s("source path", True), "destination": s("destination path", True)}, fs_paths=["source", "destination"])
def apg_cp(c: Call):
    a, b = _safe(c, "source"), _safe(c, "destination")
    if not a.exists():
        raise ToolError(f"{a} does not exist")
    if b.exists():
        raise ToolError(f"{b} exists — refusing to overwrite")
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(a, b) if a.is_dir() else shutil.copy2(a, b)
    return f"copied {paths.rel(c.root, a)} -> {paths.rel(c.root, b)}"
