from __future__ import annotations

from scripts_setup.check_shared_package_publication import check_requirements


def test_readiness_passes_when_public_artifacts_satisfy_minimums() -> None:
    requirements = {"mxc-base": "mxc-base>=0.2,<0.3"}
    releases = {"0.2.0": [{"yanked": False}], "0.3.0": [{"yanked": False}]}

    assert check_requirements(requirements, lambda _name: releases) == []


def test_readiness_blocks_missing_or_yanked_compatible_artifacts() -> None:
    requirements = {"mxc-cmd-history": "mxc-cmd-history>=0.1.0,<0.2"}
    releases = {"0.1.0": [{"yanked": True}], "0.2.0": [{"yanked": False}]}

    assert check_requirements(requirements, lambda _name: releases) == [
        "mxc-cmd-history<0.2,>=0.1.0: no non-yanked public PyPI artifact satisfies <0.2,>=0.1.0"
    ]


def test_readiness_fails_closed_on_pypi_errors() -> None:
    def unavailable(_name: str) -> dict:
        raise OSError("offline")

    assert check_requirements({"mxc-base": "mxc-base>=0.2"}, unavailable) == [
        "mxc-base>=0.2: PyPI lookup failed (offline)"
    ]
