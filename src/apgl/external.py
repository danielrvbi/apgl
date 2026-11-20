"""Re-use apg's compiled language frontends unchanged (they speak the same contract).

Point `frontend_dir` in apg/config.json (or APGL_FRONTEND_DIR) at a directory of
apg frontend artifacts — e.g. a checkout's build output or an existing
`share/apg/frontends` — and list the language in a target's `scanners`.
Nothing is installed; apgl only spawns what is already there.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .frontends import Frontend

# lang -> (artifact, detection extensions, apg id prefix)
APG_FRONTENDS = {
    "go": ("gofrontend", (".go",), "g"),
    "rust": ("rustfrontend", (".rs",), "r"),
    "cpp": ("cppfrontend", (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"), "c"),
    "py": ("pyfrontend", (".py", ".pyi"), "py"),
    "cobol": ("cobolfrontend", (".cob", ".cbl", ".cobol", ".cpy"), "cb"),
    "csharp": ("csharpfrontend", (".cs", ".csx", ".cshtml", ".razor"), "cs"),
    "java": ("java-classes", (".java",), "j"),
    "ts": ("tsfrontend", (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "t"),
}


def _cmd(d: Path, lang: str, art: str):
    def build():
        p = d / art
        if lang == "java":
            return ["java", "-Xmx5g", "-cp", str(p), "CallGraphBuilder"] if p.is_dir() and shutil.which("java") else None
        if lang == "ts":
            return ["node", str(p / "scanner.mjs")] if (p / "scanner.mjs").exists() and shutil.which("node") else None
        if lang == "csharp" and not p.exists() and (d / "csharpfrontend.exe").exists():
            return [str(d / "csharpfrontend.exe")]
        return [str(p)] if p.exists() and os.access(p, os.X_OK) else None
    return build


def external_frontends(frontend_dir: str | None) -> dict[str, Frontend]:
    from .paths import env
    d = frontend_dir or env("FRONTEND_DIR")
    if not d:
        return {}
    d = Path(d).expanduser()
    out = {}
    for lang, (art, exts, prefix) in APG_FRONTENDS.items():
        cmd = _cmd(d, lang, art)
        if cmd() is not None:
            fe = Frontend(lang, exts, cmd, builtin=False)
            fe.id_prefix = prefix
            out[lang] = fe
    return out
