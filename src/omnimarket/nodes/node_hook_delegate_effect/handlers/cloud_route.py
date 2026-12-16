# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Claude Code prompt goes to onex cloud when Cloud is saved on (OMN-27629,
YES OMN27629-CLAUDE-CLOUD, 2026-12-15).

The person's Cloud choice is saved per environment (``~/.onex/cloud.json``) by
shift+tab in the onex TUI and by ``onex delegation cloud on|off``. This reads
it for every prompt (C6). With Cloud off nothing changes (C9). When Cloud is on
but cannot run, the prompt runs on this computer with one line saying why (C1,
C3); a run the cloud started is never also run here (C4); a rejected key turns
Cloud off (C5). The lines name onex commands, since Claude Code runs in a
terminal; they never carry provider or gateway text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final

from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.nodes.node_hook_delegate_effect.protocols.protocol_delegate_cli import (
    ProtocolDelegateCli,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_OWN_LINES,
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_runs_dir,
    cloud_saved,
    cloud_where_and_flag,
    run_environment,
    save_cloud,
    task_types,
)

#: C1: why Cloud cannot run here, by the reason cloud_blocker() names.
_BLOCKED: Final[dict[str, str]] = {
    CLOUD_SIGN_IN_FIRST: (
        "Cloud is off: you are not signed in to {where}, so onex ran this on "
        "this computer. Run onex{flag} login, then ask again."
    ),
    "cloud_not_set_up": (
        "Cloud is off: cloud isn't set up for {where}, so onex ran this on this "
        "computer. Run: onex{flag} cloud login --api-key-stdin, then paste an API key "
        "from your OmniNode dashboard."
    ),
    "cloud_other_environment": (
        "Cloud is off: your saved cloud key is for another environment, so onex "
        "ran this on this computer. Open the onex TUI (onex{flag}) and choose Set "
        "up cloud in /settings."
    ),
}
_BLOCKED_ANY: Final[str] = (
    "Cloud is off for {where}, so onex ran this on this computer. Run "
    "onex{flag} doctor to see why."
)
_NOT_TAKEN: Final[str] = (
    "The cloud does not take {task_type} tasks, so onex ran this on this computer."
)
_NOT_STARTED: Final[str] = (
    "Cloud could not start this task, so onex ran it on this computer."
)
_TIMED_OUT: Final[str] = (
    "The cloud task on {where} did not finish in time. It may still finish; you "
    "can see it on your {where} dashboard. Ask again, or start your prompt with "
    "@claude to ask Claude."
)
_FAILED: Final[str] = (
    "The cloud task on {where} did not finish (run {run}). Ask again in a "
    "moment, or start your prompt with @claude to ask Claude."
)
_GATEWAY_REJECTED: Final[str] = (
    "Cloud is now off: {where} did not accept your cloud key, so onex ran this "
    "on this computer. Open the onex TUI (onex{flag}) and choose Set up cloud in "
    "/settings to add a new one."
)
_PROVIDER_REJECTED: Final[str] = (
    "Cloud is now off: the model provider refused your team's provider key on "
    "{where}, so onex ran this on this computer. Add a new one in the OmniNode "
    "app under Provider keys, then turn Cloud on again."
)
_NO_PROVIDER_KEY: Final[str] = (
    "Your team has no model provider key on {where} yet, so onex ran this on "
    "this computer. Add one in the OmniNode app under Provider keys."
)
#: The hook's own limit is the caller's; the cloud wait ends inside it (C4).
_CLOUD_WAIT_MARGIN_S: Final[float] = 20.0


@dataclass(frozen=True)
class CloudOutcome:
    """What the cloud did with one prompt."""

    answer: str = ""
    model: str = ""
    run_id: str = ""
    where: str = ""
    #: One plain line for the person, or "".
    line: str = ""
    #: Nothing ran in the cloud: run the prompt on this computer (C1, C3, C5).
    run_here: bool = False


