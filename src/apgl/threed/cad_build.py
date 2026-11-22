"""Evaluates a `.cad.json` with build123d (OpenCascade) and writes its derived artifacts.

Regeneration is incremental per part: a part's cache key hashes its features
with every expression resolved, its upstream parts' keys and any imported
file's digest, so changing a parameter rebuilds only the parts that actually
see it. Built shapes are cached as B-Rep under `apg/.trans/cad/` (transient,
derived — the `.cad.json` stays the source). Exports (3MF for Bambu Studio and
other slicers, STEP, BREP, STL) are rewritten only when one of their parts
changed, or the file is missing.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .. import paths
from . import cad_model
from .cad_model import CadError, CadModel, resolve

ENGINE = "1"  # bump when the op semantics change: invalidates every cached part
TOLERANCE = 0.01  # tessellation, mm
ANGULAR = 0.2


def isolate(root: Path | None) -> None:
    """build123d pulls in ezdxf, which writes a font cache under `~/.cache`; point
    XDG_CACHE_HOME into the project (like Blender's project-local HOME) so
    nothing outside it is touched. A caller-set XDG_CACHE_HOME is respected."""
    import os
    global _ISOLATED
    if "XDG_CACHE_HOME" not in os.environ or os.environ["XDG_CACHE_HOME"] == _ISOLATED:
        d = (root / paths.TRANS / "cache") if root else Path(tempfile.gettempdir()) / "apgl-cache"
        d.mkdir(parents=True, exist_ok=True)
        os.environ["XDG_CACHE_HOME"] = _ISOLATED = str(d)


_ISOLATED: str | None = None


def b3d():
    try:
        import build123d
    except ImportError:
        raise CadError("CAD needs build123d: install the 3d extra (`uv add --dev 'apgl[3d]'`)") from None
    return build123d


def cache_dir(root: Path | None) -> Path:
    d = (root / paths.TRANS / "cad") if root else Path(tempfile.gettempdir()) / "apgl-cad"
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def rel(root: Path | None, p: Path) -> str:
    try:
        return paths.rel(root, p) if root else str(p)
    except Exception:
        return str(p)


# ----------------------------------------------------------------- statistics

def as_part(shape):
    """A build123d Part over the shape's solids (a Part must wrap a compound:
    over a bare TopoDS_Solid its volume reads 0)."""
    B = b3d()
    if isinstance(shape, B.Part):
        return shape
    solids = shape.solids()
    return B.Part(B.Compound(solids).wrapped) if solids else shape


def is_valid(shape) -> bool:
    v = getattr(shape, "is_valid")
    return bool(v() if callable(v) else v)


def closed_shells(shape) -> bool:
    from OCP.BRep import BRep_Tool
    shells = shape.shells()
    return bool(shells) and all(BRep_Tool.IsClosed_s(s.wrapped) for s in shells)


def brep_stats(shape) -> dict:
    bb = shape.bounding_box()
    return {"solids": len(shape.solids()), "faces": len(shape.faces()), "edges": len(shape.edges()),
            "volume": round(float(shape.volume), 4), "area": round(float(shape.area), 4),
            "valid": is_valid(shape), "closed": closed_shells(shape),
            "bbox_min": [round(float(x), 4) for x in bb.min], "bbox_max": [round(float(x), 4) for x in bb.max],
            "dims": [round(float(x), 4) for x in bb.size]}


def tessellate(shape) -> tuple[np.ndarray, np.ndarray]:
    """World-space mm triangle mesh, vertices welded across faces."""
    vs, ts = shape.tessellate(TOLERANCE, ANGULAR)
    if not ts:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    v = np.array([[p.X, p.Y, p.Z] for p in vs], dtype=float)
    t = np.array(ts, dtype=np.int64)
    uniq, inv = np.unique(np.round(v, 6), axis=0, return_inverse=True)
    t = inv.reshape(-1)[t]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    return uniq, t


# ------------------------------------------------------------------ evaluation

@dataclass
class PartResult:
    name: str
    key: str
    shape: object = None
    cached: bool = False
    error: str | None = None


@dataclass
class BuildReport:
    file: str
    built: list[str] = field(default_factory=list)
    cached: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    exports: list[str] = field(default_factory=list)
    unchanged_exports: list[str] = field(default_factory=list)
    stats: dict[str, dict] = field(default_factory=dict)
    violations: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    def render(self) -> str:
        lines = [f"{self.file}: built {', '.join(self.built) or '-'}; cache hits {', '.join(self.cached) or '-'}"]
        for p, e in self.failed.items():
            lines.append(f"  FAILED {p}: {e}")
        for p, s in self.stats.items():
            lines.append(f"  {p}: dims {s['dims']} mm, volume {s['volume']} mm3, solids {s['solids']}, "
                         f"valid {s['valid']}, closed {s['closed']}")
        if self.exports:
            lines.append(f"  wrote {', '.join(self.exports)}")
        if self.unchanged_exports:
            lines.append(f"  up to date {', '.join(self.unchanged_exports)}")
        for v in self.violations:
            lines.append(f"  violation: {v}")
        return "\n".join(lines)


class Evaluator:
    def __init__(self, model: CadModel, root: Path | None):
        if model.errors:
            raise CadError("; ".join(model.errors))
        isolate(root)
        self.m = model
        self.root = root
        self.values = model.values()
        self.cache = cache_dir(root)
        self.keys: dict[str, str] = {}
        self.results: dict[str, PartResult] = {}

    # ------------------------------------------------------------- paths/keys
    def resolve_file(self, f: str) -> Path:
        p = Path(f)
        if p.is_absolute():
            return p
        for base in ([self.root] if self.root else []) + [self.m.path.parent if self.m.path else Path.cwd()]:
            if (base / p).exists():
                return base / p
        raise CadError(f"import file {f} not found (paths are project-relative)")

    def key(self, part: str) -> str:
        if part in self.keys:
            return self.keys[part]
        _, qs, fs = self.m.part_refs(part)
        doc = {"engine": ENGINE, "b3d": getattr(b3d(), "__version__", "?"),
               "features": [cad_model.resolved_feature(f, self.values) for f in self.m.features(part)],
               "parts": {q: self.key(q) for q in sorted(qs)},
               "files": {f: file_sha(self.resolve_file(f)) for f in sorted(fs)}}
        k = hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()[:24]
        self.keys[part] = k
        return k

    # ---------------------------------------------------------------- build
    def part(self, name: str) -> PartResult:
        if name in self.results:
            return self.results[name]
        k = self.key(name)
        cached = self.cache / f"{k}.brep"
        res = PartResult(name, k)
        if cached.exists():
            try:
                res.shape = self._as_part(b3d().import_brep(str(cached)))
                res.cached = True
            except Exception:
                res.shape = None
        if res.shape is None:
            try:
                res.shape = self._evaluate(name)
                b3d().export_brep(res.shape, str(cached))
            except Exception as e:  # surfaced per part; other parts still build
                res.error = f"{type(e).__name__}: {e}" if not isinstance(e, CadError) else str(e)
        self.results[name] = res
        return res

    def _as_part(self, shape):
        return as_part(shape)

    def _place(self, shape, f: dict):
        B = b3d()
        if f.get("rotate") is not None:
            rx, ry, rz = (resolve(f["rotate"], self.values) + [0, 0, 0])[:3]
            shape = B.Rot(rx, ry, rz) * shape
        if f.get("at") is not None:
            x, y, z = (resolve(f["at"], self.values) + [0, 0, 0])[:3]
            shape = B.Pos(x, y, z) * shape
        return shape

    @staticmethod
    def _combine(cur, shape, mode: str):
        if cur is None:
            if mode != "add":
                raise CadError(f"`{mode}` needs an existing body")
            return shape
        return {"add": lambda: cur + shape, "subtract": lambda: cur - shape, "intersect": lambda: cur & shape}[mode]()

    def _select_edges(self, cur, sel: str):
        B = b3d()
        es = cur.edges()
        if sel == "all":
            return es
        if sel.startswith("edges|"):
            return es.filter_by(getattr(B.Axis, sel[-1]))
        groups = es.group_by(getattr(B.Axis, sel[1]))
        return groups[-1] if sel[0] == ">" else groups[0]

    def _select_faces(self, cur, sel: str | None):
        B = b3d()
        if sel in (None, "all"):
            return None
        fs = cur.faces().sort_by(getattr(B.Axis, sel[-1]))
        return fs[-1] if sel[0] == ">" else fs[0]

    def _evaluate(self, name: str):
        B = b3d()
        V = lambda x: resolve(x, self.values)  # noqa: E731
        bottom = (B.Align.CENTER, B.Align.CENTER, B.Align.MIN)
        cur = None
        for f in self.m.features(name):
            op = f["op"]
            mode = f.get("mode", "add")
            where = f"{name}#{f['id']} ({op})"
            try:
                if op == "box":
                    x, y, z = V(f["size"])
                    cur = self._combine(cur, self._place(B.Box(x, y, z, align=bottom), f), mode)
                elif op == "cylinder":
                    cur = self._combine(cur, self._place(B.Cylinder(V(f["radius"]), V(f["height"]), align=bottom), f), mode)
                elif op == "sphere":
                    cur = self._combine(cur, self._place(B.Sphere(V(f["radius"]), align=bottom), f), mode)
                elif op == "cone":
                    cur = self._combine(cur, self._place(B.Cone(V(f["radius1"]), V(f["radius2"]), V(f["height"]),
                                                                align=bottom), f), mode)
                elif op == "extrude":
                    prof = f["profile"]
                    if prof["kind"] == "rect":
                        w, h = V(prof["size"])
                        sk = B.Rectangle(w, h)
                    elif prof["kind"] == "circle":
                        sk = B.Circle(V(prof["radius"]))
                    else:
                        sk = B.Polygon(*[tuple(p) for p in V(prof["points"])], align=None)
                    cur = self._combine(cur, self._place(B.extrude(sk, amount=V(f["height"])), f), mode)
                elif op == "hole":
                    bb = cur.bounding_box()
                    x, y = V(f["at"])[:2]
                    depth = V(f["depth"]) if f.get("depth") is not None else (bb.max.Z - bb.min.Z) + 2
                    tool = B.Pos(x, y, bb.max.Z - depth) * B.Cylinder(V(f["radius"]), depth + 1, align=bottom)
                    cur = cur - tool
                elif op == "fillet":
                    cur = B.fillet(self._select_edges(cur, f.get("select", "all")), radius=V(f["radius"]))
                elif op == "chamfer":
                    cur = B.chamfer(self._select_edges(cur, f.get("select", "all")), length=V(f["length"]))
                elif op == "shell":
                    cur = B.offset(cur, amount=-V(f["thickness"]), openings=self._select_faces(cur, f.get("select")))
                elif op == "mirror":
                    mirrored = B.mirror(cur, about=getattr(B.Plane, f["plane"]))
                    cur = self._combine(cur, mirrored, mode) if mode != "add" else cur + mirrored
                elif op in ("union", "subtract", "intersect"):
                    dep = self.part(f["part"])
                    if dep.shape is None:
                        raise CadError(f"referenced part {f['part']} failed: {dep.error}")
                    cur = self._combine(cur, self._place(dep.shape, f), {"union": "add"}.get(op, op))
                elif op == "import":
                    p = self.resolve_file(f["file"])
                    shape = B.import_step(str(p)) if p.suffix.lower() in (".step", ".stp") else B.import_brep(str(p))
                    cur = self._combine(cur, self._place(self._as_part(shape), f), mode)
                elif op == "script":
                    cur = self._script(f, cur, mode)
            except CadError as e:
                raise CadError(f"{where}: {e}") from None
            except Exception as e:
                raise CadError(f"{where}: {type(e).__name__}: {e}") from None
        if cur is None:
            raise CadError(f"part {name} has no features")
        return self._as_part(cur)

    def _script(self, f: dict, cur, mode: str):
        B = b3d()
        inp = f.get("inputs") or {}
        parts = {}
        for q in inp.get("parts") or []:
            dep = self.part(q)
            if dep.shape is None:
                raise CadError(f"input part {q} failed: {dep.error}")
            parts[q] = dep.shape
        ns = {k: getattr(B, k) for k in dir(B) if not k.startswith("_")}
        ns.update({"P": {p: self.values[p] for p in inp.get("params") or []}, "PARTS": parts,
                   "FILES": {x: str(self.resolve_file(x)) for x in inp.get("files") or []},
                   "current": cur, "result": None})
        exec(compile(f["code"], f"<cad script {f['id']}>", "exec"), ns)  # noqa: S102 - the project's own model code
        res = ns.get("result")
        if res is None:
            raise CadError("script must assign `result` (a build123d shape)")
        return self._combine(cur, res, mode)


# --------------------------------------------------------------------- build

def build(path: Path, root: Path | None, parts: list[str] | None = None, exports: bool = True,
          force_exports: bool = False) -> BuildReport:
    m = cad_model.load(path)
    ev = Evaluator(m, root)
    rep = BuildReport(rel(root, path))
    rep.violations = m.violations(ev.values)
    names = parts or m.part_order()
    for n in names:
        if n not in m.parts():
            raise CadError(f"no part {n!r}")
    for n in [p for p in m.part_order() if p in names]:
        r = ev.part(n)  # upstream parts build (or hit the cache) on demand
        if r.error:
            rep.failed[n] = r.error
        else:
            (rep.cached if r.cached else rep.built).append(n)
            rep.stats[n] = brep_stats(r.shape)
    if exports:
        for e in m.exports():
            eparts = e.get("parts") or m.part_order()
            if parts and not set(eparts) & set(parts):
                continue
            if any(p in rep.failed for p in eparts):
                continue
            out = _resolve_out(root, path, e["path"])
            stamp = _export_stamp(ev, m, e)
            if not force_exports and out.exists() and _stamps(root).get(rel(root, out)) == stamp:
                rep.unchanged_exports.append(e["path"])
                continue
            export(ev, m, eparts, out, into=_resolve_out(root, path, e["into"]) if e.get("into") else None)
            _save_stamp(root, rel(root, out), stamp)
            rep.exports.append(e["path"])
    return rep


def _resolve_out(root: Path | None, src: Path, p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ((root or src.parent) / q)


def _export_stamp(ev: Evaluator, m: CadModel, e: dict) -> str:
    doc = {"parts": {p: ev.key(p) for p in (e.get("parts") or m.part_order())},
           "materials": {p: m.parts()[p].get("material") for p in (e.get("parts") or m.part_order())},
           "into": e.get("into")}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:24]


def _stamps(root: Path | None) -> dict:
    p = cache_dir(root) / "exports.json"
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save_stamp(root: Path | None, out_rel: str, stamp: str) -> None:
    d = _stamps(root)
    d[out_rel] = stamp
    (cache_dir(root) / "exports.json").write_text(json.dumps(d, indent=2, sort_keys=True))


# -------------------------------------------------------------------- export

def mesh_dump(ev: Evaluator, m: CadModel, parts: list[str]) -> dict:
    src = rel(ev.root, m.path) if m.path else None
    objs = []
    for p in parts:
        r = ev.part(p)
        if r.shape is None:
            raise CadError(f"part {p} failed: {r.error}")
        v, t = tessellate(r.shape)
        ob = {"name": p, "vertices": v.reshape(-1).tolist(), "triangles": t.reshape(-1).tolist(),
              "source": f"{src}::{p}" if src else None}
        mat = m.parts()[p].get("material")
        if mat:
            ob["material"] = {"name": mat.get("name", "material"), "color": mat.get("color")}
        objs.append(ob)
    return {"objects": objs}


ARRANGE_GAP = 10.0  # mm between parts laid out on the plate


def bed_center(into: Path | None) -> tuple[float, float]:
    """Plate centre (mm) from the target slicer project's profile, else a 256 mm bed's."""
    if into is not None and into.exists():
        from .checks import build_volume
        from .threemf_io import ThreeMF
        vol = build_volume(ThreeMF.load(into).profiles.get("project"), None)
        if vol:
            return vol[0] / 2, vol[1] / 2
    return 128.0, 128.0


def arrange(dump: dict, center: tuple[float, float]) -> None:
    """Places each object's build item so the parts sit side by side on the bed
    (z = 0), centred on the plate; the meshes stay in CAD coordinates."""
    boxes = []
    for ob in dump["objects"]:
        v = np.array(ob["vertices"], dtype=float).reshape(-1, 3)
        boxes.append((v.min(axis=0), v.max(axis=0)) if len(v) else (np.zeros(3), np.zeros(3)))
    total = sum(float(hi[0] - lo[0]) for lo, hi in boxes) + ARRANGE_GAP * max(len(boxes) - 1, 0)
    x = center[0] - total / 2
    for ob, (lo, hi) in zip(dump["objects"], boxes):
        dx = float(hi[0] - lo[0])
        tf = np.eye(4)
        tf[0, 3] = x - float(lo[0])
        tf[1, 3] = center[1] - float(lo[1] + hi[1]) / 2
        tf[2, 3] = -float(lo[2])
        ob["transform"] = tf.reshape(-1).tolist()
        x += dx + ARRANGE_GAP


def export(ev: Evaluator, m: CadModel, parts: list[str], out: Path, into: Path | None = None) -> str:
    B = b3d()
    out.parent.mkdir(parents=True, exist_ok=True)
    suf = out.suffix.lower()
    src = rel(ev.root, m.path) if m.path else None
    if suf == ".3mf":
        from .edit_3mf import from_mesh_dump
        # No template: an existing package is re-exported in place, so slicer settings, materials and plates
        # stamped into it (apg_3mf_edit set-profile, …) survive a rebuild; only this source's objects change.
        base = into if into is not None else (out if out.exists() else None)
        dump = mesh_dump(ev, m, parts)
        arrange(dump, bed_center(base))
        return from_mesh_dump(str(out), dump, src, base=str(base) if base else None,
                              source_digest=file_sha(m.path) if m.path else None,
                              prune_source=base is not None and into is None)
    shapes = []
    for p in parts:
        r = ev.part(p)
        if r.shape is None:
            raise CadError(f"part {p} failed: {r.error}")
        s = r.shape
        s.label = p
        shapes.append(s)
    obj = B.Compound(children=shapes)  # children keep the part names as STEP labels
    if suf in (".step", ".stp"):
        B.export_step(obj, str(out))
    elif suf == ".brep":
        B.export_brep(obj, str(out))
    elif suf == ".stl":
        B.export_stl(obj, str(out), tolerance=TOLERANCE, angular_tolerance=ANGULAR)
    else:
        raise CadError(f"unsupported export format {suf} (.3mf, .step/.stp, .brep, .stl)")
    return f"wrote {', '.join(parts)} to {out}"


# --------------------------------------------------------------- B-Rep files

def load_brep_file(p: Path) -> list[tuple[str, object]]:
    """(name, solid) per solid of a STEP/BREP exchange file."""
    B = b3d()
    shape = B.import_step(str(p)) if p.suffix.lower() in (".step", ".stp") else B.import_brep(str(p))
    out = []
    labelled = [c for c in getattr(shape, "children", []) or [] if c.solids()]
    if labelled and sum(len(c.solids()) for c in labelled) == len(shape.solids()):
        for i, c in enumerate(labelled):
            for j, s in enumerate(c.solids()):
                base = c.label if c.label and c.label.upper() not in ("COMPOUND", "SOLID") else f"solid{i + 1}"
                out.append((base if len(c.solids()) == 1 else f"{base}.{j + 1}", as_part(s)))
    else:
        for i, s in enumerate(shape.solids()):
            out.append((s.label if getattr(s, "label", "") and s.label.upper() != "SOLID" else f"solid{i + 1}",
                        as_part(s)))
    seen: dict[str, int] = {}
    uniq = []
    for n, s in out:
        seen[n] = seen.get(n, 0) + 1
        uniq.append((n if seen[n] == 1 else f"{n}~{seen[n]}", s))
    return uniq
