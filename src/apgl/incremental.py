"""Per-file fact cache (port of apg `src/cache` + `src/incremental`, scoped to per-file frontends).

The 3D frontends emit self-contained per-asset record groups (every id and edge
stays inside one file's group), so a group can be cached by the file's content
digest and replayed when the bytes are unchanged — wherever the file now lives.
The store sits under the git common dir (shared by every worktree and branch):

    <git-common-dir>/apgl/facts/<lang>/<cache-key>/<content-sha256>.jsonl

`cache-key` hashes the apgl version and the scanner sources, so a scanner
change invalidates its facts. Frontends with cross-file edges (apg's code
frontends) get `--cache-dir/--cache-key` and manage their own native cache.
"""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from pathlib import Path

from . import VERSION, paths
from .git.repo import open_repo

SCANNER_SOURCES = {
    "3mf": ["scanners/threemf.py", "threed/threemf_io.py", "threed/edit_3mf.py", "scanners/common.py"],
    "cad": ["scanners/cad.py", "threed/cad_model.py", "threed/cad_build.py", "threed/threemf_io.py",
            "scanners/common.py"],
    "blend": ["scanners/blend.py", "blender/scan_blend.py", "scanners/common.py"],
}


def facts_root(root: Path) -> Path:
    repo = open_repo(root)
    if repo is None:
        return root / paths.TRANS / "facts"
    gp = Path(repo.path).resolve().as_posix()
    common = gp.split("/worktrees/")[0] if "/worktrees/" in gp else gp
    return Path(common) / "apgl" / "facts"


def cache_key(lang: str) -> str:
    h = hashlib.sha256(VERSION.encode())
    pkg = resources.files("apgl")
    for rel in SCANNER_SOURCES.get(lang, []):
        h.update((pkg / rel).read_bytes())
    return h.hexdigest()[:16]


def file_digest(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class FactStore:
    def __init__(self, root: Path, lang: str):
        self.dir = facts_root(root) / lang / cache_key(lang)

    def get(self, digest: str) -> list[dict] | None:
        p = self.dir / f"{digest}.jsonl"
        if not p.exists():
            return None
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    def put(self, digest: str, recs: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{digest}.tmp"
        tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in recs))
        tmp.replace(self.dir / f"{digest}.jsonl")


def split_by_asset(recs: list[dict]) -> dict[str, list[dict]]:
    """Group a per-file frontend stream by the asset path that opens each group."""
    groups: dict[str, list[dict]] = {}
    cur = None
    for r in recs:
        if r.get("type") == "asset":
            cur = str(Path(r["path"]).resolve())
            groups[cur] = []
        if cur is not None:
            groups[cur].append(r)
    return groups


def rebase_group(recs: list[dict], digest: str, lang: str, path: Path) -> list[dict]:
    """Namespace a group's opaque ids by its (unique) path and point it at `path` —
    two byte-identical files share a cached group but never an id."""
    ids = {r["id"] for r in recs if "id" in r}
    ns = f"{lang}_{hashlib.sha1(str(path).encode()).hexdigest()[:10]}_"
    out = []
    for r in recs:
        r = dict(r)
        for k in ("id", "asset", "from", "to"):
            if k in r and r[k] in ids:
                r[k] = ns + r[k]
        if r.get("type") == "asset":
            r["path"] = str(path)
        out.append(r)
    return out
