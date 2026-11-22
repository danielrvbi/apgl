from pathlib import Path

import pytest

from apgl.ingest import IngestOptions, ingest, render_function_fqns
from apgl.load.full import build_db
from apgl.query import run, to_csv
from apgl.schema import model

pytestmark = pytest.mark.int

BASE = Path("/abs/repo")

CODE = [
    {"type": "lang_switch", "language": "go"},
    {"type": "module", "fqn": "pkg"},
    {"type": "module", "fqn": "pkg/sub"},
    {"type": "contains", "from": "pkg", "to": "pkg/sub"},
    {"type": "file", "path": "/abs/repo/pkg/store.go", "parent": "pkg", "start_line": 1, "end_line": 50},
    {"type": "struct", "id": "n1", "parent": "pkg", "name": "Store", "path": "/abs/repo/pkg/store.go",
     "start": 10, "end": 90, "start_line": 3, "end_line": 9},
    {"type": "function", "id": "n2", "parent": "pkg.Store", "name": "Get", "params": ["string"],
     "path": "/abs/repo/pkg/store.go", "start": 100, "end": 200, "start_line": 11, "end_line": 20},
    {"type": "function", "id": "n3", "parent": "pkg", "name": "init", "file": "/abs/repo/pkg/store.go",
     "path": "/abs/repo/pkg/store.go", "start": 1, "end": 2, "start_line": 30, "end_line": 31},
    {"type": "function", "id": "n4", "parent": "pkg", "name": "Put", "params": ["int"],
     "path": "/abs/repo/pkg/store.go", "start": 1, "end": 2, "start_line": 40, "end_line": 41},
    {"type": "function", "id": "n5", "parent": "pkg", "name": "Put", "params": ["string"],
     "path": "/abs/repo/pkg/store.go", "start": 1, "end": 2, "start_line": 42, "end_line": 43},
    {"type": "contains", "from": "n1", "to": "n2"},
    {"type": "calls", "from": "n4", "to": "n2"},
    {"type": "uses", "from": "n2", "to": "n1"},
    {"type": "unresolved", "fqn": "fmt.Errorf", "category": "stdlib"},
    {"type": "unresolved_call", "from": "n2", "to": "fmt.Errorf", "target_type": "function"},
    {"type": "calls", "from": "n4", "to": "ghost"},  # dangling -> pruned
]

