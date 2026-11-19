"""Single-writer session: caller-owned durable mutation (port of apg `src/session.rs`).

    apg3d session start | status | save | end | abort

A session is the journal `apg/.trans/session.json` plus an exclusive flock held
for each mutation. Durable mutations (`apg3d node|edge ...`) land on disk at
once (validated) and are journaled; `save` commits exactly the journaled files
as ONE commit `apg: graph mutation (<paths>)`; `abort` restores every journaled
file to HEAD; `end` refuses while unsaved mutations exist. Mutations are legal
only inside a project worktree (`apg/.worktrees/<name>`) — main changes only
through `apg3d project merge` — unless apg/config.json sets
`"allow_main_mutations": true`.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from . import paths

STATE = "apg/.trans/session.json"
LOCK = "apg/.trans/session.lock"


class SessionError(RuntimeError):
    pass


def state_path(root: Path) -> Path:
    return root / STATE


def is_live(root: Path) -> bool:
    return state_path(root).exists()


def client(root: Path):
    return None  # queries read the DB directly; mutations keep it in sync


def load(root: Path) -> dict:
    try:
        return json.loads(state_path(root).read_text())
    except FileNotFoundError:
        raise SessionError("no live session — run `apg3d session start` (apg_session action=start) first") from None


def _store(root: Path, st: dict) -> None:
    p = state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, indent=2) + "\n")


def project_of(root: Path) -> str | None:
    parts = root.resolve().parts
    if len(parts) >= 3 and parts[-3:-1] == ("apg", ".worktrees"):
        return parts[-1]
    return None


def require_mutable(root: Path) -> None:
    if project_of(root) is not None:
        return
    from .config import ApgConfig
    if ApgConfig.load(root).raw.get("allow_main_mutations"):
        return
    raise SessionError(f"refused: {root} is the main checkout — durable mutations happen only inside a project "
                       "worktree (`apg3d project start <name>`, then operate in apg/.worktrees/<name>); "
                       "main changes only through `apg3d project merge`")


def start(root: Path) -> str:
    from .git.repo import open_repo
    if open_repo(root) is None:
        raise SessionError(f"{root} is not a git repository — sessions commit their mutations")
    require_mutable(root)
    if is_live(root):
        st = load(root)
        raise SessionError(f"a session is already live (started {st['started']}, {len(st['files'])} unsaved files)")
    _store(root, {"started": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "pid": os.getpid(),
                  "files": [], "saves": []})
    return f"session started in {root}"


def status(root: Path) -> str:
    if not is_live(root):
        return "no live session"
    st = load(root)
    return json.dumps({"live": True, **st}, indent=2)


@contextmanager
def mutation(root: Path):
    """Context for one durable mutation: holds the writer lock, yields a recorder."""
    st = load(root)
    require_mutable(root)
    lp = root / LOCK
    with lp.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            rec: list[str] = []
            yield rec
            st = load(root)
            st["files"] = sorted(set(st["files"]) | set(rec))
            _store(root, st)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def save(root: Path) -> str:
    from .git.commit import commit_paths, graph_mutation_message
    st = load(root)
    if not st["files"]:
        return "nothing to save"
    sha = commit_paths(root, st["files"], graph_mutation_message(st["files"]))
    st["saves"].append({"sha": sha, "files": st["files"]})
    n = len(st["files"])
    st["files"] = []
    _store(root, st)
    # The commit carries exactly the layer files already projected into the graphs:
    # re-anchor their Scan rows so freshness gates agree with the new HEAD.
    from .config import ApgConfig
    from .scan import reanchor
    for t in ApgConfig.load(root).targets:
        db = paths.db_path(root, t.name)
        if db.exists():
            reanchor(root, db)
    return f"saved {n} files in {sha[:12] if sha else '(no change)'}"


def end(root: Path) -> str:
    st = load(root)
    if st["files"]:
        raise SessionError(f"refused: {len(st['files'])} unsaved files ({', '.join(st['files'])}) — save or abort first")
    state_path(root).unlink()
    return "session ended"


def abort(root: Path) -> str:
    from .git.commit import head_blob
    st = load(root)
    for rel in st["files"]:
        p = root / rel
        blob = head_blob(root, rel)
        if blob is None:
            p.unlink(missing_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(blob)
    n = len(st["files"])
    state_path(root).unlink()
    from .layers.sync import resync
    resync(root)
    return f"session aborted ({n} files restored)"


def main(argv: list[str], root: Path) -> int:
    if not argv or argv[0] not in ("start", "status", "save", "end", "abort"):
        print("usage: apg3d session start|status|save|end|abort")
        return 2
    print({"start": start, "status": status, "save": save, "end": end, "abort": abort}[argv[0]](root))
    return 0
