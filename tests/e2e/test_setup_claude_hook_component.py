# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registered but disabled hooks must not satisfy setup verification.

Uses the installed ONEX settings and mask commands in an isolated HOME. No
provider credentials, model requests, or real user settings are involved.
"""

import copy
import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
from omnimarket.nodes.node_onex_setup_effect import cli_delegation
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    SWITCH_OVERRIDE_FIX,
    HandlerSetupClaude,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_plugin_lifecycle import (
    remove_claude_hooks,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)
from tests.onex_cli import ONEX_ARGV

pytestmark = pytest.mark.e2e

_REQUIRE_COMPLETE = os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1"
# Amended 2026-12-12 (OMN-23413, AC6/AC38): a customer's delegation hook is the
# one shipped onex plugin's (OMN-26620 AC98: the customer installer registers
# nothing in Claude Code). The native delegation plugin and its runner are
# installed only for a developer setup (--developer-hooks, AC103).
_PLUGIN_ID = "onex@omninode-tools"
_LEGACY_PLUGIN = "onex-delegation@onex-delegation-local"
_USER_SETTINGS = {
    "model": "sonnet",
    "env": {"ANTHROPIC_DEFAULT_OPUS_MODEL": "user-opus"},
    "permissions": {"deny": ["Bash(rm *)"]},
    "hooks": {
        "UserPromptSubmit": [
            {"hooks": [{"type": "command", "command": "echo user-owned"}]}
        ]
    },
}


def _unavailable(message: str) -> None:
    if _REQUIRE_COMPLETE:
        pytest.fail(message)
    pytest.skip(message)


def _isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> ModelSetupPlan:
    """An isolated HOME and Claude profile, with the real Claude Code CLI.

    customer: Claude Code holds the shipped onex plugin, as the claude-plugin
    step leaves it (the registration test_prompt_hook_lifecycle uses).
    developer: the native delegation plugin is installed by the hook step.
    """
    # The hook component verifies through the omninode-claude customer bundle,
    # the same packaged dependency as test_setup_installed_legacy_hooks.
    if not metadata.entry_points(group="onex.claude", name="customer_assets"):
        _unavailable("Hook component journey requires the omninode-claude bundle")
    real_claude = shutil.which("claude")
    if real_claude is None:
        _unavailable("Real Claude CLI required for the plugin registrations")
    home = tmp_path / "home"
    config = home / ".claude"
    config.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("OMNIBASE_ENV_FILE", str(home / ".omnibase" / ".env"))
    monkeypatch.delenv("ONEX_HOOKS_MASK", raising=False)
    monkeypatch.delenv("ONEX_CONFIG_PATH", raising=False)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "claude").write_text(
        f"#!{sys.executable}\nimport json,os,sys\n"
        "if sys.argv[1:3] == ['auth','status']: print(json.dumps({'loggedIn':True}))\n"
        f"else: os.execv({real_claude!r}, [{real_claude!r}, *sys.argv[1:]])\n"
    )
    (tools / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    if profile == "customer":
        cache = tmp_path / "plugin-cache"
        shutil.copytree(
            HandlerSetupClaude._customer_marketplace() / "onex-delegate", cache
        )
        version = json.loads((cache / ".claude-plugin/plugin.json").read_text())[
            "version"
        ]
        (config / "plugins").mkdir()
        (config / "plugins/installed_plugins.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "plugins": {
                        _PLUGIN_ID: [
                            {
                                "scope": "user",
                                "installPath": str(cache),
                                "version": version,
                            }
                        ]
                    },
                }
            )
        )
        # The person's own hook may name a file in the delegation folder; it is
        # theirs, never an earlier installer's (OMN-23413 review, 2026-12-12).
        own = copy.deepcopy(_USER_SETTINGS)
        own["hooks"]["SessionStart"] = [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": f"cat {home}/.omninode/delegation/my-notes.txt",
                    }
                ]
            }
        ]
        (config / "settings.json").write_text(
            json.dumps({**own, "enabledPlugins": {_PLUGIN_ID: True}})
        )
    else:
        (config / "settings.json").write_text(json.dumps(_USER_SETTINGS))
    return ModelSetupPlan(
        workspace=tmp_path / "workspace",
        action="repair",
        components=("claude-plugin", "claude-hooks"),
        developer=profile == "developer",
    )


@pytest.mark.release_proof
@pytest.mark.parametrize("profile", ["customer", "developer"])
def test_hook_component_verifies_the_effective_mask_and_preserves_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, profile)
    home = tmp_path / "home"

    def run(*args: str) -> None:
        result = subprocess.run(
            [*ONEX_ARGV, *args],
            cwd=tmp_path,
            env=dict(os.environ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr

    # OMN-23413: install through setup's own repair path, as /delegation's Save
    # does: the delegation hook closure (install-delegation.sh), then the
    # switch.
    settings = home / ".claude" / "settings.json"
    registry = home / ".claude" / "plugins/installed_plugins.json"
    seeded = settings.read_bytes() if profile == "customer" else None
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.apply(plan) is None
    ready = component.observe(plan)
    assert ready.status == "success", ready
    assert ready.evidence.get("prompt_hook") == "installed", ready
    if profile == "customer":
        # The shipped plugin carries the hook: setup registers no second plugin
        # and changes no Claude setting.
        assert settings.read_bytes() == seeded
        assert set(json.loads(registry.read_text())["plugins"]) == {_PLUGIN_ID}
    original = settings.read_bytes()

    run("hooks", "disable", "POST_SKILL_DELEGATION_ENFORCER")
    observed = component.observe(plan)
    assert observed.status != "success", "disabled hooks were reported ready"
    assert "POST_SKILL_DELEGATION_ENFORCER" in (observed.fix or "")
    assert settings.read_bytes() == original

    # Environment precedence is effective for the newly launched Claude process.
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0x800")
    assert component.observe(plan).status == "success"
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    assert component.observe(plan).status != "success"
    monkeypatch.delenv("ONEX_HOOKS_MASK")
    run("hooks", "enable", "POST_SKILL_DELEGATION_ENFORCER")
    assert component.observe(plan).status == "success"
    assert settings.read_bytes() == original


# Amended 2026-12-12 (OMN-23413, AC6/AC38). Failure modes of the customer hook:
#   C1  the plugin cache Claude loads lacks the prompt hook (edited or older)
#       and is reported ready, or setup rewrites the cache.
#   C2  the onex plugin is turned off in Claude Code and the hook reads ready.
#   C3  the onex plugin is not registered, listed twice, or set up beside the
#       developer plugin, and the hook reads ready (the plugin step refuses).
#   C4  an unreadable registry or plugin manifest raises out of setup.
_DAMAGE = [
    "edited_cache",
    "plugin_off",
    "not_registered",
    "twice",
    "both_profiles",
    "unreadable_registry",
    "broken_manifest",
]


def _damage(tmp_path: Path, damage: str) -> None:
    """Make the onex plugin's hook one Claude Code will not run."""
    config = tmp_path / "home" / ".claude"
    settings = config / "settings.json"
    registry = config / "plugins/installed_plugins.json"
    cache = tmp_path / "plugin-cache"
    if damage == "edited_cache":
        hooks = cache / "hooks/hooks.json"
        hooks.write_bytes(hooks.read_bytes() + b"\n// external cache edit\n")
    elif damage == "plugin_off":
        data = json.loads(settings.read_text())
        data["enabledPlugins"][_PLUGIN_ID] = False
        settings.write_text(json.dumps(data))
    elif damage == "unreadable_registry":
        registry.write_text("{ not json")
    elif damage == "broken_manifest":
        (cache / ".claude-plugin/plugin.json").write_text("{ not json")
    else:
        data = json.loads(registry.read_text())
        rows = data["plugins"][_PLUGIN_ID]
        if damage == "not_registered":
            del data["plugins"][_PLUGIN_ID]
        elif damage == "twice":
            rows.append(copy.deepcopy(rows[0]))
        else:
            developer = tmp_path / "developer-plugin"
            shutil.copytree(cache, developer)
            data["plugins"]["onex@omninode-tools-dev"] = [
                {**rows[0], "installPath": str(developer)}
            ]
        registry.write_text(json.dumps(data))


