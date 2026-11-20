"""The apg3d → apgl rename: legacy installs migrate, legacy env vars and 3MF keys still work."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from apgl import VERSION, install, paths
from apgl.config import ApgConfig
from conftest import REPO, cli

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

LEGACY_OK = {"src/apgl/paths.py", "src/apgl/install.py", "src/apgl/kit/lib/apgl.ts",
             "src/apgl/scanners/threemf.py", "README.md", "tests/test_rename.py"}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.mark.int
def test_migrates_apg3d_install(repo):
    # fabricate what apg3d 0.1 `init` left behind
    old = {".opencode/plugins/apg3d.ts": b"// old plugin\n", ".opencode/lib/apg3d.ts": b"// old lib\n",
           ".opencode/lib/apg3d-tools.json": b'{"tools": []}\n',
           ".opencode/agents/spec-writer.md": b"---\ndescription: old\n---\nold body\n"}
    for rel, b in old.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(b)
    (repo / ".opencode/lib/apg3d.ts").write_bytes(b"// my local edit\n")  # modified -> must be kept
    manifest = {"version": "0.1.0", "files": {r: sha(b) for r, b in old.items()},
                "gitignore": paths.GITIGNORE_ENTRIES, "agents_md": "block"}
    (repo / paths.LEGACY_MANIFEST).write_text(json.dumps(manifest))
    (repo / "apg").mkdir()
    (repo / "apg/config.json").write_text(json.dumps({"version": "0.1.0", "targets": [
        {"name": "models", "include": ["models/**"]}]}))
    (repo / "AGENTS.md").write_text("# Mine\n\nkeep\n\n<!-- apg3d:begin (managed by `apg3d init`; edit outside this block) -->\n"
                                    "# apg3d\nold\n<!-- apg3d:end -->\n")
    (repo / ".gitignore").write_text("# apg3d (transient graph, project worktrees, research scratch)\n"
                                     + "".join(e + "\n" for e in paths.GITIGNORE_ENTRIES))
    msgs = []
    install.init(repo, log=msgs.append)

    assert not (repo / ".opencode/plugins/apg3d.ts").exists()
    assert not (repo / ".opencode/lib/apg3d-tools.json").exists()
    assert (repo / ".opencode/lib/apg3d.ts").read_text() == "// my local edit\n"  # user edit survives
    assert (repo / ".opencode/plugins/apgl.ts").exists() and (repo / ".opencode/lib/apgl-tools.json").exists()
    assert "old body" not in (repo / ".opencode/agents/spec-writer.md").read_text()
    assert not (repo / paths.LEGACY_MANIFEST).exists() and (repo / paths.MANIFEST).exists()
    agents_md = (repo / "AGENTS.md").read_text()
    assert agents_md.startswith("# Mine\n\nkeep\n") and agents_md.count(install.BEGIN) == 1 and "apg3d:begin" not in agents_md
    assert json.loads((repo / "apg/config.json").read_text())["version"] == VERSION == "0.2.0"
    assert (repo / ".gitignore").read_text().count("apg/.trans/") == 1  # no duplicate entries
    assert any("migrated the apg3d install" in m for m in msgs)
    install.uninstall(repo, log=lambda *_: None)
    assert (repo / "AGENTS.md").read_text() == "# Mine\n\nkeep\n" and not (repo / ".gitignore").exists()


@pytest.mark.int
def test_old_layout_version_points_at_init(project):
    p = project / "apg/config.json"
    d = json.loads(p.read_text())
    d["version"] = "0.1.0"
    p.write_text(json.dumps(d))
    rc, _, err = cli(project, "scan", check=False)
    assert rc == 1 and "uv run apgl init" in err
    cli(project, "init")
    cli(project, "scan")


@pytest.mark.unit
def test_legacy_env_vars(monkeypatch, tmp_path):
    fake = tmp_path / "Blender"
    fake.write_text("")
    monkeypatch.delenv("APGL_BLENDER", raising=False)
    monkeypatch.setenv("APG3D_BLENDER", str(fake))
    assert ApgConfig.from_dict({}).blender_exe() == str(fake)
    monkeypatch.setenv("APGL_BLENDER", str(tmp_path / "missing"))
    assert paths.env("BLENDER") == str(tmp_path / "missing")


@pytest.mark.e2e
def test_legacy_3mf_source_key(project):
    from apgl.threed import edit_3mf as E
    from apgl.threed.threemf_io import ThreeMF
    make_3mf.simple_cube(project / "models/a.3mf")
    make_3mf.simple_cube(project / "models/b.3mf")
    m = ThreeMF.load(project / "models/b.3mf")
    E.op_set_metadata(m, {"apg3d:source": "models/a.3mf"})
    m.save()
    cli(project, "scan")
    _, out, _ = cli(project, "query", "--json", "MATCH (x:Asset)-[:DerivedFrom]->(y:Asset) RETURN x.fqn AS d, y.fqn AS s")
    assert json.loads(out) == [{"d": "models/b.3mf", "s": "models/a.3mf"}]


@pytest.mark.unit
def test_no_stray_old_name():
    hits = []
    for base in ("src", "tests", "testdata"):
        for f in (REPO / base).rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                try:
                    if "apg3d" in f.read_text().lower():
                        hits.append(f.relative_to(REPO).as_posix())
                except UnicodeDecodeError:
                    pass
    assert set(hits) <= LEGACY_OK, sorted(set(hits) - LEGACY_OK)
