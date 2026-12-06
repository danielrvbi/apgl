"""Builds the 3MF test fixtures (deterministic, no slicer needed).

    python testdata/make_3mf.py <out dir>
"""

import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np

CUBE_V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
CUBE_T = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                   [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])
PLANE_V = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]], float)
PLANE_T = np.array([[0, 1, 2], [0, 2, 3]])


def cube(size: float):
    return CUBE_V * size, CUBE_T


def pocket_box(w=20.0, d=30.0, h=10.0, pocket=(7.25, 8.5, 5.5, 13.0), depth=1.2):
    """A closed, manifold box [0,w]x[0,d]x[0,h] with a rectangular pocket (x0, y0, width, length) `depth` deep
    cut into its top face. Built on a 4x4 vertex grid so no edge has a T-junction."""
    x0, y0, pw, pl = pocket
    xs, ys = [0.0, x0, x0 + pw, w], [0.0, y0, y0 + pl, d]
    verts: dict = {}
    tris: list = []

    def vid(p):
        return verts.setdefault(tuple(round(c, 9) for c in p), len(verts))

    def quad(a, b, c, e, normal):
        pa, pb, pc = (np.array(x, float) for x in (a, b, c))
        if np.dot(np.cross(pb - pa, pc - pa), normal) < 0:
            a, b, c, e = a, e, c, b
        ia, ib, ic, ie = (vid(x) for x in (a, b, c, e))
        tris.extend([(ia, ib, ic), (ia, ic, ie)])

    for i in range(3):
        for j in range(3):
            xa, xb, ya, yb = xs[i], xs[i + 1], ys[j], ys[j + 1]
            quad((xa, ya, 0), (xb, ya, 0), (xb, yb, 0), (xa, yb, 0), (0, 0, -1))
            z = h - depth if (i, j) == (1, 1) else h
            quad((xa, ya, z), (xb, ya, z), (xb, yb, z), (xa, yb, z), (0, 0, 1))
    for i in range(3):  # outer walls, split on the grid
        xa, xb = xs[i], xs[i + 1]
        quad((xa, 0, 0), (xb, 0, 0), (xb, 0, h), (xa, 0, h), (0, -1, 0))
        quad((xa, d, 0), (xb, d, 0), (xb, d, h), (xa, d, h), (0, 1, 0))
        ya, yb = ys[i], ys[i + 1]
        quad((0, ya, 0), (0, yb, 0), (0, yb, h), (0, ya, h), (-1, 0, 0))
        quad((w, ya, 0), (w, yb, 0), (w, yb, h), (w, ya, h), (1, 0, 0))
    zb = h - depth  # pocket walls face into the pocket
    quad((xs[1], ys[1], zb), (xs[2], ys[1], zb), (xs[2], ys[1], h), (xs[1], ys[1], h), (0, 1, 0))
    quad((xs[1], ys[2], zb), (xs[2], ys[2], zb), (xs[2], ys[2], h), (xs[1], ys[2], h), (0, -1, 0))
    quad((xs[1], ys[1], zb), (xs[1], ys[2], zb), (xs[1], ys[2], h), (xs[1], ys[1], h), (1, 0, 0))
    quad((xs[2], ys[1], zb), (xs[2], ys[2], zb), (xs[2], ys[2], h), (xs[2], ys[1], h), (-1, 0, 0))
    v = np.array(sorted(verts, key=verts.get), float)
    return v, np.array(tris, np.int64)


def mesh_xml(v, t):
    vs = "".join(f'<vertex x="{x:g}" y="{y:g}" z="{z:g}"/>' for x, y, z in v)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in t)
    return f"<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh>"


CT = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
      '<Default Extension="config" ContentType="text/xml"/></Types>')
RELS = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        '</Relationships>')
NS = 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"'
PNS = 'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"'


def write_zip(path: Path, entries: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in entries.items():
            z.writestr(k, v)


def simple_cube(path: Path, size=20.0):
    v, t = cube(size)
    model = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" {NS}>'
             '<metadata name="Title">Cube</metadata><metadata name="Application">fixture</metadata>'
             '<resources><basematerials id="1"><base name="PLA Red" displaycolor="#FF0000FF"/></basematerials>'
             f'<object id="2" type="model" name="Cube" pid="1" pindex="0">{mesh_xml(v, t)}</object></resources>'
             '<build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 100 100 0"/></build></model>')
    write_zip(path, {"[Content_Types].xml": CT, "_rels/.rels": RELS, "3D/3dmodel.model": model})


def bambu_project(path: Path):
    """Bambu-style package: production-extension sub-model, 2 build objects,
    plates and project settings; the 'Sheet' object is a non-manifold plane."""
    cv, ct = cube(10.0)
    sub = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" {NS}><resources>'
           f'<object id="1" type="model">{mesh_xml(cv, ct)}</object>'
           f'<object id="3" type="model">{mesh_xml(PLANE_V, PLANE_T)}</object>'
           '</resources><build/></model>')
    root = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" {NS} {PNS} requiredextensions="p">'
            '<metadata name="Application">BambuStudio-01.10.00.00</metadata>'
            '<metadata name="BambuStudio:3mfVersion">1</metadata><resources>'
            '<object id="2" type="model"><components>'
            '<component p:path="/3D/Objects/object_1.model" objectid="1" transform="1 0 0 0 1 0 0 0 2 0 0 0"/>'
            '</components></object>'
            '<object id="4" type="model"><components>'
            '<component p:path="/3D/Objects/object_1.model" objectid="3"/></components></object>'
            '</resources><build>'
            '<item objectid="2" transform="1 0 0 0 1 0 0 0 1 128 128 0" printable="1"/>'
            '<item objectid="4" transform="1 0 0 0 1 0 0 0 1 20 20 0" printable="0"/>'
            '</build></model>')
    settings = ('<?xml version="1.0" encoding="UTF-8"?><config>'
                '<object id="2"><metadata key="name" value="Bracket"/><metadata key="extruder" value="1"/>'
                '<part id="1" subtype="normal_part"><metadata key="name" value="Bracket body"/></part></object>'
                '<object id="4"><metadata key="name" value="Sheet"/></object>'
                '<plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value="main"/>'
                '<model_instance><metadata key="object_id" value="2"/><metadata key="instance_id" value="0"/></model_instance>'
                '</plate>'
                '<plate><metadata key="plater_id" value="2"/>'
                '<model_instance><metadata key="object_id" value="4"/></model_instance></plate>'
                '</config>')
    project = json.dumps({"layer_height": "0.16", "sparse_infill_density": "20%",
                          "printer_model": "Bambu Lab X1 Carbon", "filament_type": ["PLA"],
                          "enable_support": "0", "wall_loops": "3"})
    write_zip(path, {"[Content_Types].xml": CT, "_rels/.rels": RELS, "3D/3dmodel.model": root,
                     "3D/Objects/object_1.model": sub, "Metadata/model_settings.config": settings,
                     "Metadata/project_settings.config": project, "Metadata/plate_1.png": b"\x89PNG fake"})


if __name__ == "__main__":
    out = Path(sys.argv[1])
    simple_cube(out / "cube.3mf")
    bambu_project(out / "bracket.3mf")