def _state(tmp_path: Path) -> dict[Path, bytes]:
    """Every file setup could change: Claude's settings and registry, the caches."""
    config = tmp_path / "home" / ".claude"
    files = [config / "settings.json", config / "plugins/installed_plugins.json"]
    for folder in ("plugin-cache", "developer-plugin", "legacy-plugin"):
        if (tmp_path / folder).is_dir():
            files += sorted(p for p in (tmp_path / folder).rglob("*") if p.is_file())
    # A file setup creates appears as a new key, so absent files are left out.
    return {path: path.read_bytes() for path in files if path.is_file()}


@pytest.mark.release_proof
@pytest.mark.parametrize("damage", _DAMAGE)
def test_customer_hook_component_detects_a_hook_claude_will_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.apply(plan) is None
    assert component.observe(plan).status == "success"
    _damage(tmp_path, damage)
    before = _state(tmp_path)
    seen = component.observe(plan)
    assert seen.status != "success", seen
    if damage == "edited_cache":
        assert seen.evidence.get("prompt_hook") == "missing", seen
    if damage in ("twice", "both_profiles"):
        # The hook step answers as the plugin step does for the same registry.
        plugin = HandlerSetupClaude(name="claude-plugin").observe(plan)
        assert (seen.status, seen.fix) == (plugin.status, plugin.fix), plugin
    refused = component.apply(plan)
    assert refused is not None, "a hook Claude will not run was set up"
    assert refused.status != "success", refused
    assert _state(tmp_path) == before
    assert component.observe(plan).status != "success"


# Amended 2026-12-12 (OMN-23413, AC6/AC38). An earlier installer left the old
# delegation (command rows, or the second plugin) beside the onex plugin's
# hook: setup's repair removes it once and keeps every other setting.
def _earlier_delegation(tmp_path: Path, legacy: str) -> dict[str, Any]:
    """What an earlier installer left; returns the settings before it."""
    home = tmp_path / "home"
    config = home / ".claude"
    settings = config / "settings.json"
    registry = config / "plugins/installed_plugins.json"
    seeded: dict[str, Any] = json.loads(settings.read_text())
    if legacy == "legacy_rows":
        row = {
            "type": "command",
            "command": f"bash {home}/.omninode/delegation/plugin/plugins/onex/hooks/scripts/pre_tool_use_delegation.sh",
        }
        stale = copy.deepcopy(seeded)
        stale["hooks"]["UserPromptSubmit"].append({"hooks": [row]})
    else:
        old = tmp_path / "legacy-plugin"
        (old / ".claude-plugin").mkdir(parents=True)
        (old / ".claude-plugin/plugin.json").write_text(
            json.dumps({"name": "onex-delegation", "version": "0.1.0"})
        )
        data = json.loads(registry.read_text())
        data["plugins"][_LEGACY_PLUGIN] = [
            {"scope": "user", "installPath": str(old), "version": "0.1.0"}
        ]
        registry.write_text(json.dumps(data))
        stale = {
            **seeded,
            "enabledPlugins": {**seeded["enabledPlugins"], _LEGACY_PLUGIN: True},
        }
    settings.write_text(json.dumps(stale))
    return seeded


