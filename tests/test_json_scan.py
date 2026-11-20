import json

import pytest

from apgl.scanners.jsontree import JsonError, parse, walk
from conftest import cli, set_targets

PRINTER = """{
  "printer": {
    "model": "Bambu Lab X1 Carbon",
    "bed": { "x": 256, "y": 256, "z": 256 },
    "nozzle": 0.4
  },
  "profile": "fine",
  "enabled": true
}
"""


def tree(text, rel="f.json", **opts):
    nodes, hit = walk(parse(text), rel, opts)
    return {f"{n.scope}.{n.name}": (n.start, n.end, n.props) for n in nodes}, nodes, hit


# ---------------------------------------------------------------- parser

@pytest.mark.unit
def test_parser_lines_jsonc_and_escapes():
    t = parse(PRINTER)
    printer = dict(t.items)["printer"]
    assert (printer.start, printer.end) == (2, 6)
    bed = dict(printer.items)["bed"]
    assert (bed.start, bed.end) == (4, 4) and dict(bed.items)["z"].value == 256
    j = parse('{\n  // comment\n  "a": [1, 2,], /* block */\n  "s": "q\\"x\\u00e9",\n}\n')
    assert j.plain() == {"a": [1, 2], "s": 'q"xé'}
    with pytest.raises(JsonError, match="line 2"):
        parse('{"a": 1,\n "b" 2}')


# ---------------------------------------------------------------- walker (examples 1-9)

@pytest.mark.unit
def test_example1_nested_and_depth_limit():
    m, _, _ = tree(PRINTER, "config/printer.json")
    assert m["config/printer.json.printer"][:2] == (2, 6)
    assert m["config/printer.json.printer"][2]["children"] == 3
    assert m["config/printer.json.printer.bed.x"][2] == {"pointer": "/printer/bed/x", "type": "number", "value": 256}
    assert m["config/printer.json.enabled"][2]["value"] is True
    m1, _, _ = tree(PRINTER, "config/printer.json", max_depth=1)
    assert set(m1) == {"config/printer.json.printer", "config/printer.json.profile", "config/printer.json.enabled"}
    assert m1["config/printer.json.printer"][2]["truncated"] is True


@pytest.mark.unit
def test_example2_scalar_list_is_one_leaf():
    m, nodes, _ = tree('{ "key": [1, 2, 3], "materials": ["PLA", "PETG", "TPU"] }', "cfg/a.json")
    assert len(nodes) == 2
    assert m["cfg/a.json.key"][2] == {"pointer": "/key", "type": "array", "length": 3, "items": [1, 2, 3]}
    m, _, _ = tree(json.dumps({"points": [i / 100 for i in range(5000)]}), max_value_chars=60)
    p = m["f.json.points"][2]
    assert p["length"] == 5000 and p["items_truncated"] and len(p["items"]) < 20


@pytest.mark.unit
def test_example3_4_object_lists_named_by_key_or_index():
    text = json.dumps({"filaments": [{"name": "PLA", "nozzle_temp": 210}, {"name": "PETG", "nozzle_temp": 240},
                                     {"name": "PLA", "nozzle_temp": 215}],
                       "moves": [{"x": 0, "y": 0}, {"x": 10, "y": 5}]}, indent=2)
    m, nodes, _ = tree(text, "config/filaments.json")
    assert m["config/filaments.json.filaments"][2]["length"] == 3
    assert m["config/filaments.json.filaments[name=PETG]"][2]["pointer"] == "/filaments/1"
    assert m["config/filaments.json.filaments[name=PETG].nozzle_temp"][2]["value"] == 240
    assert "config/filaments.json.filaments[name=PLA#1]" in m  # duplicate name
    assert "config/filaments.json.moves[1].y" in m
    by_name = {n.name: i for i, n in enumerate(nodes)}
    assert nodes[by_name["filaments[name=PETG]"]].parent == by_name["filaments"]  # Contains list -> element
    mi, _, _ = tree(text, "c.json", arrays="index")
    assert "c.json.filaments[1].nozzle_temp" in mi
    ml, _, _ = tree(text, "c.json", arrays="leaf")
    assert ml["c.json.filaments"][2]["items"][0]["name"] == "PLA"


