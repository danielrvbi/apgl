"""apg_slice: preset flattening/overlay (unit) and a real Bambu Studio slice when one is installed."""

import json
import sys
import zipfile

import pytest

from apgl.threed import slice as S
from conftest import REPO

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402


def _tree(tmp_path):
    p = tmp_path / "BBL"
    for kind, docs in {
        "machine": {"fdm_machine_common": {"nozzle_diameter": ["0.4"], "printer_model": ""},
                    "Bambu Lab A1 0.4 nozzle": {"inherits": "fdm_machine_common", "printer_model": "Bambu Lab A1"}},
        "process": {"fdm_process_common": {"wall_loops": "2", "sparse_infill_density": "15%", "enable_support": "0",
                                           "layer_height": "0.2"},
                    "0.20mm Standard @BBL A1": {"inherits": "fdm_process_common", "name": "0.20mm Standard @BBL A1"}},
        "filament": {"fdm_filament_pla": {"filament_density": ["1.26"], "filament_type": ["PLA"]},
                     "Bambu PLA Basic @BBL A1": {"inherits": "fdm_filament_pla"}},
    }.items():
        (p / kind).mkdir(parents=True)
        for name, d in docs.items():
            (p / kind / f"{name}.json").write_text(json.dumps(d))
    return p


@pytest.mark.unit
def test_flatten_choose_overlay(tmp_path):
    pdir = _tree(tmp_path)
    f = S.flatten(pdir, "filament", "Bambu PLA Basic @BBL A1")
    assert f["filament_density"] == ["1.26"] and "inherits" not in f
    pkg = {"printer_model": "Bambu Lab A1", "layer_height": "0.2", "wall_loops": "3", "filament_settings_id": "Bambu PLA Basic",
           "filament_type": "PLA", "printer_settings_id": "Bambu Lab A1 0.4 nozzle"}
    names = S.choose(pdir, pkg, None, None, None)
    assert names == ("Bambu Lab A1 0.4 nozzle", "0.20mm Standard @BBL A1", "Bambu PLA Basic @BBL A1")
    proc = S.flatten(pdir, "process", names[1])
    assert S._overlay(proc, pkg) == ["wall_loops"] and proc["wall_loops"] == "3"
    fil = S.flatten(pdir, "filament", names[2])
    S._overlay(fil, {"filament_type": "PETG"})
    assert fil["filament_type"] == ["PETG"]  # scalar package value widened to the preset's list shape
    with pytest.raises(S.SliceError, match="close"):
        S.flatten(pdir, "process", "0.20mm Standard @BBL A1 typo")


@pytest.mark.unit
def test_unavailable_without_slicer(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "slicer_exe", lambda root: None)
    f = tmp_path / "x.3mf"
    make_3mf.simple_cube(f)
    with pytest.raises(S.SliceError, match="unavailable"):
        S.slice_3mf(f, tmp_path)


@pytest.mark.slicer
def test_real_slice(tmp_path):
    if not S.slicer_exe(None) or not S.profiles_dir(S.slicer_exe(None), None):
        pytest.skip("no Bambu Studio installed")
    f = tmp_path / "cube.3mf"
    make_3mf.simple_cube(f)
    with zipfile.ZipFile(f, "a") as z:
        z.writestr("Metadata/project_settings.config",
                   json.dumps({"printer_model": "Bambu Lab A1", "layer_height": "0.2", "wall_loops": "3",
                               "filament_type": "PLA"}))
    rep = S.slice_3mf(f, tmp_path)
    assert rep["total_grams"] > 0 and rep["total_minutes"] > 0
    assert str(rep["settings"]["wall_loops"]) == "3" and "wall_loops" in rep["package_overrides"]
