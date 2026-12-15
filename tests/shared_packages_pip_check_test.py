"""Tests for pip-check tolerance of platform-tag notices in scripts_setup.shared_packages."""
from scripts_setup.shared_packages import pip_check_only_platform_tag_notices


def test_only_platform_notice_is_tolerated():
    assert pip_check_only_platform_tag_notices("reliq 0.0.48 is not supported on this platform\n")


def test_real_conflict_is_not_tolerated():
    out = "reliq 0.0.48 is not supported on this platform\nfoo 1.0 requires bar, which is not installed.\n"
    assert not pip_check_only_platform_tag_notices(out)


def test_empty_output_is_not_tolerated():
    assert not pip_check_only_platform_tag_notices("")
