"""Parametric CAD source (`.cad.json`): load, validate, evaluate parameters,
derive dependencies, compute the impact of a change, and edit it in place.

Pure Python (no OpenCascade): `cad_build` evaluates the geometry with build123d.
The file is the editable serialization of the CAD part of the graph; everything
derived from it (B-Rep, STEP, meshes, 3MF) is regenerated, never hand-edited.

    {
      "format": "apgl-cad", "version": 1, "units": "mm",
      "params":  {"width": {"value": 60, "min": 20}, "wall": 2, "inner": {"expr": "width - 2*wall"}},
      "parts":   {"Case": {"material": {"name": "PETG", "color": "#2266ff"},
                           "features": [{"id": "body", "op": "box", "size": ["width", "width", 40]}, ...]}},
      "exports": [{"path": "prints/case.3mf", "parts": ["Case"], "into": "prints/template.3mf"}]
    }

Any string where a number is expected is an expression over parameter names
(`+ - * / ** % ()`, `min`, `max`, `abs`, `sqrt`, `round`). Primitives are centred
in x/y and rest on z=0 before `at` [x,y,z] / `rotate` [rx,ry,rz] (degrees) apply.
`script` features are opaque: build123d code that sees only its declared
`inputs` (`P` = parameter values, `PARTS` = part shapes, `current`) and sets
`result`; its dependencies are exactly those declared inputs.
"""

from __future__ import annotations

import ast
import copy
import os
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

FORMAT = "apgl-cad"
SUFFIX = ".cad.json"
MODES = ("add", "subtract", "intersect")
SELECTORS = ("all", "edges|X", "edges|Y", "edges|Z", ">Z", "<Z", ">X", "<X", ">Y", "<Y")

# op -> (required keys, optional keys). Keys not listed here are refused, so a
# typo never silently drops a dimension.
PLACE = ("at", "rotate", "mode")
OPS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "box": (("size",), PLACE),
    "cylinder": (("radius", "height"), PLACE),
    "sphere": (("radius",), PLACE),
    "cone": (("radius1", "radius2", "height"), PLACE),
    "extrude": (("profile", "height"), PLACE),
    "hole": (("radius", "at"), ("depth",)),
    "fillet": (("radius",), ("select",)),
    "chamfer": (("length",), ("select",)),
    "shell": (("thickness",), ("select",)),
    "mirror": (("plane",), ("mode",)),
    "union": (("part",), ("at", "rotate")),
    "subtract": (("part",), ("at", "rotate")),
    "intersect": (("part",), ("at", "rotate")),
    "import": (("file",), PLACE),
    "script": (("code", "inputs"), ("mode",)),
}
PROFILES = {"rect": ("size",), "circle": ("radius",), "polygon": ("points",)}
PLANES = ("XY", "YZ", "XZ")
# keys whose string values are names/code, never expressions
LITERAL_KEYS = {"id", "op", "mode", "select", "part", "file", "code", "inputs", "kind", "plane", "note"}
ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PART_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_. -]*$")


class CadError(ValueError):
    pass


# ------------------------------------------------------------------ expressions

_FUNCS = {"min": min, "max": max, "abs": abs, "sqrt": math.sqrt, "round": round}
_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b,
        ast.FloorDiv: lambda a, b: a // b}


def _parse(expr: str) -> ast.AST:
    try:
        return ast.parse(expr.strip(), mode="eval").body
    except SyntaxError as e:
        raise CadError(f"bad expression {expr!r}: {e.msg}") from None


def expr_names(expr) -> set[str]:
    """Parameter names an expression (or number) references."""
    if not isinstance(expr, str):
        return set()
    out = set()
    for n in ast.walk(_parse(expr)):
        if isinstance(n, ast.Name) and n.id not in _FUNCS and n.id != "pi":
            out.add(n.id)
    return out


