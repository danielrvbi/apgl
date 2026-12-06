import json
import re

import pytest

from apgl import agents
from apgl.tools import load_all
from conftest import cli

pytestmark = pytest.mark.unit
BUILTIN = {"question", "todowrite", "webfetch", "websearch"}


def granted(text: str) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for a, r, e in re.findall(r'- action: "([^"]+)"\n    resource: "([^"]*)"\n    effect: (\w+)', text):
        out.setdefault(a, []).append((r, e))
    return out


def test_every_granted_tool_exists_and_every_tool_is_granted():
    tools = set(load_all())
    used = set()
    impl = [agents.implementer_role(k, ["models"]) for k in ("blend", "threemf", "cad")]
    for role in list(agents.ROLES.values()) + impl:
        for t in role.get("tools", []) + role.get("ask", []) + list(role.get("fs", {})):
            assert t in tools or t in BUILTIN, t
            used.add(t)
    assert tools - used == {"apg_plan_note"}, tools - used  # the banned plan-note tool is granted to nobody


def test_rendered_agents_are_deny_by_default_and_guarded():
    for rel, text in agents.suite().items():
        g = granted(text)
        name = rel.split("/")[-1][:-3]
        assert text.startswith("---\ndescription: ") and ("hidden: true" in text) == (name != "codebase-navigator")
        first = re.search(r'- action: "([^"]+)"\n    resource: "([^"]*)"\n    effect: (\w+)', text).groups()
        assert first == ("*", "*", "deny")
        assert ("apg/.trans/**", "deny") in g["read"], name
        assert "apg_plan_note" not in g
        if name != "codebase-navigator":
            assert "apg_plan_render" not in g and "question" not in g or name == "agent-builder"
        for cmd, eff in g.get("shell", []):
            assert not re.search(r"&&|\||;|\$\(|>", cmd), (name, cmd)


def test_implementer_grants_are_worktree_rooted():
    rel, text = agents.render_implementer("threemf", ["prints", "models"])
    g = granted(text)
    assert rel == ".opencode/agents/threemf-implementer.md"
    allows = [r for r, e in g["edit"] if e == "allow"]
    assert allows and all(r.startswith("apg/.worktrees/*/") for r in allows)
    assert ("prints/**", "deny") in g["edit"] and ("apg/.worktrees/*/models/*.blend", "deny") in g["edit"]
    assert ("*", "deny") == g["apg_rm"][0] and all(r.startswith("apg/.worktrees/*/") for r, e in g["apg_rm"][1:])
    assert "apg_3mf_edit" in g and "apg_blend_run" not in g and "apg_plan_done" in g
    _, btext = agents.render_implementer("blend", ["models"])
    assert "apg_blend_run" in granted(btext) and "`models/`" in btext


@pytest.mark.e2e
def test_scaffold_and_fs_tools(project):
    def tool(name, **inp):
        rc, out, err = cli(project, "tool", name, input=json.dumps({"input": inp}), check=False)
        assert rc == 0, err
        return out.strip()

    out = tool("apg_agent_scaffold", kind="blend", file=".opencode/agents/blend-implementer.md")
    assert "roots: models" in out and (project / ".opencode/agents/blend-implementer.md").exists()
    assert tool("apg_agent_scaffold", kind="blend", file="src/evil.md").startswith("Error:")
    (project / "models").mkdir()
    (project / "models/a.stl").write_text("solid x\nendsolid x\n")
    assert "copied" in tool("apg_cp", source="models/a.stl", destination="models/b.stl")
    assert "moved" in tool("apg_mv", source="models/b.stl", destination="models/sub/c.stl")
    assert "removed" in tool("apg_rm", path="models/sub/c.stl")
    assert "graph state" in tool("apg_rm", path="apg/layers/.gitkeep")
    assert "outside the project" in tool("apg_rm", path="/etc/hosts")
    spec = json.loads((project / ".opencode/lib/apgl-tools.json").read_text())
    fs = {t["name"]: t.get("fsPaths") for t in spec["tools"]}
    assert fs["apg_mv"] == ["source", "destination"] and fs["apg_blend_run"] == ["file", "saveAs"]
    assert fs["apg_query"] is None


def test_lite_flow_keeps_every_checklist():
    s = agents.suite()
    nav = next(t for r, t in s.items() if r.endswith("codebase-navigator.md"))
    lite = nav[nav.index("**Lite flow.**"):nav.index("**Review rounds.**")]
    assert "`spec-review` and `plan-review`" in lite and "in the same message" in lite
    assert "apg/.scratch/flow" in lite
    assert "merge gate only" in lite and "lint" not in lite.lower()
    rev = next(t for r, t in s.items() if r.endswith("implementation-phase-reviewer.md"))
    assert "Lite flow (one pass for all phases)" in rev
    for name in ("spec-review.md", "plan-review.md", "plan-writer.md"):
        assert "lite flow" in next(t for r, t in s.items() if r.endswith(name)), name