def _intent_task_type(intent: str) -> str | None:
    from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
        TASK_CLASS_BY_INTENT,
    )

    return TASK_CLASS_BY_INTENT.get(intent)


def cloud_task_type(intent: str, types: list[str]) -> str | None:
    """The cloud task type for a prompt's intent: its own class when the cloud
    takes it, the cloud's default when it has none, None when the cloud does
    not take it (C3)."""
    wanted = _intent_task_type(intent)
    if wanted is None:
        return types[0] if types else None
    return wanted if wanted in types else None


def cloud_first(
    cli: ProtocolDelegateCli, prompt: str, intent: str, limit: float
) -> CloudOutcome | None:
    """None when Cloud is not saved on for this environment, so nothing changes."""
    name = run_environment()[0]
    if not cloud_saved(name):
        return None
    where, flag = cloud_where_and_flag(name)
    why = cloud_blocker()
    if why is not None:
        line = _BLOCKED.get(why, _BLOCKED_ANY)
        return CloudOutcome(line=line.format(where=where, flag=flag), run_here=True)
    task_type = cloud_task_type(intent, task_types())
    if task_type is None:
        wanted = _intent_task_type(intent) or "these"
        return CloudOutcome(line=_NOT_TAKEN.format(task_type=wanted), run_here=True)
    wait = max(1, int(limit - _CLOUD_WAIT_MARGIN_S))
    ran = cli.run(
        [
            "cloud",
            "delegate",
            prompt,
            "--task-type",
            task_type,
            "--json",
            "--output-dir",
            str(cloud_runs_dir()),
            "--timeout",
            str(wait),
        ],
        max(1.0, limit - _CLOUD_WAIT_MARGIN_S / 4),
    )
    return _read(ran, name, where, flag)


def _last_document(stdout: str) -> dict[str, object] | None:
    for line in reversed(stdout.splitlines()):
        try:
            document = json.loads(line.strip())
        except ValueError:
            continue
        if isinstance(document, dict) and "workflow_id" in document:
            return document
    return None


def _read(ran: ModelDelegateCliRun, name: str, where: str, flag: str) -> CloudOutcome:
    if ran.state is EnumDelegateCliState.TIMED_OUT:
        return CloudOutcome(where=where, line=_TIMED_OUT.format(where=where))
    if ran.state is not EnumDelegateCliState.EXITED:
        return CloudOutcome(where=where, line=_NOT_STARTED, run_here=True)
    document = _last_document(ran.stdout)
    if document is None:  # the onex CLI refused before any run started
        said = ran.stderr
        if CLOUD_OWN_LINES[3] in said:  # C5: the gateway refused the saved key
            save_cloud(False, name)
            return CloudOutcome(
                where=where,
                line=_GATEWAY_REJECTED.format(where=where, flag=flag),
                run_here=True,
            )
        if CLOUD_OWN_LINES[4] in said:  # signed out after the check above
            return CloudOutcome(
                where=where,
                line=_BLOCKED[CLOUD_SIGN_IN_FIRST].format(where=where, flag=flag),
                run_here=True,
            )
        return CloudOutcome(where=where, line=_NOT_STARTED, run_here=True)
    run = str(document.get("workflow_id") or "")
    response = document.get("response")
    if (
        document.get("status") == "completed"
        and isinstance(response, str)
        and response.strip()
    ):
        return CloudOutcome(
            answer=response,
            model=str(document.get("model") or "the cloud model"),
            run_id=run,
            where=where,
        )
    reason = str(document.get("failure_reason") or "").split(":", 1)[0].strip()
    if reason == "provider_key_rejected":  # C5: nothing ran at the provider
        save_cloud(False, name)
        return CloudOutcome(
            where=where, line=_PROVIDER_REJECTED.format(where=where), run_here=True
        )
    if document.get("failure_code") == "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT":
        return CloudOutcome(
            where=where, line=_NO_PROVIDER_KEY.format(where=where), run_here=True
        )
    return CloudOutcome(where=where, line=_FAILED.format(where=where, run=run[:8]))