def eval_expr(expr, values: dict[str, float]) -> float:
    if isinstance(expr, bool):
        raise CadError(f"expected a number, got {expr!r}")
    if isinstance(expr, (int, float)):
        return float(expr)
    if not isinstance(expr, str):
        raise CadError(f"expected a number or expression, got {expr!r}")

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return float(n.value)
        if isinstance(n, ast.Name):
            if n.id == "pi":
                return math.pi
            if n.id not in values:
                raise CadError(f"unknown parameter {n.id!r} in {expr!r}")
            return values[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return float(_FUNCS[n.func.id](*[ev(a) for a in n.args]))
        raise CadError(f"unsupported syntax in expression {expr!r}")

    try:
        return ev(_parse(expr))
    except ZeroDivisionError:
        raise CadError(f"division by zero in {expr!r}") from None


# ------------------------------------------------------------------- the model

@dataclass
class Param:
    name: str
    value: float | None = None
    expr: str | None = None
    min: float | None = None
    max: float | None = None
    raw: object = None

    @property
    def source(self):
        return self.expr if self.expr is not None else self.value


@dataclass
class CadModel:
    path: Path | None
    raw: dict
    errors: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- access
    @property
    def units(self) -> str:
        return self.raw.get("units", "mm")

    def params(self) -> dict[str, Param]:
        out = {}
        for name, v in (self.raw.get("params") or {}).items():
            if isinstance(v, dict):
                val = v.get("value")
                ex = v.get("expr")
                if isinstance(val, str):
                    ex, val = val, None
                out[name] = Param(name, None if val is None else float(val), ex, v.get("min"), v.get("max"), v)
            elif isinstance(v, str):
                out[name] = Param(name, None, v, raw=v)
            else:
                out[name] = Param(name, float(v), raw=v)
        return out

    def parts(self) -> dict[str, dict]:
        return self.raw.get("parts") or {}

    def features(self, part: str) -> list[dict]:
        return self.parts()[part].get("features") or []

    def exports(self) -> list[dict]:
        return self.raw.get("exports") or []

    # ------------------------------------------------------------- evaluation
    def param_deps(self) -> dict[str, set[str]]:
        return {n: expr_names(p.expr) for n, p in self.params().items()}

    def values(self) -> dict[str, float]:
        """Every parameter's resolved value (topological; cycles refused)."""
        params = self.params()
        deps = self.param_deps()
        out: dict[str, float] = {}
        state: dict[str, int] = {}

        def visit(n: str, chain: list[str]):
            if state.get(n) == 2:
                return
            if state.get(n) == 1:
                raise CadError(f"parameter cycle: {' -> '.join(chain + [n])}")
            if n not in params:
                raise CadError(f"unknown parameter {n!r} (referenced by {chain[-1] if chain else '?'})")
            state[n] = 1
            for d in sorted(deps[n]):
                visit(d, chain + [n])
            p = params[n]
            out[n] = eval_expr(p.expr, out) if p.expr is not None else float(p.value)
            state[n] = 2

        for n in params:
            visit(n, [])
        return out

    def violations(self, values: dict[str, float] | None = None) -> list[str]:
        values = self.values() if values is None else values
        out = []
        for n, p in self.params().items():
            v = values.get(n)
            if v is None:
                continue
            if p.min is not None and v < float(p.min) - 1e-9:
                out.append(f"parameter {n} = {v:g} is below its min {p.min}")
            if p.max is not None and v > float(p.max) + 1e-9:
                out.append(f"parameter {n} = {v:g} is above its max {p.max}")
        return out

    # ------------------------------------------------------------ dependencies
    def feature_refs(self, feat: dict) -> tuple[set[str], set[str], set[str]]:
        """(parameters, parts, files) a feature depends on. Script features
        depend on exactly their declared inputs."""
        if feat.get("op") == "script":
            inp = feat.get("inputs") or {}
            return set(inp.get("params") or []), set(inp.get("parts") or []), set(inp.get("files") or [])
        params: set[str] = set()

        def walk(v, key=None):
            if isinstance(v, dict):
                for k, x in v.items():
                    if k not in LITERAL_KEYS:
                        walk(x, k)
            elif isinstance(v, list):
                for x in v:
                    walk(x, key)
            elif isinstance(v, str) and key not in LITERAL_KEYS:
                params.update(expr_names(v))

        walk(feat)
        parts = {feat["part"]} if feat.get("part") else set()
        files = {feat["file"]} if feat.get("file") else set()
        return params, parts, files

    def part_refs(self, part: str) -> tuple[set[str], set[str], set[str]]:
        ps, qs, fs = set(), set(), set()
        for f in self.features(part):
            a, b, c = self.feature_refs(f)
            ps |= a
            qs |= b
            fs |= c
        return ps, qs, fs

    def part_order(self) -> list[str]:
        """Parts in build order (referenced parts first); cycles refused."""
        parts = self.parts()
        out: list[str] = []
        state: dict[str, int] = {}

        def visit(p: str, chain: list[str]):
            if state.get(p) == 2:
                return
            if state.get(p) == 1:
                raise CadError(f"part dependency cycle: {' -> '.join(chain + [p])}")
            if p not in parts:
                raise CadError(f"unknown part {p!r} referenced by {chain[-1] if chain else '?'}")
            state[p] = 1
            for q in sorted(self.part_refs(p)[1]):
                visit(q, chain + [p])
            state[p] = 2
            out.append(p)

        for p in parts:
            visit(p, [])
        return out

    def affected(self, changed_params) -> dict:
        """What a change to these parameters touches: the transitively dependent
        parameters, features, parts (incl. parts that use an affected part) and
        exports. Scripts count only through their declared inputs."""
        deps = self.param_deps()
        hit = set(changed_params)
        grew = True
        while grew:
            grew = False
            for n, ds in deps.items():
                if n not in hit and ds & hit:
                    hit.add(n)
                    grew = True
        feats, parts = [], set()
        order = self.part_order()
        for p in order:
            for f in self.features(p):
                ps, qs, _ = self.feature_refs(f)
                if ps & hit or qs & parts:
                    feats.append(f"{p}#{f.get('id')}")
                    parts.add(p)
        exports = [e["path"] for e in self.exports() if set(e.get("parts") or self.parts()) & parts]
        return {"params": sorted(hit), "features": feats, "parts": [p for p in order if p in parts],
                "exports": exports}

    def referrers_of_param(self, name: str) -> list[str]:
        out = [f"param:{n}" for n, ds in self.param_deps().items() if name in ds]
        for p in self.parts():
            out += [f"{p}#{f.get('id')}" for f in self.features(p) if name in self.feature_refs(f)[0]]
        return out

    def referrers_of_part(self, name: str) -> list[str]:
        out = []
        for p in self.parts():
            out += [f"{p}#{f.get('id')}" for f in self.features(p) if name in self.feature_refs(f)[1]]
        out += [f"export:{e['path']}" for e in self.exports() if name in (e.get("parts") or [])]
        return out

    # -------------------------------------------------------------- validation
    def validate(self) -> list[str]:
        errs: list[str] = []
        r = self.raw
        if r.get("format") != FORMAT:
            errs.append(f"`format` must be {FORMAT!r}")
        if r.get("units", "mm") != "mm":
            errs.append("only `units: mm` is supported")
        if not isinstance(r.get("params", {}), dict) or not isinstance(r.get("parts", {}), dict):
            return errs + ["`params` and `parts` must be objects"]
        for n, v in (r.get("params") or {}).items():
            if not NAME_RE.match(n) or n in _FUNCS or n == "pi":
                errs.append(f"bad parameter name {n!r}")
            if isinstance(v, dict) and v.get("value") is None and v.get("expr") is None:
                errs.append(f"parameter {n} needs `value` or `expr`")
            try:
                for src in ([v.get("expr"), v.get("value")] if isinstance(v, dict) else [v]):
                    expr_names(src)
            except CadError as e:
                errs.append(f"parameter {n}: {e}")
        try:
            vals = self.values()
        except CadError as e:
            errs.append(str(e))
            vals = None
        names = set(self.params())
        for pname, part in self.parts().items():
            if not PART_RE.match(pname):
                errs.append(f"bad part name {pname!r}")
            if not isinstance(part, dict) or not isinstance(part.get("features", []), list):
                errs.append(f"part {pname}: `features` must be a list")
                continue
            ids = set()
            for i, f in enumerate(part.get("features") or []):
                where = f"part {pname} feature {f.get('id') or i}"
                op = f.get("op")
                if op not in OPS:
                    errs.append(f"{where}: unknown op {op!r} (ops: {', '.join(OPS)})")
                    continue
                fid = f.get("id")
                if not fid or not ID_RE.match(str(fid)):
                    errs.append(f"{where}: needs an `id` matching {ID_RE.pattern}")
                elif fid in ids:
                    errs.append(f"{where}: duplicate feature id")
                ids.add(fid)
                req, opt = OPS[op]
                for k in req:
                    if k not in f:
                        errs.append(f"{where}: `{op}` needs `{k}`")
                extra = set(f) - set(req) - set(opt) - {"id", "op", "note"}
                if extra:
                    errs.append(f"{where}: unknown keys {sorted(extra)} for `{op}`")
                if f.get("mode", "add") not in MODES:
                    errs.append(f"{where}: mode must be one of {MODES}")
                if f.get("select", "all") not in SELECTORS:
                    errs.append(f"{where}: select must be one of {SELECTORS}")
                if op == "mirror" and f.get("plane") not in PLANES:
                    errs.append(f"{where}: plane must be one of {PLANES}")
                if op == "extrude":
                    prof = f.get("profile") or {}
                    if prof.get("kind") not in PROFILES:
                        errs.append(f"{where}: profile.kind must be one of {sorted(PROFILES)}")
                    else:
                        errs += [f"{where}: profile `{prof['kind']}` needs `{k}`" for k in PROFILES[prof["kind"]]
                                 if k not in prof]
                if op == "script":
                    inp = f.get("inputs")
                    if not isinstance(inp, dict) or set(inp) - {"params", "parts", "files"}:
                        errs.append(f"{where}: `inputs` must be {{params?, parts?, files?}} (declared dependencies)")
                if i == 0 and (op in ("fillet", "chamfer", "shell", "mirror", "hole", "subtract", "intersect")
                               or f.get("mode", "add") != "add"):
                    errs.append(f"{where}: the first feature must create material (op `{op}` needs a body)")
                try:
                    ps, qs, _ = self.feature_refs(f)
                except CadError as e:
                    errs.append(f"{where}: {e}")
                    continue
                unknown = sorted(ps - names)
                for p in unknown:
                    errs.append(f"{where}: unknown parameter {p!r}")
                for q in sorted(qs - set(self.parts())):
                    errs.append(f"{where}: unknown part {q!r}")
                if pname in qs:
                    errs.append(f"{where}: a part cannot reference itself")
                if vals is not None and op != "script" and not unknown:
                    errs += [f"{where}: {e}" for e in _numeric_errors(f, vals)]
        try:
            self.part_order()
        except CadError as e:
            errs.append(str(e))
        for e in self.exports():
            if not e.get("path"):
                errs.append("every export needs a `path`")
                continue
            if not str(e["path"]).lower().endswith((".3mf", ".step", ".stp", ".brep", ".stl")):
                errs.append(f"export {e['path']}: format must be .3mf, .step/.stp, .brep or .stl")
            for q in e.get("parts") or []:
                if q not in self.parts():
                    errs.append(f"export {e['path']}: unknown part {q!r}")
        return errs

    # ------------------------------------------------------------------ save
    def dumps(self) -> str:
        return json.dumps(self.raw, indent=2) + "\n"

    def save(self, path: Path | None = None) -> Path:
        p = Path(path or self.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(self.dumps())
        os.replace(tmp, p)  # atomic: a crash or a parallel reader never sees a half-written file
        self.path = p
        return p


def _numeric_errors(feat: dict, vals: dict) -> list[str]:
    out = []

    def walk(v, key=None):
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in LITERAL_KEYS:
                    walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif key not in LITERAL_KEYS and not isinstance(v, bool):
            try:
                eval_expr(v, vals)
            except CadError as e:
                out.append(str(e))

    walk({k: v for k, v in feat.items() if k != "profile"})
    if isinstance(feat.get("profile"), dict):
        walk({k: v for k, v in feat["profile"].items() if k != "kind"})
    return out


def resolve(v, vals: dict[str, float]):
    """A feature value with every expression evaluated (lists recursively)."""
    if isinstance(v, list):
        return [resolve(x, vals) for x in v]
    if isinstance(v, dict):
        return {k: (x if k in LITERAL_KEYS else resolve(x, vals)) for k, x in v.items()}
    if isinstance(v, bool):
        return v
    return eval_expr(v, vals)


def resolved_feature(feat: dict, vals: dict[str, float]) -> dict:
    """The feature with expressions replaced by numbers (the cache key input)."""
    if feat.get("op") == "script":
        inp = feat.get("inputs") or {}
        return {**feat, "P": {p: vals[p] for p in sorted(inp.get("params") or [])}}
    return {k: (v if k in LITERAL_KEYS else resolve(v, vals)) for k, v in feat.items()}


def load(path: str | Path, strict: bool = True) -> CadModel:
    p = Path(path)
    try:
        raw = json.loads(p.read_text())
    except json.JSONDecodeError as e:
        raise CadError(f"{p}: not JSON ({e})") from None
    if not isinstance(raw, dict):
        raise CadError(f"{p}: must be a JSON object")
    m = CadModel(p, raw)
    m.errors = m.validate()
    if strict and m.errors:
        raise CadError(f"{p}: " + "; ".join(m.errors))
    return m


def new(path: str | Path) -> CadModel:
    return CadModel(Path(path), {"format": FORMAT, "version": 1, "units": "mm", "params": {}, "parts": {},
                                 "exports": []})


# ------------------------------------------------------------------- editing
# Each edit mutates the raw dict (key order preserved), then re-validates; an
# edit that leaves the model invalid is refused and nothing changes.

def _number_or_expr(s: str):
    s = s.strip()
    try:
        return float(s) if any(c in s for c in ".eE") else int(s)
    except ValueError:
        expr_names(s)  # syntax check
        return s


_DEFER = False  # set by `batch`: validate once at the end, not after every step


def _checked(m: CadModel, mutate) -> CadModel:
    before = copy.deepcopy(m.raw)
    mutate(m.raw)
    if _DEFER:
        return m
    errs = m.validate()
    if errs:
        m.raw = before
        raise CadError("; ".join(errs))
    m.errors = []
    return m


_UNSET = object()


def set_param(m: CadModel, name: str, value, min=_UNSET, max=_UNSET) -> CadModel:
    """Set a value and/or bounds. `value=None` keeps the value; a bound of `None` clears it."""
    if name not in m.params():
        raise CadError(f"no parameter {name!r} (have: {', '.join(m.params()) or 'none'}; use add-param)")
    value = _number_or_expr(value) if isinstance(value, str) else value

    def mut(raw):
        cur = raw["params"][name]
        if min is not _UNSET or max is not _UNSET:
            if not isinstance(cur, dict):
                cur = raw["params"][name] = {"value": cur}
            for k, b in (("min", min), ("max", max)):
                if b is _UNSET:
                    continue
                if b is None:
                    cur.pop(k, None)
                else:
                    cur[k] = float(b)
        if value is None:
            return
        if isinstance(cur, dict):
            cur.pop("value", None)
            cur.pop("expr", None)
            cur["expr" if isinstance(value, str) else "value"] = value
        else:
            raw["params"][name] = value
    _checked(m, mut)
    bad = [] if _DEFER else [v for v in m.violations() if v.startswith(f"parameter {name} ")]
    if bad:
        raise CadError("; ".join(bad))
    return m


def add_param(m: CadModel, name: str, value, min=None, max=None, replace=False) -> CadModel:
    if name in m.params() and not replace:
        raise CadError(f"parameter {name!r} already exists (use set-param, or add-param --replace)")
    value = _number_or_expr(value) if isinstance(value, str) else value
    spec: dict = {"expr" if isinstance(value, str) else "value": value}
    if min is not None:
        spec["min"] = float(min)
    if max is not None:
        spec["max"] = float(max)
    return _checked(m, lambda raw: raw.setdefault("params", {}).__setitem__(name, spec))


def rm_param(m: CadModel, name: str) -> CadModel:
    if name not in m.params():
        raise CadError(f"no parameter {name!r}")
    refs = [] if _DEFER else m.referrers_of_param(name)
    if refs:
        raise CadError(f"parameter {name} is still used by {', '.join(refs)}")
    return _checked(m, lambda raw: raw["params"].pop(name))


def add_part(m: CadModel, name: str, material: dict | None = None) -> CadModel:
    if name in m.parts():
        raise CadError(f"part {name!r} already exists")
    spec: dict = {"features": []}
    if material:
        spec = {"material": material, "features": []}
    return _checked(m, lambda raw: raw.setdefault("parts", {}).__setitem__(name, spec))


EXPECT_KEYS = {"solids", "max_dims", "min_dims"}


def set_expect(m: CadModel, part: str, expect: dict) -> CadModel:
    """A part's declared check targets (`apg_mesh_check`): solids (int), max_dims / min_dims ([x, y, z] mm).
    `{}` clears them."""
    if part not in m.parts():
        raise CadError(f"no part {part!r}")
    bad = set(expect) - EXPECT_KEYS
    if bad:
        raise CadError(f"expect keys are {sorted(EXPECT_KEYS)}, got {sorted(bad)}")
    if "solids" in expect and (not isinstance(expect["solids"], int) or expect["solids"] < 1):
        raise CadError("expect.solids must be a positive integer")
    for k in ("max_dims", "min_dims"):
        if k in expect and (not isinstance(expect[k], list) or len(expect[k]) != 3
                            or not all(isinstance(x, (int, float)) for x in expect[k])):
            raise CadError(f"expect.{k} must be [x, y, z] in mm")

    def fn(raw):
        if expect:
            raw["parts"][part]["expect"] = expect
        else:
            raw["parts"][part].pop("expect", None)
    return _checked(m, fn)


def rm_part(m: CadModel, name: str) -> CadModel:
    if name not in m.parts():
        raise CadError(f"no part {name!r}")
    refs = m.referrers_of_part(name)
    if refs:
        raise CadError(f"part {name} is still used by {', '.join(refs)}")
    return _checked(m, lambda raw: raw["parts"].pop(name))


def _part(m: CadModel, part: str) -> dict:
    if part not in m.parts():
        raise CadError(f"no part {part!r} (have: {', '.join(m.parts()) or 'none'}; use add-part)")
    return m.parts()[part]


def add_feature(m: CadModel, part: str, spec: dict, before: str | None = None) -> str:
    feats = _part(m, part).setdefault("features", [])
    spec = dict(spec)
    if not spec.get("id"):
        n = 1
        used = {f.get("id") for f in feats}
        while f"{spec.get('op', 'feature')}{n}" in used:
            n += 1
        spec["id"] = f"{spec.get('op', 'feature')}{n}"
    spec = {"id": spec.pop("id"), "op": spec.pop("op", None), **spec}

    def mut(raw):
        fs = raw["parts"][part]["features"]
        if before is None:
            fs.append(spec)
        else:
            idx = next((i for i, f in enumerate(fs) if f.get("id") == before), None)
            if idx is None:
                raise CadError(f"part {part} has no feature {before!r}")
            fs.insert(idx, spec)
    _checked(m, mut)
    return spec["id"]


def update_feature(m: CadModel, part: str, fid: str, patch: dict) -> CadModel:
    feats = _part(m, part).get("features") or []
    if not any(f.get("id") == fid for f in feats):
        raise CadError(f"part {part} has no feature {fid!r}")

    def mut(raw):
        for f in raw["parts"][part]["features"]:
            if f.get("id") == fid:
                for k, v in patch.items():
                    if k in ("id", "op"):
                        raise CadError("a feature's id and op are fixed (remove it and add a new one)")
                    if v is None:
                        f.pop(k, None)
                    else:
                        f[k] = v
    return _checked(m, mut)


def rm_feature(m: CadModel, part: str, fid: str) -> CadModel:
    feats = _part(m, part).get("features") or []
    if not any(f.get("id") == fid for f in feats):
        raise CadError(f"part {part} has no feature {fid!r}")
    return _checked(m, lambda raw: raw["parts"][part].__setitem__(
        "features", [f for f in raw["parts"][part]["features"] if f.get("id") != fid]))


def add_export(m: CadModel, path: str, parts: list[str] | None = None, into: str | None = None) -> CadModel:
    spec: dict = {"path": path}
    if parts:
        spec["parts"] = list(parts)
    if into:
        spec["into"] = into

    def mut(raw):
        ex = [e for e in raw.setdefault("exports", []) if e.get("path") != path]
        raw["exports"] = ex + [spec]
    return _checked(m, mut)
