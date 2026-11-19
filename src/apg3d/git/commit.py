"""Commits through libgit2 (port of apg `src/git/commit.rs`). Never pushes or tags."""

from __future__ import annotations

from pathlib import Path

import pygit2

from .repo import open_repo


def graph_mutation_message(rels: list[str]) -> str:
    return f"apg: graph mutation ({', '.join(rels)})"


def signature(repo: pygit2.Repository) -> pygit2.Signature:
    try:
        return repo.default_signature
    except (KeyError, pygit2.GitError):
        return pygit2.Signature("apg3d", "apg3d@localhost")


def commit_paths(root: Path, rels: list[str], message: str) -> str | None:
    """Stages exactly `rels` (adds present files, removes deleted ones) and commits.
    Returns the new commit sha, or None when nothing changed."""
    repo = open_repo(root)
    if repo is None:
        raise RuntimeError(f"{root} is not inside a git repository")
    wd = Path(repo.workdir)
    idx = repo.index
    idx.read()
    for rel in rels:
        p = (root / rel).resolve()
        rp = p.relative_to(wd.resolve()).as_posix()
        if p.exists():
            idx.add(rp)
        else:
            try:
                idx.remove(rp)
            except (OSError, pygit2.GitError, KeyError):
                pass
    idx.write()
    tree = idx.write_tree()
    try:
        parent = repo.head.target
        if repo[parent].tree_id == tree:
            return None
        parents = [parent]
    except pygit2.GitError:
        parents = []
    sig = signature(repo)
    ref = "HEAD"
    oid = repo.create_commit(ref, sig, sig, message, tree, parents)
    return str(oid)


def head_blob(root: Path, rel: str) -> bytes | None:
    repo = open_repo(root)
    if repo is None:
        return None
    wd = Path(repo.workdir).resolve()
    rp = (root / rel).resolve().relative_to(wd).as_posix()
    try:
        tree = repo.head.peel(pygit2.Commit).tree
        return tree[rp].data
    except (KeyError, pygit2.GitError):
        return None
