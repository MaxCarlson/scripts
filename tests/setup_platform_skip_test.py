"""Tests for the per-platform module skip in modules/setup.py."""
import importlib.util
from pathlib import Path

import pytest

SETUP_PATH = Path(__file__).resolve().parents[1] / "modules" / "setup.py"


@pytest.fixture(scope="module")
def modules_setup():
    spec = importlib.util.spec_from_file_location("scripts_modules_setup_under_test", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, body: str) -> Path:
    (tmp_path / "pyproject.toml").write_text(body, encoding="utf-8")
    return tmp_path


def test_unsupported_platform_listed_returns_reason(modules_setup, tmp_path, monkeypatch):
    monkeypatch.setattr(modules_setup, "_current_platform_tag", lambda: "android")
    module = _write(
        tmp_path,
        '[tool.scripts-setup]\nunsupported-platforms = ["Android"]\nunsupported-reason = "no wheels"\n',
    )
    assert modules_setup._unsupported_platform_reason(module) == "no wheels"


def test_other_platform_is_not_skipped(modules_setup, tmp_path, monkeypatch):
    monkeypatch.setattr(modules_setup, "_current_platform_tag", lambda: "win32")
    module = _write(tmp_path, '[tool.scripts-setup]\nunsupported-platforms = ["android"]\n')
    assert modules_setup._unsupported_platform_reason(module) is None


def test_default_reason_names_the_platform(modules_setup, tmp_path, monkeypatch):
    monkeypatch.setattr(modules_setup, "_current_platform_tag", lambda: "android")
    module = _write(tmp_path, '[tool.scripts-setup]\nunsupported-platforms = ["android"]\n')
    assert "android" in modules_setup._unsupported_platform_reason(module)


def test_missing_or_invalid_pyproject_never_skips(modules_setup, tmp_path):
    assert modules_setup._unsupported_platform_reason(tmp_path) is None
    assert modules_setup._unsupported_platform_reason(_write(tmp_path, "not = [valid toml")) is None


def test_termux_prefix_maps_to_android(modules_setup, monkeypatch):
    monkeypatch.setenv("PREFIX", "/data/data/com.termux/files/usr")
    assert modules_setup._current_platform_tag() == "android"