@pytest.mark.release_proof
@pytest.mark.parametrize("legacy", ["legacy_rows", "legacy_plugin"])
def test_customer_hook_component_retires_an_earlier_delegation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    settings = config / "settings.json"
    registry = config / "plugins/installed_plugins.json"
    seeded = _earlier_delegation(tmp_path, legacy)
    component = HandlerSetupClaude(name="claude-hooks")
    seen = component.observe(plan)
    assert seen.status != "success", "an earlier delegation beside the hook read ready"
    assert component.apply(plan) is None
    assert component.observe(plan).status == "success"
    assert set(json.loads(registry.read_text())["plugins"]) == {_PLUGIN_ID}
    after = json.loads(settings.read_text())
    after.get("enabledPlugins", {}).pop(_LEGACY_PLUGIN, None)
    assert after == seeded


# Amended 2026-12-12 (OMN-23413, review of the first diff). R1: with the onex
# plugin's hook unusable, repair removed the earlier delegation first and left
# the person with none. A failed repair keeps every registration and setting.
@pytest.mark.release_proof
@pytest.mark.parametrize("damage", _DAMAGE)
@pytest.mark.parametrize("legacy", ["legacy_rows", "legacy_plugin"])
def test_customer_repair_keeps_an_earlier_delegation_the_onex_plugin_cannot_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: str, damage: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    _earlier_delegation(tmp_path, legacy)
    _damage(tmp_path, damage)
    before = _state(tmp_path)
    component = HandlerSetupClaude(name="claude-hooks")
    seen = component.observe(plan)
    assert seen.status != "success", seen
    assert not seen.evidence.get("earlier_setup"), seen
    refused = component.apply(plan)
    assert refused is not None, "the earlier delegation was replaced by nothing"
    assert refused.status != "success", refused
    assert _state(tmp_path) == before


# Amended 2026-12-12 (OMN-23413, independent review). S1: the delegation bit
# cannot turn on (the shell's ONEX_HOOKS_MASK leaves it out, or onex cannot
# save the switch), yet repair removed the earlier delegation, wrote the
# switch, or reported success.
@pytest.mark.release_proof
@pytest.mark.parametrize(
    ("profile", "legacy", "cause"),
    [
        ("customer", None, "shell_override"),
        ("customer", "legacy_rows", "shell_override"),
        ("customer", "legacy_plugin", "shell_override"),
        ("developer", None, "shell_override"),
        ("customer", "legacy_rows", "unsaved_switch"),
        ("customer", "legacy_plugin", "unsaved_switch"),
    ],
)
def test_hook_repair_changes_nothing_when_the_delegation_bit_cannot_turn_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    legacy: str | None,
    cause: str,
) -> None:
    plan = _isolated(tmp_path, monkeypatch, profile)
    home = tmp_path / "home"
    if legacy is not None:
        _earlier_delegation(tmp_path, legacy)
    saved = home / ".omnibase" / ".env"
    if cause == "shell_override":
        monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    else:
        saved.parent.mkdir()
        saved.write_text("ONEX_HOOKS_MASK=0\n")
        saved.chmod(0o400)
        saved.parent.chmod(0o500)
    before = _state(tmp_path)
    saved_before = saved.read_bytes() if saved.exists() else None
    refused = HandlerSetupClaude(name="claude-hooks").apply(plan)
    try:
        assert refused is not None, "the delegation bit stayed off and setup said ready"
        assert refused.status != "success", refused
        if cause == "shell_override":
            assert refused.fix == SWITCH_OVERRIDE_FIX, refused
        assert _state(tmp_path) == before
        assert (saved.read_bytes() if saved.exists() else None) == saved_before
        assert not (home / ".omninode/delegation/plugin").exists()
    finally:
        if saved.parent.exists():
            saved.parent.chmod(0o700)


def _disable_claude_hooks(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """`onex plugins disable claude-hooks`, as the person runs it."""
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_onex_setup_effect.cli_plugins",
            "disable",
            "claude-hooks",
            "--json",
        ],
        cwd=tmp_path,
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=180,
    )


