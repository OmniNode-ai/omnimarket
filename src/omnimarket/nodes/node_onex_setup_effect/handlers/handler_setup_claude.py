# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Claude components use the vendor marketplace and canonical ONEX hook installer.

Verification reads the installed-plugin registry and manifest directly because
`claude plugin list` initializes config files even when called as a query.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from importlib import metadata
from pathlib import Path
from typing import Literal

from omnimarket.handlers.delegation_hook_switch import (
    delegation_switch_enabled,
    saved_delegation_switch_enabled,
)
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_command import (
    HandlerSetupCommand,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_claude_request import (
    ModelSetupClaudeRequest,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_command_request import (
    ModelSetupCommandRequest,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)
from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_setup_step import (
    SetupStepRefusedError,
)
from omnimarket.nodes.node_onex_setup_effect.setup_file_read import (
    _read,  # not handler_setup_environment: it imports the inference stack
)
from omnimarket.nodes.node_onex_setup_effect.setup_legacy_hooks import (
    ClaudeSettingsError,
    _legacy_command,
    hook_rows,
    keep_installed_hooks,
    observe_legacy_hooks,
    read_claude_settings,
    record_installed_hooks,
    remove_legacy_hook_rows,
    restore_legacy_hook_rows,
)

#: The hook assets could not be read at all (no broken-file evidence); the delegation
#: status keys its healthy-off decision on this exact text, so both import it.
HOOK_ASSETS_UNREADABLE_FIX = (
    "The Claude Code delegation files are missing from this onex installation. "
    "Reinstall onex, then switch delegation on again."
)

#: This onex's packages carry no Claude Code delegation files at all: the
#: omninode-claude it installs declares no customer assets. Reinstalling the
#: same version changes nothing (decision A, 2026-12-02).
DELEGATION_NOT_IN_THIS_VERSION = (
    "Claude Code delegation isn't available in this version of onex yet."
)


#: A failed migration whose rollback could not put everything back.
LEGACY_RESTORE_INCOMPLETE_FIX = (
    "onex could not put back the earlier delegation setup completely. Open "
    "Claude Code and review its plugins, then run onex delegation on again."
)


class LegacyRestoreIncompleteError(RuntimeError):
    """A migration failed and its rollback could not restore every part of the
    earlier setup; each part was still attempted (OMN-23413, follow-up review)."""


class DelegationNotInThisVersionError(ValueError):
    """No package of this onex declares the Claude Code delegation files."""


#: The shell's ONEX_HOOKS_MASK wins over the switch onex saves (the hooks read it first).
SWITCH_OVERRIDE_FIX = (
    "Your shell sets ONEX_HOOKS_MASK without the delegation bit, and it overrides "
    "the switch onex saves, so delegation stays off. Unset ONEX_HOOKS_MASK (or add "
    "POST_SKILL_DELEGATION_ENFORCER to it), then run onex delegation on again."
)


#: The installed onex plugin package is older than this onex: its delegation
#: installer does not know --developer-hooks (omninode-claude 0.28.0 exits 2
#: with "unknown argument: --developer-hooks", operator report 2026-12-06).
PLUGIN_OUT_OF_DATE_FIX = (
    "Your onex plugin is out of date. Run onex update, then turn delegation on again."
)
_UNKNOWN_DEVELOPER_OPTION = "unknown argument: --developer-hooks"
#: The installer's exit code for an argument it does not know.
_USAGE_EXIT = 2


class PluginOutOfDateError(SetupStepRefusedError):
    """The installed onex plugin cannot do what this onex asks of it."""

    def __init__(self) -> None:
        super().__init__(PLUGIN_OUT_OF_DATE_FIX)


def _settings_problem(step: str, error: ClaudeSettingsError) -> ModelSetupObservation:
    return ModelSetupObservation(
        step=step,
        status="action_required",
        fix=f"Claude Code's settings cannot be used: {error}. Fix that, then run onex delegation on again.",
    )


def _not_in_this_version(step: str) -> ModelSetupObservation:
    return ModelSetupObservation(
        step=step, status="action_required", fix=DELEGATION_NOT_IN_THIS_VERSION
    )


# Installer diagnostics may include settings, paths or credentials. Only these
# complete, static sentences are suitable for display to the operator.
_INSTALLER_REFUSALS = (
    "Delegation belongs to another Claude profile; uninstall that profile before changing it.",
)


def _say(key: str) -> str:
    """A customer sentence from ``tui_design.yaml`` under ``messages``."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    return str(getattr(tui_design().messages, key))


_LEGACY_PLUGIN = "onex-delegation@onex-delegation-local"


def _keychain_locked(output: str) -> bool:
    """Claude Code could not save a login: it names the locked keychain (OMN-27475)."""
    return "keychain" in output.lower()


#: Ways Claude Code is signed in without an account file.
_SIGN_IN_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
)
#: Switches that name a cloud sign-in only when they are true: 0 or false
#: leaves Claude Code signed out.
_SIGN_IN_SWITCHES = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
#: The exact line the customer plugin's hooks.json runs (OMN-26620 option A).
#: A line that only mentions the command is not the hook.
_CUSTOMER_HOOK = (
    "out=$(ONEX_CLI_SHOW_ALL_COMMANDS=1 onex delegation-hook 2>/dev/null)"
    " && printf '%s' \"$out\" || true"
)


class HandlerSetupClaude:
    """Observe or reconcile the selected plugin profile and delegation hook rows."""

    @staticmethod
    def rollback_hook_registration(
        manifest_path: Path, preserve_history: bool = False
    ) -> str:
        """Remove exact installer-owned registrations, optionally retaining history."""
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        pause = preserve_history
        backup = manifest.get("settings_backup")
        settings = manifest.get("claude_settings")
        hooks_config = manifest.get("installed_hook_config")
        settings_path = Path(settings) if settings else None
        if settings_path is None:
            raise SystemExit("rollback manifest missing claude_settings")
        if not settings_path.exists():
            if backup and Path(backup).exists():
                settings_path.parent.mkdir(parents=True, exist_ok=True)
                settings_path.write_text(
                    Path(backup).read_text(encoding="utf-8"), encoding="utf-8"
                )
                return f"restored missing {settings} from {backup}"
            return ""
        current = json.loads(settings_path.read_text(encoding="utf-8"))
        hook_cfg = {}
        if hooks_config and Path(hooks_config).exists():
            hook_cfg = json.loads(Path(hooks_config).read_text(encoding="utf-8")).get(
                "hooks", {}
            )
        delegation_commands = {
            hook.get("command")
            for groups in hook_cfg.values()
            for group in groups
            for hook in group.get("hooks", [])
            if hook.get("command")
            and not (pause and "--history-only" in hook["command"])
        }
        hooks = current.get("hooks", {})
        for event in list(hooks):
            filtered_groups = []
            for group in hooks.get(event, []):
                filtered_hooks = [
                    hook
                    for hook in group.get("hooks", [])
                    if hook.get("command") not in delegation_commands
                ]
                if filtered_hooks:
                    filtered_groups.append({**group, "hooks": filtered_hooks})
            if filtered_groups:
                hooks[event] = filtered_groups
            else:
                hooks.pop(event, None)
        if hooks:
            current["hooks"] = hooks
        else:
            current.pop("hooks", None)
        if current:
            settings_path.write_text(json.dumps(current, indent=2) + "\n")
            return f"removed delegation hooks from {settings}"
        settings_path.unlink()
        return f"removed {settings} after clearing installer-managed hooks"

    def __init__(
        self,
        *,
        name: Literal["claude-plugin", "claude-hooks"] = "claude-plugin",
        claude_home: Path | None = None,
        executable: Path | None = None,
        replace: bool = False,
    ) -> None:
        self.name = name
        # --replace: hooks onex has no record of writing are copied aside, then
        # reinstalled; without it they are never overwritten (OMN-23413).
        self._replace = replace
        own = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
        self._claude = claude_home or own
        # Claude Code keys its sign-in by CLAUDE_CONFIG_DIR: naming even the
        # default ~/.claude reads another keychain entry, and a signed-in user
        # read as signed out (OMN-23413, 2026-11-13). So the variable is set only
        # for a folder Claude Code would not use on its own; a user's own value
        # is inherited unchanged.
        self._environment = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        if self._claude.expanduser().resolve() != own.expanduser().resolve():
            self._environment["CLAUDE_CONFIG_DIR"] = str(self._claude)
        selected = shutil.which("claude")
        self._binary = executable or (
            Path(selected) if selected else Path.home() / ".local" / "bin" / "claude"
        )
        self._commands = HandlerSetupCommand()

    def handle(self, request: ModelSetupClaudeRequest) -> ModelSetupObservation:
        adapter = HandlerSetupClaude(
            name=request.component, claude_home=self._claude, executable=self._binary
        )
        if request.operation == "apply":
            applied = adapter.apply(request.plan)
            if applied is not None:
                return applied
        return adapter.observe(request.plan)

    def _claude_code_installed(self) -> bool:
        return self._binary.is_file() and os.access(self._binary, os.X_OK)

    def _not_installed(self) -> ModelSetupObservation:
        return ModelSetupObservation(
            step=self.name,
            status="unavailable",
            evidence={"claude_code": "not_installed"},
            fix=_say("claude_not_installed"),
        )

    def _run(self, argv: tuple[str, ...], *, network: bool = False) -> str:
        installer = self.name == "claude-hooks" and argv[0] == "/bin/bash"
        result = None
        for attempt in range(3 if network else 1):
            result = self._commands.handle(
                ModelSetupCommandRequest(
                    argv=argv,
                    cwd=Path.home(),
                    environment=self._environment,
                    timeout_seconds=180 if network or installer else 10,
                )
            )
            if result.returncode == 0:
                return result.stdout
            if installer:
                lines = result.stderr.splitlines() + result.stdout.splitlines()
                for refusal in _INSTALLER_REFUSALS:
                    if refusal in lines:
                        raise SetupStepRefusedError(refusal)
                if (
                    result.returncode == _USAGE_EXIT
                    and "--developer-hooks" in argv
                    and _UNKNOWN_DEVELOPER_OPTION in result.stderr
                ):
                    raise PluginOutOfDateError
            if network and attempt < 2:
                time.sleep(5)
        raise RuntimeError(
            "The Claude command failed; inspect the selected component before retrying"
        )

    def _registrations(self) -> dict[str, list[dict[str, object]]]:
        raw = _read(self._claude / "plugins" / "installed_plugins.json")
        if raw is None:
            return {}
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or data.get("version") != 2
            or not isinstance(data.get("plugins"), dict)
        ):
            raise ValueError("Unsupported Claude plugin registry")
        selected: dict[str, list[dict[str, object]]] = {}
        for name in ("onex@omninode-tools", "onex@omninode-tools-dev", _LEGACY_PLUGIN):
            entries = data["plugins"].get(name, [])
            if not isinstance(entries, list) or any(
                not isinstance(entry, dict) for entry in entries
            ):
                raise ValueError("Invalid plugin entries")
            selected[name] = [
                entry for entry in entries if entry.get("scope") == "user"
            ]
        return selected

    def developer_registered(self) -> bool:
        """Whether the developer ONEX plugin profile is registered for the user.

        A command with no workspace (onex delegation) cannot tell a developer from
        a customer by folder, so it keeps the profile already there rather than
        adding the customer one beside it (OMN-23413, 2026-11-13).
        """
        return bool(self._registrations().get("onex@omninode-tools-dev"))

    def skill_state(self, developer: bool, *, read_only: bool = False) -> str:
        """Read the effective user plugin from Claude Code, including manual edits.

        ``read_only`` reads the files Claude Code keeps instead of running it:
        every run of ``claude`` writes to the user's home (OMN-26620 AC58).
        """
        wanted = "onex@omninode-tools-dev" if developer else "onex@omninode-tools"
        if read_only:
            return self._recorded_plugin_state(wanted)
        return self._plugin_state(wanted)

    def _settings(self) -> dict[str, object]:
        raw = _read(self._claude / "settings.json")
        data = json.loads(raw) if raw is not None else {}
        if not isinstance(data, dict):
            raise ValueError("Unreadable Claude Code settings")
        return data

    def _recorded_plugin_state(self, wanted: str) -> str:
        """A registered plugin is on only when the user settings say so."""
        if not self._registrations().get(wanted):
            return "not_installed"
        enabled = self._settings().get("enabledPlugins", {})
        if not isinstance(enabled, dict) or not isinstance(
            enabled.get(wanted, False), bool
        ):
            raise ValueError("Unreadable user plugin state")
        return "enabled" if enabled.get(wanted, False) else "disabled"

    def _recorded_sign_in(self) -> bool:
        """Whether Claude Code has an account or key on record; no value is kept."""
        if any(os.environ.get(name) for name in _SIGN_IN_VARIABLES):
            return True
        if any(
            os.environ.get(name, "").strip().lower() in _TRUE_WORDS
            for name in _SIGN_IN_SWITCHES
        ):
            return True
        inside = "CLAUDE_CONFIG_DIR" in os.environ or (
            "CLAUDE_CONFIG_DIR" in self._environment
        )
        account = (self._claude if inside else Path.home()) / ".claude.json"
        for path, keys in (
            (account, ("oauthAccount", "primaryApiKey")),
            (self._claude / ".credentials.json", ("claudeAiOauth",)),
        ):
            raw = _read(path)
            data = json.loads(raw) if raw is not None else {}
            if isinstance(data, dict) and any(data.get(key) for key in keys):
                return True
        return bool(self._settings().get("apiKeyHelper"))

    def _plugin_state(self, wanted: str) -> str:
        rows = json.loads(self._run((str(self._binary), "plugin", "list", "--json")))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Unreadable Claude Code plugin list")
        flags = [
            row.get("enabled")
            for row in rows
            if row.get("id") == wanted and row.get("scope") == "user"
        ]
        if not flags:
            return "not_installed"
        if len(flags) != 1 or not isinstance(flags[0], bool):
            raise ValueError("Unreadable user plugin state")
        return "enabled" if flags[0] else "disabled"

    def customer_version_differs(self) -> bool:
        """Whether the installed customer plugin is not the one this build ships.

        False when either version cannot be read: nothing is then known to differ.
        """
        versions = self._customer_versions()
        return versions is not None and versions[0] != versions[1]

    def customer_version_current(self) -> bool:
        """Whether the installed customer plugin is, readably, the version this
        build ships. False when either version cannot be read."""
        versions = self._customer_versions()
        return versions is not None and versions[0] == versions[1]

    def _customer_versions(self) -> tuple[object, object] | None:
        """The installed and shipped customer plugin versions, or None when
        either cannot be read."""
        try:
            rows = self._registrations().get("onex@omninode-tools", [])
            location = rows[0].get("installPath") if len(rows) == 1 else None
            if not isinstance(location, str):
                return None
            shipped = _json_object(
                self._shipped_customer_plugin() / ".claude-plugin/plugin.json"
            )
            installed = _json_object(Path(location) / ".claude-plugin/plugin.json")
        except (
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            ImportError,
        ):
            return None
        versions = (installed.get("version"), shipped.get("version"))
        return versions if all(versions) else None

    @classmethod
    def _shipped_customer_plugin(cls) -> Path:
        """The onex plugin folder this onex's packaged marketplace lists."""
        marketplace = cls._customer_marketplace()
        listed = _json_object(marketplace / ".claude-plugin/marketplace.json")
        plugins = listed.get("plugins")
        (source,) = (
            str(entry["source"])
            for entry in (plugins if isinstance(plugins, list) else [])
            if entry.get("name") == "onex"
        )
        return marketplace / source

    @classmethod
    def _ships_customer_hook(cls) -> bool:
        """This onex's onex plugin carries the delegation hook, so its customer
        installer registers nothing in Claude Code (OMN-26620 AC98). An older
        bundle's installer registers the hooks itself and is verified as before;
        so is a bundle that cannot be read, which then reports why."""
        try:
            return _customer_prompt_hook(cls._shipped_customer_plugin())
        except Exception:
            return False

    def outdated_delegation(self) -> bool:
        """Delegation is on, but through an older setup that ``on`` would repair.

        Reads Claude Code's files only. A developer registration is never touched.
        """
        try:
            installed = self._registrations()
            if installed.get("onex@omninode-tools-dev"):
                return False
            enabled = self._settings().get("enabledPlugins", {})
            if not isinstance(enabled, dict) or not any(
                installed.get(name) and enabled.get(name) is True
                for name in ("onex@omninode-tools", _LEGACY_PLUGIN)
            ):
                return False
        except (OSError, ValueError):
            return False
        return bool(installed.get(_LEGACY_PLUGIN)) or self.customer_version_differs()

    def remove_legacy_delegation(
        self, verify: Callable[[], None] | None = None
    ) -> bool:
        """Migrate this Claude profile once; its delegation store remains in place.

        ``verify`` rechecks the replacement while the earlier setup can still be
        restored: when it raises, the migration is rolled back (OMN-23413)."""
        # Validate the settings before asking Claude to retire a working hook;
        # a failed migration puts back what they held (fourth review).
        earlier = read_claude_settings(self._claude)
        if not self._registrations().get(_LEGACY_PLUGIN):
            changed = remove_legacy_hook_rows(self._claude)
            if changed and verify is not None:
                try:
                    verify()
                except Exception as error:
                    try:
                        restore_legacy_hook_rows(self._claude, earlier)
                    except Exception as problem:
                        raise LegacyRestoreIncompleteError(
                            f"rows: {type(problem).__name__}: {problem}"
                        ) from error
                    raise
            return changed
        # Only the plugins a migration touches: the earlier one (below) and the
        # onex plugin replacing it. A plugin the person switches off meanwhile
        # stays off (fifth review).
        switches = earlier.get("enabledPlugins")
        enabled = [
            plugin
            for plugin in ("onex@omninode-tools",)
            if isinstance(switches, dict) and switches.get(plugin) is True
        ]
        before = self._plugin_state(_LEGACY_PLUGIN)
        if before == "not_installed":
            raise ValueError("The legacy plugin list disagrees with the user registry")
        command = (str(self._binary), "plugin")
        target = (_LEGACY_PLUGIN, "--scope", "user")
        try:
            self._run((*command, "uninstall", *target, "--keep-data"))
            if self._registrations().get(_LEGACY_PLUGIN):
                raise ValueError("The legacy delegation plugin is still registered")
            # Uninstall can rewrite settings. Filter the current document atomically.
            remove_legacy_hook_rows(self._claude)
            if verify is not None:
                verify()
        except Exception as error:
            # Each part is put back on its own: one that cannot be restored
            # never stops the others, and an incomplete rollback says so
            # (follow-up review).
            incomplete: list[str] = []

            def restore(part: str, action: Callable[[], object]) -> None:
                try:
                    action()
                except Exception as problem:
                    incomplete.append(f"{part}: {type(problem).__name__}: {problem}")

            def earlier_plugin() -> None:
                if not self._registrations().get(_LEGACY_PLUGIN):
                    self._run((*command, "install", *target), network=True)
                if self._plugin_state(_LEGACY_PLUGIN) != before:
                    verb = "enable" if before == "enabled" else "disable"
                    self._run((*command, verb, *target))

            def onex_plugin() -> None:
                # The onex plugin, on before and off now, is turned on again by
                # Claude Code; the person's other settings are left as they are.
                switches = read_claude_settings(self._claude).get("enabledPlugins")
                now = switches if isinstance(switches, dict) else {}
                registered = self._registrations()
                for plugin in enabled:
                    if now.get(plugin) is not True and registered.get(plugin):
                        self._run((*command, "enable", plugin, "--scope", "user"))

            restore("rows", lambda: restore_legacy_hook_rows(self._claude, earlier))
            restore("earlier plugin", earlier_plugin)
            restore("onex plugin", onex_plugin)
            if incomplete:
                raise LegacyRestoreIncompleteError("; ".join(incomplete)) from error
            raise
        return True

    def undo_customer_install(self) -> None:
        if self._registrations().get("onex@omninode-tools"):
            self._run(
                (
                    str(self._binary),
                    "plugin",
                    "uninstall",
                    "onex@omninode-tools",
                    "--scope",
                    "user",
                    "--keep-data",
                )
            )

    def customer_registration(self) -> dict[str, object]:
        (entry,) = self._registrations()["onex@omninode-tools"]
        return entry

    def restore_customer_registration(self, previous: dict[str, object]) -> None:
        """Claude retains versioned caches but has no downgrade command."""
        if self.customer_registration() == previous:
            return
        location = previous.get("installPath")
        if (
            not isinstance(location, str)
            or not (Path(location) / ".claude-plugin/plugin.json").is_file()
        ):
            raise ValueError("The previous customer plugin is no longer cached")
        from omnimarket.nodes.node_onex_setup_effect.setup_shell_profiles import _atomic

        path = self._claude / "plugins/installed_plugins.json"
        raw = _read(path)
        if raw is None:
            raise ValueError("Missing Claude plugin registry")
        registry = json.loads(raw)
        entries = registry["plugins"]["onex@omninode-tools"]
        (index,) = (i for i, row in enumerate(entries) if row.get("scope") == "user")
        entries[index] = previous
        # Keep every other plugin and scope from the latest registry.
        _atomic(
            path,
            (json.dumps(registry, indent=2) + "\n").encode(),
            stat.S_IMODE(path.stat().st_mode),
        )
        cache = self._claude / "plugins/cache/omninode-tools/onex"
        if Path(location).resolve().parent == cache.resolve():
            (Path(location) / ".orphaned_at").unlink(missing_ok=True)

    def update_customer_plugin(self) -> None:
        """Refresh from this onex installation's packaged local marketplace."""
        marketplace = self._customer_marketplace()
        self._run(
            (str(self._binary), "plugin", "marketplace", "add", str(marketplace)),
            network=True,
        )
        self._run(
            (
                str(self._binary),
                "plugin",
                "update",
                "onex@omninode-tools",
                "--scope",
                "user",
            ),
            network=True,
        )

    def enable_customer_plugin(self) -> None:
        self._change_customer_plugin(True)

    def disable_customer_plugin(self) -> None:
        self._change_customer_plugin(False)

    def _change_customer_plugin(self, enabled: bool) -> None:
        if self.developer_registered():
            raise ValueError("The developer plugin is managed separately")
        verb = "enable" if enabled else "disable"
        plugin = "onex@omninode-tools"
        response = self._commands.handle(
            ModelSetupCommandRequest(
                argv=(
                    str(self._binary),
                    "plugin",
                    verb,
                    plugin,
                    "--scope",
                    "user",
                    "--json",
                ),
                cwd=Path.home(),
                environment=self._environment,
                timeout_seconds=10,
            )
        )
        receipt = json.loads(response.stdout)
        if (
            not isinstance(receipt, dict)
            or receipt.get("command") != verb
            or receipt.get("scope") != "user"
        ):
            raise ValueError("Unexpected Claude Code plugin receipt")
        if response.returncode == 0:
            accepted = (
                receipt.get("outcome") == "ok" and receipt.get("pluginId") == plugin
            )
        else:
            # Installing may already enable the plugin. Claude returns exit 1 and
            # a typed receipt for this no-op. Verify its effective state below.
            accepted = (
                response.returncode == 1
                and receipt.get("outcome") == "failed"
                and receipt.get("plugin") == plugin
                and receipt.get("failureCode") == "already_in_goal_state"
                and receipt.get("alreadyInGoalState") is True
            )
        if not accepted:
            raise ValueError("Claude Code refused the plugin change")
        if self.skill_state(False) != ("enabled" if enabled else "disabled"):
            raise ValueError("Claude Code did not apply the plugin change")

    def set_enabled(self, enabled: bool) -> None:
        """Toggle the single registered ONEX user profile through Claude's owner.

        The legacy delegation plugin is never a profile: it is never enabled and
        never blocks the customer plugin (``remove_legacy_delegation`` retires
        it). Switching off still pauses it, so off means off.
        """
        installed = self._registrations()
        legacy = bool(installed.pop(_LEGACY_PLUGIN, []))
        names = [name for name, rows in installed.items() if rows]
        if len(names) > 1 or any(len(rows) > 1 for rows in installed.values()):
            raise ValueError(
                "Resolve conflicting Claude plugin registrations before changing their state"
            )
        if not names and enabled:
            raise ValueError(
                "Run onex setup to install the selected Claude plugin first"
            )
        for name in (*names, *((_LEGACY_PLUGIN,) if legacy and not enabled else ())):
            self._run(
                (
                    str(self._binary),
                    "plugin",
                    "enable" if enabled else "disable",
                    name,
                    "--scope",
                    "user",
                )
            )

    def observe(
        self,
        plan: ModelSetupPlan,
        *,
        delegation: bool = False,
        read_only: bool = False,
    ) -> ModelSetupObservation:
        try:
            if self.name == "claude-hooks":
                try:
                    # With this onex's bundle a customer's hook is the onex
                    # plugin's; the native delegation plugin is a developer
                    # setup's (AC103), and an older bundle registers its own.
                    legacy = (
                        self._observe_customer_hook(plan)
                        if not plan.developer and self._ships_customer_hook()
                        else observe_legacy_hooks(
                            self._legacy_installer(), self._claude
                        )
                    )
                except ClaudeSettingsError as error:
                    return _settings_problem(self.name, error)
                except DelegationNotInThisVersionError:
                    return _not_in_this_version(self.name)
                except (
                    OSError,
                    ValueError,
                    RuntimeError,
                    ImportError,
                    AttributeError,
                    TypeError,
                ):
                    return ModelSetupObservation(
                        step=self.name,
                        status="action_required",
                        fix=HOOK_ASSETS_UNREADABLE_FIX,
                    )
                if legacy.status != "success":
                    return legacy
                # Each hook's installed state reaches status and the TUI (OMN-23413).
                hooks = {
                    key: legacy.evidence[key]
                    for key in ("prompt_hook",)
                    if key in legacy.evidence
                }
                if not delegation_switch_enabled():
                    # A shell's ONEX_HOOKS_MASK decided this, not the saved switch.
                    if "ONEX_HOOKS_MASK" in os.environ:
                        return ModelSetupObservation(
                            step=self.name,
                            status="action_required",
                            evidence={"switch_override": "ONEX_HOOKS_MASK", **hooks},
                            fix=SWITCH_OVERRIDE_FIX,
                        )
                    return ModelSetupObservation(
                        step=self.name,
                        status="unavailable",
                        evidence=hooks,
                        fix="Enable POST_SKILL_DELEGATION_ENFORCER with onex hooks enable POST_SKILL_DELEGATION_ENFORCER and remove any conflicting ONEX_HOOKS_MASK override.",
                    )
                return ModelSetupObservation(
                    step=self.name,
                    status="success",
                    evidence={
                        "switch": "POST_SKILL_DELEGATION_ENFORCER",
                        "restart_sessions": "required after registration changes",
                        **hooks,
                    },
                )
            if not self._claude_code_installed():
                return self._not_installed()
            # OMN-23413: signing in is the user's step, so it is reported before
            # the plugin that setup adds itself; the /delegation tab then says
            # "not signed in" before a Save rather than after it.
            if read_only:
                signed_in = self._recorded_sign_in()
            else:
                auth = self._commands.handle(
                    ModelSetupCommandRequest(
                        argv=(str(self._binary), "auth", "status", "--json"),
                        timeout_seconds=10,
                        environment=self._environment,
                    )
                )
                if _keychain_locked(f"{auth.stdout}\n{auth.stderr}"):
                    return self._sign_in_observation("keychain_locked")
                status = json.loads(auth.stdout)
                signed_in = isinstance(status, dict) and status.get("loggedIn") is True
            if not signed_in:
                # A sign-in that was recorded and no longer holds is redone;
                # none recorded is a first sign-in (OMN-27475).
                return self._sign_in_observation(
                    "sign_in_needed" if self._recorded_sign_in() else "signed_out"
                )
            found = self._registered_plugin(plan, delegation=delegation)
            if isinstance(found, ModelSetupObservation):
                return found
            wanted, location, manifest = found
            evidence = {
                "plugin": wanted,
                "version": str(manifest.get("version", "unknown")),
            }
            if delegation and not plan.developer:
                evidence["customer_hook"] = (
                    "installed" if _customer_prompt_hook(location) else "missing"
                )
            return ModelSetupObservation(
                step=self.name, status="success", evidence=evidence
            )
        except (OSError, ValueError, RuntimeError):
            return ModelSetupObservation(
                step=self.name,
                status="failure",
                fix=_say("claude_plugins_unreadable"),
            )

    def _sign_in_observation(self, state: str) -> ModelSetupObservation:
        return ModelSetupObservation(
            step=self.name,
            status="action_required",
            evidence={"claude_code": state},
            fix=_say(
                {
                    "signed_out": "claude_signed_out",
                    "sign_in_needed": "claude_sign_in_needed",
                    "keychain_locked": "claude_keychain_locked",
                }[state]
            ),
        )

    def _known_developer_marketplace(self) -> bool:
        """Claude Code already knows the developer marketplace, at a folder that exists."""
        raw = _read(self._claude / "plugins" / "known_marketplaces.json")
        try:
            known = json.loads(raw) if raw is not None else {}
        except ValueError:
            return False
        entry = known.get("omninode-tools-dev") if isinstance(known, dict) else None
        location = entry.get("installLocation") if isinstance(entry, dict) else None
        return (
            isinstance(location, str)
            and Path(location).is_absolute()
            and Path(location).is_dir()
        )

    @staticmethod
    def _developer_marketplace(workspace: Path) -> Path:
        root = workspace / "omniclaude" / "plugins"
        if not root.is_dir():
            raise ValueError(
                "Prepare the developer workspace before installing its plugin profile"
            )
        found: list[Path] = []
        for directory in root.iterdir():
            if not directory.is_dir() or not directory.resolve().is_relative_to(
                root.resolve()
            ):
                continue
            try:
                raw = _read(directory / ".claude-plugin" / "marketplace.json")
                manifest = json.loads(raw) if raw is not None else {}
            except (OSError, ValueError):
                continue
            if (
                isinstance(manifest, dict)
                and manifest.get("name") == "omninode-tools-dev"
            ):
                found.append(directory)
        if len(found) != 1:
            raise ValueError(
                "The developer marketplace manifest is missing or ambiguous. Review the owning plugin checkout."
            )
        return found[0]

    @staticmethod
    def _customer_assets() -> dict[str, str]:
        entries = tuple(
            metadata.entry_points(group="onex.claude", name="customer_assets")
        )
        if not entries:
            raise DelegationNotInThisVersionError(DELEGATION_NOT_IN_THIS_VERSION)
        if len(entries) != 1:
            raise ValueError(HOOK_ASSETS_UNREADABLE_FIX)
        assets = entries[0].load()()
        if not isinstance(assets, dict):
            raise ValueError("The customer asset resolver returned no asset mapping")
        return {
            str(key): value for key, value in assets.items() if isinstance(value, str)
        }

    @classmethod
    def _customer_marketplace(cls) -> Path:
        assets = cls._customer_assets()
        location = assets.get("marketplace") if isinstance(assets, dict) else None
        if not isinstance(location, str) or not Path(location).is_absolute():
            raise ValueError(
                "The installed customer asset resolver returned no local marketplace"
            )
        marketplace = Path(location)
        if not marketplace.is_dir():
            raise ValueError("The installed customer marketplace directory is missing")
        return marketplace

    @classmethod
    def _legacy_installer(cls) -> Path:
        value = cls._customer_assets().get("installer")
        if value is None or not Path(value).is_absolute() or not Path(value).is_file():
            raise ValueError(HOOK_ASSETS_UNREADABLE_FIX)
        return Path(value)

    def _registered_plugin(
        self, plan: ModelSetupPlan, *, delegation: bool = False
    ) -> ModelSetupObservation | tuple[str, Path, dict[str, object]]:
        """The selected onex plugin's registration and manifest, or why Claude
        Code holds none it can load. Unreadable data raises ValueError."""
        installed = self._registrations()
        customer, developer = (
            installed.get("onex@omninode-tools", []),
            installed.get("onex@omninode-tools-dev", []),
        )
        if customer and developer and not (delegation and plan.developer):
            return ModelSetupObservation(
                step=self.name,
                status="action_required",
                fix=_say("claude_plugins_both"),
            )
        wanted = "onex@omninode-tools-dev" if plan.developer else "onex@omninode-tools"
        rows = installed.get(wanted, [])
        if len(rows) > 1:
            return ModelSetupObservation(
                step=self.name,
                status="action_required",
                fix=_say("claude_plugin_twice"),
            )
        if not rows:
            return ModelSetupObservation(
                step=self.name,
                status="unavailable",
                fix=f"Install the selected plugin profile: {wanted}.",
            )
        location = rows[0].get("installPath")
        if not isinstance(location, str) or not Path(location).is_absolute():
            raise ValueError("Invalid plugin installation path")
        raw = _read(Path(location) / ".claude-plugin" / "plugin.json")
        manifest = json.loads(raw) if raw is not None else {}
        if (
            not isinstance(manifest, dict)
            or manifest.get("name") != "onex"
            or (
                rows[0].get("version") is not None
                and rows[0].get("version") != manifest.get("version")
            )
        ):
            return ModelSetupObservation(
                step=self.name,
                status="unavailable",
                fix=_say("claude_plugin_stale"),
            )
        return wanted, Path(location), manifest

    def observe_customer_hook(self, plan: ModelSetupPlan) -> ModelSetupObservation:
        """The claude-hooks component's check of a customer's onex plugin: one
        registration, its cached prompt hook, on in Claude Code, and no earlier
        delegation setup beside it. It reads Claude Code's files only; signing
        in is not its question (OMN-23413, CLI review)."""
        return self._observe_customer_hook(plan)

    def _observe_customer_hook(self, plan: ModelSetupPlan) -> ModelSetupObservation:
        """The prompt hook a customer's Claude Code loads: the one in the shipped
        onex plugin's cache (OMN-26620 AC98; the customer installer registers
        nothing in Claude Code). The switch (bit 11) is read by the caller.

        The onex plugin is checked in full before an earlier setup is named, so
        a repair never removes a working old setup for one that cannot run."""
        evidence = {"prompt_hook": "missing"}

        def result(
            status: Literal["success", "unavailable", "action_required"], fix: str
        ) -> ModelSetupObservation:
            return ModelSetupObservation(
                step=self.name, status=status, evidence=evidence, fix=fix
            )

        found = self._registered_plugin(plan)
        if isinstance(found, ModelSetupObservation):
            return found.model_copy(update={"evidence": evidence})
        _, location, manifest = found
        if not _customer_prompt_hook(location):
            if self.customer_version_differs():
                evidence["installed"] = "older"
                return result(
                    "unavailable",
                    "Run onex delegation on to update the older onex plugin in Claude Code.",
                )
            # The cache Claude loads was changed; setup never rewrites it.
            return result(
                "action_required",
                "The onex plugin in Claude Code does not carry the delegation hook. Reinstall it with /plugin in Claude Code, then run onex delegation on again.",
            )
        settings = read_claude_settings(self._claude)
        enabled = settings.get("enabledPlugins", {})
        if (
            not isinstance(enabled, dict)
            or enabled.get("onex@omninode-tools") is not True
        ):
            return result(
                "unavailable",
                "Run onex delegation on to turn on the onex plugin in Claude Code.",
            )
        # The rows remove_legacy_hook_rows removes, by the same exact test: a
        # person's own command that names a file there is never one of them.
        root = Path.home() / ".omninode" / "delegation"
        if self._registrations().get(_LEGACY_PLUGIN) or any(
            hook.get("type") == "command"
            and _legacy_command(event, hook.get("command"), root)
            for event, groups in hook_rows(settings).items()
            for group in groups
            for hook in group.get("hooks") or []
        ):
            # An earlier installer's plugin or rows would run delegation twice.
            evidence["earlier_setup"] = "present"
            return result(
                "unavailable",
                "Run onex delegation on to remove the earlier delegation setup.",
            )
        evidence.update(
            prompt_hook="installed",
            plugin_id="onex@omninode-tools",
            version=str(manifest.get("version", "unknown")),
            install_path=str(location),
        )
        return result("success", "")

    def remove_delegation_hooks(
        self, *, preserve_history: bool = False, developer_hooks: bool = False
    ) -> None:
        """Remove owned delegation; OFF retains pending context, uninstall does not."""
        root = Path.home() / ".omninode" / "delegation"
        config = root / "hooks-delegation.json"
        settings = self._claude / "settings.json"
        if not config.is_file():
            registered = any(
                hook.get("type") == "command"
                and _legacy_command(event, hook.get("command"), root)
                for event, groups in hook_rows(
                    read_claude_settings(self._claude)
                ).items()
                for group in groups
                for hook in group.get("hooks") or []
            )
            if registered or (root / "plugin").exists():
                raise ValueError("Installed delegation ownership config is missing")
            return
        manifest = json.loads(
            (root / "rollback-manifest.json").read_text(encoding="utf-8")
        )
        if (
            not _same_path(manifest.get("claude_settings"), settings)
            or not _same_path(manifest.get("installed_hook_config"), config)
            or not settings.is_file()
        ):
            raise ValueError(
                "Delegation belongs to a different or changed Claude profile"
            )
        installer = self._legacy_installer()
        # Removal asks only whether the install changed; a bundle that lacks a
        # hook does not stop removing what it installed (review 2026-11-15).
        state = observe_legacy_hooks(installer, self._claude, require_both=False)
        if state.status == "action_required":
            raise ValueError(
                "Installed delegation files or settings changed; preserve them before removal"
            )
        if preserve_history and state.evidence.get("installed") == "older":
            # A recorded, unchanged old bundle may have no context hook yet.
            # Upgrade through its owner before removing delegation registrations.
            self._run(
                (
                    "/bin/bash",
                    str(installer),
                    "--apply",
                    *(("--developer-hooks",) if developer_hooks else ()),
                    "--skip-pip",
                    "--python",
                    sys.executable,
                )
            )
            if observe_legacy_hooks(installer, self._claude).status != "success":
                raise ValueError("Delegation hook upgrade could not be verified")
        self._run(
            (
                "/bin/bash",
                str(installer),
                "--pause" if preserve_history else "--uninstall",
                *(("--developer-hooks",) if developer_hooks else ()),
                "--python",
                sys.executable,
            )
        )
        if preserve_history:
            record_installed_hooks(self._claude)

    def remove_hooks(self) -> None:
        """Dispose through the delegation hooks' owner, preserving edited user state.

        A customer's hook is the onex plugin's, which stays the person's: turning
        claude-hooks off turns the delegation bit off (OMN-23413 review)."""
        installed = self._registrations()
        customer = installed.get("onex@omninode-tools", [])
        if (customer and installed.get("onex@omninode-tools-dev")) or len(customer) > 1:
            raise ValueError("More than one onex plugin is registered in Claude Code")
        if installed.get("onex@omninode-tools-dev"):
            self.remove_delegation_hooks(developer_hooks=True)
            return
        location = customer[0].get("installPath") if customer else None
        if not isinstance(location, str) or not _customer_prompt_hook(Path(location)):
            # No onex plugin, or one without the hook: what an earlier
            # installer registered is removed by its owner; the switch stays.
            self.remove_delegation_hooks()
            return
        if "ONEX_HOOKS_MASK" in os.environ and delegation_switch_enabled():
            raise ValueError("The shell's ONEX_HOOKS_MASK keeps delegation on")
        if (Path.home() / ".omninode/delegation/hooks-delegation.json").is_file():
            self.remove_delegation_hooks()  # an earlier installer's, by its owner
        if saved_delegation_switch_enabled():
            self._run(
                (*onex_argv(), "hooks", "disable", "POST_SKILL_DELEGATION_ENFORCER")
            )
        if saved_delegation_switch_enabled():
            raise ValueError("The delegation switch did not turn off")

    def _delegation_bit_on(self) -> ModelSetupObservation | None:
        """Turn the delegation bit on and read it back, saved and effective; None
        once it is on. The shell's mask can show it on while the saved switch is
        off (OMN-23413, third review)."""
        if not saved_delegation_switch_enabled():
            with suppress(RuntimeError, OSError):
                self._run(
                    (*onex_argv(), "hooks", "enable", "POST_SKILL_DELEGATION_ENFORCER")
                )
        if saved_delegation_switch_enabled() and delegation_switch_enabled():
            return None
        return ModelSetupObservation(
            step=self.name,
            status="action_required",
            fix="The delegation switch could not be saved. Check that your onex settings are writable and try again.",
        )

    def apply(self, plan: ModelSetupPlan) -> ModelSetupObservation | None:
        if self.name == "claude-hooks":
            customer = not plan.developer and self._ships_customer_hook()
            try:
                installer = self._legacy_installer()
                legacy = (
                    self._observe_customer_hook(plan)
                    if customer
                    else observe_legacy_hooks(installer, self._claude)
                )
            except ClaudeSettingsError as error:
                return _settings_problem(self.name, error)
            except DelegationNotInThisVersionError:
                return _not_in_this_version(self.name)
            except (
                OSError,
                ValueError,
                RuntimeError,
                ImportError,
                AttributeError,
                TypeError,
            ):
                return ModelSetupObservation(
                    step=self.name,
                    status="action_required",
                    fix=HOOK_ASSETS_UNREADABLE_FIX,
                )
            if "ONEX_HOOKS_MASK" in os.environ and not delegation_switch_enabled():
                # The shell's mask decides what Claude runs: nothing is changed
                # for a bit onex cannot turn on (OMN-23413 review).
                return ModelSetupObservation(
                    step=self.name,
                    status="action_required",
                    evidence={"switch_override": "ONEX_HOOKS_MASK"},
                    fix=SWITCH_OVERRIDE_FIX,
                )
            if legacy.evidence.get("bundle_missing"):
                return legacy  # AC38: reinstalling this bundle can never reach "on"
            if legacy.status == "action_required":
                # --replace keeps a copy of the native bundle only; the cache of
                # a customer's onex plugin is Claude Code's and never rewritten.
                if not self._replace or customer:
                    return legacy
                keep_installed_hooks(self._claude)
            if customer and legacy.status != "success":
                # As onex delegation on: only an earlier setup is setup's to
                # remove (the customer installer registers nothing in Claude
                # Code), and only once the onex plugin's hook is known good;
                # the rest is the onex plugin's.
                if not legacy.evidence.get("earlier_setup"):
                    return legacy
                # The bit is on, read back, before the earlier setup goes.
                was_on = saved_delegation_switch_enabled()
                refused = self._delegation_bit_on()
                if refused is not None:
                    return refused
                checked: list[ModelSetupObservation] = []

                def replacement_ready() -> None:
                    checked.append(self._observe_customer_hook(plan))
                    if checked[-1].status != "success":
                        raise ValueError("The onex plugin's hook failed its recheck")

                try:
                    # Rechecks the replacement, and restores the earlier setup
                    # itself, before it returns (third review).
                    self.remove_legacy_delegation(verify=replacement_ready)
                    legacy = (
                        checked[-1] if checked else self._observe_customer_hook(plan)
                    )
                except ClaudeSettingsError as error:
                    legacy = _settings_problem(self.name, error)
                except LegacyRestoreIncompleteError:
                    # Not the recheck's answer: part of the earlier setup is
                    # gone, which the person has to see (follow-up review).
                    legacy = ModelSetupObservation(
                        step=self.name,
                        status="action_required",
                        evidence={"restored": "incomplete"},
                        fix=LEGACY_RESTORE_INCOMPLETE_FIX,
                    )
                except (OSError, ValueError, RuntimeError, TypeError):
                    # A failed recheck reports what the replacement lacks; the
                    # earlier setup was restored before this returned.
                    legacy = (
                        checked[-1]
                        if checked and checked[-1].status != "success"
                        else ModelSetupObservation(
                            step=self.name,
                            status="action_required",
                            fix="onex could not remove the old delegation setup. Open Claude Code and review its plugins, then try again.",
                        )
                    )
                if legacy.status != "success":
                    if not was_on:
                        with suppress(RuntimeError, OSError):
                            self._run(
                                (
                                    *onex_argv(),
                                    "hooks",
                                    "disable",
                                    "POST_SKILL_DELEGATION_ENFORCER",
                                )
                            )
                    return legacy
            if legacy.status != "success":
                self._run(
                    (
                        "/bin/bash",
                        str(installer),
                        "--apply",
                        *(("--developer-hooks",) if plan.developer else ()),
                        "--skip-pip",
                        "--python",
                        sys.executable,
                    )
                )
                legacy = observe_legacy_hooks(installer, self._claude)
                if legacy.status != "success":
                    return legacy
            if not customer:  # what the installer wrote, for a later upgrade
                record_installed_hooks(self._claude)
            refused = self._delegation_bit_on()
            if refused is not None:
                return refused
            observed = self.observe(plan)
            return None if observed.status == "success" else observed
        # Resolve the selected installed assets before any vendor command. This
        # optional plugin package is never imported during non-Claude setup.
        if plan.developer:
            if (
                not (plan.workspace / "omniclaude" / "plugins").is_dir()
                and self._known_developer_marketplace()
            ):
                # onex delegation on plans with home as the workspace. A developer
                # registration whose install folder is gone is reinstalled from the
                # marketplace Claude Code already knows: `plugin install` restores the
                # folder, `plugin update` does not (Claude Code 2.1.326, 2026-11-17).
                if not self._claude_code_installed():
                    return self._not_installed()
                self._run(
                    (str(self._binary), "plugin", "install", "onex@omninode-tools-dev"),
                    network=True,
                )
                return None
            marketplace = self._developer_marketplace(plan.workspace)
        else:
            try:
                marketplace = self._customer_marketplace()
            except DelegationNotInThisVersionError:
                return _not_in_this_version(self.name)
            except Exception:
                return ModelSetupObservation(
                    step=self.name,
                    status="action_required",
                    fix=HOOK_ASSETS_UNREADABLE_FIX,
                )
        if not self._claude_code_installed():
            # OMN-23413, operator 2026-11-13: Claude Code is the user's own
            # install; setup detects and says so, and never downloads it.
            return self._not_installed()
        if plan.developer:
            self._run(
                (str(self._binary), "plugin", "marketplace", "add", str(marketplace)),
                network=True,
            )
            wanted = "onex@omninode-tools-dev"
        else:
            self._run(
                (
                    str(self._binary),
                    "plugin",
                    "marketplace",
                    "add",
                    str(marketplace),
                ),
                network=True,
            )
            wanted = "onex@omninode-tools"
        self._run((str(self._binary), "plugin", "install", wanted), network=True)
        return None


def _json_object(path: Path) -> dict[str, object]:
    raw = _read(path)
    data = json.loads(raw) if raw is not None else None
    if not isinstance(data, dict):
        raise ValueError("Unreadable plugin manifest")
    return data


def _customer_prompt_hook(plugin: Path) -> bool:
    """Check the cache Claude will load runs the prompt hook of the installed onex."""
    try:
        raw = _read(plugin / "hooks/hooks.json")
        manifest = json.loads(raw) if raw else None
        if not isinstance(manifest, dict):
            return False
        return any(
            hook.get("type") == "command" and hook.get("command") == _CUSTOMER_HOOK
            for group in hook_rows(manifest).get("UserPromptSubmit", [])
            for hook in group.get("hooks") or []
        )
    except (OSError, ValueError):
        return False


def _same_path(recorded: object, actual: Path) -> bool:
    """The installer records paths as the shell spelled them ("dir//settings.json")."""
    return isinstance(recorded, str) and Path(recorded).resolve() == actual.resolve()
