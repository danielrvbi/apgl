"""apgl command line (mirrors apg's subcommands, plus blend/3mf/mesh)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import VERSION
from .config import BUNDLES

THREED_COMMANDS = {"blend", "3mf", "mesh", "measure", "cad"}


def _root(args) -> Path:
    from . import paths
    return paths.find_root(getattr(args, "dir", None) or os.getcwd())


def cmd_init(a):
    from . import install
    install.init(Path(a.dir or os.getcwd()), force=a.force, bundles=a.bundle, drop_bundles=a.no_bundle)


def cmd_uninstall(a):
    from . import install
    install.uninstall(Path(a.dir or os.getcwd()), purge=a.purge, force=a.force)


def cmd_tool(a):
    from . import tools
    return tools.run(a.name)


def cmd_tools(a):
    from . import tools
    from .config import project_bundles
    from . import paths
    try:
        bundles = project_bundles(paths.find_root(os.getcwd()))
    except paths.NoProject:
        bundles = None
    sys.stdout.write(tools.specs_json(bundles))


def cmd_scan(a):
    from . import scan
    root = _root(a)
    targets = None if a.all else [a.target]
    for line in scan.cmd_scan(root, targets=targets, all_targets=a.all, force=a.force,
                              exclude=a.exclude_path, language=a.language):
        print(line)


def cmd_query(a):
    from . import query
    root = _root(a)
    print(query.cmd_query(root, a.cypher, target=a.target, as_json=a.json))


def cmd_targets(a):
    from .config import ApgConfig
    cfg = ApgConfig.load(_root(a))
    for t in cfg.targets:
        mark = "*" if t.name == cfg.default_target else " "
        print(f"{mark} {t.name}\tinclude={','.join(t.include)}\texclude={','.join(t.exclude)}\tscanners={','.join(t.scanners) or 'auto'}")


def _dispatch_module(modname: str):
    def run(a):
        root = _root(a)
        if getattr(a, "sub", None) in THREED_COMMANDS:
            from .config import require_bundle
            require_bundle(root, "3d", f"`apgl {a.sub}`")
        mod = __import__(f"apgl.{modname}", fromlist=["main"])
        return mod.main(a.rest, root)
    return run


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="apgl", description="project-local program/asset graph for opencode")
    p.add_argument("--version", action="version", version=f"apgl {VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="install apgl into THIS project (layout + .opencode kit)")
    s.add_argument("dir", nargs="?")
    s.add_argument("--force", action="store_true", help="overwrite locally modified kit files")
    s.add_argument("--bundle", action="append", default=[], choices=BUNDLES,
                   help="enable an optional sub-bundle (3d = CAD .cad.json/STEP + Blender + 3MF); sticky across re-inits")
    s.add_argument("--no-bundle", action="append", default=[], choices=BUNDLES, help="disable a sub-bundle")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("uninstall", help="remove what init wrote (keeps apg/ unless --purge)")
    s.add_argument("dir", nargs="?")
    s.add_argument("--purge", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_uninstall)

    s = sub.add_parser("tool", help="run one opencode tool (input JSON on stdin)")
    s.add_argument("name")
    s.set_defaults(fn=cmd_tool)

    s = sub.add_parser("tools", help="print the opencode tool registry JSON")
    s.set_defaults(fn=cmd_tools)

    s = sub.add_parser("targets", help="list the configured graph targets")
    s.add_argument("--dir")
    s.set_defaults(fn=cmd_targets)

    s = sub.add_parser("scan", help="scan a target into its graph")
    s.add_argument("--target", "-t")
    s.add_argument("--all", action="store_true", help="scan every target")
    s.add_argument("--force", action="store_true", help="discard the DB and caches first")
    s.add_argument("--exclude-path", action="append", default=[])
    s.add_argument("--language", action="append", default=[])
    s.add_argument("--dir")
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("query", help="run a Cypher query against a target graph (CSV, or --json)")
    s.add_argument("cypher")
    s.add_argument("--target", "-t")
    s.add_argument("--json", action="store_true")
    s.add_argument("--dir")
    s.set_defaults(fn=cmd_query)

    for name, mod, hlp in [
        ("node", "node_cmd", "add|update|rm a durable layer node"),
        ("edge", "node_cmd", "add|update|rm a durable layer edge"),
        ("spec", "spec_lint", "spec lint"),
        ("plan", "plan_cmd", "transient phased plan"),
        ("review", "review_cmd", "feedback lifecycle"),
        ("project", "project_cmd", "start|verify|merge|delete project worktrees"),
        ("session", "session", "start|save|end|abort|status the single-writer session"),
        ("blend", "threed.blend_cmd", "run|new|export-3mf|inspect .blend via headless Blender"),
        ("3mf", "threed.threemf_cmd", "inspect|new|set-printer|bambu-layout|set-metadata|add-object|transform|set-material|"
                                      "set-profile|merge"),
        ("mesh", "threed.mesh_cmd", "check printability / B-Rep validity of an asset (.3mf/.blend/.cad.json/.step)"),
        ("measure", "threed.measure_cmd", "ray|section|pocket: wall thickness, pocket depth, feature size of a model"),
        ("cad", "threed.cad_cmd", "new|inspect|set-param|add-feature|build|export|impact on .cad.json (build123d)"),
    ]:
        s = sub.add_parser(name, help=hlp, add_help=False)
        s.add_argument("rest", nargs=argparse.REMAINDER)
        s.set_defaults(fn=_dispatch_module(mod), dir=None, sub=name)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    a = parser.parse_args(argv)
    # node/edge share node_cmd: prepend which one
    if getattr(a, "sub", None) in ("node", "edge"):
        a.rest = [a.sub, *a.rest]
    try:
        rc = a.fn(a)
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # one-line refusal, like apg's anyhow errors
        from .paths import env
        if env("DEBUG"):
            raise
        print(f"apgl: {e}", file=sys.stderr)
        return 1
    return rc or 0


if __name__ == "__main__":
    sys.exit(main())
