"""`apgl project start|verify|merge|delete|list <name>` (port of apg `src/project_cmd/`).

One project = one branch + one worktree at `apg/.worktrees/<name>`. Main is
never edited directly; it changes only through `merge` (verify gate, git merge,
rebuild main's graphs, remove worktree + branch).
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pygit2

from .. import paths, version_gate
from ..git.repo import is_clean, open_repo

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
TRANS_SKIP = {"session.json", "session.lock", "specs.lock", "blender-home"}


class ProjectError(RuntimeError):
    pass


def _main(root: Path) -> tuple[pygit2.Repository, Path]:
    repo = open_repo(root)
    if repo is None:
        raise ProjectError(f"{root} is not a git repository")
    if "/worktrees/" in Path(repo.path).as_posix():
        raise ProjectError("refused: project commands are main-checkout operations — run them from the main checkout, "
                           "not from inside a project worktree")
    return repo, Path(repo.workdir).resolve()


def wt_dir(main: Path, name: str) -> Path:
    return main / paths.WORKTREES / name


def _branch(repo: pygit2.Repository) -> str | None:
    if repo.head_is_unborn or repo.head_is_detached:
        return None
    return repo.head.shorthand


def _clean(repo) -> bool:
    return is_clean(repo)


def fresh(root: Path, target: str) -> bool:
    from ..query import open_db, run
    try:
        db, c = open_db(root, target)
        _, rows = run(c, "MATCH (s:Scan) RETURN s.git_sha, s.git_clean")
        del c, db
    except FileNotFoundError:
        return False
    repo = open_repo(root)
    return bool(rows) and rows[0][0] == str(repo.head.target) and rows[0][1] == "true"


FLOWS = ("full", "lite")


def start(root: Path, name: str, flow: str = "full") -> str:
    if flow not in FLOWS:
        raise ProjectError(f"flow `{flow}` is invalid — use one of: {', '.join(FLOWS)}")
    repo, main = _main(root)
    if not NAME_RE.match(name):
        raise ProjectError(f"project name `{name}` is invalid — the allowlist is [a-z0-9][a-z0-9-]*")
    if repo.head_is_unborn:
        raise ProjectError("refused: the main checkout has no commits yet. Fix: commit an initial state first.")
    if _branch(repo) is None:
        raise ProjectError("refused: the main checkout is on a detached HEAD — check out the default branch first.")
    version_gate.require_layout_version(main, f"re-run `apgl project start {name}`")
    d = wt_dir(main, name)
    if d.exists() and name in repo.list_worktrees():
        return f"Project `{name}` is already active at {d}"
    if name in repo.branches.local:
        raise ProjectError(f"refused: branch `{name}` already exists. Fix: pick another name, or `apgl project delete {name}`.")
    if not _clean(repo):
        raise ProjectError("refused: the main checkout is dirty — a project must branch off a clean default. "
                           "Fix: commit or stash your changes, then re-run.")
    from ..config import ApgConfig
    cfg = ApgConfig.load(main)
    stale = [t.name for t in cfg.targets if paths.db_path(main, t.name).exists() and not fresh(main, t.name)]
    built = [t.name for t in cfg.targets if paths.db_path(main, t.name).exists()]
    if not built or stale:
        raise ProjectError(f"refused: the main checkout's scan is {'stale for ' + ', '.join(stale) if stale else 'missing'} — "
                           "a project copies main's graphs. Fix: run `apgl scan --all` in the main checkout (the `apg_scan` tool with all targets), then re-run `apg_project start`.")
    if not repo.path_is_ignored(f"{paths.WORKTREES}/{name}"):
        raise ProjectError(f"refused: {paths.WORKTREES}/ is not gitignored. Fix: re-run `apgl init` (scaffolds the entries) and commit .gitignore.")
    head = repo.head.peel(pygit2.Commit)
    br = repo.branches.local.create(name, head)
    d.parent.mkdir(parents=True, exist_ok=True)
    repo.add_worktree(name, str(d), br)
    _copy_trans(main / paths.TRANS, d / paths.TRANS)
    (d / paths.SCRATCH).mkdir(parents=True, exist_ok=True)
    (d / paths.SCRATCH / "flow").write_text(flow + "\n")
    return f"Project `{name}` started at {d} (flow: {flow}; recorded in {paths.SCRATCH}/flow)"


def flow_of(main: Path, name: str) -> str:
    """The flow recorded at `start` (`full` for projects started before flows existed)."""
    f = wt_dir(main, name) / paths.SCRATCH / "flow"
    return f.read_text().strip() if f.exists() else "full"


def _copy_trans(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        return
    for e in src.iterdir():
        if e.name in TRANS_SKIP or e.name.startswith(".load-"):
            continue
        if e.is_dir():
            shutil.copytree(e, dst / e.name, dirs_exist_ok=True)
        else:
            shutil.copy2(e, dst / e.name)


def verify(root: Path, name: str) -> str:
    repo, main = _main(root)
    d = wt_dir(main, name)
    if not d.is_dir():
        raise ProjectError(f"no project `{name}` (expected worktree {d})")
    from ..plan_cmd import PlanError, verify as plan_verify
    from ..spec_lint import lint
    errors, _ = lint(d, merge_strength=True)
    problems = ["merge-strength validation failed:\n  " + "\n  ".join(errors)] if errors else []
    try:
        msg = plan_verify(d, name)
    except PlanError as e:
        problems.append(str(e))
    if problems:
        raise ProjectError("\n".join(problems))
    return f"{msg}\nproject `{name}` verified (merge strength)"


def merge(root: Path, name: str, rebuild: bool = True) -> str:
    repo, main = _main(root)
    br = _branch(repo)
    if br is None:
        raise ProjectError("refused: the main checkout is not on a branch.")
    if br == name:
        raise ProjectError(f"refused: branch `{name}` is the main checkout's current branch.")
    d = wt_dir(main, name)
    if name not in repo.branches.local or not d.is_dir():
        raise ProjectError(f"no project `{name}`. Fix: `apgl project start {name}` from the main checkout.")
    if not _clean(repo):
        raise ProjectError("refused: the main checkout is dirty — the merge rewrites it. Commit or stash first.")
    from .. import session
    if session.is_live(d):
        raise ProjectError(f"refused: a live session in {d} — save and end it first (`apgl session save`, `apgl session end`).")
    wrepo = open_repo(d)
    if not is_clean(wrepo):
        raise ProjectError(f"refused: project worktree {d} has uncommitted changes — commit them (one commit per task) first.")
    verdict = verify(main, name)
    ours = repo.head.peel(pygit2.Commit)
    theirs = repo.branches.local[name].peel(pygit2.Commit)
    if ours.id == theirs.id:
        raise ProjectError(f"nothing to merge: project `{name}` has no commits beyond `{br}`.")
    base = repo.merge_base(ours.id, theirs.id)
    msg = f"Merge project {name} (verify gate passed)"
    if base == ours.id:
        repo.lookup_reference(f"refs/heads/{br}").set_target(theirs.id, msg)
        repo.checkout_head(strategy=pygit2.GIT_CHECKOUT_FORCE)
    else:
        idx = repo.merge_commits(ours, theirs)
        if idx.conflicts is not None:
            raise ProjectError(f"refused: merging `{name}` into `{br}` conflicts. Fix: rebase `{name}` onto `{br}` (inside the worktree), then re-run.")
        tree = idx.write_tree(repo)
        from ..git.commit import signature
        sig = signature(repo)
        repo.create_commit("HEAD", sig, sig, msg, tree, [ours.id, theirs.id])
        repo.checkout_head(strategy=pygit2.GIT_CHECKOUT_FORCE)
    _remove(repo, main, name)
    out = [verdict, f"Merged project `{name}` into `{br}`."]
    if rebuild:
        from ..scan import cmd_scan
        out += list(cmd_scan(main, all_targets=True))
    return "\n".join(out)


def _remove(repo, main: Path, name: str) -> None:
    d = wt_dir(main, name)
    shutil.rmtree(d, ignore_errors=True)
    if name in repo.list_worktrees():
        repo.lookup_worktree(name).prune(True)
    if name in repo.branches.local:
        repo.branches.local.delete(name)


def delete(root: Path, name: str, force: bool = False) -> str:
    repo, main = _main(root)
    if name not in repo.branches.local and not wt_dir(main, name).exists():
        raise ProjectError(f"no project `{name}`")
    if name in repo.branches.local and not force:
        theirs = repo.branches.local[name].peel(pygit2.Commit).id
        ours = repo.head.peel(pygit2.Commit).id
        if repo.merge_base(ours, theirs) != theirs:
            raise ProjectError(f"refused: project `{name}` has unmerged commits — `apgl project merge {name}`, or delete with --force to discard them.")
    _remove(repo, main, name)
    return f"Deleted project `{name}`."


def list_projects(root: Path) -> str:
    repo, main = _main(root)
    out = ["project,worktree,branch_exists,flow"]
    for n in sorted(repo.list_worktrees()):
        out.append(f"{n},{wt_dir(main, n)},{n in repo.branches.local},{flow_of(main, n)}")
    return "\n".join(out)


def main(argv: list[str], root: Path) -> int:
    if not argv or argv[0] not in ("start", "verify", "merge", "delete", "list"):
        print("usage: apgl project start <name> [--flow lite|full] | verify|merge|delete <name> | list")
        return 2
    act = argv[0]
    if act == "list":
        print(list_projects(root))
        return 0
    if len(argv) < 2:
        print(f"usage: apgl project {act} <name>")
        return 2
    name = argv[1]
    if act == "start":
        flow = "full"
        if "--flow" in argv[2:]:
            i = argv.index("--flow", 2)
            if i + 1 >= len(argv):
                raise ProjectError(f"--flow needs a value: one of {', '.join(FLOWS)}")
            flow = argv[i + 1]
        print(start(root, name, flow))
    elif act == "verify":
        print(verify(root, name))
    elif act == "merge":
        print(merge(root, name, rebuild="--no-rebuild" not in argv))
    else:
        print(delete(root, name, force="--force" in argv))
    return 0