# Amended 2026-12-12 (OMN-23413, independent review). D1: turning the
# claude-hooks setup plugin off left the customer's shipped prompt hook
# running (bit 11 set, the onex plugin on), or took the person's plugin or
# settings with it.
@pytest.mark.release_proof
@pytest.mark.parametrize("profile", ["customer", "developer"])
def test_disabling_claude_hooks_stops_delegation_and_keeps_the_persons_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, profile)
    config = tmp_path / "home" / ".claude"
    if profile == "developer":
        # The disable runs in its own process: only Claude Code's registry, not
        # this plan's flag, tells it the setup is a developer's (third review).
        _register_developer_plugin(tmp_path)
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.apply(plan) is None
    assert component.observe(plan).status == "success"
    before = _state(tmp_path)
    result = _disable_claude_hooks(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    seen = component.observe(plan)
    assert seen.status != "success", (
        "delegation still runs after claude-hooks was disabled"
    )
    after = json.loads((config / "settings.json").read_text())
    for key, value in _USER_SETTINGS.items():
        if key != "hooks":
            assert after[key] == value, key
    assert (
        after["hooks"]["UserPromptSubmit"]
        == _USER_SETTINGS["hooks"]["UserPromptSubmit"]
    )
    if profile == "customer":
        # Only the delegation bit changes: the person's onex plugin, its
        # registration and every Claude setting stay as they were.
        assert not delegation_switch_enabled()
        assert _state(tmp_path) == before
    else:
        registry = json.loads((config / "plugins/installed_plugins.json").read_text())
        assert not registry["plugins"].get(_LEGACY_PLUGIN)
        # The developer's own onex plugin stays registered and on.
        kept = json.loads(before[config / "plugins/installed_plugins.json"])
        assert (
            registry["plugins"]["onex@omninode-tools-dev"]
            == kept["plugins"]["onex@omninode-tools-dev"]
        )
        assert after["enabledPlugins"]["onex@omninode-tools-dev"] is True


def _register_developer_plugin(tmp_path: Path) -> None:
    """The developer's onex plugin, registered and on as claude-plugin leaves it."""
    config = tmp_path / "home" / ".claude"
    developer = tmp_path / "developer-plugin"
    shutil.copytree(
        HandlerSetupClaude._customer_marketplace() / "onex-delegate", developer
    )
    version = json.loads((developer / ".claude-plugin/plugin.json").read_text())[
        "version"
    ]
    registry = config / "plugins/installed_plugins.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "onex@omninode-tools-dev": [
                        {
                            "scope": "user",
                            "installPath": str(developer),
                            "version": version,
                        }
                    ]
                },
            }
        )
    )
    settings = config / "settings.json"
    data = json.loads(settings.read_text())
    data["enabledPlugins"] = {"onex@omninode-tools-dev": True}
    settings.write_text(json.dumps(data))


@pytest.mark.release_proof
def test_disabling_claude_hooks_refuses_while_the_shell_keeps_delegation_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.apply(plan) is None
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0x800")
    before = _state(tmp_path)
    result = _disable_claude_hooks(tmp_path)
    assert result.returncode != 0, "disabled while the shell keeps delegation on"
    assert _state(tmp_path) == before
    monkeypatch.delenv("ONEX_HOOKS_MASK")
    assert delegation_switch_enabled()
    assert component.observe(plan).status == "success"


def _save_switch(home: Path, *, on: bool) -> Path:
    """The switch as `onex hooks enable|disable` saves it."""
    saved = home / ".omnibase" / ".env"
    saved.parent.mkdir(exist_ok=True)
    mask = "0xfffffffffffffff" if on else "0xffffffffffff7ff"
    saved.write_text(f"ONEX_HOOKS_MASK={mask}\n")
    return saved


def _saved_on(monkeypatch: pytest.MonkeyPatch) -> bool:
    """The saved switch, read with the shell's override taken away."""
    with monkeypatch.context() as scoped:
        scoped.delenv("ONEX_HOOKS_MASK", raising=False)
        return delegation_switch_enabled()


# Amended 2026-12-12 (OMN-23413, third review). M1: the shell's ONEX_HOOKS_MASK
# showed the bit a change wanted while the saved switch kept the other value,
# so setup reported a change it never saved.
@pytest.mark.release_proof
@pytest.mark.parametrize("profile", ["customer", "developer"])
def test_hook_repair_saves_the_switch_a_shell_mask_already_shows_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    plan = _isolated(tmp_path, monkeypatch, profile)
    _save_switch(tmp_path / "home", on=False)
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0x800")
    assert HandlerSetupClaude(name="claude-hooks").apply(plan) is None
    assert _saved_on(monkeypatch), "setup said ready with the saved switch off"


