from dataclasses import replace
import json

import pytest

from windows_manager.autologin import AutoLoginStatus, ConfigurationError, disable, enable
from windows_manager.cli import main


class FakeBackend:
    def __init__(self):
        self.state = AutoLoginStatus(False, "old", "old-domain", False, False, None, False)
        self.calls = []
        self.fail = None
        self.secret = None

    def _record(self, action, name=None):
        self.calls.append((action, name))
        if self.fail == (action, name):
            self.fail = None
            raise OSError("injected failure")

    def status(self):
        return self.state

    def computer_name(self):
        return "TESTPC"

    def require_admin(self):
        self._record("admin")

    def validate_credentials(self, username, domain, password):
        self._record("validate")
        if password != "test-password":
            raise ConfigurationError("validation failed")

    def set_value(self, name, value):
        self._record(name, value)
        fields = {"AutoAdminLogon": "enabled", "DefaultUserName": "username", "DefaultDomainName": "domain",
                  "DefaultPassword": "plaintext_password_present"}
        if name == "AutoAdminLogon":
            value = value == "1"
        elif name == "DefaultPassword":
            assert value is None
            value = False
        self.state = replace(self.state, **{fields[name]: value})

    def store_password(self, password):
        self._record("secret", "delete" if password is None else "set")
        self.secret = password


def test_enable_orders_validation_secret_and_flag():
    backend = FakeBackend()
    state = enable(backend, "test-user", "test-password")
    assert state.enabled
    assert state.username == "test-user"
    assert state.domain == "TESTPC"
    assert backend.secret == "test-password"
    assert backend.calls == [("admin", None), ("validate", None), ("DefaultUserName", "test-user"),
                             ("DefaultDomainName", "TESTPC"), ("secret", "set"), ("AutoAdminLogon", "1")]


@pytest.mark.parametrize("fields", [
    {"enabled": True}, {"enabled": None}, {"plaintext_password_present": True},
    {"logon_count_present": True}, {"force_logon": "1"}, {"logon_banner_present": True},
    {"username": "<unexpected registry type>"},
])
def test_blockers_prevent_configuration(fields):
    backend = FakeBackend()
    backend.state = replace(backend.state, **fields)
    with pytest.raises(ConfigurationError):
        enable(backend, "test-user", "test-password")
    assert backend.calls == [("admin", None)]


@pytest.mark.parametrize("username,password", [("DOMAIN\\user", "test-password"), ("", "test-password"),
                                                ("user@example.com", "test-password"), ("local", ""),
                                                ("local", "wrong"), ("local", "a\x00b")])
def test_bad_credentials_do_not_mutate(username, password):
    backend = FakeBackend()
    with pytest.raises(ConfigurationError):
        enable(backend, username, password)
    assert all(name in {"admin", "validate"} for name, _ in backend.calls)
    assert backend.secret is None


@pytest.mark.parametrize("failure", [("DefaultUserName", "test-user"), ("DefaultDomainName", "TESTPC"),
                                      ("secret", "set"), ("AutoAdminLogon", "1")])
def test_failed_enable_recovers(failure):
    backend = FakeBackend()
    original = backend.state
    backend.fail = failure
    with pytest.raises(ConfigurationError, match="recovery attempted"):
        enable(backend, "test-user", "test-password")
    assert backend.state == original
    assert backend.secret is None


def test_disable_cleans_credentials_and_retains_account():
    backend = FakeBackend()
    backend.state = replace(backend.state, enabled=True, plaintext_password_present=True)
    backend.secret = "test-password"
    assert disable(backend).enabled is False
    assert backend.secret is None
    assert not backend.state.plaintext_password_present
    assert backend.state.username == "old"
    assert backend.calls == [("admin", None), ("AutoAdminLogon", "0"), ("secret", "delete"),
                             ("DefaultPassword", None)]


def test_disable_continues_plaintext_cleanup_on_lsa_error():
    backend = FakeBackend()
    backend.state = replace(backend.state, enabled=True, plaintext_password_present=True)
    backend.fail = ("secret", "delete")
    with pytest.raises(ConfigurationError, match="cleanup failed"):
        disable(backend)
    assert not backend.state.enabled
    assert not backend.state.plaintext_password_present


def test_admin_failure_never_writes():
    backend = FakeBackend()
    backend.fail = ("admin", None)
    with pytest.raises(OSError):
        enable(backend, "test-user", "test-password")
    assert backend.calls == [("admin", None)]


@pytest.mark.parametrize("args", [["autologin", "enable", "-u", "local"],
                                   ["autologin", "enable", "-u", "local", "-n"],
                                   ["autologin", "disable"]])
def test_cli_preview_never_prompts_or_mutates(args, monkeypatch, capsys):
    backend = FakeBackend()
    monkeypatch.setattr("windows_manager.cli._password", lambda: pytest.fail("unexpected password prompt"))
    assert main([*args, "-j"], backend=backend) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert backend.calls == []


def test_cli_status_redacts_and_aggregates(capsys):
    backend = FakeBackend()
    backend.secret = "private-value"
    assert main(["status", "--json"], backend=backend) == 0
    output = capsys.readouterr().out
    assert "private-value" not in output
    assert json.loads(output)["autologin"]["lsa_secret"] == "not inspected"


def test_cli_apply_needs_admin_before_prompt(monkeypatch, capsys):
    backend = FakeBackend()
    backend.fail = ("admin", None)
    monkeypatch.setattr("windows_manager.cli._password", lambda: pytest.fail("unexpected password prompt"))
    assert main(["autologin", "enable", "-u", "local", "-a"], backend=backend) == 1
    assert "injected failure" in capsys.readouterr().err


def test_cli_apply_uses_prompt_and_does_not_print_password(monkeypatch, capsys):
    backend = FakeBackend()
    monkeypatch.setattr("windows_manager.cli._password", lambda: "test-password")
    assert main(["autologin", "enable", "-u", "local", "-a", "-j"], backend=backend) == 0
    result = capsys.readouterr()
    assert "test-password" not in result.out + result.err
    assert json.loads(result.out)["autologin"]["enabled"] is True


def test_password_encoding_failure_is_preflight_only():
    backend = FakeBackend()
    with pytest.raises(ConfigurationError, match="UTF-16"):
        enable(backend, "local", "\ud800")
    assert backend.calls == [("admin", None)]


def test_cli_redirected_password_input_rejected(monkeypatch, capsys):
    backend = FakeBackend()
    monkeypatch.setattr("windows_manager.cli.sys.stdin.isatty", lambda: False)
    assert main(["autologin", "enable", "-u", "local", "-a"], backend=backend) == 1
    assert "interactive" in capsys.readouterr().err
    assert all(name == "admin" for name, _ in backend.calls)