@pytest.mark.unit
def test_example5_6_7_lists_of_lists_caps_and_top_level_array():
    m, _, _ = tree('{ "printable_area": [[0,0],[256,0],[256,256],[0,256]], "printable_height": 256 }')
    assert m["f.json.printable_area"][2]["items"] == [[0, 0], [256, 0], [256, 256], [0, 256]]
    big = json.dumps({"parts": [{"id": f"p-{i:03d}", "w": i} for i in range(800)]})
    m, _, _ = tree(big)
    assert m["f.json.parts"][2] == {"pointer": "/parts", "type": "array", "length": 800, "graphed": 50, "truncated": True}
    assert "f.json.parts[id=p-049]" in m and "f.json.parts[id=p-050]" not in m
    m, _, _ = tree('[ { "name": "draft", "layer": 0.28 }, { "name": "fine", "layer": 0.12 } ]', "data/presets.json")
    assert m["data/presets.json.[name=fine].layer"][2]["value"] == 0.12
    assert m["data/presets.json.[name=draft]"][2]["pointer"] == "/0"


@pytest.mark.unit
def test_example8_9_10_keys_budget_values_none():
    m, _, _ = tree('{ "layer height": 0.2, "a.b": 1, "": 3, "x/y": 4 }')
    assert m["f.json.layer-height"][2]["key"] == "layer height"
    assert m["f.json.a%2Eb"][2]["key"] == "a.b" and "f.json.section" in m and "f.json.x%2Fy" in m
    _, nodes, hit = tree(json.dumps({"k": {str(i): {"v": i} for i in range(300)}}), max_nodes=100)
    assert hit and len(nodes) == 100
    m, _, _ = tree(PRINTER, values="none")
    assert m["f.json.printer.bed.x"][2] == {"pointer": "/printer/bed/x", "type": "number"}


# ---------------------------------------------------------------- end to end

@pytest.fixture
def cfgproj(project):
    (project / "config").mkdir()
    (project / "config/printer.json").write_text(PRINTER)
    (project / "config/a.json").write_text('{ "key": [1, 2, 3] }\n')
    (project / "config/package-lock.json").write_text(json.dumps({"name": "x", "packages": {"a": {"v": 1}}}))
    (project / "config/settings.jsonc").write_text('{\n  // tuned\n  "speed": 200,\n}\n')
    (project / "config/broken.json").write_text('{"a": ')
    set_targets(project, [{"name": "configs", "include": ["config/**"], "scanners": ["json"]}])
    return project


def q(root, cy):
    _, out, _ = cli(root, "query", "--json", cy)
    return json.loads(out)


@pytest.mark.e2e
def test_scan_graph_tool_and_override(cfgproj):
    _, out, _ = cli(cfgproj, "scan")
    assert "with json" in out
    rows = q(cfgproj, "MATCH (s:Struct {fqn:'json.config/a.json.key'}) RETURN s.properties AS p, s.start_line AS l")
    assert json.loads(rows[0]["p"])["items"] == [1, 2, 3] and rows[0]["l"] == 1
    chain = q(cfgproj, "MATCH (:File {fqn:'config/printer.json'})-[:Contains]->(a:Struct)-[:Contains]->(b:Struct)"
                       "-[:Contains]->(c:Struct) RETURN c.fqn AS f ORDER BY f")
    assert [r["f"] for r in chain] == [f"json.config/printer.json.printer.bed.{k}" for k in "xyz"]
    lock = q(cfgproj, "MATCH (s:Struct) WHERE s.path = 'config/package-lock.json' RETURN s.fqn AS f, s.properties AS p ORDER BY f")
    assert [r["f"] for r in lock] == ["json.config/package-lock.json.name", "json.config/package-lock.json.packages"]
    assert json.loads(lock[1]["p"])["truncated"] is True  # shallow by default
    assert q(cfgproj, "MATCH (s:Struct {fqn:'json.config/settings.jsonc.speed'}) RETURN s.start_line AS l") == [{"l": 3}]
    assert q(cfgproj, "MATCH (s:Struct) WHERE s.path = 'config/broken.json' RETURN s.fqn") == []
    assert q(cfgproj, "MATCH (f:File {fqn:'config/broken.json'}) RETURN f.fqn AS f") == [{"f": "config/broken.json"}]

    _, out, _ = cli(cfgproj, "tool", "apg_json", input=json.dumps({"input": {"path": "config/printer.json", "prefix": "/printer/bed"}}))
    assert out.splitlines()[0] == "fqn,lines,pointer,type,value"
    assert "json.config/printer.json.printer.bed.x,4-4,/printer/bed/x,number,256" in out
    assert "profile" not in out

    _, out, _ = cli(cfgproj, "scan")
    assert "up to date" in out
    cfg = json.loads((cfgproj / "apg/config.json").read_text())
    cfg["targets"][0]["json"] = {"max_depth": 1}
    (cfgproj / "apg/config.json").write_text(json.dumps(cfg))
    _, out, _ = cli(cfgproj, "scan")
    assert "up to date" not in out  # config change invalidates the target
    assert q(cfgproj, "MATCH (s:Struct) WHERE s.fqn STARTS WITH 'json.config/printer.json.printer.' RETURN s.fqn") == []
