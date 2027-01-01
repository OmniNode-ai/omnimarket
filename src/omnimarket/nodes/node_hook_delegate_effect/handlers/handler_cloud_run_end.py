# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a cloud run from Claude Code ended, and whether the task may run here too.

A task runs on this computer only in two cases (OMN-27629, Amendment 26). Either it is
certain that the cloud never took it. Or the cloud ended it because it found no provider key
or no way to the team's own server, and the receipt shows no tokens. After a refused provider
key nothing runs here: an earlier attempt of the same run can have cost money, and the receipt
does not always show it. The lines never carry provider or gateway text.
"""

from __future__ import annotations

import json
import re
from typing import Final

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.handlers.cli_failure import say
from omnimarket.handlers.gateway_prompt import TOO_LONG
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
)
from omnimarket.nodes.node_hook_delegate_effect.models.model_cloud_run_end import (
    CloudOutcome,
    ModelCloudRunEnd,
)
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    CLOUD_OWN_LINES,
    cloud_run_failure,
    cloud_where_and_flag,
    save_cloud,
)

_NOT_STARTED: Final[str] = (
    "Cloud could not start this task, so onex ran it on this computer."
)
#: The cloud took the task, and onex got no result: silence, the time limit, a refused key.
_TAKEN: Final[str] = (
    "{where} took your task, but onex did not get its result. It may have finished "
    "or may still be running: look for it on your {where} dashboard before you ask "
    "again, or start your prompt with @claude to ask Claude."
)
_NOT_KNOWN: Final[str] = (
    "onex cannot tell whether {where} took your task, so it did not run it on this "
    "computer: look at your {where} dashboard before you ask again, or start your "
    "prompt with @claude to ask Claude."
)
_CLOUD_OFF_TOO: Final[str] = "Cloud is now off: {where} did not accept your cloud key."
#: `onex cloud delegate` prints this as soon as the gateway took the task, which the gateway
#: says only after it passed the task on.
_SUBMITTED: Final[re.Pattern[str]] = re.compile(
    r"^submitted delegation \S", re.MULTILINE
)
#: The first error line. A gateway's own words come later in it, or on a line below it.
_ERROR: Final[re.Pattern[str]] = re.compile(r"^Error: (.*)", re.MULTILINE)
_NEEDS_KEY, _OTHER_KEY, _WHICH, _REFUSED_KEY, _SIGN_IN, _NO_ANSWER = map(
    re.escape, CLOUD_OWN_LINES[:6]
)
#: The starts of the messages that say for certain that the cloud never took the task:
#: nothing was sent, or the gateway answered with a refusal, a number from 400 to 499.
#: Read after the name of the place (_after_place). A path of a key file counts only
#: without a space in it, because a gateway's words never stand in the first word.
_NEVER_TAKEN: Final[re.Pattern[str]] = re.compile(
    rf"{_NEEDS_KEY}|{_REFUSED_KEY}|{_NO_ANSWER}|{_OTHER_KEY}|{_WHICH}|{_SIGN_IN}"
    r"|Only your own models may get a task now, so nothing was sent"
    r"|this computer holds a client-credential pair, "
    r"|an API key was given but no base URL\."
    r"|no API key file at "
    r"|\S+ is mode 0\d{3}; it must be 0600 "
    r"|\S+ is empty \u2014 it must contain the "
    r"|onex could not pick a task type\."
    r"|(?:\[[^\]\s]+\] )?(?:"
    rf"the prompt is \d+ characters and {re.escape(TOO_LONG)} "
    r"|the gateway refused the request to submit the delegation with 4\d\d\."
    r"|the gateway answered 429 when asked to submit the delegation "
    r"|the gateway rejected the API key \(40[13]\) when asked to submit the delegation\."
    r"|the gateway declares workflow type )"
)
_KEY_REFUSED: Final[re.Pattern[str]] = re.compile(_REFUSED_KEY)
#: After the sentence that says why a cloud run failed (AC7): the other way to an answer.
_OR_CLAUDE: Final[str] = "To ask Claude, start your prompt with @claude."
_GATEWAY_REJECTED: Final[str] = (
    "Cloud is now off: {where} did not accept your cloud key, so onex ran this "
    "on this computer. Open the onex TUI (onex{flag}) and choose Set up cloud in "
    "/settings to add a new one."
)
_PROVIDER_REJECTED: Final[str] = (
    "Cloud is now off: the model provider refused your team's provider key on "
    "{where}. An earlier attempt may have cost money, so onex did not run this prompt "
    "on this computer. Your next prompt runs on this computer: send this one again if "
    "you want it here. Add a new key in the OmniNode app under Provider keys, then turn "
    "Cloud on again. (run {run})"
)
_NO_PROVIDER_KEY: Final[str] = (
    "Your team has no model provider key on {where} yet, so onex ran this on "
    "this computer. Add one in the OmniNode app under Provider keys. (run {run})"
)


_NO_KEY: Final[str] = EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING.value


def _last_document(stdout: str) -> dict[str, object] | None:
    for line in reversed(stdout.splitlines()):
        try:
            document = json.loads(line.strip())
        except ValueError:
            continue
        if isinstance(document, dict) and "workflow_id" in document:
            return document
    return None


def _after_place(said: str, where: str) -> str:
    """The message without the name of the place that it starts with.

    Only the names that onex itself gives count, never any text before the words: a
    gateway's own words could stand there.
    """
    names = {cloud_where_and_flag(name)[0] for name in ("prod", "dev", "staging")}
    names |= {where, "OmniNode Cloud", say("cloud_cli_typed_gateway")}
    for name in sorted(names, key=len, reverse=True):
        if said.startswith(f"{name} "):
            return said[len(name) :]
    return said


def _switched_off(name: str) -> bool:
    """Cloud is saved off now; False when it cannot be saved, on a full disk for one."""
    try:
        save_cloud(False, name)
    except OSError:
        return False
    return True


class HandlerCloudRunEnd:
    """Reads the end of one `onex cloud delegate`."""

    def handle(self, request: ModelCloudRunEnd) -> CloudOutcome:
        ran, name, where = request.ran, request.name, request.where
        if ran.state is EnumDelegateCliState.TIMED_OUT:  # stopped: never also here
            said = (ran.stopped_stderr or b"").decode(errors="replace")
            line = _TAKEN if _SUBMITTED.search(said) else _NOT_KNOWN
            return CloudOutcome(where=where, line=line.format(where=where))
        if ran.state is not EnumDelegateCliState.EXITED:
            return CloudOutcome(where=where, line=_NOT_STARTED, run_here=True)
        document = _last_document(ran.stdout)
        if document is None:
            return self._no_result(request)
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
        if failure.turns_cloud_off:  # C5: the provider refused the key
            line = f"{failure.line} {_OR_CLAUDE}"
            if _switched_off(name):
                line = f"{_PROVIDER_REJECTED.format(where=where, run=run[:8])} {_OR_CLAUDE}"
            return CloudOutcome(where=where, line=line)
        if not failure.runs_here or document.get("total_tokens") != 0:
            return CloudOutcome(where=where, line=f"{failure.line} {_OR_CLAUDE}")
        no_key = failure.cause.value == _NO_KEY
        line = _NO_PROVIDER_KEY.format(where=where, run=run[:8])
        return CloudOutcome(
            where=where, line=line if no_key else failure.line, run_here=True
        )

    def _no_result(self, request: ModelCloudRunEnd) -> CloudOutcome:
        """The command ended without a run's result: here only if the cloud never took the task."""
        from omnimarket.nodes.node_onex_sign_in_effect.launcher import SIGN_IN_FIRST

        ran, name, where = request.ran, request.name, request.where
        stderr = ran.stderr
        first = _ERROR.search(stderr)
        said = first[1] if first else ""
        reason = _after_place(said, where)
        # signed out after the check in cloud_first
        signed_out = stderr.startswith(SIGN_IN_FIRST) or bool(re.match(_SIGN_IN, said))
        now_off = bool(_KEY_REFUSED.match(reason)) and _switched_off(name)  # C5
        if _SUBMITTED.search(stderr):
            line = f"{_TAKEN} {_CLOUD_OFF_TOO}" if now_off else _TAKEN
            return CloudOutcome(where=where, line=line.format(where=where))
        # "Usage: " comes first when the command takes the prompt for an option; on stdout
        # for --help
        never_taken = signed_out or (ran.stdout or stderr).startswith("Usage: ")
        if not (never_taken or _NEVER_TAKEN.match(reason)):
            return CloudOutcome(where=where, line=_NOT_KNOWN.format(where=where))
        line = _NOT_STARTED
        if now_off:
            line = _GATEWAY_REJECTED.format(where=where, flag=request.flag)
        elif signed_out:
            line = request.signed_out
        return CloudOutcome(where=where, line=line, run_here=True)
