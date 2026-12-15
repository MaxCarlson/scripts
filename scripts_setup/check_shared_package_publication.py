"""Fail closed when a mandatory shared distribution has no compatible public PyPI release."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from packaging.requirements import Requirement
from packaging.version import InvalidVersion, Version

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shared_packages import SHARED_DISTRIBUTION_REQUIREMENTS  # noqa: E402


def _releases(project: str) -> dict:
    with urlopen(f"https://pypi.org/pypi/{project}/json", timeout=30) as response:
        return json.load(response).get("releases", {})


def check_requirements(requirements: dict[str, str], fetch=_releases) -> list[str]:
    """Return requirements without a non-yanked PyPI artifact satisfying their specifier."""
    errors = []
    for requirement_text in requirements.values():
        requirement = Requirement(requirement_text)
        try:
            versions = fetch(requirement.name)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            errors.append(f"{requirement}: PyPI lookup failed ({exc})")
            continue
        compatible = False
        for raw_version, files in versions.items():
            try:
                version = Version(raw_version)
            except InvalidVersion:
                continue
            if requirement.specifier.contains(version, prereleases=False) and any(
                not artifact.get("yanked", False) for artifact in files
            ):
                compatible = True
                break
        if not compatible:
            errors.append(f"{requirement}: no non-yanked public PyPI artifact satisfies {requirement.specifier}")
    return errors


def main() -> int:
    errors = check_requirements(SHARED_DISTRIBUTION_REQUIREMENTS)
    if errors:
        for error in errors:
            print(f"BLOCKED: {error}", file=sys.stderr)
        return 1
    print(f"All {len(SHARED_DISTRIBUTION_REQUIREMENTS)} required shared distributions have public compatible releases.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
