# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex delegation on|off|status`: Claude Code delegation is global (OMN-23413).

Operator 2026-11-13: "hooks should be installed in claude code global, not
workspace related; we can run claude on this mac from anywhere, but if onex
delegation enables it, it should work". The /delegation Save ran the whole
`onex setup`, so it refused a work folder as a workspace and rewrote setup.json
with a Claude-only plan. `onex delegate` itself already works from any folder
(read 2026-11-13: from a random project folder Qwen3.8-27B answered).

Failure modes:
  D1  switching on writes a workspace or setup.json, or needs one.
  D2  a missing Claude Code is not named, or something runs anyway.
  D3  a signed-out Claude Code is not named, or hooks install anyway.
  D4  a ready Claude Code is not switched on (plugin, hooks, switch).
  D5  status does not say whether Claude Code is there and delegation is on.
  D6  off does not turn the switch off.
  D9  a developer install (onex@omninode-tools-dev registered) gets the
      customer plugin added beside it, and `on` then stops on the conflict
      (seen 2026-11-13 on the real CLI).
  D10 The legacy --replace flag still runs a separate hook installer.
  D11 An old hook or mask makes the customer plugin status untrue.
  D12 A refused migration changes the plugin or guard or exposes private text.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_delegation
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)

pytestmark = pytest.mark.unit


class _Claude:
    """HandlerSetupClaude as the command uses it, scripted per step name."""

    def __init__(
        self, plugin: list[ModelSetupObservation], hooks: list[ModelSetupObservation]
    ) -> None:
        self.seen = {"claude-plugin": list(plugin), "claude-hooks": list(hooks)}
        self.skill = "enabled" if plugin[0].status == "success" else "not_installed"
        self.applied: list[str] = []
        self.plans: list[ModelSetupPlan] = []
        self.developer = False
        self.replace: dict[str, bool] = {}
        self.removed: list[str] = []
        self.remove_error = False

    def make(self, *, name: str, replace: bool = False) -> object:
        outer = self
        self.replace[name] = self.replace.get(name, False) or replace

        class _Step:
            def observe(
                self,
                plan: ModelSetupPlan,
                *,
                delegation: bool = False,
                read_only: bool = False,
            ) -> ModelSetupObservation:
                outer.plans.append(plan)
                queue = outer.seen[name]
                return queue.pop(0) if len(queue) > 1 else queue[0]

            def apply(self, plan: object) -> ModelSetupObservation | None:
                if name == "claude-plugin":
                    outer.skill = "enabled"
                outer.applied.append(name)
                return None

            def skill_state(self, developer: bool, *, read_only: bool = False) -> str:
                return outer.skill

            def undo_customer_install(self) -> None:
                outer.skill = "not_installed"

            def disable_customer_plugin(self) -> None:
                outer.skill = "disabled"

            def enable_customer_plugin(self) -> None:
                outer.skill = "enabled"

            def developer_registered(self) -> bool:
                return outer.developer

            def customer_version_differs(self) -> bool:
                return False

            def outdated_delegation(self) -> bool:
                return False

            def remove_legacy_delegation(
                self, verify: Callable[[], None] | None = None
            ) -> bool:
                # The real contract (OMN-23413): ``verify`` rechecks the
                # replacement only after something was removed; this double
                # removes nothing, so it is never called.
                outer.removed.append(name)
                if outer.remove_error:
                    raise ValueError("fixture-sensitive-removal-error")
                return False

        return _Step()


def _obs(
    step: str, status: str, claude_code: str | None = None
) -> ModelSetupObservation:
    evidence = {"claude_code": claude_code} if claude_code else {}
    if step == "claude-plugin" and status == "success":
        evidence["customer_hook"] = "installed"
    return ModelSetupObservation(
        step=step,
        status=status,
        evidence=evidence,
        fix=None if status == "success" else f"{step} fix",
    )


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude: _Claude, *args: str
) -> tuple[int, dict[str, object], list[tuple[str, ...]]]:
    # AC95 requires a runnable saved model before these hook scenarios.
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)
    switched: list[tuple[str, ...]] = []
    monkeypatch.setattr(cli_delegation, "HandlerSetupClaude", claude.make)
    guard = cli_delegation.delegation_switch_enabled()

    def save_guard(on: bool) -> None:
        nonlocal guard
        guard = on
        switched.append(("on",) if on else ("off",))

    monkeypatch.setattr(cli_delegation, "_switch", save_guard)
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: guard)
    # The restore path compares the saved switch, which `_switch` stands in for.
    monkeypatch.setattr(
        cli_delegation, "saved_delegation_switch_enabled", lambda: guard
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    work = tmp_path / "a work folder"
    work.mkdir(exist_ok=True)
    (work / "notes.txt").write_text("mine")
    monkeypatch.chdir(work)
    result = CliRunner().invoke(cli_delegation.delegation_group, [*args, "--json"])
    assert sorted(p.name for p in work.iterdir()) == ["notes.txt"]  # D1
    assert not (tmp_path / "home" / ".onex" / "setup.json").exists()  # D1
    return (
        result.exit_code,
        json.loads(result.output.strip().splitlines()[-1]),
        switched,
    )


def test_on_with_a_ready_claude_code_adds_the_plugin_and_sets_the_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D1, D4."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "unavailable"), _obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "unavailable"), _obs("claude-hooks", "success")],
    )
    code, document, switched = _run(monkeypatch, tmp_path, claude, "on")
    assert code == 0, document
    assert document["status"] == "on"
    # AC99 ships the hook inside the customer plugin.
    assert claude.applied == ["claude-plugin"]
    assert switched == [("on",)]


