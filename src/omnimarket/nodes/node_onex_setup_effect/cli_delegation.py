# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex delegation`: Claude Code delegation, global (OMN-23413).

The customer plugin carries the skill and the prompt hook, so a
`claude` started in any folder delegates once this is on. Nothing here reads
or writes a workspace or the setup journal (operator 2026-11-13: "hooks should
be installed in claude code global, not workspace related"). Claude Code is
the user's own install: a missing or signed-out one is named, never installed.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import click
from omnibase_core.cli.cli_user_config import user_config_path

from omnimarket.handlers.cli_failure import log_detail
from omnimarket.handlers.delegation_hook_history import move_old_prompt_history
from omnimarket.handlers.delegation_hook_switch import (
    delegation_switch_enabled,
    saved_delegation_switch_enabled,
)
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    read_switches,
    write_switches,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import INTERNAL_WORDS
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    LEGACY_RESTORE_INCOMPLETE_FIX,
    SWITCH_OVERRIDE_FIX,
    HandlerSetupClaude,
    LegacyRestoreIncompleteError,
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

#: The mask bit the delegation hooks read (OMN-22498).
_SWITCH = "POST_SKILL_DELEGATION_ENFORCER"
#: What the user does when Claude Code is not ready; ONEX never does it for them.
_USER_STEP = {
    "not_installed": "Claude Code is not installed. Install Claude Code, then try again.",
    "signed_out": "Claude Code is not signed in. Open Claude Code and sign in, then try again.",
}


#: A switch that failed for a reason onex did not plan for: the user reads
#: this, the cause goes to the diagnostics log (operator report 2026-12-06).
_NOT_CHANGED_FIX = (
    "onex could not turn {state} the onex plugin in Claude Code. "
    "Run onex doctor to see why, then try again."
)
#: The onex plugin Claude Code holds is older than this onex's and onex
#: could not update it (customer end-to-end test E2E-2, 2026-12-06).
_NOT_UPDATED_FIX = (
    "onex could not update the onex plugin in Claude Code. "
    "Run onex doctor to see why, then try again."
)
#: A setup step's sentence that names an internal, in plain words.
_PLAIN_WORDS = {
    SWITCH_OVERRIDE_FIX: (
        "A setting in your shell keeps delegation off. Remove that setting from "
        "your shell profile, then turn delegation on again."
    ),
}
_SHELL_KEEPS_ON_FIX = (
    "A setting in your shell keeps delegation on. Remove that setting from "
    "your shell profile, then turn delegation off again."
)
#: What status says for a setup sentence that names an internal.
_STATUS_FIX = "Turn delegation on to set up the onex plugin again."
#: The diagnostics log's size limit, and how much of one cause it keeps.
_LOG_CEILING = 1_000_000
_CAUSE_CHARS = 400


def _design_message(key: str, **values: str) -> str:
    """A customer sentence from ``tui_design.yaml`` under ``messages``."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    return str(getattr(tui_design().messages, key)).format(**values)


def diagnostics_log() -> Path:
    """Where a failed switch's real cause is kept, beside onex's other logs."""
    return user_config_path().parent / "logs" / "delegation.log"


def _log_cause(on: bool, cause: str) -> None:
    """Keep the real cause of a failed switch for onex doctor and support:
    secrets and the home folder scrubbed, owner-only, never on screen."""
    from omnimarket.nodes.node_onboarding_clean_vm_walk_effect.handlers.receipt_redaction import (
        redact,
    )

    said = " ".join(cause.split())
    home = str(Path.home())
    if len(home) > 1:
        said = said.replace(home, "~")
    said = redact(said)[:_CAUSE_CHARS]
    when = datetime.now(UTC).isoformat(timespec="seconds")
    line = f"{when} delegation {'on' if on else 'off'} failed: {said}\n"
    with suppress(OSError):
        path = diagnostics_log()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        os.fchmod(fd, 0o600)
        if os.fstat(fd).st_size > _LOG_CEILING:
            os.ftruncate(fd, 0)
        with os.fdopen(fd, "a", encoding="utf-8") as log:
            log.write(line)


def log_worked(on: bool) -> None:
    """Note that a switch worked, so onex doctor no longer reports the failure
    before it. Written only to a log that exists: a change that never failed
    leaves no file."""
    when = datetime.now(UTC).isoformat(timespec="seconds")
    line = f"{when} delegation {'on' if on else 'off'} worked\n"
    with suppress(OSError):
        flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
        fd = os.open(diagnostics_log(), flags)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as log:
            log.write(line)


def plain_fix(fix: str | None, on: bool | None, *, log: bool = True) -> str | None:
    """``fix`` as the user reads it. A sentence that names an internal (a
    hook, the mask, the developer profile) is said in plain words, and the
    original goes to the diagnostics log (operator 2026-12-06)."""
    if not fix or not INTERNAL_WORDS.search(fix):
        return fix
    if on is None:
        return _STATUS_FIX
    if log:
        _log_cause(on, fix)
    return _PLAIN_WORDS.get(fix) or _NOT_CHANGED_FIX.format(state="on" if on else "off")


def _older_plugin(step: HandlerSetupClaude, plugin: ModelSetupObservation) -> bool:
    """The onex plugin Claude Code holds is not the one this onex ships."""
    return (
        plugin.evidence.get("customer_hook") != "installed"
        or step.customer_version_differs()
    )


def _plan() -> ModelSetupPlan:
    # The Claude steps use no workspace; home stands in for the field the plan
    # requires, and nothing is written there. The ONEX plugin profile is the one
    # already registered: a developer install keeps onex@omninode-tools-dev
    # instead of gaining the customer plugin beside it (seen 2026-11-13).
    try:
        developer = HandlerSetupClaude(name="claude-plugin").developer_registered()
    except (OSError, ValueError):
        developer = False  # the plugin step then reports the unreadable registry
    return ModelSetupPlan(
        workspace=Path.home(),
        action="repair",
        components=("claude-plugin", "claude-hooks")
        if developer
        else ("claude-plugin",),
        developer=developer,
    )


def _switch(on: bool) -> None:
    subprocess.run(
        [*onex_argv(), "hooks", "enable" if on else "disable", _SWITCH],
        check=True,
        capture_output=True,
        text=True,
    )


def _switch_words() -> dict[str, str]:
    """The prompt hook's switch (~/.onex/delegation.json): on, or paused. It is
    the one switch (OMN-23413 Amendment 14a): subagents always run on Claude."""
    return {"prompts": "on" if read_switches().prompts else "paused"}


def _claude_code(plugin: ModelSetupObservation) -> str:
    if plugin.step != "claude-plugin":
        return "unknown"
    marked = plugin.evidence.get("claude_code")
    if marked in ("not_installed", "signed_out"):
        return str(marked)
    return "ready" if plugin.status == "success" else "installed"


_RESTART = "Restart Claude Code, or run /reload-plugins, to apply this."


def _has_runnable_model() -> bool:
    from omnimarket.handlers.handler_endpoint_connections import (
        HandlerModelConnections,
        ModelEndpointConnectionRequest,
    )
    from omnimarket.handlers.model_catalog import EMPTY_INDEX
    from omnimarket.handlers.models_only_command import listed
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import selected_models
    from omnimarket.nodes.node_onex_setup_effect.model_readiness import (
        models_that_can_run,
    )

    connections = HandlerModelConnections().handle(
        ModelEndpointConnectionRequest(operation="list")
    )
    if connections.status != "ready":
        raise ValueError("Saved connections could not be read")
    selection = selected_models(
        [row.model_dump(mode="json") for row in listed(True)],
        [row.model_dump(mode="json") for row in connections.connections],
        EMPTY_INDEX,
        tests=[row.model_dump(mode="json") for row in connections.tests],
    )
    return bool(models_that_can_run(selection.entries))


def _observe_skill(
    plan: ModelSetupPlan, *, read_signed_out: bool = False, read_only: bool = False
) -> ModelSetupObservation:
    step = HandlerSetupClaude(name="claude-plugin")
    plugin = step.observe(plan, delegation=True, read_only=read_only)
    auth = plugin.evidence.get("claude_code")
    if auth == "signed_out":
        if not read_signed_out:
            return plugin
    elif auth or plugin.status not in ("success", "unavailable"):
        return plugin
    try:
        skill = step.skill_state(plan.developer, read_only=read_only)
        if plugin.status == "success" and skill == "not_installed":
            raise ValueError("Registered user plugin missing from list")
    except (OSError, RuntimeError, ValueError):
        return plugin.model_copy(
            update={
                "status": "failure",
                "fix": "onex could not read the onex plugin in Claude Code. Open Claude Code and check its plugins, then try again.",
            }
        )
    return plugin.model_copy(
        update={
            "evidence": {
                **plugin.evidence,
                "skill": skill,
                "profile": "developer" if plan.developer else "customer",
            }
        }
    )


def _plugin_word(plugin: ModelSetupObservation) -> str:
    skill = plugin.evidence.get("skill")
    if skill == "enabled":
        return "on"
    if (
        skill in ("disabled", "not_installed")
        or _claude_code(plugin) == "not_installed"
    ):
        return "off"
    return "unknown"


def _developer_hook_installed(observed: ModelSetupObservation) -> bool:
    return (
        observed.status == "success"
        or observed.evidence.get("prompt_hook") == "installed"
        or (
            observed.evidence.get("installed") == "older"
            and not observed.evidence.get("installed_missing")
        )
    )


def _set_developer_hook(
    step: HandlerSetupClaude,
    plan: ModelSetupPlan,
    on: bool,
    observed: ModelSetupObservation,
) -> None:
    if on and observed.status != "success":
        applied = step.apply(plan) or step.observe(plan)
        if applied.status != "success":
            raise SetupStepRefusedError(
                applied.fix or "Open Claude Code and check its plugins, then try again."
            )
    elif not on:
        step.remove_delegation_hooks(developer_hooks=True)
        if _developer_hook_installed(step.observe(plan)):
            raise ValueError("Delegation is still installed in Claude Code")


def _report(
    plugin: ModelSetupObservation,
    status: str,
    json_output: bool,
    *,
    cause: ModelSetupObservation | None = None,
    restart: bool = False,
    repair: bool = False,
    on: bool | None = None,
    word: str | None = None,
) -> None:
    claude_code = _claude_code(plugin)
    # An older setup is never said to be on (OMN-26620). ``word`` is the state
    # status worked out when it is not the plugin's own (D4).
    word = "off" if repair else word or _plugin_word(plugin)
    fix = cause.fix if cause is not None else _USER_STEP.get(claude_code)
    if not fix and plugin.status != "success":
        fix = plugin.fix
    fix = plain_fix(fix, on)
    observation = plugin.model_dump(mode="json")
    observation["fix"] = plain_fix(observation.get("fix"), on, log=False)
    if json_output:
        if not fix and status == "off" and word == "off":
            fix = "Run onex delegation on, or switch it on in onex under /delegation."
        click.echo(
            json.dumps(
                {
                    "status": status,
                    "plugin": word,
                    "claude_code": claude_code,
                    "switches": _switch_words(),
                    "profile": plugin.evidence.get("profile"),
                    "skill": plugin.evidence.get("skill", "unknown"),
                    **({"restart_note": _RESTART} if restart else {}),
                    **({"repair": "needed"} if repair else {}),
                    "fix": fix,
                    "observations": [observation],
                }
            )
        )
        return
    if word != "unknown":
        click.echo(f"onex plugin  {word}")
    if fix and (cause is not None or claude_code in _USER_STEP or word == "unknown"):
        click.echo(fix)
    if restart:
        click.echo(_RESTART)


@click.group("delegation")
@click.pass_context
def delegation_group(ctx: click.Context) -> None:
    """Claude Code delegation, for every folder you run claude in."""
    ctx.ensure_object(dict)


#: S2 (YES OMN27629-CLAUDE-CLOUD): the onex CLI's own words; it may name commands.
_CLOUD_REFUSED = {
    "cloud_own_models_only": (
        "Only your own models may get a task now, so Cloud stays off. To allow cloud "
        "models again, run: onex models only --clear"
    ),
    "cloud_sign_in_first": "Cloud needs you to sign in to {where} first: run onex{flag} login.",
    "cloud_not_set_up": (
        "{where} needs a cloud key: run onex{flag} cloud login --api-key-stdin "
        "and paste one from {page}."
    ),
    "cloud_other_environment": (
        "Your saved cloud key is for another environment, not {where}: run "
        "onex{flag} cloud login --api-key-stdin and paste a key for {where} from {page}."
    ),
}


def _key_sign_in_present() -> bool:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
        api_key_sign_in_present,
    )

    return api_key_sign_in_present()


def _key_not_cloud_words() -> str:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
        KEY_NOT_CLOUD,
    )

    return KEY_NOT_CLOUD


@delegation_group.command("cloud")
@click.argument("state", required=False, type=click.Choice(["on", "off"]))
def cloud_command(state: str | None) -> None:
    """Send Claude Code prompts and onex TUI tasks to onex cloud, for this environment."""
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
        cloud_blocker,
        cloud_key_page,
        cloud_saved,
        cloud_where_and_flag,
        save_cloud,
    )

    where, flag = cloud_where_and_flag()
    if state == "on":
        why = cloud_blocker()
        if why is not None:
            line = _CLOUD_REFUSED.get(
                why, "Cloud cannot run for {where} now. Run: onex{flag} doctor"
            )
            if why == "cloud_sign_in_first" and _key_sign_in_present():
                # OMN-27813: the key signed in, but cloud mode needs the account sign-in too.
                line = _CLOUD_REFUSED[why] + " " + _key_not_cloud_words()
            raise click.ClickException(
                line.format(where=where, flag=flag, page=cloud_key_page())
            )
        save_cloud(True)
    elif state == "off":
        save_cloud(False)
    click.echo(
        f"Cloud is on for {where}: Claude Code prompts and onex TUI tasks go to the cloud."
        if cloud_saved()
        else f"Cloud is off for {where}: tasks run on this computer."
    )


@delegation_group.command("status")
@click.option("--json", "json_output", is_flag=True)
def status_command(json_output: bool) -> None:
    """Whether Claude Code is there and delegation is on; changes nothing."""
    plan = _plan()
    plugin = _observe_skill(plan, read_signed_out=True, read_only=True)
    status = _plugin_word(plugin)
    if plan.developer and status == "on":
        hooks = HandlerSetupClaude(name="claude-hooks").observe(plan)
        status = (
            "on"
            if delegation_switch_enabled() and _developer_hook_installed(hooks)
            else "off"
        )
    repair = HandlerSetupClaude(name="claude-plugin").outdated_delegation()
    _report(
        plugin,
        "off" if repair else status,
        json_output,
        repair=repair,
        word=status,
    )


@delegation_group.command("log")
@click.option("--json", "json_output", is_flag=True)
def log_command(json_output: bool) -> None:
    """Count local prompt routing decisions and potential misroutes."""
    import sqlite3

    from omnimarket.nodes.node_hook_delegate_effect.routing_log import routing_counts

    try:
        counts = routing_counts()
    except (OSError, sqlite3.Error) as exc:
        log_detail("onex delegation log", repr(exc))
        raise click.ClickException(_design_message("routing_log_unreadable")) from None
    # The CLI exposes only these aggregates, even if the reader gains diagnostics.
    groups = {
        "by_route": counts["by_route"],
        "by_reason": counts["by_reason"],
        "by_rule": counts["by_rule"],
        "by_outcome": counts["by_outcome"],
    }
    if json_output:
        click.echo(
            json.dumps(
                {**groups, "misroute_candidates": counts["misroute_candidates"]},
                sort_keys=True,
            )
        )
        return
    for name, group in groups.items():
        click.echo(f"{name.removeprefix('by_').capitalize()}:")
        for value, count in sorted(group.items()):
            click.echo(f"  {value}: {count}")
    click.echo(f"Misroute candidates: {counts['misroute_candidates']}")


@delegation_group.command("on")
@click.option(
    "--replace",
    is_flag=True,
    help="Keep a copy of changed onex plugin files, then set them up again.",
)
@click.option(
    "--prompts/--no-prompts",
    default=True,
    help="Send every prompt to your models. --no-prompts pauses that.",
)
@click.option("--json", "json_output", is_flag=True)
def on_command(replace: bool, prompts: bool, json_output: bool) -> None:
    """Switch Claude Code delegation on, for every folder you run claude in.

    --no-prompts keeps the plugin enabled and pauses automatic delegation."""
    try:
        runnable = _has_runnable_model()
        # A23 item 24 (AC136): the onex CLI names its own commands, not a tab
        # of the onex TUI.
        fix = (
            "No model can run tasks yet. Add one with onex models add <provider>, "
            "or run onex and open /config."
        )
    except Exception:
        runnable = False
        fix = "The saved models could not be read. Run onex models list to see why."
    if not runnable:
        failed = ModelSetupObservation(step="models", status="action_required", fix=fix)
        _report(failed, "not_ready", json_output, cause=failed, on=True)
        raise SystemExit(1)
    _change(True, json_output, prompts=prompts, replace=replace)


@delegation_group.command("off")
@click.option("--json", "json_output", is_flag=True)
def off_command(json_output: bool) -> None:
    """Switch Claude Code delegation off; your past tasks are kept."""
    _change(False, json_output)


@contextmanager
def _change_lock() -> Iterator[None]:
    home = user_config_path().parent
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(home / "setup.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _change(
    on: bool, json_output: bool, *, prompts: bool = True, replace: bool = False
) -> None:
    with ExitStack() as held:
        try:
            held.enter_context(_change_lock())
        except BlockingIOError:
            _refuse(
                on,
                json_output,
                "Another setup change is running. Try again when it finishes.",
            )
        except OSError as exc:
            # D1: the settings folder or its lock could not be opened. The cause
            # (permission, symlink) goes to the log; the user reads the fix.
            _log_cause(on, f"setup lock: {exc!r}")
            _refuse(
                on,
                json_output,
                _design_message(
                    "delegation_folder_locked", state="on" if on else "off"
                ),
            )
        _change_locked(on, json_output, prompts, replace)


def _refuse(on: bool, json_output: bool, fix: str) -> NoReturn:
    failed = ModelSetupObservation(step="switch", status="action_required", fix=fix)
    _report(failed, "action_required", json_output, cause=failed, on=on)
    raise SystemExit(1)


def _change_locked(on: bool, json_output: bool, prompts: bool, replace: bool) -> None:
    plan = _plan()
    plugin = _observe_skill(plan)
    before = plugin.evidence.get("skill", "unknown")
    failure_status = "not_ready" if on else "action_required"
    if before == "unknown":
        _report(plugin, failure_status, json_output, on=on)
        raise SystemExit(1)
    step = HandlerSetupClaude(name="claude-plugin")
    previous_mask = delegation_switch_enabled()
    saved_before: bool | None = None
    previous_switches = read_switches()
    changed_prompts = False
    skill = before
    previous_registration = None
    changed_plugin = False
    changed_hooks = False
    hook_step = None
    hook_before = None
    migrated = False
    fix = "Open Claude Code and review its plugin settings, then try again."
    try:
        # A shell override controls this session, but rollback must restore
        # the switch that will be read after the override goes away.
        saved_before = saved_delegation_switch_enabled()
        if on and not previous_mask and "ONEX_HOOKS_MASK" in os.environ:
            raise SetupStepRefusedError(SWITCH_OVERRIDE_FIX)
        if plan.developer and on and (skill != "enabled" or plugin.status != "success"):
            raise SetupStepRefusedError(
                "The onex plugin is not on in Claude Code. Open Claude Code, turn on the onex plugin, then try again."
            )
        if (
            plan.developer
            and not on
            and previous_mask
            and "ONEX_HOOKS_MASK" in os.environ
        ):
            raise SetupStepRefusedError(_SHELL_KEEPS_ON_FIX)
        if plan.developer:
            fix = _NOT_CHANGED_FIX.format(state="on" if on else "off")
            hook_step = HandlerSetupClaude(name="claude-hooks", replace=replace)
            hook_before = hook_step.observe(plan)
            if not on:
                _switch(False)
            _set_developer_hook(hook_step, plan, on, hook_before)
            changed_hooks = _developer_hook_installed(hook_before) != on
        else:
            if on and before == "not_installed":
                fix = "The onex plugin could not be installed. Open Claude Code and review its plugins."
                changed_plugin = True
                plugin = step.apply(plan) or step.observe(plan, delegation=True)
                if plugin.status != "success":
                    raise SetupStepRefusedError(plugin.fix or fix)
            elif on and plugin.status != "success":
                raise SetupStepRefusedError(plugin.fix or fix)
            elif (
                on
                and _older_plugin(step, plugin)
                and not step.customer_version_current()
            ):
                # E2E-2 (2026-12-06): this onex is current and the plugin
                # Claude Code holds is older. onex updates it; when `plugin
                # update` keeps the old copy, it installs this onex's plugin
                # as a fresh install does. A cache at the version this onex
                # ships but without the hook is damaged, not older: it is
                # refused below and no marketplace is added to the settings.
                fix = _NOT_UPDATED_FIX
                changed_plugin = True
                previous_registration = step.customer_registration()
                step.update_customer_plugin()
                plugin = step.observe(plan, delegation=True)
                if _older_plugin(step, plugin):
                    applied = step.apply(plan)
                    if applied is not None and applied.status != "success":
                        raise SetupStepRefusedError(_NOT_UPDATED_FIX)
                    plugin = step.observe(plan, delegation=True)
                skill = step.skill_state(False)
            if on and (plugin.status != "success" or _older_plugin(step, plugin)):
                raise SetupStepRefusedError(_NOT_UPDATED_FIX)
            if on and skill != "enabled":
                fix = _NOT_CHANGED_FIX.format(state="on")
                changed_plugin = True
                step.enable_customer_plugin()
                skill = "enabled"
            elif not on and before == "enabled":
                fix = _NOT_CHANGED_FIX.format(state="off")
                changed_plugin = True
                step.disable_customer_plugin()
                skill = "disabled"
        fix = "The delegation switch could not be saved. Check that your onex settings are writable and try again."
        if on or not plan.developer:
            _switch(on)
        if on and previous_switches.prompts != prompts:
            write_switches(previous_switches.model_copy(update={"prompts": prompts}))
            changed_prompts = True
        if not plan.developer:
            # The old plugin goes only once the onex plugin works: a working
            # old setup is never removed for a new one that failed (OMN-26620).
            fix = "onex could not remove the old delegation setup. Open Claude Code and review its plugins, then try again."

            def replacement_ready() -> None:
                # "on" retires the old setup only while the onex plugin's hook
                # works after the uninstall, checked inside its rollback as the
                # claude-hooks component checks it (follow-up and CLI reviews).
                seen = step.observe_customer_hook(plan)
                if seen.status != "success":
                    raise SetupStepRefusedError(
                        seen.fix
                        or "The onex plugin is not on in Claude Code. Open Claude Code, turn on the onex plugin, then try again."
                    )

            migrated = step.remove_legacy_delegation(
                verify=replacement_ready if on else None
            )
            if on:
                # The old hook is retired, so nothing writes its folder now
                # (AC102). Every "on" looks: an earlier "off" may have retired
                # it. "off" moves nothing.
                move_old_prompt_history()
    except Exception as error:
        if isinstance(error, SetupStepRefusedError):
            fix = str(error)
        else:  # the screen says what to do; the log keeps why (W2)
            _log_cause(on, f"{type(error).__name__}: {error}")
            if isinstance(error, LegacyRestoreIncompleteError):
                fix = LEGACY_RESTORE_INCOMPLETE_FIX
        failure = ModelSetupObservation(
            step="delegation", status="action_required", fix=fix
        )
        # Claude can change state and then fail to return its receipt or plugin list.
        # Restore the known state without depending on another successful read.
        if hook_step is not None and hook_before is not None:
            with suppress(
                OSError, RuntimeError, ValueError, subprocess.SubprocessError
            ):
                current = hook_step.observe(plan)
                restore = _developer_hook_installed(hook_before)
                if _developer_hook_installed(current) != restore:
                    _set_developer_hook(hook_step, plan, restore, current)
        if changed_prompts:
            with suppress(OSError):
                write_switches(previous_switches)
        if previous_registration is not None:
            with suppress(OSError, RuntimeError, ValueError):
                step.restore_customer_registration(previous_registration)
        if changed_plugin:
            with suppress(
                OSError, RuntimeError, ValueError, subprocess.SubprocessError
            ):
                if before == "not_installed":
                    step.undo_customer_install()
                elif before == "enabled":
                    step.enable_customer_plugin()
                else:
                    step.disable_customer_plugin()
        if saved_before is not None:
            try:
                if saved_delegation_switch_enabled() != saved_before:
                    _switch(saved_before)
                    if saved_delegation_switch_enabled() != saved_before:
                        raise ValueError("Saved delegation switch was not restored")
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                failure = failure.model_copy(
                    update={"fix": LEGACY_RESTORE_INCOMPLETE_FIX}
                )
        _report(_observe_skill(plan), failure_status, json_output, cause=failure, on=on)
        raise SystemExit(1) from None
    plugin = plugin.model_copy(
        update={
            "changed": changed_plugin,
            "evidence": {
                **plugin.evidence,
                "skill": skill,
                "profile": "developer" if plan.developer else "customer",
            },
        }
    )
    log_worked(on)
    _report(
        plugin,
        "on" if on else "off",
        json_output,
        restart=changed_plugin
        or migrated
        or changed_hooks
        or (plan.developer and previous_mask != on),
        on=on,
    )
