"""Bambu project stamping (set-printer), ready-to-print layout and the multi-filament slice."""

import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from apgl.threed import bambu as B
from apgl.threed import edit_3mf as E
from apgl.threed import slice as S
from apgl.threed import threemf_cmd
from apgl.threed.threemf_io import ThreeMF
from conftest import REPO

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

A1 = ("Bambu Lab A1 0.4 nozzle", "0.16mm High Quality @BBL A1", "Bambu PLA Basic @BBL A1")


def _has_slicer() -> bool:
    exe = S.slicer_exe(None)
    return bool(exe and S.profiles_dir(exe, None))


needs_slicer = pytest.mark.skipif(not _has_slicer(), reason="no Bambu Studio installed")


def _tree(tmp_path):
    p = tmp_path / "BBL"
    for kind, docs in {
        "machine": {"fdm_machine_common": {"nozzle_diameter": ["0.4"]},
                    A1[0]: {"inherits": "fdm_machine_common", "printer_model": "Bambu Lab A1"}},
        "process": {A1[1]: {"layer_height": "0.16", "wall_loops": "2"}},
        "filament": {"fdm_filament_pla": {"filament_density": ["1.26"], "filament_type": ["PLA"]},
                     A1[2]: {"inherits": "fdm_filament_pla", "filament_id": "GFA00"},
                     "Bambu PLA Matte @BBL A1": {"inherits": "fdm_filament_pla", "filament_id": "GFA01"}},
    }.items():
        (p / kind).mkdir(parents=True)
        for name, d in docs.items():
            (p / kind / f"{name}.json").write_text(json.dumps(d))
    return p


def _fake_cli(monkeypatch, tmp_path, calls):
    """A stand-in for `BambuStudio --export-3mf`: records the args, writes a project whose settings echo the
    loaded presets the way the real CLI does (per-filament arrays sized, identity arrays left at one)."""
    pdir = _tree(tmp_path)
    monkeypatch.setattr(B, "locate", lambda root: ("/fake/BambuStudio", pdir))

    def run(cmd, capture_output, text, timeout, cwd):
        calls.append(cmd)
        fils = cmd[cmd.index("--load-filaments") + 1].split(";")
        docs = [json.loads(Path(f).read_text()) for f in fils]
        settings = {"printer_model": "Bambu Lab A1", "version": "02.09.02.62", "curr_bed_type": "Cool Plate",
                    "filament_colour": ["#00AE42"], "filament_map": ["1"], "flush_multiplier": ["1"],
                    "filament_ids": [d["filament_id"] for d in docs], "filament_density": [d["filament_density"][0] for d in docs],
                    "filament_settings_id": [Path(f).stem for f in fils], "wall_loops": "2", "enable_support": "0"}
        with zipfile.ZipFile(Path(cwd) / cmd[cmd.index("--export-3mf") + 1], "w") as z:
            z.writestr("Metadata/project_settings.config", json.dumps(settings))

        class P:
            returncode, stdout, stderr = 0, "", ""
        return P()

    monkeypatch.setattr(B.subprocess, "run", run)
    return pdir


# ------------------------------------------------------------------ task 1

@pytest.mark.unit
def test_flat_presets_resolve_short_filament_name(tmp_path):
    pdir = _tree(tmp_path)
    p = B.flat_presets(pdir, A1[0], A1[1], ["Bambu PLA Basic", "Bambu PLA Matte @BBL A1"])
    assert p["names"]["filaments"] == [A1[2], "Bambu PLA Matte @BBL A1"]
    assert p["filaments"][0]["filament_density"] == ["1.26"] and "inherits" not in p["filaments"][0]
    args = B.write_presets(p, tmp_path / "w")
    assert args[0] == "--load-settings" and len(args[3].split(";")) == 2


