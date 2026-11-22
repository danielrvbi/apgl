"""`apg/config.json`: classification rules (port of apg `src/classify.rs`) plus
the apgl additions — named, folder-targeted graphs, the Blender executable and
an optional directory of re-used apg frontend executables.

    {
      "version": "0.1.0",                     # binary-managed (version gate)
      "default": "src",
      "types": [{"name": "test", "globs": ["tests/**"]}],
      "structural": {"include": [], "exclude": [], "code_type": "config"},
      "blender": "/Applications/Blender.app/Contents/MacOS/Blender",
      "frontend_dir": null,
      "default_target": "prints",
      "targets": [
        {"name": "prints", "include": ["models/**"], "exclude": ["**/archive/**"],
         "scanners": ["3mf", "blend"]}
      ]
    }
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

# Optional sub-bundles of an apgl install (`apgl init --bundle 3d`). Core is always on.
BUNDLES = ("3d",)
THREED_SCANNERS = ("3mf", "blend", "cad")

CORE_TARGET = {"name": "project", "include": ["**"], "exclude": ["**/node_modules/**", "**/dist/**", "**/build/**"]}
THREED_TARGET = {
    "name": "models",
    "include": ["models/**"],
    "exclude": ["**/archive/**", "**/*.blend1"],
    "scanners": list(THREED_SCANNERS),
}

DEFAULT_CONFIG: dict = {
    "default": "src",
    "types": [
        {"name": "test", "globs": ["tests/**", "**/tests/**", "**/test_*.py", "**/*_test.go", "**/*.test.ts"]},
    ],
    "bundles": [],
    "frontend_dir": None,
    "default_target": "project",
    "targets": [CORE_TARGET],
}


def default_config(bundles: list[str]) -> dict:
    """A fresh `apg/config.json` for the selected bundles."""
    import copy
    d = copy.deepcopy(DEFAULT_CONFIG)
    d["bundles"] = sorted(bundles)
    if "3d" in bundles:
        d["blender"] = None
        d["targets"] = [copy.deepcopy(THREED_TARGET)]
        d["default_target"] = "models"
    return d


TARGET_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def matches_glob(pattern: str, path: str) -> bool:
    """apg's wildcard match: `?` one char, `*`/`**` any run (crossing `/`)."""
    pi = ti = 0
    star = None
    star_ti = 0
    while ti < len(path):
        if pi < len(pattern) and (pattern[pi] == "?" or pattern[pi] == path[ti]):
            pi += 1
            ti += 1
        elif pi < len(pattern) and pattern[pi] == "*":
            star = pi
            star_ti = ti
            pi += 1
            while pi < len(pattern) and pattern[pi] == "*":
                pi += 1
        elif star is not None:
            pi = star + 1
            star_ti += 1
            ti = star_ti
        else:
            return False
    while pi < len(pattern) and pattern[pi] == "*":
        pi += 1
    return pi == len(pattern)


@dataclass
class Target:
    name: str
    include: list[str]
    exclude: list[str] = field(default_factory=list)
    scanners: list[str] = field(default_factory=list)  # empty = auto-detect

    def admits(self, relpath: str) -> bool:
        if not any(_include_match(g, relpath) for g in self.include):
            return False
        return not any(matches_glob(g, relpath) for g in self.exclude)

    def roots(self) -> list[str]:
        """The literal directory prefixes of the include globs — the only trees
        a targeted walk ever descends (never the repo root unless a glob is
        rooted there)."""
        out = []
        for g in self.include:
            at = re.search(r"[*?]", g)
            if at is None:
                out.append(g.strip("/"))  # a literal dir or file
            else:
                prefix = g[: at.start()]
                out.append(prefix.rsplit("/", 1)[0] if "/" in prefix else "")
        uniq: list[str] = []
        for p in sorted(set(out), key=len):
            if "" in uniq:
                break
            if not any(p.startswith(u + "/") for u in uniq):
                uniq.append(p)
        return uniq


def _include_match(glob: str, relpath: str) -> bool:
    if matches_glob(glob, relpath):
        return True
    # A bare directory include (`models`, `models/`) admits its whole tree.
    if not re.search(r"[*?]", glob):
        d = glob.rstrip("/")
        return relpath == d or relpath.startswith(d + "/")
    return False


