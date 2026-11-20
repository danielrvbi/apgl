"""libgit2 (pygit2) helpers. Like apg, the git CLI is never shelled out to for
state; push/tag are never performed (they remain human-approved acts)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pygit2


def open_repo(path: Path) -> pygit2.Repository | None:
    try:
        gp = pygit2.discover_repository(str(path))
    except pygit2.GitError:
        return None
    return pygit2.Repository(gp) if gp else None


def toplevel(path: Path) -> Path:
    r = open_repo(path)
    if r is None or r.workdir is None:
        return Path(path).resolve()
    return Path(r.workdir).resolve()


def head_sha(repo: pygit2.Repository) -> str | None:
    try:
        return str(repo.head.target)
    except (pygit2.GitError, ValueError):
        return None


def is_clean(repo: pygit2.Repository, ignore_prefixes: tuple[str, ...] = ()) -> bool:
    for path, flags in repo.status().items():
        if flags == pygit2.GIT_STATUS_IGNORED:
            continue
        if ignore_prefixes and path.startswith(ignore_prefixes):
            continue
        return False
    return True


def dirty_paths(repo: pygit2.Repository) -> list[str]:
    return sorted(p for p, f in repo.status().items() if f != pygit2.GIT_STATUS_IGNORED)


class IgnoreProbe:
    def __init__(self, base: Path):
        self.repo = open_repo(base)
        self.base = base

    @lru_cache(maxsize=65536)
    def __call__(self, relpath: str) -> bool:
        if self.repo is None or not relpath:
            return False
        try:
            return self.repo.path_is_ignored(relpath)
        except pygit2.GitError:
            return False