@pytest.mark.unit
def test_stamp_pads_colours_overrides_and_guards_flush():
    base = {"filament_colour": ["#00AE42"], "filament_map": ["1"], "flush_multiplier": ["1"], "wall_loops": "2",
            "enable_support": "0", "filament_flow_ratio": ["0.98", "0.98"]}
    s, changed = B.stamp(base, 2, ["#d97757", "161616"], "Textured PEI Plate",
                         {"wall_loops": 3, "filament_flow_ratio": "1"})
    assert s["filament_colour"] == ["#D97757", "#161616"] and s["filament_map"] == ["1", "1"]
    assert s["curr_bed_type"] == "Textured PEI Plate" and s["wall_loops"] == "3"
    assert s["filament_flow_ratio"] == ["1", "1"]  # scalar fills every slot
    assert set(changed) == {"curr_bed_type", "wall_loops", "filament_flow_ratio"}
    assert base["filament_colour"] == ["#00AE42"]  # input untouched
    with pytest.raises(S.SliceError, match="Partial purging"):
        B.stamp(base, 1, overrides={"flush_multiplier": "0"})
    with pytest.raises(S.SliceError, match="colour"):
        B.stamp(base, 1, ["red"])


@pytest.mark.unit
def test_set_printer_op_with_fake_cli_and_cache(tmp_path, monkeypatch):
    calls = []
    _fake_cli(monkeypatch, tmp_path, calls)
    f = tmp_path / "cube.3mf"
    make_3mf.simple_cube(f)
    rc = threemf_cmd.main(["set-printer", str(f), "--printer", A1[0], "--process", A1[1],
                           "--filament", f"{A1[2]},Bambu PLA Matte @BBL A1", "--color", "#D97757,#161616",
                           "--bed-type", "Textured PEI Plate", "enable_support=1"], tmp_path)
    assert rc == 0 and len(calls) == 1
    st = ThreeMF.load(f).profiles["project"]
    assert st["filament_ids"] == ["GFA00", "GFA01"] and st["filament_colour"] == ["#D97757", "#161616"]
    assert st["filament_map"] == ["1", "1"] and st["enable_support"] == "1" and st["curr_bed_type"] == "Textured PEI Plate"
    # a second stamp with the same presets comes from the cache under apg/.trans/bambu
    threemf_cmd.main(["set-printer", str(f), "--printer", A1[0], "--process", A1[1], "--filament",
                      f"{A1[2]},Bambu PLA Matte @BBL A1"], tmp_path)
    assert len(calls) == 1 and list((tmp_path / "apg/.trans/bambu").glob("settings-*.json"))


@pytest.mark.unit
def test_new_with_presets_and_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "slicer_exe", lambda root: None)
    monkeypatch.setattr(B, "slicer_exe", lambda root: None)
    f = tmp_path / "n.3mf"
    with pytest.raises(S.SliceError, match="unavailable"):
        threemf_cmd.main(["new", str(f), "--printer", A1[0], "--process", A1[1], "--filament", A1[2]], tmp_path)
    assert not f.exists()  # no half-made package left behind
    with pytest.raises(S.SliceError, match="need --printer"):
        B.project_settings(A1[0], "", [A1[2]], tmp_path)


@pytest.mark.slicer
@needs_slicer
def test_real_stamp_then_slice(tmp_path):
    f = tmp_path / "cube.3mf"
    make_3mf.simple_cube(f)
    threemf_cmd.main(["set-printer", str(f), "--printer", A1[0], "--process", A1[1], "--filament", A1[2]], tmp_path)
    st = ThreeMF.load(f).profiles["project"]
    assert len(st) >= 600 and st["filament_ids"] == ["GFA00"] and st["printer_model"] == "Bambu Lab A1"
    assert st["print_settings_id"] == A1[1] and st["printer_settings_id"] == A1[0] and st["version"]
    assert st["flush_multiplier"] != ["0"]
    rep = S.slice_3mf(f, tmp_path)
    assert rep["presets"]["filament"] == A1[2] and rep["total_grams"] > 0


# ------------------------------------------------------------------ task 2

def _source(tmp_path):
    """A plain apgl export: a 20 mm cube and a pocketed box, apgl:source metadata, a set-profile override."""
    from apgl.threed.threemf_io import add_mesh_object, new_model
    f = tmp_path / "models" / "parts.3mf"
    m = new_model(f, metadata={"apgl:source": "models/parts.blend"})
    for name, (v, t) in {"Cube": make_3mf.cube(20.0), "Box": make_3mf.pocket_box()}.items():
        oid = add_mesh_object(m, name, v + [50, 60, 5], t)
        E.set_object_metadata(m, oid, "apgl:source", f"models/parts.blend::{name}")
    E.op_set_profile(m, {"wall_loops": "3", "sparse_infill_density": "15%"})
    m.save()
    return f


