"""`apgl cad <op> <file.cad.json> ...` — edit, regenerate and export parametric CAD (3d bundle).

Every edit validates the whole model first (nothing is written if it would
become invalid), then regenerates incrementally: only parts whose resolved
inputs changed are rebuilt, and only exports containing a changed part are
rewritten. `--no-build` skips the regeneration. Lengths are millimetres.

  new <file> [--param k=v ...]                 inspect <file> [--json]
  set-param <file> k=v [k=v ...] [--min N|none --max N|none]   impact <file> <param> [<param> ...] [--json]
  batch <file> '[["rm-param","x"],["add-param","y","3"],...]'   all-or-nothing: one validate, one write, one build
  add-param <file> <name> <value|expr> [--min N] [--max N] [--replace]     rm-param <file> <name>
  add-part <file> <name> [--material N] [--color #RRGGBB]      rm-part <file> <name>
  set-expect <file> <part> '<json>'   ({"solids": 2, "max_dims": [x,y,z]}; '{}' clears)
  add-feature <file> <part> '<json spec>' [--before <id>]
  update-feature <file> <part> <id> '<json patch>'   (null removes a key)
  rm-feature <file> <part> <id>
  add-export <file> <out.3mf|.step|.brep|.stl> [--parts A,B] [--into template.3mf]
  build <file> [--parts A,B] [--force] [--json]
  export <file> <out> [--parts A,B] [--into template.3mf]
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
from pathlib import Path

from . import cad_model as M
from .cad_model import CadError


def _abs(p: str, root: Path | None) -> Path:
    q = Path(p)
    return q if q.is_absolute() else Path.cwd() / q


def _json(s: str) -> dict:
    try:
        v = json.loads(s)
    except json.JSONDecodeError as e:
        raise CadError(f"expected a JSON object, got {s!r} ({e.msg})") from None
    if not isinstance(v, dict):
        raise CadError("expected a JSON object")
    return v


def _parts(s: str | None) -> list[str] | None:
    return [x.strip() for x in s.split(",") if x.strip()] if s else None


def inspect(m: M.CadModel) -> dict:
    try:
        vals = m.values()
    except CadError as e:
        vals = {}
        m.errors = m.errors or [str(e)]
    return {
        "file": str(m.path), "errors": m.errors, "violations": m.violations(vals) if vals else [],
        "params": {n: {"value": vals.get(n), "expr": p.expr, "min": p.min, "max": p.max,
                       "used_by": m.referrers_of_param(n)} for n, p in m.params().items()},
        "parts": {n: {"features": [f"{f.get('id')}:{f.get('op')}" + (f"({f['mode']})" if f.get("mode") else "")
                                   for f in m.features(n)],
                      "depends_on": sorted(m.part_refs(n)[1] | m.part_refs(n)[2]),
                      "used_by": m.referrers_of_part(n)} for n in m.parts()},
        "exports": m.exports(),
    }


def render_inspect(d: dict) -> str:
    lines = [f"{d['file']}"]
    for e in d["errors"]:
        lines.append(f"  ERROR {e}")
    for v in d["violations"]:
        lines.append(f"  violation: {v}")
    lines.append("params:")
    for n, p in d["params"].items():
        src = f" = {p['expr']}" if p["expr"] else ""
        b = "".join([f" min {p['min']}" if p["min"] is not None else "", f" max {p['max']}" if p["max"] is not None else ""])
        lines.append(f"  {n}{src} -> {p['value']}{b}" + (f"  (used by {', '.join(p['used_by'])})" if p["used_by"] else ""))
    lines.append("parts:")
    for n, p in d["parts"].items():
        lines.append(f"  {n}: {' > '.join(p['features']) or '(no features)'}"
                     + (f"  depends on {', '.join(p['depends_on'])}" if p["depends_on"] else ""))
    if d["exports"]:
        lines.append("exports:")
        for e in d["exports"]:
            lines.append(f"  {e['path']} <- {', '.join(e.get('parts') or ['all parts'])}"
                         + (f" (into {e['into']})" if e.get("into") else ""))
    return "\n".join(lines)


def _regen(path: Path, root: Path | None, a, impact: dict | None = None) -> str:
    if getattr(a, "no_build", False):
        return ""
    from .cad_build import build
    rep = build(path, root)
    head = ""
    if impact is not None:
        head = (f"impact: params {', '.join(impact['params'])}; parts {', '.join(impact['parts']) or '-'}; "
                f"exports {', '.join(impact['exports']) or '-'}\n")
    return "\n" + head + rep.render()


def main(argv: list[str], root: Path | None) -> int:
    p = argparse.ArgumentParser(prog="apgl cad", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="op", required=True)

    def op(name, *args):
        s = sub.add_parser(name)
        s.add_argument("file")
        for a in args:
            s.add_argument(a)
        return s

    s = op("new")
    s.add_argument("--param", action="append", default=[])
    s = op("inspect")
    s.add_argument("--json", action="store_true")
    s = op("set-param")
    s.add_argument("pairs", nargs="*")
    s.add_argument("--min")
    s.add_argument("--max")
    s.add_argument("--no-build", action="store_true")
    s = op("impact")
    s.add_argument("params", nargs="+")
    s.add_argument("--json", action="store_true")
    s = op("batch", "ops")
    s.add_argument("--no-build", action="store_true")
    s = op("add-param", "name", "value")
    s.add_argument("--replace", action="store_true")
    s.add_argument("--min", type=float)
    s.add_argument("--max", type=float)
    s.add_argument("--no-build", action="store_true")
    s = op("rm-param", "name")
    s.add_argument("--no-build", action="store_true")
    s = op("add-part", "name")
    s.add_argument("--material")
    s.add_argument("--color")
    s.add_argument("--no-build", action="store_true")
    s = op("rm-part", "name")
    s.add_argument("--no-build", action="store_true")
    s = op("set-expect", "part", "spec")
    s.add_argument("--no-build", action="store_true")
    s = op("add-feature", "part", "spec")
    s.add_argument("--before")
    s.add_argument("--no-build", action="store_true")
    s = op("update-feature", "part", "id", "patch")
    s.add_argument("--no-build", action="store_true")
    s = op("rm-feature", "part", "id")
    s.add_argument("--no-build", action="store_true")
    s = op("add-export", "out")
    s.add_argument("--parts")
    s.add_argument("--into")
    s.add_argument("--no-build", action="store_true")
    s = op("build")
    s.add_argument("--parts")
    s.add_argument("--force", action="store_true", help="rewrite every export even if up to date")
    s.add_argument("--json", action="store_true")
    s = op("export", "out")
    s.add_argument("--parts")
    s.add_argument("--into")
    a = p.parse_args(argv)
    path = _abs(a.file, root)

    if a.op == "new":
        if path.exists():
            raise CadError(f"{path} already exists")
        if not path.name.endswith(M.SUFFIX):
            raise CadError(f"CAD sources are named *{M.SUFFIX}")
        m = M.new(path)
        for kv in a.param:
            k, v = kv.split("=", 1)
            M.add_param(m, k, v)
        m.save()
        print(f"created {path}")
        return 0

    if a.op in ("inspect", "impact"):
        m = M.load(path, strict=False)
        if a.op == "inspect":
            d = inspect(m)
            print(json.dumps(d, indent=2) if a.json else render_inspect(d))
        else:
            unknown = [x for x in a.params if x not in m.params()]
            if unknown:
                raise CadError(f"no parameter {', '.join(unknown)}")
            d = m.affected(a.params)
            print(json.dumps(d, indent=2) if a.json else
                  f"params {', '.join(d['params'])}\nfeatures {', '.join(d['features']) or '-'}\n"
                  f"parts {', '.join(d['parts']) or '-'}\nexports {', '.join(d['exports']) or '-'}")
        return 0

    if a.op == "build":
        from .cad_build import build
        rep = build(path, root, parts=_parts(a.parts), force_exports=a.force)
        print(json.dumps(rep.as_dict(), indent=2) if a.json else rep.render())
        return 1 if rep.failed else 0

    if a.op == "export":
        from .cad_build import Evaluator, export
        m = M.load(path)
        parts = _parts(a.parts) or m.part_order()
        out = _abs(a.out, root)
        into = _abs(a.into, root) if a.into else None
        print(export(Evaluator(m, root), m, parts, out, into=into))
        return 0

    with _locked(path):
        m = M.load(path)
        impact = None
        if a.op == "batch":
            ops = json.loads(a.ops)
            if not isinstance(ops, list) or not all(isinstance(o, list) and o for o in ops):
                raise CadError("batch takes a JSON list of argv lists, e.g. [[\"rm-param\",\"x\"]]")
            before = copy.deepcopy(m.raw)
            msgs = []
            M._DEFER = True
            try:
                for o in ops:
                    if o[0] in ("batch", "build", "export", "inspect", "impact", "new"):
                        raise CadError(f"{o[0]!r} is not allowed inside batch")
                    sa = p.parse_args([str(o[0]), a.file, *map(str, o[1:])])
                    _, msg1 = _apply(m, sa)
                    msgs.append(msg1)
            except BaseException:
                m.raw = before
                raise
            finally:
                M._DEFER = False
            errs = m.validate() or []
            errs += m.violations()
            if errs:
                raise CadError("batch refused, nothing written: " + "; ".join(errs))
            msg = f"batch of {len(ops)} ops: " + "; ".join(msgs)
        else:
            impact, msg = _apply(m, a)
        m.save()
    print(msg + _regen(path, root, a, impact))
    return 0


def _bound(v):
    if v is None:
        return M._UNSET
    return None if v.lower() in ("none", "null", "-") else float(v)


@contextlib.contextmanager
def _locked(path: Path):
    """Serialise edits to one file across processes (parallel agents): lock, and the caller re-reads under it."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        yield
        return
    with open(path.with_name(path.name + ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _apply(m, a):
    impact = None
    if a.op == "set-param":
        lo, hi = _bound(a.min), _bound(a.max)
        pairs = {}
        for kv in a.pairs:
            if "=" not in kv:
                raise CadError(f"expected name=value, got {kv!r}")
            k, v = kv.split("=", 1)
            pairs[k.strip()] = v
        if (lo is not M._UNSET or hi is not M._UNSET) and len(pairs) > 1:
            raise CadError("--min/--max apply to a single parameter; pass one name (name=value, or name= to keep the value)")
        if not pairs:
            raise CadError("set-param needs name=value")
        impact = m.affected(list(pairs))
        for k, v in pairs.items():
            M.set_param(m, k, v or None, lo, hi)
        msg = f"set {', '.join(f'{k}={v}' if v else k for k, v in pairs.items())}" + (
            f" bounds [{a.min}, {a.max}]" if (lo is not M._UNSET or hi is not M._UNSET) else "")
    elif a.op == "add-param":
        M.add_param(m, a.name, a.value, a.min, a.max, replace=a.replace)
        msg = f"added parameter {a.name}"
    elif a.op == "rm-param":
        M.rm_param(m, a.name)
        msg = f"removed parameter {a.name}"
    elif a.op == "add-part":
        mat = {"name": a.material, **({"color": a.color} if a.color else {})} if a.material else None
        M.add_part(m, a.name, mat)
        msg = f"added part {a.name}"
    elif a.op == "rm-part":
        M.rm_part(m, a.name)
        msg = f"removed part {a.name}"
    elif a.op == "set-expect":
        M.set_expect(m, a.part, _json(a.spec))
        msg = f"set expect of {a.part}"
    elif a.op == "add-feature":
        fid = M.add_feature(m, a.part, _json(a.spec), before=a.before)
        msg = f"added feature {a.part}#{fid}"
    elif a.op == "update-feature":
        M.update_feature(m, a.part, a.id, _json(a.patch))
        msg = f"updated feature {a.part}#{a.id}"
    elif a.op == "rm-feature":
        M.rm_feature(m, a.part, a.id)
        msg = f"removed feature {a.part}#{a.id}"
    elif a.op == "add-export":
        M.add_export(m, a.out, _parts(a.parts), a.into)
        msg = f"export {a.out} declared"
    else:  # pragma: no cover - argparse guards ops
        raise CadError(f"unknown op {a.op}")
    return impact, msg
