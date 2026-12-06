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
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import click
from omnibase_core.cli.cli_user_config import user_config_path

from omnimarket.handlers.delegation_hook_history import move_old_prompt_history
from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    read_switches,
    write_switches,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    SWITCH_OVERRIDE_FIX,
    HandlerSetupClaude,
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
    onex = str(Path(sys.executable).parent / "onex")
    subprocess.run(
        [onex, "hooks", "enable" if on else "disable", _SWITCH],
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
                "fix": "The delegate skill could not be read. Open Claude Code and check its plugins, then try again.",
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
                applied.fix or "Review the developer hook settings in Claude Code."
            )
    elif not on:
        step.remove_delegation_hooks(developer_hooks=True)
        if _developer_hook_installed(step.observe(plan)):
            raise ValueError("The developer hook is still installed")


def _report(
    plugin: ModelSetupObservation,
    status: str,
    json_output: bool,
    *,
    cause: ModelSetupObservation | None = None,
    restart: bool = False,
    repair: bool = False,
) -> None:
    claude_code = _claude_code(plugin)
    # An older setup is never said to be on (OMN-26620).
    word = "off" if repair else _plugin_word(plugin)
    fix = cause.fix if cause is not None else _USER_STEP.get(claude_code)
    if not fix and plugin.status != "success":
        fix = plugin.fix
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
                    "observations": [plugin.model_dump(mode="json")],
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
    _report(plugin, "off" if repair else status, json_output, repair=repair)


@delegation_group.command("log")
@click.option("--json", "json_output", is_flag=True)
def log_command(json_output: bool) -> None:
    """Count local prompt routing decisions and potential misroutes."""
    import sqlite3

    from omnimarket.nodes.node_hook_delegate_effect.routing_log import routing_counts

    try:
        counts = routing_counts()
    except (OSError, sqlite3.Error) as exc:
        raise click.ClickException(
            f"Could not read the local routing log: {exc}"
        ) from exc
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
    help="Back up changed developer hooks before reinstalling them.",
)
@click.option(
    "--prompts/--no-prompts",
    default=True,
    help="Delegate every prompt (the prompt hook). --no-prompts pauses it.",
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
        _report(failed, "not_ready", json_output, cause=failed)
        raise SystemExit(1)
    _change(True, json_output, prompts=prompts, replace=replace)


@delegation_group.command("off")
@click.option("--json", "json_output", is_flag=True)
def off_command(json_output: bool) -> None:
    """Disable the customer plugin and preserve delegation history."""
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
    try:
        with _change_lock():
            _change_locked(on, json_output, prompts, replace)
    except BlockingIOError:
        failed = ModelSetupObservation(
            step="switch",
            status="action_required",
            fix="Another setup change is running. Try again when it finishes.",
        )
        _report(failed, "action_required", json_output, cause=failed)
        raise SystemExit(1) from None


def _change_locked(on: bool, json_output: bool, prompts: bool, replace: bool) -> None:
    plan = _plan()
    plugin = _observe_skill(plan)
    before = plugin.evidence.get("skill", "unknown")
    failure_status = "not_ready" if on else "action_required"
    if before == "unknown":
        _report(plugin, failure_status, json_output)
        raise SystemExit(1)
    step = HandlerSetupClaude(name="claude-plugin")
    previous_mask = delegation_switch_enabled()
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
        if on and not previous_mask and "ONEX_HOOKS_MASK" in os.environ:
            raise SetupStepRefusedError(SWITCH_OVERRIDE_FIX)
        if plan.developer and on and (skill != "enabled" or plugin.status != "success"):
            raise SetupStepRefusedError(
                "The developer skill is unavailable. Restore it in Claude Code and try again."
            )
        if (
            plan.developer
            and not on
            and previous_mask
            and "ONEX_HOOKS_MASK" in os.environ
        ):
            raise SetupStepRefusedError(
                "Your shell keeps delegation on. Remove the hook mask override and try again."
            )
        if plan.developer:
            fix = "The developer hook could not be changed. Open Claude Code and review its hook settings."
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
            elif on and (
                plugin.evidence.get("customer_hook") != "installed"
                or step.customer_version_differs()
            ):
                fix = "Update onex to a version that includes the Claude Code delegation hook, then turn delegation on."
                changed_plugin = True
                previous_registration = step.customer_registration()
                step.update_customer_plugin()
                skill = step.skill_state(False)
                plugin = step.observe(plan, delegation=True)
            if on and (
                plugin.status != "success"
                or plugin.evidence.get("customer_hook") != "installed"
                or step.customer_version_differs()
            ):
                raise SetupStepRefusedError(
                    "Update onex to a version that includes the Claude Code delegation hook, then turn delegation on."
                )
            if on and skill != "enabled":
                fix = "The delegate skill could not be enabled. Open Claude Code and check its plugins, then try again."
                changed_plugin = True
                step.enable_customer_plugin()
                skill = "enabled"
            elif not on and before == "enabled":
                fix = "The delegate skill could not be disabled. Open Claude Code and check its plugins, then try again."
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
            fix = "The old delegation setup could not be removed. Open Claude Code and review its plugins and hook settings."
            migrated = step.remove_legacy_delegation()
            if on:
                # The old hook is retired, so nothing writes its folder now
                # (AC102). Every "on" looks: an earlier "off" may have retired
                # it. "off" moves nothing.
                move_old_prompt_history()
    except Exception as error:
        if isinstance(error, SetupStepRefusedError):
            fix = str(error)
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
        with suppress(OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            if delegation_switch_enabled() != previous_mask:
                _switch(previous_mask)
        _report(_observe_skill(plan), failure_status, json_output, cause=failure)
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
    _report(
        plugin,
        "on" if on else "off",
        json_output,
        restart=changed_plugin
        or migrated
        or changed_hooks
        or (plan.developer and previous_mask != on),
    )