@pytest.mark.parametrize(
    ("marked", "word"),
    [("not_installed", "not_installed"), ("signed_out", "signed_out")],
)
def test_on_refuses_a_missing_or_signed_out_claude_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marked: str, word: str
) -> None:
    """D2, D3."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "action_required", marked)],
        hooks=[_obs("claude-hooks", "unavailable")],
    )
    code, document, switched = _run(monkeypatch, tmp_path, claude, "on")
    assert code == 1
    assert document["claude_code"] == word
    assert document["status"] == "not_ready"
    assert claude.applied == []
    assert switched == []


def test_status_says_whether_claude_code_is_there_and_delegation_is_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D5."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "success")],
    )
    code, document, _ = _run(monkeypatch, tmp_path, claude, "status")
    assert code == 0
    assert (document["claude_code"], document["status"]) == ("ready", "on")
    assert [o["step"] for o in document["observations"]] == ["claude-plugin"]


def test_off_turns_the_switch_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D6."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "unavailable")],
    )
    code, document, switched = _run(monkeypatch, tmp_path, claude, "off")
    assert code == 0
    assert switched == [("off",)]
    assert claude.removed == ["claude-plugin"]
    assert claude.skill == "disabled"
    assert document["status"] == "off"


def test_migration_refusal_preserves_the_guard_and_plugin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "action_required")],
    )
    claude.remove_error = True
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: True)
    code, document, switched = _run(monkeypatch, tmp_path, claude, "off")
    assert code == 1
    # AC102 restores the original guard if retiring the legacy hook fails.
    assert switched == [("off",), ("on",)]
    assert claude.skill == "enabled"
    assert document["status"] == "action_required"
    assert "old delegation setup" in str(document["fix"])
    assert "fixture-sensitive" not in json.dumps(document)


@pytest.mark.parametrize("developer", [True, False])
def test_on_uses_the_onex_plugin_profile_already_registered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, developer: bool
) -> None:
    """D9."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "unavailable"), _obs("claude-hooks", "success")],
    )
    claude.developer = developer
    code, document, _ = _run(monkeypatch, tmp_path, claude, "on")
    assert code == 0, document
    assert "claude-plugin" not in claude.applied
    assert {plan.developer for plan in claude.plans} == {developer}


@pytest.mark.parametrize("flag", [True, False])
def test_legacy_replace_flag_never_invokes_a_hooks_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: bool
) -> None:
    """D10."""
    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[
            _obs("claude-hooks", "action_required"),
            _obs("claude-hooks", "success"),
        ],
    )
    args = ("on", "--replace") if flag else ("on",)
    code, document, _ = _run(monkeypatch, tmp_path, claude, *args)
    assert "claude-hooks" not in claude.replace
    assert claude.replace.get("claude-plugin", False) is False
    assert code == 0, document


@pytest.mark.parametrize("switch", [True, False])
def test_customer_status_ignores_old_hook_and_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, switch: bool
) -> None:
    # AC100 reports the vendor plugin state even after a manual change.
    claude = _Claude(plugin=[_obs("claude-plugin", "success")], hooks=[])
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: switch)
    _, document, _ = _run(monkeypatch, tmp_path, claude, "status")
    assert document["status"] == "on"
    assert document["fix"] is None


@pytest.mark.parametrize("flag", ["--prompts", "--no-prompts"])
def test_on_sets_only_the_prompt_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str
) -> None:
    """AC33: the prompt switch pauses only prompts; a paused subagent switch stays paused."""
    from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
        read_switches,
        switches_path,
    )

    claude = _Claude(
        plugin=[_obs("claude-plugin", "success")],
        hooks=[_obs("claude-hooks", "success")],
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    switches_path().parent.mkdir(parents=True, exist_ok=True)
    switches_path().write_text(json.dumps({"prompts": True, "subagents": False}))
    code, document, _ = _run(monkeypatch, tmp_path, claude, "on", flag)
    assert code == 0, document
    assert read_switches().prompts is (flag == "--prompts")
    assert read_switches().subagents is False
