"""Regression coverage for the editable installation's package resolution."""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest


def test_editable_package_beats_outer_namespace(tmp_path: Path) -> None:
    if any(importlib.util.find_spec(name) is None for name in ("setuptools", "wheel")):
        pytest.skip("Editable wheel build requires setuptools and wheel")

    module_root = Path(__file__).resolve().parents[1]
    modules = tmp_path / "modules"
    project = modules / "windows_manager"
    project.mkdir(parents=True)
    for name in ("pyproject.toml", "README.md"):
        shutil.copy2(module_root / name, project / name)
    shutil.copytree(
        module_root / "windows_manager",
        project / "windows_manager",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    build_tmp = tmp_path / "build-tmp"
    build_tmp.mkdir()
    build = subprocess.run(
        [
            sys.executable,
            "-c",
            "from setuptools.build_meta import build_editable; import sys; build_editable(sys.argv[1])",
            str(wheels),
        ],
        cwd=project,
        # Distutils interpolates braces in installation paths; use a controlled
        # temporary directory rather than a sandbox's GUID-bearing TEMP path.
        env=dict(os.environ, TMP=str(build_tmp), TEMP=str(build_tmp), PYTHONUSERBASE=str(tmp_path / "userbase")),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    (wheel,) = wheels.glob("*.whl")
    site_packages = tmp_path / "site-packages"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site_packages)

    # Reproduce a repository modules directory on PYTHONPATH, ahead of the editable
    # installation. -S excludes any preinstalled windows_manager from this probe.
    env = dict(os.environ, PYTHONPATH=str(modules))
    probe = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            "import site, sys; from pathlib import Path; "
            "site.addsitedir(sys.argv[1]); import windows_manager; "
            "assert Path(windows_manager.__file__).resolve() == Path(sys.argv[2]).resolve(); "
            "from windows_manager.cli import main; main(['-h'])",
            str(site_packages),
            str(project / "windows_manager" / "__init__.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr
    assert "usage: windows-manager" in probe.stdout
