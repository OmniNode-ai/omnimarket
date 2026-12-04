# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex delegation`: Claude Code delegation, global (OMN-23413).

The delegation hooks live in Claude Code's user settings and ~/.omninode, so a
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
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import click
from omnibase_core.cli.cli_user_config import user_config_path

from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    read_switches,
    write_switches,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    HOOK_ASSETS_UNREADABLE_FIX,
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
_Step = Literal["claude-plugin", "claude-hooks"]
_STEPS: tuple[_Step, ...] = ("claude-plugin", "claude-hooks")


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
        components=_STEPS,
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


def _advice(observations: list[ModelSetupObservation]) -> str | None:
    """What the user does next. A change they made, or a failure, keeps its own
    message; what `on` adds by itself (a missing plugin or hooks) is one command,
    never `onex setup` (OMN-23413, 2026-11-13: setup is per workspace)."""
    own = [o for o in observations if o.status not in ("success", "unavailable")]
    if own:
        return next((o.fix for o in own if o.fix), None)
    older = [o for o in observations if o.evidence.get("installed") == "older"]
    if older:
        return older[0].fix
    if any(o.status == "unavailable" for o in observations):
        return "Run onex delegation on, or switch it on in onex under /delegation."
    return None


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
    plan: ModelSetupPlan, *, read_signed_out: bool = False
) -> ModelSetupObservation:
    step = HandlerSetupClaude(name="claude-plugin")
    plugin = step.observe(plan, delegation=True)
    auth = plugin.evidence.get("claude_code")
    if auth == "signed_out":
        if not read_signed_out:
            return plugin
    elif auth or plugin.status not in ("success", "unavailable"):
        return plugin
    try:
        skill = step.skill_state(plan.developer)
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


def _hook_installed(hooks: ModelSetupObservation) -> bool:
    return (
        hooks.status == "success"
        or hooks.evidence.get("prompt_hook") == "installed"
        or (
            hooks.evidence.get("installed") == "older"
            and not hooks.evidence.get("installed_missing")
        )
    )


def _hook_state(hooks: ModelSetupObservation) -> str:
    if hooks.status == "success" or (
        _hook_installed(hooks) and delegation_switch_enabled()
    ):
        return "on" if read_switches().prompts else "paused"
    if hooks.status in ("failure", "action_required") and delegation_switch_enabled():
        return "unknown"
    return "off"


def _status(
    plugin: ModelSetupObservation, hooks: ModelSetupObservation, developer: bool
) -> str:
    skill = plugin.evidence.get("skill")
    hook = _hook_state(hooks)
    if skill == "enabled" and hook in ("on", "paused"):
        return "on"
    if skill == "enabled" and developer and hook == "off":
        return "off"
    if hook == "unknown" or (skill is None and hook in ("on", "paused")):
        return "needs_attention"
    if (
        (skill == "enabled" and hook == "off")
        or (skill in ("disabled", "not_installed") and hook in ("on", "paused"))
        or plugin.status == "failure"
    ):
        return "needs_attention"
    return "off"


def _report(
    observations: list[ModelSetupObservation],
    status: str,
    json_output: bool,
    *,
    cause: ModelSetupObservation | None = None,
    restart: bool = False,
) -> None:
    """``cause`` is the step that stopped the command; its fix leads, so a refused
    off never leads with advice for on (review 2026-11-15)."""
    claude_code = _claude_code(observations[0])
    hooks_obs = next(
        (o for o in observations if getattr(o, "step", None) == "claude-hooks"), None
    )
    generic_unreadable_assets = (
        hooks_obs is not None
        and hooks_obs.status == "action_required"
        and hooks_obs.fix == HOOK_ASSETS_UNREADABLE_FIX
    )
    # Only `status` reports "off"; `on` that failed reports "not_ready" and keeps its repair.
    healthy_off = (
        status == "off"
        and cause is None
        and claude_code == "ready"
        and not delegation_switch_enabled()
        and generic_unreadable_assets
    )
    fix: str | None
    skill = observations[0].evidence.get("skill", "unknown")
    hook = _hook_state(hooks_obs) if hooks_obs else "unknown"
    repair = None
    if cause is None and claude_code in _USER_STEP:
        fix = _USER_STEP[claude_code]
    elif (
        status == "needs_attention"
        and cause is None
        and skill != "unknown"
        and hook != "unknown"
    ):
        # Off can repair both parts even if the model selection cannot be read.
        try:
            repair = "on" if _has_runnable_model() else "off"
        except Exception:
            repair = "off"
        fix = (
            "Run onex delegation on." if repair == "on" else "Run onex delegation off."
        )
    elif healthy_off:
        fix = "Run onex delegation on, or switch it on in onex under /delegation."
    else:
        fix = (cause.fix if cause is not None else None) or _advice(observations)
    switches = _switch_words()
    if json_output:
        click.echo(
            json.dumps(
                {
                    "status": status,
                    "claude_code": claude_code,
                    "switches": switches,
                    "profile": observations[0].evidence.get("profile"),
                    "skill": skill,
                    "automatic_hook": hook,
                    **({"restart_note": _RESTART} if restart else {}),
                    **({"repair": repair} if repair else {}),
                    "fix": fix,
                    "observations": [o.model_dump(mode="json") for o in observations],
                }
            )
        )
        return
    label = "Needs attention" if status == "needs_attention" else status
    click.echo(f"Claude Code delegation: {label} (Claude Code: {claude_code})")
    click.echo(f"Delegate skill: {skill.replace('_', ' ')}")
    click.echo(f"Automatic hook: {hook}")
    if restart:
        click.echo(_RESTART)
    if status == "on":
        click.echo(f"Prompts: {switches['prompts']}")
    if fix:
        click.echo(fix)