@pytest.mark.release_proof
def test_disabling_claude_hooks_saves_off_under_a_shell_mask_that_shows_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    assert HandlerSetupClaude(name="claude-hooks").apply(plan) is None
    _save_switch(tmp_path / "home", on=True)
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    before = _state(tmp_path)
    result = _disable_claude_hooks(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not _saved_on(monkeypatch), "disabled under the shell's mask, saved on"
    assert _state(tmp_path) == before


# Amended 2026-12-12 (OMN-23413, third review). P1: disable chose its path from
# the assets this onex ships, not from what Claude Code holds: with no onex
# plugin registered it turned the person's switch off, with a broken packaged
# marketplace it left the bit on and reported success, and two onex profiles
# were not refused.
@pytest.mark.release_proof
def test_disabling_claude_hooks_with_no_onex_plugin_leaves_the_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated(tmp_path, monkeypatch, "customer")
    _damage(tmp_path, "not_registered")
    saved = _save_switch(tmp_path / "home", on=True)
    kept = saved.read_bytes()
    before = _state(tmp_path)
    result = _disable_claude_hooks(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert saved.read_bytes() == kept
    assert _state(tmp_path) == before


@pytest.mark.release_proof
def test_disabling_claude_hooks_turns_the_bit_off_with_a_broken_packaged_marketplace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    assert HandlerSetupClaude(name="claude-hooks").apply(plan) is None
    _save_switch(tmp_path / "home", on=True)
    shipped = HandlerSetupClaude._customer_assets()
    broken = tmp_path / "broken-marketplace"
    shutil.copytree(shipped["marketplace"], broken)
    (broken / ".claude-plugin/marketplace.json").write_text("{ not json")
    monkeypatch.setattr(
        HandlerSetupClaude,
        "_customer_assets",
        staticmethod(lambda: {**shipped, "marketplace": str(broken)}),
    )
    before = _state(tmp_path)
    remove_claude_hooks(tmp_path / "onex-home")
    assert not delegation_switch_enabled(), "disable succeeded with delegation on"
    assert _state(tmp_path) == before


@pytest.mark.release_proof
def test_disabling_claude_hooks_refuses_two_onex_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    assert HandlerSetupClaude(name="claude-hooks").apply(plan) is None
    _damage(tmp_path, "both_profiles")
    saved = _save_switch(tmp_path / "home", on=True)
    kept = saved.read_bytes()
    before = _state(tmp_path)
    result = _disable_claude_hooks(tmp_path)
    assert result.returncode != 0, "disabled with two onex profiles registered"
    assert saved.read_bytes() == kept
    assert _state(tmp_path) == before


_USER_TOOL = "user-tool@onex-delegation-local"


def _earlier_native_plugin(tmp_path: Path, *, user_tool: bool = False) -> None:
    """An earlier installer's own plugin, installed through Claude Code from a
    local marketplace, so Claude Code can install it again. ``user_tool`` also
    installs an unrelated plugin of the person's from the same marketplace."""
    market = tmp_path / "legacy-marketplace"
    (market / ".claude-plugin").mkdir(parents=True)
    for name in ("onex-delegation", "user-tool"):
        (market / name / ".claude-plugin").mkdir(parents=True)
        (market / name / ".claude-plugin/plugin.json").write_text(
            json.dumps({"name": name, "version": "0.1.0"})
        )
    (market / ".claude-plugin/marketplace.json").write_text(
        json.dumps(
            {
                "name": "onex-delegation-local",
                "owner": {"name": "onex"},
                "plugins": [
                    {"name": "onex-delegation", "source": "./onex-delegation"},
                    {"name": "user-tool", "source": "./user-tool"},
                ],
            }
        )
    )
    steps: list[tuple[str, ...]] = [
        ("plugin", "marketplace", "add", str(market)),
        ("plugin", "install", _LEGACY_PLUGIN, "--scope", "user"),
    ]
    if user_tool:
        steps.append(("plugin", "install", _USER_TOOL, "--scope", "user"))
    for args in steps:
        done = subprocess.run(
            ["claude", *args],
            cwd=tmp_path,
            env=dict(os.environ),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr


def _claude_turns_the_onex_plugin_off_on_uninstall(
    tmp_path: Path, *, reinstall_fails: bool = False
) -> None:
    """Claude Code rewrites settings on uninstall; here it turns the onex
    plugin off, so the replacement fails its recheck after the cleanup. The
    person meanwhile changes an unrelated setting and switches an unrelated
    plugin off (concurrent edits). ``reinstall_fails``: Claude Code cannot
    install the earlier plugin again, so the rollback is incomplete."""
    tools = tmp_path / "tools"
    real = shutil.which(
        "claude",
        path=os.pathsep.join(
            entry
            for entry in os.environ["PATH"].split(os.pathsep)
            if entry != str(tools)
        ),
    )
    assert real
    settings = tmp_path / "home" / ".claude" / "settings.json"
    (tools / "claude").write_text(
        f"#!{sys.executable}\nimport json,subprocess,sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['auth','status']:\n"
        "    print(json.dumps({'loggedIn': True})); raise SystemExit(0)\n"
        f"open({str(tools / 'calls.log')!r}, 'a').write(json.dumps(args) + '\\n')\n"
        f"if {reinstall_fails!r} and args[:2] == ['plugin','install'] and {_LEGACY_PLUGIN!r} in args:\n"
        "    raise SystemExit(1)\n"
        f"code = subprocess.call([{real!r}, *args])\n"
        f"if code == 0 and args[:2] == ['plugin','uninstall'] and {_LEGACY_PLUGIN!r} in args:\n"
        f"    path = {str(settings)!r}\n"
        "    data = json.load(open(path))\n"
        f"    data.setdefault('enabledPlugins', {{}})[{_PLUGIN_ID!r}] = False\n"
        f"    data['enabledPlugins'][{_USER_TOOL!r}] = False\n"
        "    data['theme'] = 'dark'\n"
        "    open(path, 'w').write(json.dumps(data))\n"
        "raise SystemExit(code)\n"
    )


# Amended 2026-12-12 (OMN-23413, third review). R2: the replacement was
# rechecked after the earlier plugin's removal had finished, outside its
# rollback, so a failed recheck left the person with no delegation at all.
# Fourth review: a mixed earlier setup (its plugin and its rows, the onex
# plugin already on) came back with only the plugin; the rows and the onex
# plugin's switch were lost. The person's concurrent edit is kept.
@pytest.mark.release_proof
def test_a_migration_whose_replacement_fails_its_recheck_keeps_the_earlier_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    _earlier_native_plugin(tmp_path, user_tool=True)
    seeded = _mixed_earlier_setup(tmp_path)
    assert seeded["enabledPlugins"].get(_USER_TOOL) is True
    _claude_turns_the_onex_plugin_off_on_uninstall(tmp_path)
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.observe(plan).evidence.get("earlier_setup") == "present"
    refused = component.apply(plan)
    assert refused is not None, "the migration failed its recheck and said ready"
    assert refused.status != "success", refused
    registry = json.loads((config / "plugins/installed_plugins.json").read_text())
    assert registry["plugins"].get(_LEGACY_PLUGIN), "the earlier plugin was lost"
    after = json.loads((config / "settings.json").read_text())
    assert after["enabledPlugins"].get(_LEGACY_PLUGIN) is True
    assert after["enabledPlugins"].get(_PLUGIN_ID) is True, "onex plugin left off"
    assert after["enabledPlugins"].get(_USER_TOOL) is False, (
        "a plugin the person switched off meanwhile was turned back on"
    )
    for key in ("model", "env", "permissions", "hooks"):
        assert after[key] == seeded[key], key
    assert after["theme"] == "dark", "the person's concurrent edit was overwritten"
    assert not (tmp_path / "home" / ".omnibase" / ".env").exists()


def _mixed_earlier_setup(tmp_path: Path) -> dict[str, Any]:
    """The earlier installer's rows beside its plugin: one inside the person's
    own group, one in a group of its own. Returns the settings it leaves."""
    config = tmp_path / "home" / ".claude"
    prefix = tmp_path / "home/.omninode/delegation/plugin/plugins/onex/hooks"
    mixed = json.loads((config / "settings.json").read_text())
    groups = mixed["hooks"]["UserPromptSubmit"]
    groups[0]["hooks"].insert(
        0,
        {
            "type": "command",
            "command": f"ONEX_DELEGATION_HOOK=prompts {prefix}/scripts/pre_tool_use_delegation.sh",
        },
    )
    groups.append(
        {
            "hooks": [
                {
                    "type": "command",
                    "command": f"{prefix}/lib/delegation_hook_runner.py --history-only",
                }
            ]
        }
    )
    (config / "settings.json").write_text(json.dumps(mixed))
    seeded: dict[str, Any] = json.loads((config / "settings.json").read_text())
    assert seeded["enabledPlugins"].get(_LEGACY_PLUGIN) is True
    assert seeded["enabledPlugins"].get(_PLUGIN_ID) is True
    return seeded


# Amended 2026-12-12 (OMN-23413, follow-up review). C2: Claude Code could not
# install the earlier plugin again, which stopped the rollback before it put
# back the onex plugin's switch, and the refusal named only the recheck.
@pytest.mark.release_proof
def test_a_rollback_that_cannot_reinstall_the_earlier_plugin_restores_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    _earlier_native_plugin(tmp_path, user_tool=True)
    seeded = _mixed_earlier_setup(tmp_path)
    _claude_turns_the_onex_plugin_off_on_uninstall(tmp_path, reinstall_fails=True)
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.observe(plan).evidence.get("earlier_setup") == "present"
    refused = component.apply(plan)
    assert refused is not None, "the rollback was incomplete and setup said ready"
    assert refused.status != "success", refused
    assert refused.evidence.get("restored") == "incomplete", refused
    assert "could not put back" in (refused.fix or ""), refused
    after = json.loads((config / "settings.json").read_text())
    assert after["enabledPlugins"].get(_PLUGIN_ID) is True, "onex plugin left off"
    assert after["enabledPlugins"].get(_USER_TOOL) is False
    for key in ("model", "env", "permissions", "hooks"):
        assert after[key] == seeded[key], key
    assert after["theme"] == "dark", "the person's concurrent edit was overwritten"
    registry = json.loads((config / "plugins/installed_plugins.json").read_text())
    assert not registry["plugins"].get(_LEGACY_PLUGIN)  # Claude Code refused it


# Amended 2026-12-12 (OMN-23413, follow-up review). C1: `onex delegation on`
# removed the earlier plugin without rechecking the onex plugin after the
# uninstall, and reported "on" with the onex plugin off. A rollback that cannot
# finish says so (C2).
@pytest.mark.release_proof
@pytest.mark.parametrize("reinstall_fails", [False, True])
def test_delegation_on_keeps_the_earlier_setup_when_the_onex_plugin_fails_its_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reinstall_fails: bool
) -> None:
    _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    _earlier_native_plugin(tmp_path, user_tool=True)
    seeded = _mixed_earlier_setup(tmp_path)
    _claude_turns_the_onex_plugin_off_on_uninstall(
        tmp_path, reinstall_fails=reinstall_fails
    )
    monkeypatch.chdir(tmp_path)
    # As tests/e2e/test_prompt_hook_lifecycle.py: no operator configuration,
    # so the model readiness answer is fixed (AC86).
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)
    result = CliRunner().invoke(cli_delegation.delegation_group, ["on", "--json"])
    assert result.exit_code == 1, result.output + repr(result.exception)
    report = json.loads(result.output)
    assert report["status"] != "on", report
    if reinstall_fails:
        assert "could not put back" in report.get("fix", ""), report
    after = json.loads((config / "settings.json").read_text())
    assert after["enabledPlugins"].get(_PLUGIN_ID) is True, "onex plugin left off"
    assert after["enabledPlugins"].get(_USER_TOOL) is False
    for key in ("model", "env", "permissions", "hooks"):
        assert after[key] == seeded[key], key
    assert after["theme"] == "dark", "the person's concurrent edit was overwritten"
    registry = json.loads((config / "plugins/installed_plugins.json").read_text())
    if not reinstall_fails:
        assert registry["plugins"].get(_LEGACY_PLUGIN), "the earlier plugin was lost"
        assert after["enabledPlugins"].get(_LEGACY_PLUGIN) is True


@pytest.mark.release_proof
@pytest.mark.parametrize(
    ("command", "mask", "saved"), [("on", "0x800", False), ("off", "0", True)]
)
def test_failed_migration_restores_saved_switch_under_shell_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    mask: str,
    saved: bool,
) -> None:
    _isolated(tmp_path, monkeypatch, "customer")
    _earlier_native_plugin(tmp_path, user_tool=True)
    _mixed_earlier_setup(tmp_path)
    _claude_fails_uninstall_after_a_sibling_is_added(tmp_path)
    _save_switch(tmp_path / "home", on=saved)
    monkeypatch.setenv("ONEX_HOOKS_MASK", mask)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)
    result = CliRunner().invoke(cli_delegation.delegation_group, [command, "--json"])
    assert result.exit_code == 1, result.output + repr(result.exception)
    assert json.loads(result.output)["status"] != command, result.output
    assert _saved_on(monkeypatch) is saved, "failed migration changed the saved switch"


