"""3MF read/write model (pure Python + numpy).

A .3mf is an OPC zip: `_rels/.rels` names the root model part (usually
`3D/3dmodel.model`), whose XML holds `<resources>` (objects with a `<mesh>` or
`<components>`, base materials, color groups) and a `<build>` of items. The
Production extension lets components point into other model parts
(`p:path`, how Bambu Studio stores `3D/Objects/object_N.model`). Slicers add
`Metadata/*.config`: Bambu `model_settings.config` (XML: object names, plates)
and `project_settings.config` (JSON print/filament/printer settings); Prusa
`Slic3r_PE.config` (`; key = value` lines) and `Slic3r_PE_model.config`.

`ThreeMF.load()` parses everything an agent needs; `ThreeMF.save()` re-serialises
the touched XML parts and copies every other zip entry byte-for-byte, so
unknown extensions and thumbnails survive edits.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
MAT = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MODEL_REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
UNIT_MM = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}

for _p, _u in [("", CORE), ("p", PROD), ("m", MAT)]:
    ET.register_namespace(_p, _u)


def q(tag: str, ns: str = CORE) -> str:
    return f"{{{ns}}}{tag}"


IDENTITY = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], dtype=float)


def parse_transform(s: str | None) -> np.ndarray:
    """3MF `transform` = 12 numbers m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32
    (row-vector convention) -> 4x4 column-vector matrix."""
    if not s:
        return IDENTITY.copy()
    v = [float(x) for x in s.split()]
    if len(v) != 12:
        raise ValueError(f"3MF transform needs 12 numbers, got {len(v)}")
    m = IDENTITY.copy()
    m[:3, :3] = np.array(v[:9]).reshape(3, 3).T
    m[:3, 3] = v[9:12]
    return m


def format_transform(m: np.ndarray) -> str:
    r = m[:3, :3].T.reshape(-1).tolist() + m[:3, 3].tolist()
    return " ".join(_num(x) for x in r)


def _num(x: float) -> str:
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


@dataclass
class MeshStats:
    vertices: int
    triangles: int
    bbox_min: list[float]
    bbox_max: list[float]
    volume: float
    manifold: bool
    watertight: bool
    non_manifold_edges: int
    boundary_edges: int
    degenerate_triangles: int

    @property
    def dims(self) -> list[float]:
        return [round(b - a, 6) for a, b in zip(self.bbox_min, self.bbox_max)]


def mesh_stats(verts: np.ndarray, tris: np.ndarray) -> MeshStats:
    if len(verts) == 0 or len(tris) == 0:
        z = [0.0, 0.0, 0.0]
        return MeshStats(len(verts), len(tris), z, z, 0.0, False, False, 0, 0, 0)
    v = verts.astype(float)
    t = tris.astype(np.int64)
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    volume = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)
    degenerate = int(np.sum(np.linalg.norm(np.cross(b - a, c - a), axis=1) < 1e-12))
    directed = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    undirected = np.sort(directed, axis=1)
    _, ucount = np.unique(undirected, axis=0, return_counts=True)
    boundary = int(np.sum(ucount == 1))
    non_manifold = int(np.sum(ucount > 2))
    manifold = boundary == 0 and non_manifold == 0
    # watertight + consistently oriented: every directed edge appears once, its reverse once
    _, dcount = np.unique(directed, axis=0, return_counts=True)
    oriented = bool(np.all(dcount == 1))
    used = np.unique(t)
    vv = v[used]
    return MeshStats(
        vertices=len(v), triangles=len(t),
        bbox_min=[round(float(x), 6) for x in vv.min(axis=0)],
        bbox_max=[round(float(x), 6) for x in vv.max(axis=0)],
        volume=round(abs(volume), 6), manifold=manifold, watertight=manifold and oriented,
        non_manifold_edges=non_manifold, boundary_edges=boundary, degenerate_triangles=degenerate,
    )


@dataclass
class Component:
    objectid: str
    transform: np.ndarray
    path: str | None = None  # production-extension target model part


@dataclass
class Obj:
    id: str
    part: str  # model part path inside the zip ("3D/3dmodel.model")
    name: str
    type: str
    pid: str | None
    pindex: str | None
    verts: np.ndarray | None = None
    tris: np.ndarray | None = None
    tri_props: list | None = None
    components: list[Component] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    elem: ET.Element | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.part, self.id)


@dataclass
class Item:
    objectid: str
    transform: np.ndarray
    printable: bool
    path: str | None
    partnumber: str | None
    elem: ET.Element | None = None


@dataclass
class Material:
    group_id: str
    index: int
    name: str
    color: str | None
    kind: str  # base | color


@dataclass
class Plate:
    number: int
    name: str
    objects: list[str]  # object ids
    metadata: dict


class ThreeMF:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.entries: dict[str, bytes] = {}
        self.trees: dict[str, ET.ElementTree] = {}
        self.root_part = "3D/3dmodel.model"
        self.unit = "millimeter"
        self.metadata: dict[str, str] = {}
        self.objects: dict[tuple[str, str], Obj] = {}
        self.items: list[Item] = []
        self.materials: list[Material] = []
        self.plates: list[Plate] = []
        self.object_settings: dict[str, dict] = {}  # Bambu/Prusa per-object metadata by object id
        self.profiles: dict[str, dict] = {}  # name -> settings
        self.producer: str | None = None

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, path: str | Path) -> "ThreeMF":
        self = cls(Path(path))
        with zipfile.ZipFile(self.path) as z:
            for n in z.namelist():
                self.entries[n] = z.read(n)
        self.root_part = self._find_root_part()
        self._parse_part(self.root_part, root=True)
        # Production-extension parts referenced by components/items
        pending = {c.path for o in list(self.objects.values()) for c in o.components if c.path}
        pending |= {i.path for i in self.items if i.path}
        done = {self.root_part}
        while pending - done:
            part = sorted(pending - done)[0]
            done.add(part)
            if part in self.entries:
                self._parse_part(part, root=False)
                pending |= {c.path for o in self.objects.values() for c in o.components if c.path}
        self._parse_slicer_configs()
        return self

    def _find_root_part(self) -> str:
        rels = self.entries.get("_rels/.rels")
        if rels:
            for r in ET.fromstring(rels).iter(f"{{{REL_NS}}}Relationship"):
                if r.get("Type") == MODEL_REL:
                    return r.get("Target", "").lstrip("/")
        for n in self.entries:
            if n.lower().endswith(".model"):
                return n
        raise ValueError(f"{self.path}: no 3D model part found")

    def _parse_part(self, part: str, root: bool) -> None:
        tree = ET.ElementTree(ET.fromstring(self.entries[part]))
        self.trees[part] = tree
        model = tree.getroot()
        if root:
            self.unit = model.get("unit", "millimeter")
            for m in model.findall(q("metadata")):
                self.metadata[m.get("name", "")] = (m.text or "").strip()
            app = self.metadata.get("Application") or self.metadata.get("BambuStudio:3mfVersion")
            self.producer = self.metadata.get("Application") or ("BambuStudio" if app else None)
        res = model.find(q("resources"))
        if res is not None:
            for bm in res.findall(q("basematerials")):
                for i, b in enumerate(bm.findall(q("base"))):
                    self.materials.append(Material(bm.get("id", ""), i, b.get("name", f"base{i}"),
                                                   b.get("displaycolor"), "base"))
            for cg in res.findall(q("colorgroup", MAT)):
                for i, c in enumerate(cg.findall(q("color", MAT))):
                    self.materials.append(Material(cg.get("id", ""), i, f"color{cg.get('id')}-{i}",
                                                   c.get("color"), "color"))
            for o in res.findall(q("object")):
                self.objects[(part, o.get("id", ""))] = self._parse_object(part, o)
        if root:
            build = model.find(q("build"))
            if build is not None:
                for it in build.findall(q("item")):
                    self.items.append(Item(
                        objectid=it.get("objectid", ""), transform=parse_transform(it.get("transform")),
                        printable=it.get("printable", "1") not in ("0", "false"),
                        path=(it.get(q("path", PROD)) or "").lstrip("/") or None,
                        partnumber=it.get("partnumber"), elem=it))

    def _parse_object(self, part: str, o: ET.Element) -> Obj:
        ob = Obj(id=o.get("id", ""), part=part, name=o.get("name") or f"object{o.get('id')}",
                 type=o.get("type", "model"), pid=o.get("pid"), pindex=o.get("pindex"), elem=o)
        for m in o.findall(q("metadatagroup") + "/" + q("metadata")):
            ob.metadata[m.get("name", "")] = (m.text or "").strip()
        mesh = o.find(q("mesh"))
        if mesh is not None:
            vs = mesh.find(q("vertices"))
            ts = mesh.find(q("triangles"))
            verts = [(float(v.get("x")), float(v.get("y")), float(v.get("z")))
                     for v in (vs if vs is not None else [])]
            tris, props = [], []
            for t in (ts if ts is not None else []):
                tris.append((int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))))
                if t.get("pid") or t.get("p1"):
                    props.append((t.get("pid"), t.get("p1")))
            ob.verts = np.array(verts, dtype=float).reshape(-1, 3)
            ob.tris = np.array(tris, dtype=np.int64).reshape(-1, 3)
            ob.tri_props = props
        comps = o.find(q("components"))
        if comps is not None:
            for c in comps.findall(q("component")):
                ob.components.append(Component(
                    objectid=c.get("objectid", ""), transform=parse_transform(c.get("transform")),
                    path=(c.get(q("path", PROD)) or "").lstrip("/") or None))
        return ob

    def _parse_slicer_configs(self) -> None:
        ms = self.entries.get("Metadata/model_settings.config")
        if ms:
            root = ET.fromstring(ms)
            for o in root.findall("object"):
                md = {m.get("key"): m.get("value") for m in o.findall("metadata")}
                parts = [{k: v for k, v in ((m.get("key"), m.get("value")) for m in p.findall("metadata"))}
                         for p in o.findall("part")]
                self.object_settings[o.get("id", "")] = {**md, "parts": parts}
            for pl in root.findall("plate"):
                md = {m.get("key"): m.get("value") for m in pl.findall("metadata")}
                objs = []
                for inst in pl.findall("model_instance"):
                    im = {m.get("key"): m.get("value") for m in inst.findall("metadata")}
                    if im.get("object_id"):
                        objs.append(im["object_id"])
                num = int(md.get("plater_id") or len(self.plates) + 1)
                self.plates.append(Plate(num, md.get("plater_name") or f"plate {num}", objs, md))
        ps = self.entries.get("Metadata/project_settings.config")
        if ps:
            try:
                self.profiles["project"] = json.loads(ps)
                self.producer = self.producer or "BambuStudio"
            except json.JSONDecodeError:
                pass
        for name in ("Metadata/Slic3r_PE.config", "Metadata/PrusaSlicer.config"):
            raw = self.entries.get(name)
            if raw:
                d = {}
                for line in raw.decode("utf-8", "replace").splitlines():
                    m = re.match(r"^;\s*([\w.]+)\s*=\s*(.*)$", line)
                    if m:
                        d[m.group(1)] = m.group(2)
                self.profiles["project"] = d
                self.producer = self.producer or "PrusaSlicer"
        pm = self.entries.get("Metadata/Slic3r_PE_model.config")
        if pm:
            root = ET.fromstring(pm)
            for o in root.findall("object"):
                md = {m.get("key"): m.get("value") for m in o.findall("metadata") if m.get("type") == "object"}
                self.object_settings.setdefault(o.get("id", ""), {}).update(md)

    # --------------------------------------------------------------- queries
    def scale_mm(self) -> float:
        return UNIT_MM.get(self.unit, 1.0)

    def resolve(self, objectid: str, part: str | None) -> Obj | None:
        return self.objects.get((part or self.root_part, objectid))

    def display_name(self, o: Obj) -> str:
        if o.part == self.root_part:
            s = self.object_settings.get(o.id, {})
            if s.get("name"):
                return s["name"]
        return o.name

    def world_mesh(self, o: Obj, m: np.ndarray | None = None, depth: int = 0) -> tuple[np.ndarray, np.ndarray]:
        """All triangles of `o` (recursing components) under transform `m`."""
        if depth > 32:
            raise ValueError("3MF component cycle")
        m = IDENTITY if m is None else m
        vs, ts, off = [], [], 0
        if o.verts is not None and len(o.verts):
            hv = np.c_[o.verts, np.ones(len(o.verts))] @ m.T
            vs.append(hv[:, :3])
            ts.append(o.tris)
            off = len(o.verts)
        for c in o.components:
            child = self.resolve(c.objectid, c.path or o.part)
            if child is None:
                continue
            cv, ct = self.world_mesh(child, m @ c.transform, depth + 1)
            if len(cv):
                vs.append(cv)
                ts.append(ct + off)
                off += len(cv)
        if not vs:
            return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
        return np.vstack(vs), np.vstack(ts)

    def material_of(self, o: Obj) -> Material | None:
        if o.pid is None:
            return None
        idx = int(o.pindex or 0)
        for mat in self.materials:
            if mat.group_id == o.pid and mat.index == idx:
                return mat
        return None

    def item_objects(self) -> list[tuple[Item, Obj | None]]:
        return [(it, self.resolve(it.objectid, it.path)) for it in self.items]

    # ------------------------------------------------------------------ save
    def save(self, out: str | Path | None = None) -> Path:
        out = Path(out or self.path)
        for part, tree in self.trees.items():
            buf = io.BytesIO()
            tree.write(buf, encoding="UTF-8", xml_declaration=True)
            self.entries[part] = buf.getvalue()
        tmp = out.with_suffix(out.suffix + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            order = ["[Content_Types].xml", "_rels/.rels"]
            for n in order + sorted(k for k in self.entries if k not in order):
                if n in self.entries:
                    z.writestr(n, self.entries[n])
        tmp.replace(out)
        self.path = out
        return out


# --------------------------------------------------------------- authoring

CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f'<Types xmlns="{CT_NS}">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '<Default Extension="png" ContentType="image/png"/>'
    '<Default Extension="config" ContentType="text/xml"/>'
    '</Types>'
)
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f'<Relationships xmlns="{REL_NS}">'
    f'<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="{MODEL_REL}"/>'
    '</Relationships>'
)


def new_model(path: str | Path, unit: str = "millimeter", metadata: dict | None = None) -> ThreeMF:
    """Creates an empty 3MF package at `path` and returns it loaded."""
    model = ET.Element(q("model"), {"unit": unit, "{http://www.w3.org/XML/1998/namespace}lang": "en-US"})
    for k, v in {"Application": "apg3d", **(metadata or {})}.items():
        m = ET.SubElement(model, q("metadata"), {"name": k})
        m.text = str(v)
    ET.SubElement(model, q("resources"))
    ET.SubElement(model, q("build"))
    buf = io.BytesIO()
    ET.ElementTree(model).write(buf, encoding="UTF-8", xml_declaration=True)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("3D/3dmodel.model", buf.getvalue())
    return ThreeMF.load(p)


def read_stl(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Reads a binary or ASCII STL into (unique vertices, triangles)."""
    data = Path(path).read_bytes()
    if data[:5].lower() == b"solid" and b"facet" in data[:1024]:
        pts = [tuple(map(float, m.groups())) for m in
               re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)]
        raw = np.array(pts, dtype=float).reshape(-1, 3)
    else:
        n = int.from_bytes(data[80:84], "little")
        rec = np.frombuffer(data[84:84 + n * 50], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)),
                                                                     ("a", "<u2")]))
        raw = rec["v"].reshape(-1, 3).astype(float)
    uniq, inv = np.unique(np.round(raw, 6), axis=0, return_inverse=True)
    return uniq, inv.reshape(-1, 3).astype(np.int64)


