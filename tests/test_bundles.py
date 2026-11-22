"""The optional `3d` sub-bundle: core installs carry no CAD/Blender/3MF surface."""

import json
import re

import pytest

from apgl import agents, install
from apgl.config import ApgConfig, config_bundles
from apgl.tools import load_all
from conftest import cli, set_targets

pytestmark = pytest.mark.unit

THREED_TOOLS = {n for n, t in load_all().items() if t.bundle == "3d"}
THREED_WORDS = re.compile(r"apg_(blend|3mf|cad|mesh_check|assets|asset|objects|object|print_profile|agent_scaffold|slice|render|render_compare|image_trace)\b"
                          r"|print-reviewer|vision-analyst|visual-reviewer|\.cad\.json|\.blend\b|apgl:3d")


def kit_tools(root):
    return {t["name"] for t in json.loads((root / ".opencode/lib/apgl-tools.json").read_text())["tools"]}


def kit_text(root):
    return {p.relative_to(root).as_posix(): p.read_text() for p in [root / "AGENTS.md", *(root / ".opencode/agents").glob("*.md")]}


def test_core_init_has_no_3d_surface(core_project):
    root = core_project
    cfg = json.loads((root / "apg/config.json").read_text())
    assert cfg["bundles"] == [] and [t["name"] for t in cfg["targets"]] == ["project"]
    assert "blender" not in cfg
    assert not kit_tools(root) & THREED_TOOLS and "apg_query" in kit_tools(root)
    assert not (root / ".opencode/agents/print-reviewer.md").exists()
    assert not (root / ".opencode/agents/vision-analyst.md").exists() and not (root / ".opencode/agents/visual-reviewer.md").exists()
    for rel, text in kit_text(root).items():
        assert not THREED_WORDS.search(text), (rel, THREED_WORDS.search(text).group(0))
    assert json.loads((root / ".opencode/apgl-manifest.json").read_text())["bundles"] == []


def test_core_refuses_3d_commands_tools_and_scanners(core_project):
    root = core_project
    rc, _, err = cli(root, "3mf", "inspect", "x.3mf", check=False)
    assert rc == 1 and "--bundle 3d" in err
    rc, _, err = cli(root, "cad", "inspect", "x.cad.json", check=False)
    assert rc == 1 and "--bundle 3d" in err
    rc, out, _ = cli(root, "tool", "apg_mesh_check", input=json.dumps({"input": {"file": "x.3mf", "directory": str(root)}}))
    assert "belongs to the `3d` bundle" in out
    set_targets(root, [{"name": "models", "include": ["models/**"], "scanners": ["3mf"]}])
    rc, _, err = cli(root, "scan", check=False)
    assert rc == 1 and "`3d` bundle" in err
    _, out, _ = cli(root, "tools")
    assert not {t["name"] for t in json.loads(out)["tools"]} & THREED_TOOLS


def test_core_auto_scan_ignores_3d_files(core_project):
    root = core_project
    (root / "docs").mkdir()
    (root / "docs/readme.md").write_text("# Hello\n")
    (root / "models").mkdir()
    (root / "models/case.cad.json").write_text('{"format": "apgl-cad"}\n')
    _, out, _ = cli(root, "scan")
    assert "cad" not in out.split("with ")[1].split(" ->")[0]
    _, rows, _ = cli(root, "query", "--json", "MATCH (n) WHERE n.fqn CONTAINS 'case.cad' RETURN n.fqn")
    assert json.loads(rows) == []  # not a 3D asset, and not a plain JSON tree either


def test_bundle_on_off_is_sticky_and_prunes(core_project):
    root = core_project
    msgs = []
    install.init(root, bundles=["3d"], log=msgs.append)
    cfg = ApgConfig.load(root)
    assert cfg.bundles == ["3d"] and cfg.has("3d")
    assert {t.name for t in cfg.targets} == {"project", "models"}
    assert any("added the `models` target" in m for m in msgs)
    assert THREED_TOOLS <= kit_tools(root) and (root / ".opencode/agents/print-reviewer.md").exists()
    assert (root / ".opencode/agents/vision-analyst.md").exists() and (root / ".opencode/agents/visual-reviewer.md").exists()
    assert "apg_cad_edit" in (root / "AGENTS.md").read_text() and "apgl:3d" not in (root / "AGENTS.md").read_text()
    install.init(root, log=lambda *_: None)  # no flags: the bundle stays
    assert ApgConfig.load(root).bundles == ["3d"] and THREED_TOOLS <= kit_tools(root)
    msgs = []
    install.init(root, drop_bundles=["3d"], log=msgs.append)
    assert ApgConfig.load(root).bundles == [] and not kit_tools(root) & THREED_TOOLS
    assert not (root / ".opencode/agents/print-reviewer.md").exists()
    assert any("removed stale .opencode/agents/print-reviewer.md" in m for m in msgs)
    assert "apg_cad_edit" not in (root / "AGENTS.md").read_text()


def test_3d_init_fresh_config(project):
    cfg = json.loads((project / "apg/config.json").read_text())
    assert cfg["bundles"] == ["3d"] and cfg["default_target"] == "models"
    assert cfg["targets"][0]["scanners"] == ["3mf", "blend", "cad"]
    snap = (project / "apg/config.json").read_text()
    install.init(project, log=lambda *_: None)
    assert (project / "apg/config.json").read_text() == snap


def test_pre_bundle_config_keeps_3d(repo):
    """A config written before bundles existed (apgl 0.2 always shipped 3D) reads as `3d`."""
    (repo / "apg").mkdir()
    (repo / "apg/config.json").write_text(json.dumps({
        "version": "0.2.0", "default_target": "prints",
        "targets": [{"name": "prints", "include": ["prints/**"]}]}))
    assert config_bundles(json.loads((repo / "apg/config.json").read_text())) == ["3d"]
    msgs = []
    install.init(repo, log=msgs.append)
    d = json.loads((repo / "apg/config.json").read_text())
    assert d["bundles"] == ["3d"] and [t["name"] for t in d["targets"]] == ["prints"]  # targets untouched
    assert (repo / ".opencode/agents/print-reviewer.md").exists()


def test_unknown_bundle_refused(repo):
    with pytest.raises(ValueError, match="unknown bundle"):
        install.init(repo, bundles=["cam"], log=lambda *_: None)


def test_core_agents_grant_no_3d_tool():
    for rel, text in agents.suite([]).items():
        granted = set(re.findall(r'- action: "([^"]+)"', text))
        assert not granted & THREED_TOOLS, (rel, granted & THREED_TOOLS)
    nav = agents.suite([])[".opencode/agents/codebase-navigator.md"]
    assert '"print-reviewer"' not in nav and '"*-implementer"' in nav
    assert '"apg_cad_params"' in agents.suite(["3d"])[".opencode/agents/codebase-navigator.md"]


def test_bundle_text():
    t = "a<!-- apgl:3d -->B<!-- /apgl:3d -->c\n<!-- apgl:3d -->\nblock\n<!-- /apgl:3d -->\nend\n"
    assert agents.bundle_text(t, []) == "ac\nend\n"
    assert agents.bundle_text(t, ["3d"]) == "aBc\nblock\nend\n"
