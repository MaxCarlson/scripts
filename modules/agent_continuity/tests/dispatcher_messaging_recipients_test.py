"""Exact managed-session recipient resolution regressions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agent_continuity.dispatcher import DispatcherService
from agent_continuity.messaging import RecipientSelection, resolve_message_recipients, revalidate_message_recipient
from agent_continuity.runtime_discovery import EvidenceAvailability, MatchStatus, ProcessIdentity, ProcessLiveness


def _observation(session_id: str, *, liveness=ProcessLiveness.RUNNING, pid: int = 1001, started_ns: int = 100000):
    return SimpleNamespace(
        key=SimpleNamespace(native_session_id=session_id),
        captured_at=datetime(2026, 12, 1, 18, 0, tzinfo=UTC),
        process_liveness=liveness,
        process_session_match=MatchStatus.EXACT,
        process_availability=EvidenceAvailability.COMPLETE,
        processes=(SimpleNamespace(identity=ProcessIdentity(pid, started_ns, 0)),),
        identity_conflict=False,
        evidence_conflict=False,
    )


def _add_slot(dispatcher: DispatcherService, *, gui: str, name: str, session_id: str, managed: bool = True):
    dispatcher.create_gui(gui, apply=True)
    dispatcher.create_slot(gui=gui, name=name, apply=True)
    dispatcher.attach_session(gui=gui, name=name, provider="codex", session_id=session_id, apply=True)
    slot = dispatcher.get_slot(gui=gui, name=name)
    current = slot["current"]
    terminal_id = str(uuid.uuid4())
    launch_id = f"launch-{name}-{session_id}"
    if managed:
        dispatcher.record_terminal_launch(
            {
                "launch_id": launch_id,
                "terminal_session_id": terminal_id,
                "slot_id": slot["slot_id"],
                "slot_name": name,
                "gui_id": slot["gui_id"],
                "gui_alias": gui,
                "provider": "codex",
                "native_session_id": session_id,
                "environment_id": current["environment_id"],
                "launch_started_at": "2026-12-01T17:59:00+00:00",
                "status": "running",
            }
        )
    return slot, current, terminal_id, launch_id


def _install_observations(dispatcher: DispatcherService, *, unknown: set[str] | None = None) -> None:
    unknown = unknown or set()
    original = dispatcher.observe_runtime_sessions

    def observe(requests):
        return {
            identity: (None if identity[2] in unknown else _observation(identity[2]))
            for identity in requests
        }

    dispatcher.observe_runtime_sessions = observe
    dispatcher._original_observe_runtime_sessions = original


def test_gui_resolution_snapshots_only_active_exact_managed_sessions(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    active, _, _, _ = _add_slot(dispatcher, gui="GUI", name="Builder", session_id="session-1")
    _add_slot(dispatcher, gui="GUI", name="Unmanaged", session_id="session-2", managed=False)
    paused, _, _, _ = _add_slot(dispatcher, gui="GUI", name="Paused", session_id="session-3")
    dispatcher.set_slot_state(gui="GUI", name="Paused", state="inactive", apply=True)
    _install_observations(dispatcher)

    result = resolve_message_recipients(dispatcher, RecipientSelection(gui="GUI"))

    assert [recipient.slot_id for recipient in result.recipients] == [active["slot_id"]]
    assert result.recipients[0].native_session_id == "session-1"
    assert result.recipients[0].terminal_launch_id == "launch-Builder-session-1"
    assert {row["reason"] for row in result.excluded} >= {"no exact running managed terminal launch", "slot is inactive"}


def test_global_selection_excludes_unknown_process_liveness(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    first, _, _, _ = _add_slot(dispatcher, gui="GUI-A", name="One", session_id="session-1")
    _add_slot(dispatcher, gui="GUI-B", name="Two", session_id="session-2")
    _install_observations(dispatcher, unknown={"session-2"})

    result = resolve_message_recipients(dispatcher, RecipientSelection(all_running=True))

    assert [recipient.slot_id for recipient in result.recipients] == [first["slot_id"]]
    assert any(row["reason"] == "runtime observation is unavailable or not exact and running" for row in result.excluded)


def test_agent_selection_requires_exactly_one_selector_and_gui_scope(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)

    with pytest.raises(ValueError, match="GUI or all-running selection"):
        resolve_message_recipients(dispatcher, RecipientSelection(agent="Builder"))


def test_revalidation_refuses_slot_after_provider_session_changes(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    slot, _, _, _ = _add_slot(dispatcher, gui="GUI", name="Builder", session_id="session-old")
    _install_observations(dispatcher)
    snapshot = resolve_message_recipients(dispatcher, RecipientSelection(gui="GUI")).recipients[0]
    dispatcher.attach_session(gui="GUI", name="Builder", provider="agy", session_id="session-new", apply=True)

    with pytest.raises(ValueError, match="recipient identity changed"):
        revalidate_message_recipient(dispatcher, snapshot)


def test_revalidation_refuses_slot_after_gui_transfer(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    _add_slot(dispatcher, gui="GUI-A", name="Builder", session_id="session-1")
    dispatcher.create_gui("GUI-B", apply=True)
    _install_observations(dispatcher)
    snapshot = resolve_message_recipients(dispatcher, RecipientSelection(gui="GUI-A")).recipients[0]
    dispatcher.transfer_slot(gui="GUI-A", name="Builder", destination_gui="GUI-B", apply=True)

    with pytest.raises(ValueError, match="identity changed"):
        revalidate_message_recipient(dispatcher, snapshot)


def test_revalidation_refuses_replaced_provider_process(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    _add_slot(dispatcher, gui="GUI", name="Builder", session_id="session-1")
    _install_observations(dispatcher)
    snapshot = resolve_message_recipients(dispatcher, RecipientSelection(gui="GUI")).recipients[0]

    dispatcher.observe_runtime_session = lambda *_args, **_kwargs: _observation("session-1", pid=2002, started_ns=200000)

    with pytest.raises(ValueError, match="process identity changed"):
        revalidate_message_recipient(dispatcher, snapshot)


def test_resolution_excludes_observation_without_exact_process_identity(tmp_path) -> None:
    dispatcher = DispatcherService(home_dir=tmp_path)
    slot, _, _, _ = _add_slot(dispatcher, gui="GUI", name="Builder", session_id="session-1")
    _install_observations(dispatcher)
    dispatcher.observe_runtime_sessions = lambda requests: {
        identity: SimpleNamespace(**{**vars(_observation(identity[2])), "processes": ()})
        for identity in requests
    }

    result = resolve_message_recipients(dispatcher, RecipientSelection(gui="GUI"))

    assert not result.recipients
    assert result.excluded[0]["slot_id"] == slot["slot_id"]
