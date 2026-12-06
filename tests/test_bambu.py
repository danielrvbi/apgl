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