@pytest.mark.unit
def test_bambu_layout_structure_and_sources(tmp_path, monkeypatch):
    import numpy as np
    from apgl.threed.threemf_io import mesh_stats
    _fake_cli(monkeypatch, tmp_path, [])
    src = _source(tmp_path)
    out = tmp_path / "models" / "print" / "parts_print.3mf"
    rc = threemf_cmd.main(["bambu-layout", str(out), "--from", str(src), "--objects", "Box,Cube",
                           "--rename", "Box=Pocket Box", "--extruder", "Cube=2", "--axis", "y", "--gap", "10",
                           "--printer", A1[0], "--process", A1[1], "--filament", f"{A1[2]},Bambu PLA Matte @BBL A1",
                           "--color", "#D97757,#161616", "--title", "Parts", "enable_support=1"], tmp_path)
    assert rc == 0
    names = set(zipfile.ZipFile(out).namelist())
    assert {"3D/Objects/object_1.model", "3D/Objects/object_2.model", "3D/_rels/3dmodel.model.rels",
            "Metadata/model_settings.config", "Metadata/project_settings.config"} <= names
    m = ThreeMF.load(out)
    placed = {m.display_name(o): (it, o) for it, o in m.item_objects()}
    assert list(placed) == ["Pocket Box", "Cube"]
    assert all(o.components and o.components[0].path for _, o in placed.values())
    assert m.object_settings[placed["Cube"][1].id]["extruder"] == "2"
    assert m.object_settings[placed["Pocket Box"][1].id]["extruder"] == "1"
    assert m.plates and len(m.plates[0].objects) == 2
    srcm = ThreeMF.load(src)
    box = {}
    for name, sname in (("Pocket Box", "Box"), ("Cube", "Cube")):
        it, o = placed[name]
        v, t = m.world_mesh(o, it.transform)
        so = next(x for _, x in srcm.item_objects() if srcm.display_name(x) == sname)
        sv, st = srcm.world_mesh(so)
        assert abs(mesh_stats(v, t).volume - mesh_stats(sv, st).volume) < 1e-3
        assert mesh_stats(v, t).manifold and abs(v[:, 2].min()) < 1e-6  # on the bed
        assert o.metadata["apgl:source"] == f"models/parts.blend::{sname}"
        box[name] = (v.min(0), v.max(0))
    # a row along Y, centred on the A1 bed (128,128), 10 mm apart
    assert abs(box["Cube"][0][1] - box["Pocket Box"][1][1] - 10) < 1e-3
    assert abs((box["Pocket Box"][0][1] + box["Cube"][1][1]) / 2 - 128) < 1e-3
    assert abs((box["Cube"][0][0] + box["Cube"][1][0]) / 2 - 128) < 1e-3
    st = m.profiles["project"]
    assert st["filament_colour"] == ["#D97757", "#161616"] and st["enable_support"] == "1"
    assert st["wall_loops"] == "3"  # the source's deliberate set-profile key carried over
    assert m.metadata["apgl:source"] == "models/parts.blend" and m.metadata["Title"] == "Parts"


@pytest.mark.unit
def test_bambu_layout_scanner_derived_from(tmp_path, monkeypatch, capsys):
    from apgl.scanners import threemf as scan
    _fake_cli(monkeypatch, tmp_path, [])
    src = _source(tmp_path)
    out = tmp_path / "p.3mf"
    E.op_bambu_layout(str(out), str(src), printer=A1[0], process=A1[1], filaments=[A1[2]], root=tmp_path)
    tf = tmp_path / "targets"
    tf.write_text(str(out) + "\n")
    capsys.readouterr()
    scan.main([str(tmp_path), "--targets", str(tf)])
    recs = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]
    to = {r["to"] for r in recs if r["type"] == "derived_from"}
    assert {"models/parts.blend", "models/parts.blend::Cube", "models/parts.blend::Box"} <= to


