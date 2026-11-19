"""The `blend` frontend: .blend files -> asset/part records via headless Blender.

Contract as in common.py. The Blender executable comes from APG3D_BLENDER, the
project's apg/config.json `blender`, `blender` on PATH, or the macOS app bundle.
Blender runs with --factory-startup (no user add-ons/prefs) and never opens a GUI.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path

from .common import files, parse_args


def blender_exe(project_dir: Path) -> str | None:
    from .. import paths
    from ..config import ApgConfig
    try:
        root = paths.find_root(project_dir)
        return ApgConfig.load(root).blender_exe()
    except Exception:
        return ApgConfig.from_dict({}).blender_exe()


def script_path(name: str) -> str:
    return str(resources.files("apg3d") / "blender" / name)


def blender_env(project_dir: Path | None) -> dict:
    """Blender writes `~/.thumbnails` (and, without --factory-startup, prefs) into
    HOME; give it a project-local HOME so nothing outside the project is touched."""
    from .. import paths
    home = None
    if project_dir is not None:
        try:
            home = paths.find_root(project_dir) / paths.TRANS / "blender-home"
        except paths.NoProject:
            home = None
    if home is None:
        home = Path(tempfile.gettempdir()) / "apg3d-blender-home"
    home.mkdir(parents=True, exist_ok=True)
    return {**os.environ, "HOME": str(home), "PYTHONNOUSERSITE": "1"}


def run_blender(exe: str, script: str, script_args: list[str], blend: str | None = None,
                timeout: int = 900, project_dir: Path | None = None) -> subprocess.CompletedProcess:
    cmd = [exe, "-b"]
    if blend:
        cmd.append(blend)
    cmd += ["--factory-startup", "-noaudio", "--python-exit-code", "3", "--python", script, "--", *script_args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=blender_env(project_dir))


def main(argv=None) -> int:
    args = parse_args(argv)
    targets = files(args, (".blend",))
    if not targets:
        return 0
    exe = blender_exe(Path(args.dir))
    if not exe:
        print("blend: no Blender executable (set APG3D_BLENDER or apg/config.json `blender`)", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="apg3d-blend-") as td:
        out = Path(td) / "records.jsonl"
        proc = run_blender(exe, script_path("scan_blend.py"),
                           ["--out", str(out), "--prefix", args.id_prefix, *map(str, targets)],
                           project_dir=Path(args.dir))
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout[-4000:] + proc.stderr[-4000:])
            return proc.returncode or 1
        err = [l for l in proc.stderr.splitlines() if "scan_blend" in l or "Traceback" in l]
        if err:
            sys.stderr.write("\n".join(err) + "\n")
        if out.exists():
            sys.stdout.write(out.read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())
