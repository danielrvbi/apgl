"""`apgl scan` — targeted scan of one (or every) configured target into its own graph.

Port of apg `src/scan.rs`, re-shaped around named targets: a target's include
globs decide the ONLY trees walked (never the whole repo), its exclude globs and
the repo .gitignore prune them, and its graph lands at
`apg/.trans/graphs/<target>/db.lbug`. Frontends follow apg's contract and are
spawned once per stream with a `--targets` file listing exactly the target's
files for that stream. The authored layers and transient plans/feedback are
chained after the scanned records, as in apg.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import paths, version_gate
from .config import ApgConfig, Target, matches_glob
from .frontends import DEFAULT_AUTO, Frontend, all_frontends
from .git import repo as gitrepo
from .ingest import SCAN_HEAD, IngestOptions, ingest
from .load.full import build_db

SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", ".worktrees", ".trans"}
LOG = "apg/.trans/apg-frontend.log"


class PartialGraph(RuntimeError):
    pass


@contextmanager
def scan_lock(root: Path):
    p = root / paths.TRANS / "specs.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def target_files(root: Path, target: Target, excludes: list[str], ignored) -> list[str]:
    """Repo-relative files the target covers: walk only the include roots."""
    out: set[str] = set()
    for r in target.roots():
        start = root / r if r else root
        if start.is_file():
            cands = [start]
        elif start.is_dir():
            cands = []
            for dirpath, dirnames, filenames in os.walk(start):
                rel_dir = Path(dirpath).relative_to(root).as_posix()
                keep = []
                for d in dirnames:
                    rd = f"{rel_dir}/{d}" if rel_dir != "." else d
                    if d in SKIP_DIRS or rd == "apg" or rd.startswith("apg/"):
                        continue
                    if d.startswith(".") and not any(_include_could_enter(g, rd) for g in target.include):
                        continue
                    if ignored(rd + "/") or ignored(rd):
                        continue
                    keep.append(d)
                dirnames[:] = keep
                cands.extend(Path(dirpath) / f for f in filenames)
        else:
            continue
        for p in cands:
            rel = p.relative_to(root).as_posix()
            if rel == "apg" or rel.startswith("apg/"):
                continue
            if not target.admits(rel) or any(matches_glob(g, rel) for g in excludes):
                continue
            if ignored(rel):
                continue
            out.add(rel)
    return sorted(out)


def _include_could_enter(glob: str, reldir: str) -> bool:
    return glob.startswith(reldir + "/") or glob == reldir


def content_key(root: Path, files: list[str], extra: list[Path]) -> str:
    h = hashlib.sha256()
    for rel in files:
        p = root / rel
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        h.update(rel.encode() + b"\0")
        h.update(_file_digest(p, st).encode() + b"\0")
    for d in extra:
        if d.is_dir():
            for p in sorted(d.rglob("*")):
                if p.is_file():
                    h.update(p.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
        elif d.is_file():
            h.update(d.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(d.read_bytes()).digest())
    return h.hexdigest()


_DIGESTS: dict[tuple[str, int, int], str] = {}


def _file_digest(p: Path, st) -> str:
    k = (str(p), st.st_size, st.st_mtime_ns)
    d = _DIGESTS.get(k)
    if d is None:
        hh = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                hh.update(chunk)
        d = _DIGESTS[k] = hh.hexdigest()
    return d


def recorded_key(db: Path) -> str | None:
    if not db.exists():
        return None
    try:
        import ladybug as lb
        from .lbdb import database
        d = database(db, read_only=True)
        c = lb.Connection(d)
        r = c.execute(f"MATCH (s:Scan {{fqn: '{SCAN_HEAD}'}}) RETURN s.content_key")
        v = r.get_next()[0] if r.has_next() else None
        del c, d
        return v
    except Exception:
        return None


def reanchor(root: Path, db: Path) -> None:
    """Refresh the Scan row's git state when the content is unchanged (a commit
    elsewhere moved HEAD), so freshness gates agree with the tree."""
    repo = gitrepo.open_repo(root)
    if repo is None:
        return
    import ladybug as lb
    from .lbdb import database
    d = database(db)
    c = lb.Connection(d)
    c.execute(f"MATCH (s:Scan {{fqn: '{SCAN_HEAD}'}}) SET s.git_sha = $sha, s.git_clean = $clean",
              {"sha": gitrepo.head_sha(repo), "clean": "true" if gitrepo.is_clean(repo) else "false"})
    del c, d


def select_frontends(target: Target, files: list[str], fes: dict[str, Frontend], languages: list[str]) -> list[Frontend]:
    wanted = languages or target.scanners
    if wanted:
        missing = [l for l in wanted if l not in fes]
        from .config import THREED_SCANNERS
        gated = [l for l in missing if l in THREED_SCANNERS]
        if gated:
            raise ValueError(f"target {target.name}: scanners {', '.join(gated)} belong to the `3d` bundle; enable it "
                             f"with `uv run apgl init --bundle 3d` (and `uv add --dev 'apgl[3d]'`)")
        if missing:
            raise ValueError(f"target {target.name}: no frontend for {', '.join(missing)} "
                             f"(available: {', '.join(sorted(fes))}; set apg/config.json `frontend_dir` for apg's code frontends)")
        return [fes[l] for l in wanted]
    auto = [fes[l] for l in fes if l != "agent" and any(fes[l].wants(f) for f in files)]
    return auto or [fes[l] for l in DEFAULT_AUTO if l in fes]


def agent_files(root: Path) -> list[str]:
    d = root / ".opencode" / "agents"
    return sorted(f".opencode/agents/{p.name}" for p in d.glob("*.md")) if d.is_dir() else []


def _spawn(fe: Frontend, root: Path, mine: list[str], excludes: list[str], log, extra: list[str] = (),
           target: str | None = None) -> tuple[list[dict], str | None]:
    cmd = fe.command()
    if cmd is None:
        return [], f"{fe.lang}: frontend not installed"
    with tempfile.NamedTemporaryFile("w", suffix=".targets", delete=False) as tf:
        tf.write("".join(str(root / f) + "\n" for f in mine))
        targets = tf.name
    try:
        argv = [*cmd, str(root), "--id-prefix", fe.id_prefix or f"{fe.lang}_", *fe.stream_args, "--targets", targets,
                *extra, *excludes]
        env = {**os.environ, "APGL_TARGET": target} if target else None  # per-target scanner options
        proc = subprocess.run(argv, capture_output=True, text=True, cwd=root, env=env)
    finally:
        os.unlink(targets)
    if proc.stderr.strip():
        log(f"[{fe.lang}] {proc.stderr.strip()}")
    if proc.returncode != 0:
        return [], f"{fe.lang}: exit {proc.returncode}"
    return [json.loads(l) for l in proc.stdout.splitlines() if l.strip()], None


def run_frontend(fe: Frontend, root: Path, files: list[str], excludes: list[str], log,
                 stats: dict | None = None, target: str | None = None) -> tuple[list[dict], str | None]:
    from . import incremental as inc
    mine = [f for f in files if fe.wants(f)]
    if not mine:
        return [], None
    if not fe.per_file:
        extra = ["--cache-dir", str(inc.facts_root(root) / fe.lang), "--cache-key", inc.cache_key(fe.lang)]
        return _spawn(fe, root, mine, excludes, log, extra if not fe.builtin else [], target=target)
    store = inc.FactStore(root, fe.lang)
    digests = {f: inc.file_digest(root / f) for f in mine}
    groups: dict[str, list[dict]] = {}
    misses = []
    for f in mine:
        hit = store.get(digests[f])
        if hit is None:
            misses.append(f)
        else:
            groups[f] = hit
    if misses:
        recs, err = _spawn(fe, root, misses, excludes, log, target=target)
        if err:
            return [], err
        by_path = inc.split_by_asset(recs)
        for f in misses:
            g = by_path.get(str((root / f).resolve()))
            if g is None:
                log(f"[{fe.lang}] {f}: frontend emitted nothing")
                continue
            store.put(digests[f], g)
            groups[f] = g
    if stats is not None:
        stats[fe.lang] = (len(mine) - len(misses), len(mine))
    out = []
    for f in mine:
        if f in groups:
            out.extend(inc.rebase_group(groups[f], digests[f], fe.lang, root / f))
    return out, None


def authored_records(root: Path) -> list[dict]:
    try:
        from .layers.tree import ingest_tree
    except ImportError:
        return []
    return ingest_tree(root)


def transient_records(root: Path) -> list[dict]:
    try:
        from .specs import transient_records as tr
    except ImportError:
        return []
    return tr(root)


def scan_target(root: Path, cfg: ApgConfig, target: Target, force: bool = False, excludes=(),
                languages=()) -> str:
    t0 = time.time()
    base = gitrepo.toplevel(root)
    if base != root.resolve():
        base = root.resolve()  # a project worktree / nested project: identities stay project-relative
    probe = gitrepo.IgnoreProbe(root)
    gdir = paths.graph_dir(root, target.name)
    db = paths.db_path(root, target.name)
    if force and gdir.exists():
        shutil.rmtree(gdir)
    files = target_files(root, target, list(excludes), probe)
    # Agent definitions join every target (the plan's assigned-to edges land on them), as apg appends `agent`.
    agents = [a for a in agent_files(root) if a not in files]
    files = sorted(set(files) | set(agents))
    extra = [root / paths.LAYERS, root / paths.PLANS] + [root / paths.TRANS / l for l in
                                                         ("requirements", "domain", "solution", "implementation", "global")]
    key = content_key(root, files, extra)
    key = hashlib.sha256((key + json.dumps(cfg.raw, sort_keys=True) + target.name).encode()).hexdigest()
    if not force and recorded_key(db) == key:
        reanchor(root, db)
        return f"target {target.name}: up to date ({len(files)} files) -> {paths.rel(root, db)}"

    fes = all_frontends(cfg.frontend_dir, cfg.bundles)
    chosen = select_frontends(target, [f for f in files if f not in agents], fes, list(languages))
    if agents and "agent" not in [f.lang for f in chosen]:
        chosen.append(fes["agent"])
    admits = lambda p: target.admits(p) or p in agents
    logp = root / LOG
    logp.parent.mkdir(parents=True, exist_ok=True)
    logs: list[str] = []
    failures: list[str] = []
    repo = gitrepo.open_repo(root)
    meta = {"type": "scan_meta", "scanned_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "content_key": key, "target": target.name}
    if repo is not None:
        meta["git_sha"] = gitrepo.head_sha(repo)
        meta["git_clean"] = gitrepo.is_clean(repo)
    records: list[dict] = [meta]
    stats: dict = {}
    for fe in chosen:
        recs, err = run_frontend(fe, root, files, list(excludes), logs.append, stats, target=target.name)
        if err:
            failures.append(err)
            continue
        if recs:
            records.append({"type": "lang_switch", "language": fe.lang})
            records.extend(recs)
    records.extend(authored_records(root))
    records.extend(transient_records(root))
    g, rep = ingest(records, IngestOptions(base=base, config=cfg, is_ignored=probe, target_admits=admits))
    _validate_layers(root, g, target.name)
    counts = build_db(g, db)
    if logs:
        with logp.open("a") as fh:
            fh.write("\n".join(logs) + "\n")
    summary = ", ".join(f"{counts[k]} {k}" for k in ("Asset", "Object", "Mesh", "File", "Function", "Struct",
                                                      "Agent", "Requirement", "Component", "Task")
                        if counts.get(k))
    cached = "; ".join(f"{l} cached {h}/{n}" for l, (h, n) in stats.items() if n)
    line = (f"target {target.name}: scanned {len(files)} files with {', '.join(f.lang for f in chosen) or 'no frontends'}"
            f"{' (' + cached + ')' if cached else ''}"
            f" -> {summary or 'empty graph'} in {time.time() - t0:.1f}s -> {paths.rel(root, db)}")
    if failures:
        raise PartialGraph(f"{line}\npartial graph: {'; '.join(failures)} (see {LOG})")
    return line


def _validate_layers(root: Path, g, target: str) -> None:
    from .layers.code_refs import validate_code_refs
    validate_code_refs(root, g, target)


def cmd_scan(root: Path, targets: list[str | None] | None = None, all_targets: bool = False, force: bool = False,
             exclude=(), language=()):
    version_gate.require_layout_version(root, "re-run `apgl scan`")
    from . import session
    if session.is_live(root):
        raise RuntimeError("refused: a session is live (apgl session status); save or abort it before scanning")
    cfg = ApgConfig.load(root)
    chosen = cfg.targets if all_targets else [cfg.target(t) for t in (targets or [None])]
    with scan_lock(root):
        for t in chosen:
            yield scan_target(root, cfg, t, force=force, excludes=exclude, languages=language)
