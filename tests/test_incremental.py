import json
import shutil
import sys

import pytest

from apg3d.incremental import facts_root
from conftest import REPO, cli

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


def test_fact_cache_reuses_unchanged_files(project):
    make_3mf.simple_cube(project / "models/a.3mf")
    make_3mf.bambu_project(project / "models/b.3mf")
    _, out, _ = cli(project, "scan")
    assert "3mf cached 0/2" in out
    assert any(facts_root(project).rglob("*.jsonl"))
    assert facts_root(project).is_relative_to(project / ".git")  # shared git common dir, never HOME
    make_3mf.simple_cube(project / "models/a.3mf", size=30)
    _, out, _ = cli(project, "scan")
    assert "3mf cached 1/2" in out
    # identical bytes at two paths: one cached group, two distinct assets
    shutil.copy(project / "models/b.3mf", project / "models/c.3mf")
    _, out, _ = cli(project, "scan")
    assert "3mf cached 3/3" in out or "3mf cached 2/3" in out
    _, out, _ = cli(project, "query", "--json", "MATCH (a:Asset)-[:Contains]->(o:Object {name:'Bracket'}) RETURN a.fqn AS f ORDER BY f")
    assert json.loads(out) == [{"f": "models/b.3mf"}, {"f": "models/c.3mf"}]
    # a cached rescan equals a cold rebuild
    _, warm, _ = cli(project, "query", "MATCH (n) RETURN label(n) AS l, count(*) AS c ORDER BY l")
    shutil.rmtree(facts_root(project))
    cli(project, "scan", "--force")
    _, cold, _ = cli(project, "query", "MATCH (n) RETURN label(n) AS l, count(*) AS c ORDER BY l")
    assert warm == cold