def _ensure(
    name: _Step,
    plan: ModelSetupPlan,
    observed: ModelSetupObservation | None = None,
    *,
    replace: bool = False,
) -> ModelSetupObservation:
    """Apply one step when it is not ready, then observe it again; an observation
    already taken is used rather than asking Claude Code a second time."""
    step = (
        HandlerSetupClaude(name=name, replace=True)
        if replace
        else HandlerSetupClaude(name=name)
    )
    observed = observed or step.observe(plan)
    if observed.status == "success":
        return observed
    try:
        applied = step.apply(plan)
    except SetupStepRefusedError as refused:
        return ModelSetupObservation(step=name, status="failure", fix=str(refused))
    except Exception:  # its text may carry secrets; say what to do instead
        return ModelSetupObservation(
            step=name,
            status="failure",
            fix=(
                "The automatic hook could not be installed. Open Claude Code and review its hook settings."
                if name == "claude-hooks"
                else "The onex plugin could not be installed. Open Claude Code and review its plugins."
            ),
        )
    # Like onex setup, a step that had to be applied reads changed (review 2026-11-15).
    return applied or step.observe(plan).model_copy(update={"changed": True})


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
    plugin = _observe_skill(plan, read_signed_out=True)
    hooks = HandlerSetupClaude(name="claude-hooks").observe(plan)
    _report([plugin, hooks], _status(plugin, hooks, plan.developer), json_output)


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
    help="Copy hooks onex did not write to ~/.omninode/delegation/backups, then reinstall.",
)
@click.option(
    "--prompts/--no-prompts",
    default=True,
    help="Delegate every prompt (the prompt hook). --no-prompts pauses it.",
)
@click.option("--json", "json_output", is_flag=True)
def on_command(replace: bool, prompts: bool, json_output: bool) -> None:
    """Switch Claude Code delegation on, for every folder you run claude in.

    One hook is installed, the prompt hook; --no-prompts installs it paused
    without touching Claude Code's settings again."""
    try:
        runnable = _has_runnable_model()
        fix = "No model can run tasks yet. Add a provider on the Providers tab."
    except Exception:
        runnable = False
        fix = "The saved models could not be read. Open the Models tab and try again."
    if not runnable:
        failed = ModelSetupObservation(step="models", status="action_required", fix=fix)
        _report([failed], "not_ready", json_output, cause=failed)
        raise SystemExit(1)
    _change(True, json_output, prompts=prompts, replace=replace)


@delegation_group.command("off")
@click.option("--json", "json_output", is_flag=True)
def off_command(json_output: bool) -> None:
    """Disable delegation and remove the whole hook, its history helper included.

    Nothing records prompts while delegation is off; the delegation store keeps
    its run history."""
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
        _report([failed], "action_required", json_output, cause=failed)
        raise SystemExit(1) from None


def _restore(
    plan: ModelSetupPlan,
    previous_skill: str,
    restore_hooks: bool,
    previous_mask: bool,
    *,
    plugin_attempted: bool,
    hooks_attempted: bool,
) -> None:
    """Reverse only the parts this operation could have changed; keep the install."""
    try:
        if hooks_attempted:
            step = HandlerSetupClaude(name="claude-hooks")
            current = step.observe(plan)
            try:
                if restore_hooks and not _hook_installed(current):
                    restored = step.apply(plan) or step.observe(plan)
                    if not _hook_installed(restored):
                        raise ValueError("Automatic hook could not be restored")
                elif not restore_hooks and _hook_installed(current):
                    step.remove_delegation_hooks()
            finally:
                if delegation_switch_enabled() != previous_mask:
                    _switch(previous_mask)
    finally:
        if plugin_attempted and not plan.developer:
            step = HandlerSetupClaude(name="claude-plugin")
            try:
                skill = step.skill_state(False)
            except (OSError, RuntimeError, ValueError):
                # Claude can accept the write before its list becomes unreadable.
                # Restore the known target even when verification is unavailable.
                skill = "unknown"
            if previous_skill == "enabled" and skill in ("disabled", "unknown"):
                step.enable_customer_plugin()
            elif previous_skill != "enabled" and skill in ("enabled", "unknown"):
                step.disable_customer_plugin()


