"""opencode tools: sessions, durable spec mutations, spec lint (plans/reviews/projects in plan.py)."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

from . import Call, ToolError, arr, s, tool

WT = s("The project worktree to act on (the path `apg_project start` printed); mutations are refused on main.")


def _cli(c: Call, mod: str, args: list[str]) -> str:
    m = __import__(f"apgl.{mod}", fromlist=["main"])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = m.main(args, c.root)
        except SystemExit as e:
            raise ToolError(f"bad arguments: {buf.getvalue().strip()}") from e
        except Exception as e:  # keep what the command printed (e.g. every lint `error:` line) with the failure
            out = buf.getvalue().strip()
            if out:
                raise RuntimeError(f"{out}\n{e}") from e
            raise
    out = buf.getvalue().strip()
    return out if not rc else f"{out}\n(exit {rc})"


@tool("apg_session", "Single-writer session lifecycle for durable spec mutations: start → apg_node/apg_edge … → save "
      "(one atomic commit `apg: graph mutation (...)`) → end; or abort (restores every touched node file). "
      "end refuses while unsaved mutations exist.",
      {"action": s("start | status | save | end | abort", True, enum=["start", "status", "save", "end", "abort"]),
       "directory": WT})
def apg_session(c: Call):
    return _cli(c, "session", [c.need("action")])


@tool("apg_node", "Add, update or remove a durable spec node (apg/layers/<layer>/<type>/<name>.json). Layers/types: "
      "requirements: stakeholder,user,requirement,constraint | domain: group,actor,entity(kind=entity|event),value,service,constraint | "
      "solution: system,container(kind),component,person,role(applies-to=container|component|both),constraint | "
      "implementation: note,constraint | global: constraint. Names match [a-z0-9][a-z0-9-]*. Bodies: one present-tense sentence ≤244 chars. "
      "Needs a live session in a project worktree.",
      {"action": s("add | update | rm", True, enum=["add", "update", "rm"]), "layer": s("layer", True),
       "type": s("node type", True), "name": s("node name", True), "body": s("node body"),
       "properties": arr("key=value properties to set"), "unset": arr("property keys to remove"), "directory": WT})
def apg_node(c: Call):
    args = ["node", c.need("action"), c.need("layer"), c.need("type"), c.need("name")]
    if c.get("body") is not None:
        args += ["--body", c.get("body")]
    for kv in c.get("properties") or []:
        args += ["--prop", kv]
    for k in c.get("unset") or []:
        args += ["--unset", k]
    return _cli(c, "node_cmd", args)


@tool("apg_edge", "Add, update or remove a durable spec edge (both endpoint files are written). Kinds and shapes: "
      "requires (stakeholder|user→requirement), contains (requirement→requirement, group→group|entity|service, entity→value, "
      "system→container, container→component), driven-by (service→requirement), reads/writes (service→entity), calls "
      "(actor|service→service), publishes/subscribes (→entity kind=event), realises (component→service), is-role "
      "(container|component→role), uses (person→component), represents (actor→user, person→actor), implemented-by "
      "(component→code or 3D FQN, e.g. models/case.3mf::Case or models/case.blend::Case), details (note→one code/3D FQN), "
      "applies-to (implementation constraint→language id e.g. 3mf, blend, py).",
      {"action": s("add | update | rm", True, enum=["add", "update", "rm"]), "kind": s("edge kind", True),
       "source": s("source FQN <layer>.<type>.<name>", True), "target": s("target FQN", True),
       "properties": arr("key=value edge properties"), "directory": WT})
def apg_edge(c: Call):
    args = ["edge", c.need("action"), c.need("kind"), c.need("source"), c.need("target")]
    for kv in c.get("properties") or []:
        args += ["--prop", kv]
    return _cli(c, "node_cmd", args)


@tool("apg_project", "Project lifecycle (main-checkout operations; the navigator runs them): start <name> creates branch + "
      "worktree apg/.worktrees/<name> with main's graphs; verify <name> runs the plan verify + merge-strength gate; "
      "merge <name> verifies, merges into the default branch, rebuilds main's graphs and removes the worktree; "
      "delete <name> discards an unmerged project only with force; list shows projects.",
      {"action": s("start | verify | merge | delete | list", True, enum=["start", "verify", "merge", "delete", "list"]),
       "name": s("project name [a-z0-9][a-z0-9-]*"), "flow": s("start only: lite (spec + plan reviews in parallel, one final implementation review) | full (default); recorded in the worktree's apg/.scratch/flow", enum=["lite", "full"]), "force": s('"true" to delete unmerged work')},
      timeout_ms=1_800_000)
def apg_project(c: Call):
    act = c.need("action")
    args = [act] + ([c.need("name")] if act != "list" else [])
    if c.get("force") == "true":
        args.append("--force")
    if act == "start" and c.get("flow"):
        args += ["--flow", c.get("flow")]
    from ..paths import WORKTREES
    root = c.root
    if WORKTREES in root.as_posix():  # called from inside a worktree: operate on its main checkout
        root = Path(root.as_posix().split("/" + WORKTREES + "/")[0])
    c = Call(root, c.input, c.agent, c.session)
    return _cli(c, "project_cmd", args)


@tool("apg_agent_scaffold", "agent-builder only: render a 3D code-writer agent (kind blend → headless-Blender .blend work; "
      "threemf → .3mf print-project work; cad → parametric .cad.json CAD through build123d) with deny-by-default, worktree-rooted grants over the given roots (default: "
      "every target's include roots). Writes `file` (.opencode/agents/<name>-implementer.md) on the main checkout; "
      "commit it, then the navigator rebases/rescans and the user restarts opencode.",
      {"kind": s("blend | threemf | cad", True, enum=["blend", "threemf", "cad"]),
       "file": s(".opencode/agents/<name>-implementer.md", True), "roots": arr("model folders the agent owns")},
      fs_paths=["file"], bundle="3d")
def apg_agent_scaffold(c: Call):
    import re
    from ..agents import render_implementer
    from ..config import ApgConfig
    f = c.need("file")
    m = re.fullmatch(r"\.opencode/agents/([a-z0-9][a-z0-9-]*-implementer)\.md", f)
    if not m:
        raise ToolError("file must be .opencode/agents/<name>-implementer.md")
    roots = c.get("roots") or sorted({r for t in ApgConfig.load(c.root).targets for r in t.roots() if r})
    rel, text = render_implementer(c.need("kind"), roots, m.group(1))
    p = c.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return f"wrote {rel} (roots: {', '.join(roots)}) — commit it on main; the `*-implementer` subagent glob already admits it"


@tool("apg_spec_lint", "Lint the durable spec: model rules, cardinalities, R3/R4, body budget (blocking) and wording advisories.",
      {"tier": s("requirements | domain | solution (cumulative scope); default all")})
def apg_spec_lint(c: Call):
    args = ["lint"] + (["--tier", c.get("tier")] if c.get("tier") else [])
    try:
        return _cli(c, "spec_lint", args)
    except RuntimeError as e:
        return str(e)
