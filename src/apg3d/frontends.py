"""Frontend registry: stream id -> detection extensions + how to spawn it.

Built-in Python frontends run as `python -m apg3d.scanners.<mod>` in the project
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

    def wants(self, relpath: str) -> bool:
        if self.match is not None:
            return self.match(relpath)
        return relpath.lower().endswith(self.exts)


def _py(mod: str) -> Callable[[], list[str]]:
    return lambda: [sys.executable, "-m", f"apg3d.scanners.{mod}"]


def builtin_frontends() -> dict[str, Frontend]:
    fes = {
        "3mf": Frontend("3mf", (".3mf",), _py("threemf"), per_file=True),
        "blend": Frontend("blend", (".blend",), _py("blend"), per_file=True),
    }
    try:
        from .scanners import agents, structural  # noqa: F401  (phase 9)
        fes["agent"] = Frontend("agent", (".md",), _py("agents"),
                                match=lambda p: p.startswith(".opencode/agents/") and p.endswith(".md"))
        for sid, exts in structural.STREAMS.items():
            fes[sid] = Frontend(sid, exts, _py("structural"), match=structural.matcher(sid),
                                stream_args=["--stream", sid])
    except ImportError:
        pass
    return fes


def all_frontends(frontend_dir: str | None) -> dict[str, Frontend]:
    fes = builtin_frontends()
    try:
        from .external import external_frontends
        for lang, fe in external_frontends(frontend_dir).items():
            fes.setdefault(lang, fe)
    except ImportError:
        pass
    return fes


DEFAULT_AUTO = ("3mf", "blend")