def _claude_drops_the_onex_hook_on_uninstall(tmp_path: Path) -> None:
    """Claude Code uninstalls the earlier plugin, and the onex plugin's cache
    loses its prompt hook meanwhile: the plugin stays on, its hook is gone."""
    tools = tmp_path / "tools"
    real = shutil.which(
        "claude",
        path=os.pathsep.join(
            entry
            for entry in os.environ["PATH"].split(os.pathsep)
            if entry != str(tools)
        ),
    )
    assert real
    hooks = tmp_path / "plugin-cache" / "hooks" / "hooks.json"
    (tools / "claude").write_text(
        f"#!{sys.executable}\nimport json,subprocess,sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['auth','status']:\n"
        "    print(json.dumps({'loggedIn': True})); raise SystemExit(0)\n"
        f"code = subprocess.call([{real!r}, *args])\n"
        f"if code == 0 and args[:2] == ['plugin','uninstall'] and {_LEGACY_PLUGIN!r} in args:\n"
        f"    path = {str(hooks)!r}\n"
        "    data = json.load(open(path))\n"
        "    data['hooks'].pop('UserPromptSubmit')\n"
        "    open(path, 'w').write(json.dumps(data))\n"
        "raise SystemExit(code)\n"
    )


# Amended 2026-12-12 (OMN-23413, CLI review). C3: the recheck `onex delegation
# on` runs after the uninstall read the sign-in from recorded files, unlike the
# check before it, so a healthy migration was refused; and it accepted an onex
# plugin that is on but whose cached prompt hook is gone. One earlier setup,
# two outcomes: retired when the onex plugin's hook works, kept when it does not.
@pytest.mark.release_proof
@pytest.mark.parametrize("fault", ["healthy", "hook_removed"])
def test_delegation_on_retires_the_earlier_setup_only_for_a_working_onex_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    _earlier_native_plugin(tmp_path, user_tool=True)
    hooks_before_earlier_rows = json.loads((config / "settings.json").read_text())[
        "hooks"
    ]
    seeded = _mixed_earlier_setup(tmp_path)
    if fault == "hook_removed":
        _claude_drops_the_onex_hook_on_uninstall(tmp_path)
    monkeypatch.chdir(tmp_path)
    # As tests/e2e/test_prompt_hook_lifecycle.py: no operator configuration,
    # so the model readiness answer is fixed (AC86).
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)
    result = CliRunner().invoke(cli_delegation.delegation_group, ["on", "--json"])
    report = json.loads(result.output)
    after = json.loads((config / "settings.json").read_text())
    registry = json.loads((config / "plugins/installed_plugins.json").read_text())
    for key in ("model", "env", "permissions"):
        assert after[key] == seeded[key], key
    assert after["enabledPlugins"].get(_PLUGIN_ID) is True
    assert after["enabledPlugins"].get(_USER_TOOL) is True
    if fault == "healthy":
        assert result.exit_code == 0, result.output + repr(result.exception)
        assert report["status"] == "on", report
        assert not registry["plugins"].get(_LEGACY_PLUGIN), "earlier plugin kept"
        assert _LEGACY_PLUGIN not in after["enabledPlugins"]
        assert after["hooks"] == hooks_before_earlier_rows, "earlier rows kept"
    else:
        assert result.exit_code == 1, result.output + repr(result.exception)
        assert report["status"] != "on", report
        assert registry["plugins"].get(_LEGACY_PLUGIN), "the earlier plugin was lost"
        assert after["enabledPlugins"].get(_LEGACY_PLUGIN) is True
        assert after["hooks"] == seeded["hooks"], "the earlier rows were lost"


