# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Installed-wheel hook journey; vendor login is a controlled fixture.

The actual bundled canonical installer, CLI, closure and disposal owners run.
No model endpoint, user profile, notification or real Claude session is used.

Amended 2026-12-12 (OMN-23413, wheel review): the bundled install-delegation.sh
installs the native delegation plugin only with --developer-hooks, which setup
passes for the developer profile alone. The native journey therefore runs under
--developer with the developer onex plugin registered and on; the customer
profile is proven separately from the real bundled marketplace, and a customer
whose onex plugin is off is refused in its own scenario.
"""

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.e2e

_CUSTOMER_ID = "onex@omninode-tools"
_DEVELOPER_ID = "onex@omninode-tools-dev"
_NATIVE_ID = "onex-delegation@onex-delegation-local"
_CUSTOMER_SETTINGS: dict[str, Any] = {
    "customer_owned": True,
    "env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9876"},
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "Bash",
                "hooks": [
                    {
                        "type": "command",
                        "command": "echo existing-user-hook",
                    }
                ],
            }
        ]
    },
}


@dataclass
class _Installed:
    """The installed onex launcher, an isolated HOME and Claude profile."""

    cli: Path
    home: Path
    profile: Path
    tools: Path
    run: Callable[..., subprocess.CompletedProcess[str]]
    artifact: Path
    evidence: dict[str, Any]
    location: Path = field(default=Path())
    version: str = ""


def _installed(tmp_path: Path) -> _Installed:
    selected = os.environ.get("ONEX_TEST_CLI")
    wheel_value = os.environ.get("ONEX_TEST_CLAUDE_WHEEL")
    if not selected or not wheel_value:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail(
                "Installed legacy hook journey requires ONEX_TEST_CLI and ONEX_TEST_CLAUDE_WHEEL"
            )
        pytest.skip(
            "Installed legacy hook journey requires explicit wheel installation"
        )
    cli, wheel = Path(selected).resolve(), Path(wheel_value).resolve()
    assert cli.is_file()
    assert wheel.is_file()
    real_claude = shutil.which("claude")
    assert real_claude, "Real Claude CLI required for native plugin lifecycle proof"
    home, profile, tools = (
        tmp_path / "home",
        tmp_path / "custom profile",
        tmp_path / "tools",
    )
    for directory in (home, profile, tools):
        directory.mkdir()
    env = {
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(profile),
        "PATH": f"{tools}:{cli.parent}:/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "ONEX_STATE_DIR": str(tmp_path / "state"),
    }
    artifact = tmp_path / "installed-legacy-hooks.json"
    evidence: dict[str, Any] = {
        "outcome": "failed",
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "vendor_auth": "controlled fixture",
        "real_model": False,
    }
    artifact.write_text(json.dumps(evidence))

    def run(
        *args: str, executable: Path = cli, answer: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(executable), *args],
            cwd=tmp_path,
            env=env,
            input=answer,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )

    resolved = run(
        "-c",
        "import json,importlib.metadata as m,pathlib,zipfile,sys; e=tuple(m.entry_points(group='onex.claude',name='customer_assets')); assert len(e)==1; a=e[0].load()(); z=zipfile.ZipFile(sys.argv[1]); d=m.distribution('omninode-claude'); names=[n for n in z.namelist() if n.startswith('omniclaude/resources/customer/') and not n.endswith('/')]; assert names and all(d.locate_file(n).read_bytes()==z.read(n) for n in names); assert '/site-packages/' in a['installer']; print(json.dumps(a))",
        str(wheel),
        executable=cli.parent / "python",
    )
    assert resolved.returncode == 0, resolved.stderr
    assets = json.loads(resolved.stdout)
    marketplace = Path(assets["marketplace"])
    manifest = json.loads((marketplace / ".claude-plugin/marketplace.json").read_text())
    plugin = next(item for item in manifest["plugins"] if item["name"] == "onex")
    location = (marketplace / plugin["source"]).resolve()
    version = json.loads((location / ".claude-plugin/plugin.json").read_text())[
        "version"
    ]
    vendor = tools / "claude"
    vendor.write_text(
        f"#!{cli.parent / 'python'}\nimport json,os,sys\n"
        'if sys.argv[1:]==["auth","status","--json"]: print(json.dumps({"loggedIn":True}))\n'
        f"else: os.execv({real_claude!r}, [{real_claude!r}, *sys.argv[1:]])\n"
    )
    vendor.chmod(0o700)
    return _Installed(
        cli=cli,
        home=home,
        profile=profile,
        tools=tools,
        run=run,
        artifact=artifact,
        evidence=evidence,
        location=location,
        version=version,
    )


def _register(installed: _Installed, plugin_id: str) -> None:
    """The onex plugin from this wheel's bundled marketplace, registered for the user."""
    (installed.profile / "plugins").mkdir()
    (installed.profile / "plugins/installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    plugin_id: [
                        {
                            "scope": "user",
                            "installPath": str(installed.location),
                            "version": installed.version,
                        }
                    ]
                },
            }
        )
    )


