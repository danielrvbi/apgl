import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from conftest import REPO, cli, git, set_targets

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e
APG_FE = os.environ.get("APGL_TEST_FRONTEND_DIR")
APG_TS = Path(os.environ.get("APGL_TEST_APG_REPO", str(Path(__file__).resolve().parents[2] / "apg"))) / "testdata/ts"


def q(root, cy, target=None):
    _, out, _ = cli(root, "query", "--json", cy, *(["--target", target] if target else []))
    return json.loads(out)


def test_agents_join_every_target(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    (project / ".opencode/agents/threemf-implementer.md").write_text("---\nmode: subagent\n---\nImplements 3MF edits.\n")
    _, out, _ = cli(project, "scan")
    assert "Agent" in out
    agents = {r["f"] for r in q(project, "MATCH (a:Agent) RETURN a.fqn AS f")}
    assert {"agent.codebase-navigator", "agent.threemf-implementer"} <= agents
    assert q(project, "MATCH (:Language {fqn:'agent'})-[:Contains]->(m:Module) RETURN m.fqn AS module") == [{"module": "agent..opencode/agents"}]


def test_structural_streams_auto(project):
    (project / "docs").mkdir()
    (project / "docs/print-guide.md").write_text("# Printing\n\nIntro.\n\n## Bed\n\nGlue.\n\n## Supports\n\nTree.\n# Post\n\nSand.\n")
    (project / "docs/settings.json").write_text(json.dumps({"layer_height": 0.2, "infill": "15%"}))
    make_3mf.simple_cube(project / "docs/sample.3mf")
    set_targets(project, [{"name": "docs", "include": ["docs/**"]}])
    _, out, _ = cli(project, "scan")
    assert "md" in out and "json" in out and "3mf" in out
    secs = q(project, "MATCH (f:File {fqn:'docs/print-guide.md'})-[:Contains]->(s:Struct) RETURN s.fqn AS sec ORDER BY s.start_line")
    assert [r["sec"] for r in secs] == ["md.docs/print-guide.md.Printing", "md.docs/print-guide.md.Printing.Bed",
                                       "md.docs/print-guide.md.Printing.Supports", "md.docs/print-guide.md.Post"]
    nested = q(project, "MATCH (p:Struct)-[:Contains]->(c:Struct) RETURN p.fqn AS parent, c.fqn AS child ORDER BY child")
    assert len(nested) == 2
    keys = q(project, "MATCH (f:File {fqn:'docs/settings.json'})-[:Contains]->(s:Struct) RETURN s.fqn AS sec ORDER BY sec")
    assert [r["sec"] for r in keys] == ["json.docs/settings.json.infill", "json.docs/settings.json.layer_height"]
    assert q(project, "MATCH (f:File) WHERE f.fqn ENDS WITH '.3mf' RETURN f.fqn") == []  # 3D files are never structural
    assert q(project, "MATCH (a:Asset) RETURN a.fqn AS asset") == [{"asset": "docs/sample.3mf"}]


@pytest.mark.skipif(not (APG_FE and (Path(APG_FE) / "tsfrontend/scanner.mjs").exists() and APG_TS.exists()),
                    reason="set APGL_TEST_FRONTEND_DIR to a dir with apg's built tsfrontend/")
def test_reuses_apg_ts_frontend(project):
    for p in APG_TS.iterdir():
        dst = project / p.name
        shutil.copytree(p, dst) if p.is_dir() else shutil.copy(p, dst)
    cfg = json.loads((project / "apg/config.json").read_text())
    cfg["frontend_dir"] = APG_FE
    (project / "apg/config.json").write_text(json.dumps(cfg))
    set_targets(project, [{"name": "models", "include": ["models/**"]},
                          {"name": "code", "include": ["src/**", "package.json"], "scanners": ["ts"]}])
    _, out, _ = cli(project, "scan", "--target", "code")
    assert "with ts" in out
    fns = {r["f"] for r in q(project, "MATCH (f:Function) RETURN f.fqn AS f", target="code")}
    assert "ts.@apg/ts-fixture.src.geometry.Circle.diameter()" in fns
    assert "ts.@apg/ts-fixture.src.geometry.Circle.diameter(number)" in fns
    assert "ts.@apg/ts-fixture.src.geometry.totalArea" in fns
    files = {r["f"] for r in q(project, "MATCH (:Language {fqn:'ts'})-[:Contains]->(:Module)-[:Contains]->(f:File) RETURN f.fqn AS f", target="code")}
    assert files == {"src/geometry.ts", "src/main.ts", "src/shapes.ts"}
    uses = q(project, "MATCH (a:Struct)-[:Uses]->(b:Struct) RETURN a.fqn AS user, b.fqn AS used ORDER BY used", target="code")
    assert {"user": "ts.@apg/ts-fixture.src.geometry.Circle", "used": "ts.@apg/ts-fixture.src.shapes.Shape"} in uses
    _, out, _ = cli(project, "tool", "apg_callers", input=json.dumps(
        {"input": {"fqn": "ts.@apg/ts-fixture.src.geometry.Circle.area", "target": "code"}}))
    assert out.startswith("c.fqn")