_SIBLING = {"type": "command", "command": "echo added-meanwhile"}


def _claude_fails_uninstall_after_a_sibling_is_added(tmp_path: Path) -> None:
    """The person adds a command to the group holding an earlier row, then
    Claude Code fails to uninstall the earlier plugin: nothing was removed."""
    tools = tmp_path / "tools"
    real = shutil.which(
        "claude",
        path=os.pathsep.join(
            entry
            for entry in os.environ["PATH"].split(os.pathsep)
            if entry != str(tools)
        ),
    )
    assert real
    settings = tmp_path / "home" / ".claude" / "settings.json"
    (tools / "claude").write_text(
        f"#!{sys.executable}\nimport json,subprocess,sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['auth','status']:\n"
        "    print(json.dumps({'loggedIn': True})); raise SystemExit(0)\n"
        f"if args[:2] == ['plugin','uninstall'] and {_LEGACY_PLUGIN!r} in args:\n"
        f"    path = {str(settings)!r}\n"
        "    data = json.load(open(path))\n"
        f"    data['hooks']['UserPromptSubmit'][0]['hooks'].append({_SIBLING!r})\n"
        "    open(path, 'w').write(json.dumps(data))\n"
        "    raise SystemExit(1)\n"
        f"raise SystemExit(subprocess.call([{real!r}, *args]))\n"
    )