def _change_locked(on: bool, json_output: bool, prompts: bool, replace: bool) -> None:
    plan = _plan()
    plugin = _observe_skill(plan)
    hook_step = HandlerSetupClaude(name="claude-hooks")
    hooks = hook_step.observe(plan)
    previous_skill = plugin.evidence.get("skill", "unknown")
    previous_hooks = hooks
    previous_mask = delegation_switch_enabled()
    hook_before = _hook_state(hooks)
    mixed = (
        not plan.developer
        and hook_before != "unknown"
        and (previous_skill == "enabled") != (hook_before in ("on", "paused"))
    )
    failure_status = "not_ready" if on else "action_required"
    if previous_skill == "unknown":
        _report([plugin, hooks], failure_status, json_output)
        raise SystemExit(1)
    if on and "ONEX_HOOKS_MASK" in os.environ and not previous_mask:
        failure = ModelSetupObservation(
            step="claude-hooks",
            status="action_required",
            evidence={"switch_override": "ONEX_HOOKS_MASK"},
            fix=SWITCH_OVERRIDE_FIX,
        )
        _report([plugin, failure], failure_status, json_output, cause=failure)
        raise SystemExit(1)

    step = HandlerSetupClaude(name="claude-plugin")
    skill = previous_skill
    plugin_attempted = hooks_attempted = False
    changed = False
    failure = None
    fix = "The delegate skill could not be changed. Open Claude Code and check its plugins, then try again."
    try:
        if on:
            if plan.developer and (skill != "enabled" or plugin.status != "success"):
                fix = "The developer skill is unavailable. Restore it in Claude Code and try again."
                raise ValueError
            if not plan.developer and plugin.status != "success":
                plugin_attempted = True
                plugin = _ensure("claude-plugin", plan, plugin)
                if plugin.status != "success":
                    failure = plugin
                    raise ValueError
                skill = step.skill_state(False)
                changed = True
            if skill != "enabled":
                plugin_attempted = True
                step.enable_customer_plugin()
                skill = "enabled"
                changed = True
            hooks_attempted = True
            hooks = _ensure("claude-hooks", plan, hooks, replace=replace)
            if hooks.status != "success":
                failure = hooks
                raise ValueError
            fix = "The automatic hook could not be turned on. Check the Claude Code hook settings and try again."
            _switch(True)
            write_switches(read_switches().model_copy(update={"prompts": prompts}))
        else:
            hooks_attempted = True
            fix = "The automatic hook could not be turned off. Check the Claude Code hook settings and try again."
            _switch(False)
            fix = "Claude Code refused to remove the automatic hook. Review its hook settings and try again."
            hook_step.remove_delegation_hooks()
            hooks = hook_step.observe(plan)
            if _hook_installed(hooks):
                raise ValueError("Automatic hook is still installed")
            if not plan.developer and skill == "enabled":
                plugin_attempted = True
                fix = "The delegate skill could not be disabled. Open Claude Code and check its plugins, then try again."
                step.disable_customer_plugin()
                skill = "disabled"
                changed = True
    except Exception as error:
        if isinstance(error, SetupStepRefusedError):
            fix = str(error)
        failure = failure or ModelSetupObservation(
            step="delegation", status="action_required", fix=fix
        )
        try:
            # A failed repair of a pre-existing mixed customer state has no
            # consistent snapshot. Fall back to off after On, or restore an
            # enabled skill's hook after Off if a saved model can still run.
            restore_on = (
                mixed
                and not on
                and previous_skill == "enabled"
                and _has_runnable_model()
            )
            _restore(
                plan,
                ("enabled" if restore_on else "disabled") if mixed else previous_skill,
                restore_on if mixed else _hook_installed(previous_hooks),
                restore_on if mixed else previous_mask,
                plugin_attempted=plugin_attempted or mixed,
                hooks_attempted=hooks_attempted or mixed,
            )
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            failure_status = "needs_attention"
            # Keep the actionable original refusal if recovery also fails.
        _report(
            [_observe_skill(plan), hook_step.observe(plan)],
            failure_status,
            json_output,
            cause=failure,
        )
        raise SystemExit(1) from None
    plugin = plugin.model_copy(
        update={
            "evidence": {
                **plugin.evidence,
                "skill": skill,
                "profile": "developer" if plan.developer else "customer",
            }
        }
    )
    _report(
        [plugin, hooks],
        "on" if on else "off",
        json_output,
        restart=changed or _hook_installed(previous_hooks) != _hook_installed(hooks),
    )
