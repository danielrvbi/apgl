"""Frontend registry: stream id -> detection extensions + how to spawn it.

Built-in Python frontends run as `python -m apgl.scanners.<mod>` in the project
venv. apg's own compiled frontends (gofrontend, rustfrontend, tsfrontend/, …) are
re-used unchanged from a configured `frontend_dir` (see phase 9 / `external_frontends`):
they speak the identical argv/JSONL contract.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class Frontend:
    lang: str
    exts: tuple[str, ...]
    command: Callable[[], list[str] | None]
    builtin: bool = True
    match: Callable[[str], bool] | None = None  # custom path predicate (overrides exts)
    stream_args: list[str] = field(default_factory=list)
    per_file: bool = False  # self-contained per-file record groups -> fact-cacheable
    id_prefix: str | None = None  # opaque-id prefix (default `<lang>_`)

    def wants(self, relpath: str) -> bool:
        if self.match is not None:
            return self.match(relpath)
        return relpath.lower().endswith(self.exts)


def _py(mod: str) -> Callable[[], list[str]]:
    return lambda: [sys.executable, "-m", f"apgl.scanners.{mod}"]


CAD_EXTS = (".cad.json", ".step", ".stp", ".brep")


def builtin_frontends(bundles=None) -> dict[str, Frontend]:
    """Core frontends always; the 3D ones (`3mf`, `blend`, `cad`) with the `3d` bundle (None = all)."""
    fes = {}
    if bundles is None or "3d" in bundles:
        fes["3mf"] = Frontend("3mf", (".3mf",), _py("threemf"), per_file=True)
        fes["blend"] = Frontend("blend", (".blend",), _py("blend"), per_file=True)
        fes["cad"] = Frontend("cad", CAD_EXTS, _py("cad"), per_file=True)
    from .scanners import structural
    fes["agent"] = Frontend("agent", (".md",), _py("agents"), match=is_agent_definition)
    for sid, exts in structural.STREAMS.items():
        fes[sid] = Frontend(sid, exts, _py("structural"), match=structural.matcher(sid), stream_args=["--stream", sid])
    return fes


def is_agent_definition(rel: str) -> bool:
    return rel.startswith(".opencode/agents/") and rel.endswith(".md") and rel.count("/") == 2


def all_frontends(frontend_dir: str | None, bundles=None) -> dict[str, Frontend]:
    from .external import external_frontends
    fes = builtin_frontends(bundles)
    for lang, fe in external_frontends(frontend_dir).items():
        fes.setdefault(lang, fe)
    return fes


DEFAULT_AUTO = ("3mf", "blend", "cad")  # fallback when nothing is detected (only if enabled)
