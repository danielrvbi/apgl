import json

import pytest

from apgl import VERSION, install, paths, version_gate
from apgl.config import ApgConfig, Target, matches_glob

pytestmark = pytest.mark.unit


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and ".git/" not in p.as_posix() and not p.as_posix().endswith("/.git")}


def test_init_writes_only_project_paths(repo):
    install.init(repo, log=lambda *_: None)
    written = set(files(repo))
    allowed = ("apg/", ".opencode/", "AGENTS.md", ".gitignore")
    assert all(w.startswith(allowed) for w in written), written
    assert (repo / ".opencode/plugins/apgl.ts").exists()
    assert (repo / ".opencode/lib/apgl-tools.json").exists()
    assert json.loads((repo / "apg/config.json").read_text())["version"] == VERSION
    gi = (repo / ".gitignore").read_text()
    assert all(e in gi for e in paths.GITIGNORE_ENTRIES)
    # HOME emptiness is asserted by the `home` fixture teardown


def test_init_idempotent_and_keeps_local_edits(repo):
    install.init(repo, log=lambda *_: None)
    snap = files(repo)
    install.init(repo, log=lambda *_: None)
    again = files(repo)
    assert snap.keys() == again.keys()
    assert [p for p in snap if snap[p] != again[p]] == []
    msgs = []
    install.init(repo, log=msgs.append)
    assert not any("removed stale" in m for m in msgs), msgs  # a re-init prunes nothing

    lib = repo / ".opencode/lib/apgl.ts"
    lib.write_text("// my edit\n")
    msgs = []
    install.init(repo, log=msgs.append)
    assert lib.read_text() == "// my edit\n"
    assert any("modified locally" in m for m in msgs)
    install.init(repo, force=True, log=lambda *_: None)
    assert lib.read_text() != "// my edit\n"


def test_existing_agents_md_and_gitignore_roundtrip(repo):
    (repo / "AGENTS.md").write_text("# My project\n\nkeep me\n")
    (repo / ".gitignore").write_text("node_modules/\n")
    install.init(repo, log=lambda *_: None)
    text = (repo / "AGENTS.md").read_text()
    assert text.startswith("# My project") and install.BEGIN in text
    install.init(repo, log=lambda *_: None)
    assert (repo / "AGENTS.md").read_text().count(install.BEGIN) == 1
    install.uninstall(repo, log=lambda *_: None)
    assert (repo / "AGENTS.md").read_text() == "# My project\n\nkeep me\n"
    assert (repo / ".gitignore").read_text() == "node_modules/\n"
    assert not (repo / ".opencode").exists()
    assert (repo / "apg/config.json").exists()  # authored layout kept
    install.uninstall(repo, purge=True, log=lambda *_: None)
    assert not (repo / "apg").exists()


def test_version_gate():
    assert version_gate.check_version("0.1.0", "0.1.7") is None
    assert version_gate.check_version("0.1.0", None) == "unversioned"
    assert version_gate.check_version("0.1.0", "x") == "malformed"
    assert version_gate.check_version("0.2.0", "0.1.0") == "older"
    assert version_gate.check_version("0.1.0", "0.2.0") == "newer"


def test_version_gate_blocks(project):
    p = project / "apg/config.json"
    d = json.loads(p.read_text())
    d["version"] = "9.9.0"
    p.write_text(json.dumps(d))
    with pytest.raises(version_gate.VersionBlocked, match="NEWER"):
        version_gate.require_layout_version(project, "re-run `apgl scan`")


def test_globs_and_targets():
    assert matches_glob("models/**", "models/a/b.3mf")
    assert matches_glob("**/archive/**", "models/archive/x.blend")
    assert not matches_glob("models/**", "src/models/x")
    t = Target("prints", include=["models/**", "parts", "lib/*.3mf"], exclude=["**/archive/**"])
    assert t.admits("models/a.3mf") and t.admits("parts/x/y.blend") and t.admits("lib/a.3mf")
    assert not t.admits("models/archive/a.3mf") and not t.admits("src/a.py")
    assert sorted(t.roots()) == ["lib", "models", "parts"]
    assert Target("all", include=["**/*.3mf"]).roots() == [""]
    assert Target("n", include=["a/**", "a/b/**"]).roots() == ["a"]


def test_config_validation():
    with pytest.raises(ValueError):
        ApgConfig.from_dict({"targets": [{"name": "Bad Name", "include": ["x"]}]})
    with pytest.raises(ValueError):
        ApgConfig.from_dict({"targets": [{"name": "a", "include": []}]})
    cfg = ApgConfig.from_dict({"targets": [{"name": "a", "include": ["x/**"]}, {"name": "b", "include": ["y"]}]})
    assert cfg.target(None).name == "a" and cfg.target("b").name == "b"
    with pytest.raises(ValueError, match="unknown target"):
        cfg.target("zzz")
