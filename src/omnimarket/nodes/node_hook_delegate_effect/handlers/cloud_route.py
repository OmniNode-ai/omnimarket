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

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
)
from omnimarket.nodes.node_hook_delegate_effect.protocols.protocol_delegate_cli import (
    ProtocolDelegateCli,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_KEPT_OUT,
    CLOUD_OWN_LINES,
    CLOUD_SIGN_IN_FIRST,
    cloud_blocker,
    cloud_key_page,
    cloud_run_failure,
    cloud_runs_dir,
    cloud_saved,
    cloud_where_and_flag,
    run_environment,
    save_cloud,
)

#: C1: why Cloud cannot run here, by the reason cloud_blocker() names.
_BLOCKED: Final[dict[str, str]] = {
    CLOUD_KEPT_OUT: (
        "Cloud is off: only your own models may get a task, so onex kept this one on "
        "them; to allow cloud models again, run onex models only --clear."
    ),
    CLOUD_SIGN_IN_FIRST: (
        "Cloud is off: you are not signed in to {where}, so onex ran this on "
        "this computer; run onex{flag} login, then ask again."
    ),
    "cloud_not_set_up": (
        "Cloud is off: {where} needs a cloud key, so onex ran this on this "
        "computer; run onex{flag} cloud login --api-key-stdin and paste one from "
        "{page}."
    ),
    "cloud_other_environment": (
        "Cloud is off: your saved cloud key is for another environment, so onex "
        "ran this on this computer; run onex{flag} cloud login --api-key-stdin and "
        "paste a key for {where} from {page}."
    ),
}
_BLOCKED_ANY: Final[str] = (
    "Cloud is off for {where}, so onex ran this on this computer. Run "
    "onex{flag} doctor to see why."
)
_NOT_STARTED: Final[str] = (
    "Cloud could not start this task, so onex ran it on this computer."
)
_TIMED_OUT: Final[str] = (
    "The cloud task on {where} did not finish in time. It may still finish; you "
    "can see it on your {where} dashboard. Ask again, or start your prompt with "
    "@claude to ask Claude."
)
#: After the sentence that says why a cloud run failed (AC7): the other way to an answer.
_OR_CLAUDE: Final[str] = "To ask Claude, start your prompt with @claude."
_GATEWAY_REJECTED: Final[str] = (
    "Cloud is now off: {where} did not accept your cloud key, so onex ran this "
    "on this computer. Open the onex TUI (onex{flag}) and choose Set up cloud in "
    "/settings to add a new one."
)
_PROVIDER_REJECTED: Final[str] = (
    "Cloud is now off: the model provider refused your team's provider key on "
    "{where}, so onex ran this on this computer. Add a new one in the OmniNode "
    "app under Provider keys, then turn Cloud on again. (run {run})"
)
_NO_PROVIDER_KEY: Final[str] = (
    "Your team has no model provider key on {where} yet, so onex ran this on "
    "this computer. Add one in the OmniNode app under Provider keys. (run {run})"
)
#: The hook's own words for these causes, because the task runs on this computer.
_KEY_LINES: Final[dict[str, str]] = {
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED.value: _PROVIDER_REJECTED,
    EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING.value: _NO_PROVIDER_KEY,
}
#: The cloud waits the delegation's whole limit, so a run of up to that limit is
#: answered (OMN-21261 AC9; it waited 20 s less until 2026-12-19). The onex process
#: gets this much more to report and exit; the hook's own alarm is the limit plus
#: cli_claude_hook.GRACE_SECONDS (30 s), so the hook still has time to answer (C4).
_CLOUD_EXIT_MARGIN_S: Final[float] = 15.0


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


def cloud_first(
    cli: ProtocolDelegateCli, prompt: str, limit: float
) -> CloudOutcome | None:
    """None when Cloud is not saved on for this environment, so nothing changes.

    No task type is passed: `onex cloud delegate` picks it from the prompt, the
    same one a person typing that command gets (OMN-27629, OMN-21261 AC9). The
    hook used to pick it from the classifier's intent and, for an intent with no
    task class, sent the onex TUI's "Auto" label, which the command refuses.
    """
    name = run_environment()[0]
    if not cloud_saved(name):
        return None
    where, flag = cloud_where_and_flag(name)
    why = cloud_blocker()
    if why is not None:
        return CloudOutcome(
            line=_BLOCKED.get(why, _BLOCKED_ANY).format(
                where=where, flag=flag, page=cloud_key_page()
            ),
            run_here=True,
        )
    wait = max(1, int(limit))
    ran = cli.run(
        [
            "cloud",
            "delegate",
            prompt,
            "--json",
            "--output-dir",
            str(cloud_runs_dir()),
            "--timeout",
            str(wait),
        ],
        wait + _CLOUD_EXIT_MARGIN_S,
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
    failure = cloud_run_failure(document, where)
    if failure.turns_cloud_off:  # C5: nothing ran at the provider
        save_cloud(False, name)
    if not failure.runs_here:
        return CloudOutcome(where=where, line=f"{failure.line} {_OR_CLAUDE}")
    said = _KEY_LINES.get(failure.cause.value)
    line = said.format(where=where, run=run[:8]) if said else failure.line
    return CloudOutcome(where=where, line=line, run_here=True)
