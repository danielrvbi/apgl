"""`apgl init` / `apgl uninstall` — the PROJECT-LOCAL installer.

This replaces apg's `src/install.rs`, which wrote the opencode suite into the
user's global `~/.config/opencode/`. apgl writes only inside the project:

  apg/config.json, apg/layers/, apg/migration-guide.md, apg/.trans/,
  apg/.worktrees/, apg/.scratch/, .gitignore entries,
  .opencode/plugins/apgl.ts, .opencode/lib/{apgl.ts,apgl-tools.json},
  .opencode/agents/<suite agents>.md, .opencode/package.json (if absent),
  AGENTS.md (whole file if absent, else a marked block),
  .opencode/apgl-manifest.json (what was written, with sha256s).

Re-running init is idempotent. A kit file the user edited (its hash differs
from the manifest) is left alone unless `--force`. `uninstall` removes exactly
the manifest's unmodified files, the AGENTS.md block and the .gitignore entries
it added; the authored `apg/` layout (layer files, config) is kept unless
`--purge`.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from importlib import resources
from pathlib import Path

from . import VERSION, paths, version_gate
from .config import DEFAULT_CONFIG

BEGIN = "<!-- apgl:begin (managed by `apgl init`; edit outside this block) -->"
END = "<!-- apgl:end -->"
# pre-rename (apg3d 0.1) installs: their block, manifest and .gitignore comment are migrated by init
LEGACY_BEGIN = re.compile(r"<!-- apg3d:begin[^\n]*-->")
LEGACY_END = "<!-- apg3d:end -->"
GITIGNORE_COMMENTS = {"# apgl (transient graph, project worktrees, research scratch)",
                      "# apg3d (transient graph, project worktrees, research scratch)"}

PACKAGE_JSON = json.dumps({"private": True, "dependencies": {"@opencode/plugin": "2.0.29"}}, indent=2) + "\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def kit_files() -> dict[str, bytes]:
    """Project-relative destination -> content, for every kit file init owns."""
    from .tools import specs_json

    kit = resources.files("apgl") / "kit"
    out: dict[str, bytes] = {}
    out[".opencode/plugins/apgl.ts"] = (kit / "plugins" / "apgl.ts").read_bytes()
    out[".opencode/lib/apgl.ts"] = (kit / "lib" / "apgl.ts").read_bytes()
    out[".opencode/lib/apgl-tools.json"] = specs_json().encode()
    from .agents import suite
    for rel, text in suite().items():
        out[rel] = text.encode()
    return out


def agents_block() -> str:
    body = (resources.files("apgl") / "kit" / "AGENTS.md").read_text()
    return f"{BEGIN}\n{body.rstrip()}\n{END}\n"


def load_manifest(root: Path) -> dict:
    for rel in (paths.MANIFEST, paths.LEGACY_MANIFEST):
        p = root / rel
        if p.exists():
            return json.loads(p.read_text())
    return {"files": {}, "gitignore": [], "agents_md": None}


def strip_legacy_block(text: str) -> tuple[str, bool]:
    """Removes a pre-rename `apg3d:begin … apg3d:end` block; returns (text, found)."""
    m = LEGACY_BEGIN.search(text)
    if not m or LEGACY_END not in text[m.end():]:
        return text, False
    end = text.index(LEGACY_END, m.end()) + len(LEGACY_END)
    return (text[:m.start()].rstrip("\n") + "\n" + text[end:].lstrip("\n")).strip("\n") + "\n", True


def scaffold_gitignore(root: Path) -> list[str]:
    p = root / ".gitignore"
    text = p.read_text() if p.exists() else ""
    have = {l.strip() for l in text.splitlines()}
    added = [e for e in paths.GITIGNORE_ENTRIES if e not in have]
    if added:
        if text and not text.endswith("\n"):
            text += "\n"
        text += "# apgl (transient graph, project worktrees, research scratch)\n" + "".join(e + "\n" for e in added)
        p.write_text(text)
    return added


def write_agents_md(root: Path) -> tuple[str, str]:
    """Returns (mode, action): mode file|block."""
    p = root / "AGENTS.md"
    block = agents_block()
    if not p.exists():
        p.write_text(block)
        return "file", "created"
    text, legacy = strip_legacy_block(p.read_text())
    if legacy and not text.strip():
        p.write_text(block)
        return "file", "migrated"
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        _, post = rest.split(END, 1)
        new = pre + block.rstrip("\n") + post
        if new != text:
            p.write_text(new)
            return "block", "updated"
        return "block", "unchanged"
    p.write_text(text.rstrip("\n") + "\n\n" + block)
    return "block", "migrated" if legacy else "appended"


def init(root: Path, force: bool = False, log=print) -> dict:
    root = root.resolve()
    if not (root / ".git").exists():
        log(f"note: {root} is not a git repository root; sessions/projects need git (`git init`).")
    manifest = load_manifest(root)
    old_files: dict = manifest.get("files", {})

    # 1. the apg/ layout
    apg = root / paths.APG
    for d in [paths.LAYERS, paths.TRANS, paths.WORKTREES, paths.SCRATCH, paths.GRAPHS, paths.PLANS]:
        (root / d).mkdir(parents=True, exist_ok=True)
    cfg = root / paths.CONFIG
    if not cfg.exists():
        cfg.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
        log(f"created {paths.CONFIG} (edit `targets` to point at your model folders)")
    if version_gate.ensure_config_version(root):
        log(f"{paths.CONFIG}: layout version -> {VERSION}")
    guide = root / paths.MIGRATION_GUIDE
    if not guide.exists() or manifest.get("version") != VERSION:
        guide.write_text(migration_guide(manifest.get("version")))
    (apg / "layers" / ".gitkeep").touch()

    added = scaffold_gitignore(root)
    manifest["gitignore"] = sorted(set(manifest.get("gitignore", [])) | set(added))

    # 2. the opencode kit
    new_files = {}
    written = skipped = 0
    for rel, content in kit_files().items():
        dest = root / rel
        h = sha(content)
        if dest.exists():
            cur = sha(dest.read_bytes())
            if cur == h:
                new_files[rel] = h
                continue
            if old_files.get(rel) != cur and not force:
                log(f"kept {rel}: modified locally (re-run with --force to overwrite)")
                new_files[rel] = old_files.get(rel, cur)
                skipped += 1
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        new_files[rel] = h
        written += 1
    pkg = root / ".opencode" / "package.json"
    if not pkg.exists():
        pkg.write_text(PACKAGE_JSON)
        new_files[".opencode/package.json"] = sha(PACKAGE_JSON.encode())
    elif ".opencode/package.json" in old_files:
        new_files[".opencode/package.json"] = old_files[".opencode/package.json"]
    # prune kit files a newer apgl dropped (only if unmodified)
    for rel, h in old_files.items():
        if rel not in new_files:
            p = root / rel
            if p.exists() and sha(p.read_bytes()) == h:
                p.unlink()
                log(f"removed stale {rel}")

    mode, action = write_agents_md(root)
    manifest.update({"version": VERSION, "files": dict(sorted(new_files.items())),
                     "agents_md": manifest.get("agents_md") or mode})
    (root / paths.MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    (root / paths.MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
    if (root / paths.LEGACY_MANIFEST).exists():
        (root / paths.LEGACY_MANIFEST).unlink()
        log("migrated the apg3d install to apgl")
    log(f"apgl {VERSION} installed into {root} (project-local): {written} kit files written, "
        f"{skipped} kept, AGENTS.md {action}")
    return manifest


def uninstall(root: Path, purge: bool = False, force: bool = False, log=print) -> None:
    root = root.resolve()
    manifest = load_manifest(root)
    for rel, h in manifest.get("files", {}).items():
        p = root / rel
        if not p.exists():
            continue
        if sha(p.read_bytes()) != h and not force:
            log(f"kept {rel}: modified locally (--force removes it)")
            continue
        p.unlink()
    agents = root / "AGENTS.md"
    if agents.exists():
        text, legacy = strip_legacy_block(agents.read_text())
        if legacy:
            agents.write_text(text) if text.strip() else agents.unlink()
        if agents.exists() and BEGIN in text and END in text:
            pre, rest = text.split(BEGIN, 1)
            _, post = rest.split(END, 1)
            new = (pre.rstrip("\n") + "\n" + post.lstrip("\n")).strip("\n")
            if new:
                agents.write_text(new + "\n")
            else:
                agents.unlink()
    gi = root / ".gitignore"
    if gi.exists() and manifest.get("gitignore"):
        drop = set(manifest["gitignore"]) | GITIGNORE_COMMENTS
        lines = [l for l in gi.read_text().splitlines() if l.strip() not in drop]
        if any(l.strip() for l in lines):
            gi.write_text("\n".join(lines) + "\n")
        else:
            gi.unlink()
    (root / paths.MANIFEST).unlink(missing_ok=True)
    (root / paths.LEGACY_MANIFEST).unlink(missing_ok=True)
    for d in [".opencode/plugins", ".opencode/lib", ".opencode/agents", ".opencode"]:
        p = root / d
        if p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    shutil.rmtree(root / paths.TRANS, ignore_errors=True)
    shutil.rmtree(root / paths.SCRATCH, ignore_errors=True)
    if purge:
        shutil.rmtree(root / paths.APG, ignore_errors=True)
    else:
        (root / paths.MIGRATION_GUIDE).unlink(missing_ok=True)
        log("kept apg/ (config + authored layer files); --purge removes it")
    log(f"apgl uninstalled from {root}")


def migration_guide(old: str | None) -> str:
    return (
        "# apgl migration guide\n\n"
        f"Written by `apgl init` {VERSION}. Previous layout version: {old or 'none'}.\n\n"
        f"No layout migration is needed into {VERSION}.\n"
    )