def _delegation_bit(installed: _Installed, *, saved: bool) -> bool:
    """Bit 11 as the installed onex reads it: effective, or as saved."""
    reader = "saved_delegation_switch_enabled" if saved else "delegation_switch_enabled"
    read = installed.run(
        "-c",
        f"from omnimarket.handlers.delegation_hook_switch import {reader}; print({reader}())",
        executable=installed.cli.parent / "python",
    )
    assert read.returncode == 0, read.stderr
    return read.stdout.strip() == "True"


def _observation(stdout: str, step: str) -> dict[str, Any]:
    rows = json.loads(stdout)["observations"]
    (row,) = (row for row in rows if row["step"] == step)
    return row


@pytest.mark.release_proof
def test_installed_cli_legacy_closure_and_owned_disposal(tmp_path: Path) -> None:
    installed = _installed(tmp_path)
    home, profile, run = installed.home, installed.profile, installed.run
    evidence = installed.evidence
    try:
        # The developer profile's own onex plugin, registered and on; only it
        # asks the bundled installer for the native hooks (--developer-hooks).
        _register(installed, _DEVELOPER_ID)
        default = home / ".claude/settings.json"
        default.parent.mkdir()
        default.write_text('{"default_profile":"unchanged"}\n')
        original_default = default.read_bytes()
        settings = profile / "settings.json"
        settings.write_text(
            json.dumps({**_CUSTOMER_SETTINGS, "enabledPlugins": {_DEVELOPER_ID: True}})
        )
        root = home / ".omninode/delegation"
        root.mkdir(parents=True)
        overlay = root / "bifrost_overrides.yaml"
        overlay.write_text("customer_owned: keep\nbackends: []\n")
        args = (
            "setup",
            "--workspace",
            str(tmp_path / "workspace"),
            "--developer",
            "--component",
            "claude-hooks",
            "--yes",
            "--no-interactive",
            "--json",
        )
        installed_run = run(*args)
        assert installed_run.returncode == 0, (
            installed_run.stdout + installed_run.stderr
        )
        assert default.read_bytes() == original_default
        assert yaml.safe_load(overlay.read_text())["customer_owned"] == "keep"
        observed = json.loads(installed_run.stdout)
        assert (
            next(
                row for row in observed["observations"] if row["step"] == "claude-hooks"
            )["status"]
            == "success"
        )
        actual = json.loads(settings.read_text())
        native_id = _NATIVE_ID
        assert actual["enabledPlugins"][native_id] is True
        assert "pre_tool_use_delegation.sh" not in settings.read_text()
        assert "existing-user-hook" in settings.read_text()
        registry = json.loads((profile / "plugins/installed_plugins.json").read_text())
        native = registry["plugins"][native_id]
        assert len(native) == 1
        loaded = Path(native[0]["installPath"])
        assert (loaded / "hooks/lib/native_delegation_mod.js").is_file()
        native_hooks = json.loads((loaded / "hooks/hooks.json").read_text())
        assert native_hooks.get("hooks", {}) == {}
        assert native_hooks["modules"] == ["./lib/native_delegation_mod.js"]
        developer_entry = registry["plugins"][_DEVELOPER_ID]
        before = {
            str(p): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        repeated = run(*args)
        assert repeated.returncode == 0, repeated.stdout + repeated.stderr
        assert before == {
            str(p): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        assert all(
            not row["changed"] for row in json.loads(repeated.stdout)["observations"]
        )
        actual["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "echo later-user-hook"}],
            }
        )
        settings.write_text(json.dumps(actual))
        disposed = run("plugins", "disable", "claude-hooks", "--json")
        assert disposed.returncode == 0, disposed.stdout + disposed.stderr
        remaining = json.loads(settings.read_text())
        assert remaining["customer_owned"] is True
        assert remaining["env"] == actual["env"]
        assert "later-user-hook" in settings.read_text()
        assert "existing-user-hook" in settings.read_text()
        assert "pre_tool_use_delegation.sh" not in settings.read_text()
        assert "post_tool_use_cost_accounting.sh" not in settings.read_text()
        assert remaining.get("enabledPlugins", {}).get(native_id) is not True
        assert (
            native_id
            not in json.loads((profile / "plugins/installed_plugins.json").read_text())[
                "plugins"
            ]
        )
        assert default.read_bytes() == original_default
        # The developer's own onex plugin stays registered and on.
        assert remaining["enabledPlugins"][_DEVELOPER_ID] is True
        assert (
            json.loads((profile / "plugins/installed_plugins.json").read_text())[
                "plugins"
            ][_DEVELOPER_ID]
            == developer_entry
        )
        evidence.update(
            outcome="passed",
            installed_file_count=len(before),
            unchanged_rerun=True,
            selected_profile_only=True,
            owned_disposal=True,
            native_registration=True,
            vendor_registration="real Claude CLI; auth only is controlled",
        )
    finally:
        installed.artifact.write_text(json.dumps(evidence, indent=2))


@pytest.mark.release_proof
def test_installed_cli_refuses_a_customer_hook_whose_onex_plugin_is_off(
    tmp_path: Path,
) -> None:
    """A customer whose onex plugin is registered but off: Claude Code will not
    run its hook, so setup refuses and changes nothing."""
    installed = _installed(tmp_path)
    profile, run = installed.profile, installed.run
    evidence = installed.evidence
    try:
        _register(installed, _CUSTOMER_ID)
        settings = profile / "settings.json"
        settings.write_text(json.dumps(_CUSTOMER_SETTINGS))
        registry = profile / "plugins/installed_plugins.json"
        kept = {path: path.read_bytes() for path in (settings, registry)}
        refused = run(
            "setup",
            "--workspace",
            str(tmp_path / "workspace"),
            "--component",
            "claude-hooks",
            "--yes",
            "--no-interactive",
            "--json",
        )
        assert refused.returncode != 0, refused.stdout + refused.stderr
        row = _observation(refused.stdout, "claude-hooks")
        assert row["status"] != "success", row
        assert "turn on the onex plugin" in row["fix"], row
        assert {path: path.read_bytes() for path in kept} == kept
        assert not (installed.home / ".omninode/delegation/plugin").exists()
        assert not (installed.home / ".omnibase/.env").exists()
        evidence.update(outcome="passed", refused_disabled_customer=True)
    finally:
        installed.artifact.write_text(json.dumps(evidence, indent=2))


@pytest.mark.release_proof
def test_installed_cli_customer_hook_from_the_bundled_marketplace(
    tmp_path: Path,
) -> None:
    """A customer setup installs the one onex plugin from this wheel's bundled
    marketplace through Claude Code; its cached prompt hook runs with bit 11.
    A repeat changes nothing; disabling claude-hooks turns bit 11 off and keeps
    the person's settings and the onex plugin."""
    installed = _installed(tmp_path)
    home, profile, run = installed.home, installed.profile, installed.run
    evidence = installed.evidence
    try:
        default = home / ".claude/settings.json"
        default.parent.mkdir()
        default.write_text('{"default_profile":"unchanged"}\n')
        original_default = default.read_bytes()
        settings = profile / "settings.json"
        settings.write_text(json.dumps(_CUSTOMER_SETTINGS))
        args = (
            "setup",
            "--workspace",
            str(tmp_path / "workspace"),
            "--component",
            "claude-plugin",
            "--component",
            "claude-hooks",
            "--yes",
            "--no-interactive",
            "--json",
        )
        first = run(*args)
        assert first.returncode == 0, first.stdout + first.stderr
        for step in ("claude-plugin", "claude-hooks"):
            assert _observation(first.stdout, step)["status"] == "success", step
        registry_path = profile / "plugins/installed_plugins.json"
        registry = json.loads(registry_path.read_text())["plugins"]
        assert set(registry) == {_CUSTOMER_ID}, registry
        (entry,) = registry[_CUSTOMER_ID]
        assert entry["scope"] == "user"
        cache = Path(entry["installPath"])
        assert cache.is_relative_to(profile / "plugins/cache"), cache
        prompt = json.loads((cache / "hooks/hooks.json").read_text())["hooks"][
            "UserPromptSubmit"
        ]
        assert any(
            "onex delegation-hook" in hook["command"]
            for group in prompt
            for hook in group["hooks"]
        ), prompt
        assert (cache / "hooks/hooks.json").read_bytes() == (
            installed.location / "hooks/hooks.json"
        ).read_bytes()
        actual = json.loads(settings.read_text())
        assert actual["enabledPlugins"] == {_CUSTOMER_ID: True}
        for key, value in _CUSTOMER_SETTINGS.items():
            assert actual[key] == value, key
        assert _delegation_bit(installed, saved=False)
        assert _delegation_bit(installed, saved=True)
        assert default.read_bytes() == original_default

        def state() -> dict[str, bytes]:
            files = [settings, registry_path, home / ".omnibase/.env"]
            files += sorted(p for p in cache.rglob("*") if p.is_file())
            return {str(p): p.read_bytes() for p in files if p.is_file()}

        before = state()
        repeated = run(*args)
        assert repeated.returncode == 0, repeated.stdout + repeated.stderr
        assert all(
            not row["changed"] for row in json.loads(repeated.stdout)["observations"]
        )
        assert state() == before
        actual["hooks"]["PreToolUse"].append(
            {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": "echo later-user-hook"}],
            }
        )
        settings.write_text(json.dumps(actual))
        kept_registry = registry_path.read_bytes()
        disposed = run("plugins", "disable", "claude-hooks", "--json")
        assert disposed.returncode == 0, disposed.stdout + disposed.stderr
        assert json.loads(settings.read_text()) == actual
        assert registry_path.read_bytes() == kept_registry
        assert (cache / "hooks/hooks.json").is_file()
        assert not _delegation_bit(installed, saved=False)
        assert not _delegation_bit(installed, saved=True)
        assert default.read_bytes() == original_default
        evidence.update(
            outcome="passed",
            customer_registration="real Claude CLI from the bundled marketplace",
            cached_prompt_hook=True,
            unchanged_rerun=True,
            disable_keeps_settings_and_plugin=True,
        )
    finally:
        installed.artifact.write_text(json.dumps(evidence, indent=2))
