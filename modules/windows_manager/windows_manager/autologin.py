"""Automatic logon policy; native operations are injected for testing."""

from dataclasses import dataclass
from typing import Optional, Protocol


class ConfigurationError(RuntimeError):
    """Configuration cannot safely be applied or verified."""


@dataclass(frozen=True)
class AutoLoginStatus:
    enabled: Optional[bool]
    username: Optional[str]
    domain: Optional[str]
    plaintext_password_present: bool
    logon_count_present: bool
    force_logon: Optional[str]
    logon_banner_present: bool
    lsa_secret: str = "not inspected"

    def blockers(self) -> list[str]:
        reasons = []
        if self.enabled is None:
            reasons.append("AutoAdminLogon has an unexpected value")
        elif self.enabled:
            reasons.append("Automatic logon is already enabled; disable before changing credentials")
        if self.plaintext_password_present:
            reasons.append("Legacy plaintext password exists; disable first to remove it")
        if "<unexpected registry type>" in (self.username, self.domain):
            reasons.append("An account registry value has an unexpected type; review manually")
        if self.logon_count_present:
            reasons.append("AutoLogonCount is configured; review/remove the counter manually")
        if self.force_logon not in (None, "0"):
            reasons.append("ForceAutoLogon is configured; review it manually")
        if self.logon_banner_present:
            reasons.append("A logon banner may prevent automatic logon; review policy manually")
        return reasons


class Backend(Protocol):
    def status(self) -> AutoLoginStatus: ...
    def computer_name(self) -> str: ...
    def require_admin(self) -> None: ...
    def validate_credentials(self, username: str, domain: str, password: str) -> None: ...
    def set_value(self, name: str, value: Optional[str]) -> None: ...
    def store_password(self, password: Optional[str]) -> None: ...


def validate_username(username: str) -> None:
    if not username or username != username.strip() or any(c in username for c in "\\/@\x00"):
        raise ConfigurationError("Specify a bare local Windows account name, not DOMAIN\\user or an email")


def check_enable(backend: Backend, username: str) -> AutoLoginStatus:
    validate_username(username)
    state = backend.status()
    blockers = state.blockers()
    if blockers:
        raise ConfigurationError("; ".join(blockers))
    return state


def enable(backend: Backend, username: str, password: str) -> AutoLoginStatus:
    """Enable for a local account; enable flag is written last, never a plaintext password."""
    backend.require_admin()
    original = check_enable(backend, username)
    if not password or "\x00" in password:
        raise ConfigurationError("A non-empty account password is required; a PIN is not a password")
    try:
        byte_length = len(password.encode("utf-16-le"))
    except UnicodeError:
        raise ConfigurationError("Account password is not valid UTF-16") from None
    if byte_length > 65532:
        raise ConfigurationError("Account password exceeds the LSA string length limit")
    domain = backend.computer_name()
    backend.validate_credentials(username, domain, password)
    secret_attempted = False
    try:
        backend.set_value("DefaultUserName", username)
        backend.set_value("DefaultDomainName", domain)
        secret_attempted = True
        backend.store_password(password)
        backend.set_value("AutoAdminLogon", "1")
        state = backend.status()
        if not (state.enabled is True and state.username == username and state.domain == domain
                and not state.plaintext_password_present):
            raise ConfigurationError("Registry verification failed")
        return state
    except (OSError, ConfigurationError, KeyboardInterrupt) as error:
        recovery_errors = []
        actions = [("disable", lambda: backend.set_value("AutoAdminLogon", "0"))]
        if secret_attempted:
            actions.append(("clear LSA secret", lambda: backend.store_password(None)))
        actions.extend([
            ("restore username", lambda: backend.set_value("DefaultUserName", original.username)),
            ("restore domain", lambda: backend.set_value("DefaultDomainName", original.domain)),
        ])
        for name, action in actions:
            try:
                action()
            except (OSError, ConfigurationError, KeyboardInterrupt):
                recovery_errors.append(name)
        detail = "; recovery incomplete: " + ", ".join(recovery_errors) if recovery_errors else ""
        raise ConfigurationError(f"Enable failed; automatic logon recovery attempted{detail}. Check status.") from error


def disable(backend: Backend) -> AutoLoginStatus:
    """Turn off automatic logon, then remove both possible password representations."""
    backend.require_admin()
    backend.set_value("AutoAdminLogon", "0")
    failures = []
    for name, action in (
        ("LSA secret", lambda: backend.store_password(None)),
        ("legacy plaintext value", lambda: backend.set_value("DefaultPassword", None)),
    ):
        try:
            action()
        except (OSError, ConfigurationError, KeyboardInterrupt):
            failures.append(name)
    if failures:
        raise ConfigurationError("Automatic logon was switched off but cleanup failed: " + ", ".join(failures))
    state = backend.status()
    if state.enabled is not False or state.plaintext_password_present:
        raise ConfigurationError("Disable verification failed; check status before rebooting")
    return state
