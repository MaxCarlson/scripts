from __future__ import annotations

import pytest

from notifications.config import ensure_shared_token, read_shared_token
from notifications.exceptions import AuthenticationError


def test_environment_token_is_persisted_for_helper_and_provider_processes(tmp_path, monkeypatch):
    token_path = tmp_path / "secrets" / "broker-token"
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.setenv("NOTIFICATIONS_TOKEN", "A" * 40)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)

    assert ensure_shared_token() == "A" * 40
    assert token_path.read_text(encoding="ascii") == "A" * 40


def test_shared_token_discovery_rejects_environment_file_mismatch(tmp_path, monkeypatch):
    token_path = tmp_path / "secrets" / "broker-token"
    token_path.parent.mkdir()
    token_path.write_text("B" * 40, encoding="ascii")
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.setenv("NOTIFICATIONS_TOKEN", "A" * 40)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)

    with pytest.raises(AuthenticationError, match="does not match"):
        ensure_shared_token()
    assert token_path.read_text(encoding="ascii") == "B" * 40


def test_conflicting_environment_token_aliases_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(tmp_path / "broker-token"))
    monkeypatch.setenv("NOTIFICATIONS_TOKEN", "A" * 40)
    monkeypatch.setenv("NOTIFICATIONS_INGEST_TOKEN", "B" * 40)

    with pytest.raises(AuthenticationError, match="(?i)conflicting"):
        ensure_shared_token()


def test_read_shared_token_does_not_create_missing_credentials(tmp_path, monkeypatch):
    token_path = tmp_path / "secrets" / "broker-token"
    monkeypatch.setenv("NOTIFICATIONS_TOKEN_FILE", str(token_path))
    monkeypatch.delenv("NOTIFICATIONS_TOKEN", raising=False)
    monkeypatch.delenv("NOTIFICATIONS_INGEST_TOKEN", raising=False)

    assert read_shared_token() is None
    assert not token_path.exists()
