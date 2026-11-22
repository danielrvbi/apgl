import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TESTDATA = REPO / "testdata"


def git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An empty fake HOME: every test asserts apgl never writes into it."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    yield h
    assert list(h.iterdir()) == [], f"apgl wrote into HOME: {list(h.rglob('*'))}"


@pytest.fixture
def repo(tmp_path, home):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "commit", "-q", "--allow-empty", "-m", "root")
    return r


@pytest.fixture
def project(repo):
    """An initialised apgl project with the `3d` bundle; its default `models` target covers models/**."""
    from apgl import install
    install.init(repo, log=lambda *_: None, bundles=["3d"])
    return repo


@pytest.fixture
def core_project(repo):
    """An initialised core-only apgl project (no bundles)."""
    from apgl import install
    install.init(repo, log=lambda *_: None)
    return repo


def set_targets(root: Path, targets: list[dict], default: str | None = None):
    p = root / "apg/config.json"
    d = json.loads(p.read_text())
    d["targets"] = targets
    d["default_target"] = default or targets[0]["name"]
    p.write_text(json.dumps(d, indent=2))


def cli(root: Path, *args: str, input: str | None = None, check: bool = True):
    """Runs the apgl CLI in-process with cwd=root; returns (rc, stdout, stderr)."""
    import contextlib
    import io
    import sys

    from apgl.cli import main

    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    os.chdir(root)
    old_stdin = sys.stdin
    if input is not None:
        sys.stdin = io.StringIO(input)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(list(args))
    finally:
        os.chdir(old)
        sys.stdin = old_stdin
    if check and rc != 0:
        raise AssertionError(f"apgl {' '.join(args)} -> {rc}\nstdout:{out.getvalue()}\nstderr:{err.getvalue()}")
    return rc, out.getvalue(), err.getvalue()