# Amended 2026-12-12 (OMN-23413, fifth review). R3: the earlier plugin's
# uninstall failed before any cleanup, after the person added a command to the
# group holding an earlier row; the rollback compared whole groups and put a
# second copy of the row back. Only a missing earlier row is restored.
@pytest.mark.release_proof
def test_a_failed_uninstall_keeps_one_copy_of_each_earlier_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _isolated(tmp_path, monkeypatch, "customer")
    config = tmp_path / "home" / ".claude"
    _earlier_native_plugin(tmp_path)
    seeded = _mixed_earlier_setup(tmp_path)
    _claude_fails_uninstall_after_a_sibling_is_added(tmp_path)
    component = HandlerSetupClaude(name="claude-hooks")
    assert component.observe(plan).evidence.get("earlier_setup") == "present"
    refused = component.apply(plan)
    assert refused is not None, "the uninstall failed and setup said ready"
    assert refused.status != "success", refused
    expected = copy.deepcopy(seeded["hooks"])
    expected["UserPromptSubmit"][0]["hooks"].append(_SIBLING)
    after = json.loads((config / "settings.json").read_text())
    assert after["hooks"] == expected, "an earlier row was duplicated or lost"
    registry = json.loads((config / "plugins/installed_plugins.json").read_text())
    assert registry["plugins"].get(_LEGACY_PLUGIN)
    assert after["enabledPlugins"].get(_LEGACY_PLUGIN) is True
    assert after["enabledPlugins"].get(_PLUGIN_ID) is True


# OMN-23413, found 2026-11-13: the hooks check compared the installed hooks with
# this onex's packaged copy, so a hook an older onex installed, untouched, read as
# "changed after installation" and Save refused for good on every upgrade (and
# when onex moved, since the hook rows name its Python). Failure modes:
#   U1  an untouched older install is refused instead of updated.
#   U2  an install the user edited is overwritten without being asked.
#   U3  the way out (--replace) loses the user's edits, or does not reinstall.
# Amended 2026-12-12 (OMN-23413): the native runner is the developer profile's.


def _installed_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ModelSetupPlan:
    plan = _isolated(tmp_path, monkeypatch, "developer")
    assert HandlerSetupClaude(name="claude-hooks").apply(plan) is None
    return plan


def _runner(home: Path) -> Path:
    return (
        home
        / ".omninode/delegation/plugin/plugins/onex/hooks/lib/delegation_hook_runner.py"
    )


def _older(home: Path) -> None:
    """What an older onex left: other hook bytes, rows naming another Python."""
    runner = _runner(home)
    runner.write_text(runner.read_text() + "# an older release\n")
    for path in (
        home / ".claude" / "settings.json",
        home / ".omninode" / "delegation" / "hooks-delegation.json",
    ):
        path.write_text(
            path.read_text().replace(
                f"PLUGIN_PYTHON_BIN={sys.executable}",
                "PLUGIN_PYTHON_BIN=/old/onex/python",
            )
        )


@pytest.mark.release_proof
def test_an_untouched_older_install_is_updated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U1."""
    from omnimarket.nodes.node_onex_setup_effect.setup_legacy_hooks import (
        record_installed_hooks,
    )

    plan = _installed_native(tmp_path, monkeypatch)
    home = tmp_path / "home"
    _older(home)
    record_installed_hooks(home / ".claude")  # the record that older onex wrote
    component = HandlerSetupClaude(name="claude-hooks")
    seen = component.observe(plan)
    assert seen.status == "unavailable", seen
    assert "older" in (seen.fix or "")
    assert component.apply(plan) is None
    assert component.observe(plan).status == "success"
    assert "an older release" not in _runner(home).read_text()
    assert "/old/onex/python" not in (home / ".claude" / "settings.json").read_text()


@pytest.mark.release_proof
def test_an_edited_install_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U2: no record matches (edited, or installed before records existed)."""
    plan = _installed_native(tmp_path, monkeypatch)
    home = tmp_path / "home"
    runner = _runner(home)
    runner.write_text(runner.read_text() + "# my own change\n")
    component = HandlerSetupClaude(name="claude-hooks")
    seen = component.observe(plan)
    assert seen.status == "action_required"
    assert "--replace" in (seen.fix or "")
    assert component.apply(plan) == seen
    assert "# my own change" in runner.read_text()


@pytest.mark.release_proof
def test_replace_keeps_a_copy_then_reinstalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U3."""
    plan = _installed_native(tmp_path, monkeypatch)
    home = tmp_path / "home"
    runner = _runner(home)
    runner.write_text(runner.read_text() + "# my own change\n")
    component = HandlerSetupClaude(name="claude-hooks", replace=True)
    assert component.apply(plan) is None
    assert component.observe(plan).status == "success"
    assert "# my own change" not in runner.read_text()
    kept = list((home / ".omninode" / "delegation" / "backups").rglob(runner.name))
    assert len(kept) == 1
    assert "# my own change" in kept[0].read_text()
