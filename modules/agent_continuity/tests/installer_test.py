"""Tests for reversible, dry-run-first hook installation, uninstall, and rollback."""

from __future__ import annotations

import json
from pathlib import Path

from agent_continuity.cli import main
from agent_continuity.installer import inspect_hooks_status, install_hooks, rollback_hooks, uninstall_hooks


def test_codex_hook_install_preserves_unrelated_hooks_and_legacy_notify(tmp_path: Path) -> None:
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True)
    (codex_dir / "config.toml").write_text('notify = ["pwsh", "notify.ps1"]\n', encoding="utf-8")
    original_hooks = {
        "description": "Preserve this label",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "echo existing-stop"}]}],
            "PostModelRequest": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "agents hook-notify -p codex",
                            "_managed_by": "agent_continuity",
                        },
                        {"type": "command", "command": "echo existing-model-hook"},
                    ]
                }
            ],
        },
    }
    (codex_dir / "hooks.json").write_text(json.dumps(original_hooks, indent=2), encoding="utf-8")

    # Dry-run must not modify hooks.json
    dry = install_hooks("codex", config_dir=codex_dir, apply=False)
    assert dry["applied"] is False
    assert json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8")) == original_hooks

    # Apply creates backup, preserves existing Stop hook, and is idempotent
    res1 = install_hooks("codex", config_dir=codex_dir, apply=True)
    assert res1["applied"] is True
    assert res1["backup_path"] is not None
    res2 = install_hooks("codex", config_dir=codex_dir, apply=True)
    data = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    assert len(data["hooks"]["Stop"]) == 2
    assert data["hooks"]["Stop"][0] == {"hooks": [{"type": "command", "command": "echo existing-stop"}]}
    assert [item["command"] for item in data["hooks"]["Stop"][1]["hooks"]] == [
        "agents hook-shim -p codex",
        "agents hook-notify -p codex",
    ]
    assert len(data["hooks"]["UserPromptSubmit"]) == 1
    assert len(data["hooks"]["UserPromptSubmit"][0]["hooks"]) == 2
    assert len(data["hooks"]["PermissionRequest"][0]["hooks"]) == 1
    assert data["hooks"]["PostModelRequest"] == [
        {"hooks": [{"type": "command", "command": "echo existing-model-hook"}]}
    ]
    assert res2["applied"] is True

    st = inspect_hooks_status("codex", config_dir=codex_dir)
    assert st["installed"] is True
    assert st["legacy_notify_present"] is True
    assert st["unrelated_hooks_present"] >= 1

    # Uninstall removes only managed entries
    data["hooks"]["Stop"][0]["hooks"].append(
        {"type": "command", "command": "agents hook-notify -p codex"}
    )
    (codex_dir / "hooks.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    removal_preview = uninstall_hooks("codex", config_dir=codex_dir)
    assert removal_preview["changed"] is True
    assert json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8")) == data
    uninst = uninstall_hooks("codex", config_dir=codex_dir, apply=True)
    assert uninst["changed"] is True
    after_uninst = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    assert after_uninst["hooks"]["PostModelRequest"] == [
        {"hooks": [{"type": "command", "command": "echo existing-model-hook"}]}
    ]
    assert after_uninst["hooks"]["Stop"] == original_hooks["hooks"]["Stop"]

    # Rollback restores backup
    rb = rollback_hooks("codex", config_dir=codex_dir, backup_path=res1["backup_path"], apply=True)
    assert rb["applied"] is True
    assert json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8")) == original_hooks


def test_agy_hook_install_and_cli_roundtrip(tmp_path: Path, capsys) -> None:
    gemini_cfg = tmp_path / ".gemini" / "config"
    gemini_cfg.mkdir(parents=True)
    existing = {
        "custom-lint": {"enabled": True, "PostToolUse": []},
        "agent_continuity": {
            "Stop": [
                {"type": "command", "command": "agents hook-shim -p agy", "timeout": 10},
                {"type": "command", "command": "echo user-stop"},
            ],
            "Custom": [{"type": "command", "command": "echo user-custom"}],
        },
        "llmd-agent-notifications": {
            "PostToolUse": [{"matcher": "read_file", "hooks": [{"type": "command", "command": "echo user"}]}]
        },
    }
    (gemini_cfg / "hooks.json").write_text(json.dumps(existing), encoding="utf-8")

    preview = install_hooks("agy", config_dir=gemini_cfg, include_session_start=False)
    assert preview["applied"] is False
    assert json.loads((gemini_cfg / "hooks.json").read_text(encoding="utf-8")) == existing

    # CLI install with --no-session-start (for AGY 1.2.x compatibility)
    assert main(["hooks", "install", "-p", "agy", "-c", str(gemini_cfg), "-S", "-a", "-j"]) == 0
    inst_out = json.loads(capsys.readouterr().out)
    assert inst_out["applied"] is True
    data = json.loads((gemini_cfg / "hooks.json").read_text(encoding="utf-8"))
    assert "custom-lint" in data
    assert data["agent_continuity"] == {
        "Stop": [{"type": "command", "command": "echo user-stop"}],
        "Custom": [{"type": "command", "command": "echo user-custom"}],
    }
    assert "llmd-agent-notifications" in data
    assert "SessionStart" not in data["llmd-agent-notifications"]
    assert "PreInvocation" in data["llmd-agent-notifications"]
    post_tool = data["llmd-agent-notifications"]["PostToolUse"]
    assert post_tool == [
        {"matcher": "read_file", "hooks": [{"type": "command", "command": "echo user"}]},
        {
            "matcher": ".*",
            "hooks": [{"type": "command", "command": "agents hook-notify -p agy", "timeout": 3}],
        },
    ]

    assert main(["hooks", "status", "-p", "agy", "-c", str(gemini_cfg), "-j"]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["hooks"][0]["installed"] is True

    removal_preview = uninstall_hooks("agy", config_dir=gemini_cfg)
    assert removal_preview["changed"] is True
    assert json.loads((gemini_cfg / "hooks.json").read_text(encoding="utf-8")) == data

    assert main(["hooks", "uninstall", "-p", "agy", "-c", str(gemini_cfg), "-a", "-j"]) == 0
    capsys.readouterr()
    assert json.loads((gemini_cfg / "hooks.json").read_text(encoding="utf-8")) == {
        **existing,
        "agent_continuity": {
            "Stop": [{"type": "command", "command": "echo user-stop"}],
            "Custom": [{"type": "command", "command": "echo user-custom"}],
        },
    }


def test_claude_settings_preview_install_and_remove_preserve_unrelated_hooks(tmp_path: Path) -> None:
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    original = {
        "model": "sonnet",
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "echo user-stop"}]}],
            "Notification": [{"matcher": "custom", "hooks": [{"type": "command", "command": "echo user"}]}],
        },
    }
    settings = claude_dir / "settings.json"
    settings.write_text(json.dumps(original), encoding="utf-8")

    preview = install_hooks("claude", config_dir=claude_dir)
    assert preview["applied"] is False
    assert json.loads(settings.read_text(encoding="utf-8")) == original
    applied = install_hooks("claude", config_dir=claude_dir, apply=True)
    assert applied["backup_path"]
    configured = json.loads(settings.read_text(encoding="utf-8"))
    assert configured["model"] == "sonnet"
    assert len(configured["hooks"]["Stop"]) == 2
    assert configured["hooks"]["Stop"][0] == original["hooks"]["Stop"][0]
    assert any("hook-notify -p claude" in item["hooks"][0]["command"] for item in configured["hooks"]["Stop"])
    assert {item["matcher"] for item in configured["hooks"]["Notification"]} == {
        "custom", "permission_prompt", "idle_prompt", "agent_needs_input"
    }

    configured["hooks"]["Notification"][0]["hooks"].append(
        {"type": "command", "command": "agents hook-notify -p claude"}
    )
    settings.write_text(json.dumps(configured), encoding="utf-8")

    status = inspect_hooks_status("claude", config_dir=claude_dir)
    assert status["installed"] is True
    removal_preview = uninstall_hooks("claude", config_dir=claude_dir)
    assert removal_preview["changed"] is True
    assert json.loads(settings.read_text(encoding="utf-8")) == configured
    uninstall_hooks("claude", config_dir=claude_dir, apply=True)
    assert json.loads(settings.read_text(encoding="utf-8")) == original