@pytest.mark.unit
def test_bambu_layout_errors(tmp_path, monkeypatch):
    _fake_cli(monkeypatch, tmp_path, [])
    src = _source(tmp_path)
    with pytest.raises(E.EditError, match="no placed object"):
        E.op_bambu_layout(str(tmp_path / "o.3mf"), str(src), ["Nope"], printer=A1[0], process=A1[1], filaments=[A1[2]],
                          root=tmp_path)
    with pytest.raises(E.EditError, match="extruder out of range"):
        E.op_bambu_layout(str(tmp_path / "o.3mf"), str(src), extruders={"Cube": 2}, printer=A1[0], process=A1[1],
                          filaments=[A1[2]], root=tmp_path)
    with pytest.raises(E.EditError, match="no full Bambu settings"):
        E.op_bambu_layout(str(tmp_path / "o.3mf"), str(src))


@pytest.mark.slicer
@needs_slicer
def test_real_bambu_layout_slices(tmp_path):
    src = _source(tmp_path)
    out = tmp_path / "print.3mf"
    E.op_bambu_layout(str(out), str(src), printer=A1[0], process=A1[1], filaments=[A1[2]], root=tmp_path)
    rep = S.slice_3mf(out, tmp_path)
    assert rep["total_grams"] > 0 and sorted(rep["plates"][0]["objects"]) == ["Box", "Cube"]
    assert not rep["plates"][0]["warning"]


GOLDEN = os.environ.get("APGL_GOLDEN_CLAWD")


@pytest.mark.slicer
@needs_slicer
@pytest.mark.skipif(not GOLDEN, reason="set APGL_GOLDEN_CLAWD to the claudeairpods project (local, CC BY-NC)")
def test_golden_clawd_projects(tmp_path):
    """Rebuilds the two clawd print projects through apgl alone, from stock presets plus the source's own
    set-profile keys, and slices them like the golden files (within 1%). The golden case project was
    re-saved by the app (user preset `… - Copy`, resolved from the user preset folder)."""
    root = Path(GOLDEN)
    src = root / "models" / "clawd_case.3mf"
    oracle = json.loads((root / "tools" / "a1_project_settings.json").read_text())  # the CLI export
    for name, objs, axis, gap, colour in (
            ("clawd_case_print.3mf", {"Print_Bottom": "Clawd Bottom", "Print_Lid": "Clawd Lid"}, 1, 14.0, "#D97757"),
            ("clawd_eyes_print.3mf", {f"Print_Eye_{i}": f"Clawd Eye {i}" for i in range(1, 5)}, 0, 6.0, "#161616")):
        gold = root / "models" / "print" / name
        gs = json.loads(zipfile.ZipFile(gold).read("Metadata/project_settings.config"))
        out = tmp_path / name
        E.op_bambu_layout(str(out), str(src), list(objs), objs, axis, gap, printer=A1[0], process=A1[1],
                          filaments=[A1[2]], colours=[colour], bed_type=gs["curr_bed_type"], root=tmp_path)
        mine = json.loads(zipfile.ZipFile(out).read("Metadata/project_settings.config"))
        assert set(oracle) <= set(mine)
        a, b = S.slice_3mf(out, tmp_path), S.slice_3mf(gold, tmp_path)
        assert abs(a["total_grams"] - b["total_grams"]) <= 0.01 * b["total_grams"] + 0.01
        assert abs(a["total_minutes"] - b["total_minutes"]) <= 0.01 * b["total_minutes"] + 0.5


@pytest.mark.unit
def test_user_preset_resolves_to_system(tmp_path, monkeypatch):
    pdir = _tree(tmp_path)
    user = tmp_path / "user" / "12345" / "process"
    user.mkdir(parents=True)
    (user / f"{A1[1]} - Copy.json").write_text(json.dumps({"inherits": A1[1], "enable_support": "1", "from": "User"}))
    monkeypatch.setenv("APGL_SLICER_USER_PROFILES", str(tmp_path / "user"))
    d = S.flatten(pdir, "process", f"{A1[1]} - Copy")
    assert d["enable_support"] == "1" and d["wall_loops"] == "2"  # user key over the system chain
