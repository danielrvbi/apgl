"""The structural frontend (a compact port of apg `structfrontend`): text/config/data files.

One spawn per stream id (`--stream md|sh|yaml|json|toml|xml|dockerfile|makefile|ini|sln|misc`).
Per directory a `module` (identity = the repo-relative dir, `""` at the root)
with Module->Module containment; per file a `file`; per section a `struct`
(Markdown headings nested by level, top-level JSON/YAML/TOML keys, INI/TOML
tables, shell functions, Makefile targets, Dockerfile stages, XML root children).
Code and 3D files are never claimed here; `misc` is the residual stream.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .common import Emitter, parse_args

CODE_EXTENSIONS = {"go", "rs", "java", "py", "pyi", "ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs", "c", "cc",
                   "cpp", "cxx", "h", "hh", "hpp", "hxx", "cs", "csx", "cshtml", "razor", "cob", "cbl", "cobol", "cpy",
                   "3mf", "blend", "blend1"}
STREAMS = {"md": (".md",), "sh": (".sh",), "yaml": (".yaml",), "json": (".json",), "toml": (".toml",),
           "xml": (".xml",), "dockerfile": (), "makefile": (), "ini": (".ini",), "sln": (".sln",), "misc": ()}


def stream_for_path(rel: str) -> str | None:
    name = rel.rsplit("/", 1)[-1]
    low = name.lower()
    ext = low.rsplit(".", 1)[1] if "." in low.lstrip(".") else None
    if rel.startswith(".opencode/agents/"):
        return None
    if ext in CODE_EXTENSIONS:
        return None
    if low == "dockerfile" or low.startswith("dockerfile.") or low.endswith(".dockerfile"):
        return "dockerfile"
    if low in ("makefile", "gnumakefile") or low.endswith(".mk"):
        return "makefile"
    if low == "cargo.lock":
        return "toml"
    if low in (".editorconfig", ".gitconfig", ".env") or low.startswith(".env."):
        return "ini"
    return {"md": "md", "markdown": "md", "sh": "sh", "bash": "sh", "zsh": "sh", "ksh": "sh", "yaml": "yaml",
            "yml": "yaml", "json": "json", "toml": "toml", "xml": "xml", "csproj": "xml", "props": "xml",
            "targets": "xml", "config": "xml", "resx": "xml", "sln": "sln", "ini": "ini", "cfg": "ini",
            "conf": "ini", "properties": "ini", "env": "ini"}.get(ext or "", "misc")


def matcher(sid: str):
    return lambda rel: stream_for_path(rel) == sid


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


def sections(stream: str, text: str) -> list[tuple[int, str, int, int]]:
    """(depth, name, start_line, end_line) per section."""
    lines = text.splitlines()
    n = max(1, len(lines))
    out: list[tuple[int, str, int, int]] = []
    if stream == "md":
        heads = []
        fence = False
        for i, l in enumerate(lines, 1):
            if l.lstrip().startswith(("```", "~~~")):
                fence = not fence
            m = None if fence else re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", l)
            if m:
                heads.append((len(m.group(1)), m.group(2), i))
        for j, (lvl, name, s) in enumerate(heads):
            e = next((h[2] - 1 for h in heads[j + 1:] if h[0] <= lvl), n)
            out.append((lvl, name, s, e))
        return out
    if stream == "json":
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(d, dict):
            for k in d:
                m = re.search(r'"%s"\s*:' % re.escape(k), text)
                s = _line_of(text, m.start()) if m else 1
                out.append((1, k, s, s))
        return _close(out, n)
    pat = {
        "yaml": r"^([A-Za-z0-9_.\-\"']+)\s*:",
        "toml": r"^\[\[?([^\]]+)\]\]?\s*$|^([A-Za-z0-9_\-]+)\s*=",
        "ini": r"^\[([^\]]+)\]\s*$",
        "sh": r"^(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{?",
        "makefile": r"^([A-Za-z0-9_.\-/%]+)\s*:(?!=)",
        "dockerfile": r"^FROM\s+\S+(?:\s+AS\s+(\S+))?",
        "sln": r'^Project\("[^"]*"\)\s*=\s*"([^"]+)"',
    }.get(stream)
    if stream == "xml":
        m = re.search(r"<([A-Za-z_][\w:.\-]*)[^>]*>", re.sub(r"<\?.*?\?>|<!--.*?-->", "", text, flags=re.S))
        if m:
            for c in re.finditer(r"^\s{2,4}<([A-Za-z_][\w:.\-]*)", text, re.M):
                out.append((1, c.group(1), _line_of(text, c.start()), _line_of(text, c.start())))
        return _close(out, n)
    if not pat:
        return []
    for i, l in enumerate(lines, 1):
        m = re.match(pat, l, re.I if stream == "dockerfile" else 0)
        if m:
            name = next((g for g in m.groups() if g), None) or f"stage{len(out) + 1}"
            out.append((1, name.strip("\"'"), i, i))
    return _close(out, n)


def _close(out, n):
    res = []
    for j, (d, name, s, _) in enumerate(out):
        e = out[j + 1][2] - 1 if j + 1 < len(out) else n
        res.append((d, name, s, max(s, e)))
    return res


def main(argv=None) -> int:
    a = parse_args(argv)
    sid = a.stream or "misc"
    root = Path(a.dir).resolve()
    files = []
    if a.targets and Path(a.targets).exists():
        files = [Path(l.strip()) for l in Path(a.targets).read_text().splitlines() if l.strip()]
    files = sorted(p for p in files if p.is_file() and stream_for_path(p.resolve().relative_to(root).as_posix()) == sid)
    if not files:
        return 0
    emit = Emitter(a.id_prefix)
    dirs: set[str] = set()
    for p in files:
        rel = p.resolve().relative_to(root).as_posix()
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        parts = d.split("/") if d else []
        for i in range(len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    for d in sorted(dirs, key=lambda x: (x.count("/"), x)):
        emit({"type": "module", "fqn": d})
        if d:
            parent = d.rsplit("/", 1)[0] if "/" in d else ""
            emit({"type": "contains", "from": parent, "to": d})
    for p in files:
        rel = p.resolve().relative_to(root).as_posix()
        d = rel.rsplit("/", 1)[0] if "/" in rel else ""
        try:
            text = p.read_text(errors="replace") if p.stat().st_size < 4_000_000 else ""
        except OSError:
            text = ""
        n = max(1, len(text.splitlines()))
        emit({"type": "file", "path": rel, "parent": d, "start_line": 1, "end_line": n})
        stack: list[tuple[int, str, str]] = []  # (depth, id, fqn-ish parent path)
        seen: set[str] = set()
        for depth, name, s, e in sections(sid, text):
            while stack and stack[-1][0] >= depth:
                stack.pop()
            parent = stack[-1][2] if stack else rel
            base = re.sub(r"\s+", "-", name.strip()) or "section"
            nm, k = base, 0
            while f"{parent}.{nm}" in seen:
                k += 1
                nm = f"{base}-{k}"
            seen.add(f"{parent}.{nm}")
            sid_ = emit.id("s")
            emit({"type": "struct", "id": sid_, "parent": parent, "name": nm, "path": rel, "start": 0, "end": 0,
                  "start_line": s, "end_line": e})
            if stack:
                emit({"type": "contains", "from": stack[-1][1], "to": sid_})
            stack.append((depth, sid_, f"{parent}.{nm}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