def add_mesh_object(m: ThreeMF, name: str, verts: np.ndarray, tris: np.ndarray,
                    transform: np.ndarray | None = None, build: bool = True) -> str:
    """Appends a mesh object (and a build item) to the root model part; returns its id."""
    tree = m.trees[m.root_part]
    model = tree.getroot()
    res = model.find(q("resources"))
    ids = [int(o.get("id")) for o in res.iter() if o.get("id", "").isdigit()]
    oid = str(max(ids, default=0) + 1)
    o = ET.SubElement(res, q("object"), {"id": oid, "type": "model", "name": name})
    mesh = ET.SubElement(o, q("mesh"))
    vs = ET.SubElement(mesh, q("vertices"))
    for x, y, z in verts:
        ET.SubElement(vs, q("vertex"), {"x": _num(x), "y": _num(y), "z": _num(z)})
    ts = ET.SubElement(mesh, q("triangles"))
    for a, b, c in tris:
        ET.SubElement(ts, q("triangle"), {"v1": str(int(a)), "v2": str(int(b)), "v3": str(int(c))})
    m.objects[(m.root_part, oid)] = m._parse_object(m.root_part, o)
    if build:
        build_el = model.find(q("build"))
        attrs = {"objectid": oid}
        if transform is not None:
            attrs["transform"] = format_transform(transform)
        it = ET.SubElement(build_el, q("item"), attrs)
        m.items.append(Item(oid, transform if transform is not None else IDENTITY.copy(), True, None, None, it))
    return oid
