"""The opencode tool registry.

Each tool is a Python function registered with `@tool(...)`. `apgl init`
renders the registry into `.opencode/lib/apgl-tools.json`; the single TS
plugin registers one opencode tool per entry and calls back into
`apgl tool <name>` with the input on stdin. So the tool surface, its schema and
its behaviour are all single-sourced (and unit-testable) here.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

DIRECTORY_PARAM = {
    "type": "string",
    "description": "Project root (or a project worktree path) to operate on. Defaults to the workspace root.",
}


@dataclass
class ToolDef:
    name: str
    description: str
    params: dict  # name -> JSON schema (with optional "required": True)
    fn: Callable
    fs_paths: list[str] = field(default_factory=list)
    timeout_ms: int | None = None
    bundle: str | None = None  # optional sub-bundle that ships this tool (None = core)

    def spec(self) -> dict:
        props = {"directory": DIRECTORY_PARAM}
        required = []
        for k, v in self.params.items():
            v = dict(v)
            if v.pop("required", False):
                required.append(k)
            props[k] = v
        d = {
            "name": self.name,
            "description": self.description,
            "input": {"type": "object", "properties": props, "required": required, "additionalProperties": False},
        }
        if self.fs_paths:
            d["fsPaths"] = self.fs_paths
        if self.timeout_ms:
            d["timeoutMs"] = self.timeout_ms
        return d


REGISTRY: dict[str, ToolDef] = {}


def tool(name: str, description: str, params: dict | None = None, fs_paths: list[str] | None = None,
         timeout_ms: int | None = None, bundle: str | None = None):
    def deco(fn):
        REGISTRY[name] = ToolDef(name, description, params or {}, fn, fs_paths or [], timeout_ms, bundle)
        return fn
    return deco


def s(desc: str, required: bool = False, enum: list[str] | None = None) -> dict:
    d = {"type": "string", "description": desc}
    if required:
        d["required"] = True
    if enum:
        d["enum"] = enum
    return d


def arr(desc: str, required: bool = False) -> dict:
    d = {"type": "array", "items": {"type": "string"}, "description": desc}
    if required:
        d["required"] = True
    return d


def load_all() -> dict[str, ToolDef]:
    # Import side-effects register the tools.
    from . import graph, authoring, threed, files, plan  # noqa: F401
    return REGISTRY


def enabled(bundles=None) -> dict[str, ToolDef]:
    """The tools a project with these bundles gets (None = every tool)."""
    return {n: t for n, t in load_all().items() if bundles is None or t.bundle is None or t.bundle in bundles}


def specs_json(bundles=None) -> str:
    tools = [t.spec() for t in sorted(enabled(bundles).values(), key=lambda t: t.name)]
    return json.dumps({"tools": tools}, indent=2) + "\n"


class ToolError(Exception):
    pass


@dataclass
class Call:
    root: Path
    input: dict
    agent: str
    session: str

    def get(self, key: str, default=None):
        v = self.input.get(key)
        return default if v in (None, "") else v

    def need(self, key: str):
        v = self.get(key)
        if v is None:
            raise ToolError(f"{key} is required")
        return v


def run(name: str) -> int:
    """`apgl tool <name>`: read {input, agent, sessionID} from stdin, print the result."""
    from .. import paths

    tools = load_all()
    t = tools.get(name)
    if t is None:
        print(f"unknown tool {name}", file=sys.stderr)
        return 2
    raw = sys.stdin.read() or "{}"
    payload = json.loads(raw)
    inp = payload.get("input", payload) or {}
    start = inp.get("directory") or os.getcwd()
    try:
        root = paths.find_root(start)
        if t.bundle:
            from ..config import project_bundles
            if t.bundle not in project_bundles(root):
                raise ToolError(f"{name} belongs to the `{t.bundle}` bundle, which this project has not enabled "
                                f"(`uv run apgl init --bundle {t.bundle}`)")
        out = t.fn(Call(root, inp, payload.get("agent") or paths.env("AGENT", ""),
                        payload.get("sessionID") or paths.env("SESSION", "")))
    except ToolError as e:
        print(f"Error: {e}")
        return 0
    except Exception as e:  # surfaced verbatim to the agent: tool failures are terminal
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if out is None:
        out = "ok"
    if not isinstance(out, str):
        out = json.dumps(out, indent=2, default=str)
    print(out)
    return 0
