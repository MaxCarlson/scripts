"""setup.py must never lose a working .venv when recreation fails."""
import importlib.util
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[1] / "setup.py"


@pytest.fixture()
def setup_module(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("scripts_root_setup_under_test", SETUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / "marker").write_text("working")
    monkeypatch.setattr(module, "VENV_DIR", venv)
    return module, venv


def test_failed_recreation_restores_original(setup_module, monkeypatch):
    module, venv = setup_module

    def failing_create():
        venv.mkdir()
        (venv / "partial").write_text("x")
        raise RuntimeError("uv failed")

    monkeypatch.setattr(module, "_create_venv", failing_create)
    with pytest.raises(RuntimeError):
        module._recreate_venv()
    assert (venv / "marker").read_text() == "working"
    assert not (venv / "partial").exists()
    assert not list(venv.parent.glob(".venv.replaced.*"))


def test_successful_recreation_replaces_venv(setup_module, monkeypatch):
    module, venv = setup_module
    monkeypatch.setattr(module, "_create_venv", lambda: (venv.mkdir(), (venv / "new").write_text("n")))
    module._recreate_venv()
    assert (venv / "new").exists() and not (venv / "marker").exists()
    assert not list(venv.parent.glob(".venv.replaced.*"))