@dataclass
class ApgConfig:
    raw: dict
    default: str = "src"
    types: list[dict] = field(default_factory=list)
    structural: dict | None = None
    blender: str | None = None
    frontend_dir: str | None = None
    default_target: str | None = None
    targets: list[Target] = field(default_factory=list)
    version: str | None = None
    bundles: list[str] = field(default_factory=list)

    def has(self, bundle: str) -> bool:
        return bundle in self.bundles

    @classmethod
    def from_dict(cls, d: dict) -> "ApgConfig":
        targets = []
        for t in d.get("targets") or []:
            name = t.get("name", "")
            if not TARGET_NAME.match(name):
                raise ValueError(f"apg/config.json: target name {name!r} must match {TARGET_NAME.pattern}")
            if not t.get("include"):
                raise ValueError(f"apg/config.json: target {name!r} needs a non-empty `include` list")
            targets.append(
                Target(name=name, include=list(t["include"]), exclude=list(t.get("exclude") or []),
                       scanners=list(t.get("scanners") or []))
            )
        names = [t.name for t in targets]
        if len(set(names)) != len(names):
            raise ValueError("apg/config.json: duplicate target names")
        return cls(
            raw=d,
            default=d.get("default", "src"),
            types=list(d.get("types") or []),
            structural=d.get("structural"),
            blender=d.get("blender"),
            frontend_dir=d.get("frontend_dir"),
            default_target=d.get("default_target") or (names[0] if names else None),
            targets=targets,
            version=d.get("version"),
            bundles=config_bundles(d),
        )

    @classmethod
    def load(cls, root: Path) -> "ApgConfig":
        p = root / paths.CONFIG
        try:
            d = json.loads(p.read_text())
        except FileNotFoundError:
            raise paths.NoProject(f"{p} does not exist. Fix: run `uv run apgl init`.")
        if not isinstance(d, dict):
            raise ValueError(f"{p} must be a JSON object")
        return cls.from_dict(d)

    def target(self, name: str | None) -> Target:
        name = name or self.default_target
        if not self.targets:
            raise ValueError("apg/config.json declares no `targets` — add one (name + include globs)")
        for t in self.targets:
            if t.name == name:
                return t
        raise ValueError(
            f"unknown target {name!r}; declared targets: {', '.join(t.name for t in self.targets)}"
        )

    def blender_exe(self) -> str | None:
        """APGL_BLENDER env, then config `blender`, then `blender` on PATH, then the macOS app bundle."""
        for c in [paths.env("BLENDER"), self.blender]:
            if c and Path(c).exists():
                return c
        found = shutil.which("blender")
        if found:
            return found
        mac = "/Applications/Blender.app/Contents/MacOS/Blender"
        return mac if Path(mac).exists() else None


def config_bundles(d: dict) -> list[str]:
    """The enabled bundles. A config without the key predates bundles (apgl < 0.3,
    which always carried the 3D workflows), so it reads as `3d`."""
    if "bundles" not in d:
        return ["3d"] if d else []
    return [b for b in d.get("bundles") or [] if b in BUNDLES]


def project_bundles(root: Path | None) -> list[str]:
    """Bundles of the project at `root` (none when there is no config)."""
    if root is None:
        return []
    p = root / paths.CONFIG
    try:
        d = json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return []
    return config_bundles(d) if isinstance(d, dict) else []


def require_bundle(root: Path | None, bundle: str, what: str) -> None:
    if bundle not in project_bundles(root):
        raise RuntimeError(f"{what} needs the `{bundle}` bundle; enable it with `uv run apgl init --bundle {bundle}`"
                           + (" (and `uv add --dev 'apgl[3d]'`)" if bundle == "3d" else ""))


# ---------------------------------------------------------------- code_type

STRUCTURAL_LANGUAGES = {"md", "sh", "yaml", "json", "toml", "xml", "dockerfile", "makefile", "ini", "sln", "misc"}
THREED_LANGUAGES = {"3mf", "blend", "cad"}


def classify_code_type(path: str, fqn: str, language: str, cfg: ApgConfig | None) -> str:
    """Port of apg `classify_code_type`: first config rule (glob on path, or
    name pattern on simple name / FQN) wins, else the per-language default."""
    if cfg is not None:
        for rule in cfg.types:
            if any(matches_glob(g, path) for g in rule.get("globs", [])):
                return rule["name"]
            names = rule.get("names") or []
            if names:
                simple = fqn.rsplit(".", 1)[-1]
                if any(matches_glob(n, simple) or matches_glob(n, fqn) for n in names):
                    return rule["name"]
        if language in STRUCTURAL_LANGUAGES:
            if language == "md":
                return builtin_code_type(path, "md")
            return (cfg.structural or {}).get("code_type") or "config"
        if language in THREED_LANGUAGES:
            return builtin_code_type(path, language)
        if language != "agent":
            return cfg.default
    if language == "agent":
        return builtin_code_type(path, "md")
    return builtin_code_type(path, language)


def builtin_code_type(path: str, language: str) -> str:
    segs = path.split("/")
    fn = segs[-1].lower() if segs else ""

    def has(*names: str) -> bool:
        return any(s in names for s in segs)

    if language in THREED_LANGUAGES:
        # A .3mf is a print job (plate + slicer settings); a .blend is a model source.
        if has("archive", "old"):
            return "external"
        if has("test", "tests", "fixtures"):
            return "test"
        return "print" if language == "3mf" else "model"
    if language == "md":
        if has("gen", "generated", "dist", "build", "out"):
            return "generated"
        if has("vendor", "third_party"):
            return "external"
        return "docs"
    if language in STRUCTURAL_LANGUAGES:
        return "config"
    test_suffix = {
        "go": ("_test.go",), "rust": ("_test.rs",), "java": ("test.java", "tests.java"),
        "cpp": ("_test.cpp", "_test.cc", "_test.c"), "py": ("_test.py", ".test.py"),
        "ts": ("_test.ts", "_test.tsx", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"),
        "js": (".test.js", ".spec.js", "_test.js"), "csharp": ("test.cs", "tests.cs"),
    }.get(language, ())
    if fn.endswith(test_suffix) or (language in ("py", "cpp") and fn.startswith("test_")) \
            or has("test", "tests", "__tests__"):
        return "test"
    if has("gen", "generated", "__pycache__") or fn.endswith((".pb.go", ".pb.cc", ".pb.h", ".g.cs")) \
            or (language in ("ts", "js") and (has("dist", "build", "out") or re.search(r"\.(min|bundle)\.[cm]?jsx?$", fn))):
        return "generated"
    if has("vendor", "third_party", "thirdparty"):
        return "external"
    return "src"


def is_build_output_path(path: str) -> bool:
    return any(s in (".git", "target") for s in re.split(r"[/\\]", path))
