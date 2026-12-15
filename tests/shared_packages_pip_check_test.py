"""Tests for the Android-only pip-check tolerance in scripts_setup.shared_packages."""
from scripts_setup.shared_packages import pip_check_only_android_wheel_notices

ANDROID_TAGS = {"reliq": ["py3-py3-android_24_arm64_v8a"]}


def _tags(name):
    return ANDROID_TAGS.get(name.lower(), [])


def test_android_wheel_notice_is_tolerated_on_android():
    out = "reliq 0.0.48 is not supported on this platform\n"
    assert pip_check_only_android_wheel_notices(out, android=True, wheel_tags=_tags)


def test_same_notice_is_not_tolerated_off_android():
    out = "reliq 0.0.48 is not supported on this platform\n"
    assert not pip_check_only_android_wheel_notices(out, android=False, wheel_tags=_tags)


def test_notice_for_non_android_wheel_is_not_tolerated():
    out = "foo 1.0 is not supported on this platform\n"
    tags = {"foo": ["cp312-cp312-win_amd64"]}
    assert not pip_check_only_android_wheel_notices(out, android=True, wheel_tags=lambda n: tags.get(n, []))


def test_notice_for_unknown_distribution_is_not_tolerated():
    out = "ghost 1.0 is not supported on this platform\n"
    assert not pip_check_only_android_wheel_notices(out, android=True, wheel_tags=_tags)


def test_real_conflict_alongside_notice_is_not_tolerated():
    out = "reliq 0.0.48 is not supported on this platform\nfoo 1.0 requires bar, which is not installed.\n"
    assert not pip_check_only_android_wheel_notices(out, android=True, wheel_tags=_tags)


def test_empty_output_is_not_tolerated():
    assert not pip_check_only_android_wheel_notices("", android=True, wheel_tags=_tags)