THREED = [
    {"type": "lang_switch", "language": "3mf"},
    {"type": "asset", "id": "a1", "path": "/abs/repo/models/cube.3mf", "format": "3mf", "units": "millimeter",
     "size_bytes": 1234, "properties": {"Title": "Cube"}},
    {"type": "part", "id": "o1", "asset": "a1", "kind": "object", "key": "Cube", "name": "Cube",
     "obj_type": "model", "dims_x": 20.0, "dims_y": 20.0, "dims_z": 20.0},
    {"type": "part", "id": "o2", "asset": "a1", "kind": "object", "key": "Cube", "name": "Cube"},  # dup key
    {"type": "part", "id": "m1", "asset": "a1", "kind": "mesh", "key": "mesh:1", "vertices": 8, "triangles": 12,
     "manifold": True, "watertight": True, "volume": 8000.0},
    {"type": "part", "id": "b1", "asset": "a1", "kind": "build_item", "key": "build:0", "printable": True,
     "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 10, 10, 0]},
    {"type": "part", "id": "p1", "asset": "a1", "kind": "print_profile", "key": "profile:process",
     "layer_height": 0.2, "infill": "15%", "properties": {"sparse_infill_pattern": "gyroid"}},
    {"type": "contains", "from": "a1", "to": "o1"},
    {"type": "contains", "from": "a1", "to": "o2"},
    {"type": "contains", "from": "a1", "to": "m1"},
    {"type": "contains", "from": "a1", "to": "b1"},
    {"type": "contains", "from": "a1", "to": "p1"},
    {"type": "has_mesh", "from": "o1", "to": "m1"},
    {"type": "builds", "from": "b1", "to": "o1"},
    {"type": "configured_by", "from": "a1", "to": "p1"},
]

SPEC = [
    {"type": "component", "fqn": "solution.component.cube-part", "name": "cube-part", "body": "the cube"},
    {"type": "implemented-by", "from": "solution.component.cube-part", "to": "models/cube.3mf::Cube"},
    {"type": "planned_node", "fqn": "go.pkg.Store.Get", "kind": "function", "name": "Get", "parent": "go.pkg.Store"},
    {"type": "planned_node", "fqn": "go.pkg.Future", "kind": "function", "name": "Future"},
]


def test_function_fqn_rules():
    mk = lambda i, n, p, lang="go": {"id": i, "parent": "go.pkg", "name": n, "params": p, "file": "a.go",
                                     "path": "a.go", "start_line": 1, "language": lang}
    out = dict(render_function_fqns([mk("1", "F", []), mk("2", "G", ["int"]), mk("3", "G", ["string"]),
                                     mk("4", "init", [])]))
    assert out == {"1": "go.pkg.F", "2": "go.pkg.G(int)", "3": "go.pkg.G(string)", "4": "go.pkg.init#a.go"}


def test_ingest_code_and_3d():
    g, rep = ingest(CODE + THREED + SPEC, IngestOptions(base=BASE))
    assert g.label("go.pkg") == "Module" and g.label("go.pkg/sub") == "Module"
    assert g.label("pkg/store.go") == "File"
    assert g.label("go.pkg.Store") == "Struct"
    assert g.label("go.pkg.Store.Get") == "Function"
    assert g.nodes["go.pkg.Store.Get"].get("status") is None  # real code replaced the planned node
    assert g.nodes["go.pkg.Future"]["status"] == "planned"
    assert g.label("go.pkg.init#store.go") == "Function"
    assert {"go.pkg.Put(int)", "go.pkg.Put(string)"} <= set(g.nodes)
    assert ("go.pkg.Put(int)", "go.pkg.Store.Get") in g.edges["Calls"]
    assert ("go", "go.pkg") in g.edges["Contains"]
    assert ("pkg/store.go", "go.pkg.Store") in g.edges["Contains"]
    assert rep.dangling_edges >= 1
    # 3D
    assert g.label("models/cube.3mf") == "Asset"
    assert g.nodes["models/cube.3mf"]["code_type"] == "print"
    assert g.label("models/cube.3mf::Cube") == "Object"
    assert g.label("models/cube.3mf::Cube~2") == "Object" and rep.deduped_parts == 1
    assert ("models/cube.3mf::Cube", "models/cube.3mf::mesh:1") in g.edges["HasMesh"]
    assert ("solution.component.cube-part", "models/cube.3mf::Cube") in g.edges["SpecImplementedBy"]
    assert ("3mf", "models/cube.3mf") in g.edges["Contains"]


def test_build_db_and_query(tmp_path):
    g, _ = ingest(CODE + THREED + SPEC, IngestOptions(base=BASE))
    db_path = tmp_path / "g" / "db.lbug"
    counts = build_db(g, db_path)
    assert counts["Function"] == g.count("Function")
    import ladybug as lb
    db = lb.Database(str(db_path), read_only=True)
    c = lb.Connection(db)
    cols, rows = run(c, "MATCH (o:Object)-[:HasMesh]->(m:Mesh) RETURN o.fqn, m.triangles, m.manifold")
    assert rows == [["models/cube.3mf::Cube", 12, True]]
    cols, rows = run(c, "MATCH (b:BuildItem)-[:Builds]->(o:Object) RETURN b.printable, b.transform")
    assert rows == [[True, "1 0 0 0 1 0 0 0 1 10 10 0"]]
    cols, rows = run(c, "MATCH (a:Asset)-[:ConfiguredBy]->(p:PrintProfile) RETURN p.layer_height, p.properties")
    assert rows[0][0] == 0.2 and "gyroid" in rows[0][1]
    cols, rows = run(c, "MATCH (c:Component)-[:SpecImplementedBy]->(o) RETURN label(o), o.fqn")
    assert rows == [["Object", "models/cube.3mf::Cube"]]
    cols, rows = run(c, "MATCH (f:Function) WHERE f.status = 'planned' RETURN f.fqn")
    assert rows == [["go.pkg.Future"]]
    out = to_csv(*run(c, "MATCH (s:Struct) RETURN s.fqn, s.path"))
    assert out == "s.fqn,s.path\ngo.pkg.Store,pkg/store.go"


def test_ddl_covers_every_wire_rel():
    for wire, rel in model.WIRE_TO_REL.items():
        assert rel in model.REL_TABLES, wire
    assert len(model.TASK_EDGE_TABLES) == 3 + 20 + 5 + 4 + 4  # + Parameter create|modify|delete|rename
