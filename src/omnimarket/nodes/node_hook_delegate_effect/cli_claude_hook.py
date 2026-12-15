# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex delegation-hook``: the command the customer plugin's hooks.json runs.

stdin is Claude Code's UserPromptSubmit event. stdout is the hook's whole
output or nothing, and the exit status is always 0: Claude Code reads status 2
as "block this prompt" and any plain text as context. Whatever goes wrong, the
prompt reaches Claude unchanged and the reason goes to the hook log only.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

import click

#: The same limit the shell hook set for one delegation.
_DEFAULT_TIMEOUT_S = 240.0
#: How long the whole hook may run beyond the delegation's own limit.
GRACE_SECONDS = 30.0
_KILL_SWITCHES = ("OMNICLAUDE_HOOKS_DISABLED", "PRE_TOOL_DELEGATION_DISABLED")


class _TimeLimit(BaseException):
    """Not an Exception, so no handler on the way swallows it."""


def _expire(_signum: int, _frame: FrameType | None) -> None:
    raise _TimeLimit


def _log(line: str) -> None:
    """One line in the hook log; a log that cannot be written changes nothing."""
    with contextlib.suppress(Exception):
        root = Path(os.environ.get("ONEX_STATE_DIR") or Path.home() / ".onex_state")
        path = root / "hooks" / "logs" / "pre-tool-delegation.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="backslashreplace") as log:
            log.write(f"[{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}] [hook] {line}\n")


def _count_failure(payload: str, cause: str) -> None:
    """Add the given-up prompt to the per-day counter; a counter that fails changes nothing."""
    with contextlib.suppress(Exception):
        from omnimarket.nodes.node_hook_delegate_effect.routing_log import (
            record_hook_failure,
        )

        fields = json.loads(payload)
        if (
            isinstance(fields, dict)
            and fields.get("hook_event_name") == "UserPromptSubmit"
        ):
            record_hook_failure(
                session_id=str(
                    fields.get("session_id")
                    or os.environ.get("CLAUDE_CODE_SESSION_ID", "")
                ),
                prompt=str(fields.get("prompt") or ""),
                cause=cause,
            )


def _limit() -> float:
    return float(os.environ.get("ONEX_HOOK_DELEGATE_TIMEOUT_S") or _DEFAULT_TIMEOUT_S)


def _answer(payload: str, limit: float) -> str:
    # Imported here so a package that cannot load is caught like any failure.
    from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
    from omnimarket.nodes.node_hook_delegate_effect.container import (
        create_hook_delegate_container,
    )
    from omnimarket.nodes.node_hook_delegate_effect.handlers import (
        handler_claude_hook,
    )
    from omnimarket.nodes.node_hook_delegate_effect.models.model_claude_hook import (
        ModelClaudeHookRequest,
    )

    result = handler_claude_hook.HandlerClaudeHook(
        create_hook_delegate_container()
    ).handle(
        ModelClaudeHookRequest(
            payload=payload,
            switch_on=delegation_switch_enabled(),
            muted=any(os.environ.get(name) == "1" for name in _KILL_SWITCHES),
            session_id_fallback=os.environ.get("CLAUDE_CODE_SESSION_ID", ""),
            timeout_seconds=limit,
        )
    )
    for line in result.log_lines:
        _log(line)
    return result.stdout


@click.command("delegation-hook", hidden=True)
def delegation_hook_command() -> None:
    """Answer one Claude Code UserPromptSubmit hook event."""
    output = ""
    payload = ""
    try:
        # The limit starts before stdin is read: an input pipe left open must
        # not hold the prompt past it.
        limit = _limit()
        signal.signal(signal.SIGALRM, _expire)
        signal.setitimer(signal.ITIMER_REAL, limit + GRACE_SECONDS)
        payload = sys.stdin.read()
        # The run of `onex delegate` starts from the home folder with a clean
        # import path, as it did from the shell hook.
        os.environ.pop("PYTHONPATH", None)
        os.environ.pop("ONEX_CLI_SHOW_ALL_COMMANDS", None)
        with contextlib.suppress(OSError):
            os.chdir(Path.home())
        # Only the hook's answer may reach stdout; anything else printed on the
        # way would become Claude's context.
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            output = _answer(payload, limit)
    except _TimeLimit:
        signal.setitimer(signal.ITIMER_REAL, 0)
        _log("pass time_limit")
        _count_failure(payload, "time_limit")
    except Exception as error:  # the type only: a message can quote the prompt
        signal.setitimer(signal.ITIMER_REAL, 0)
        _log(f"pass error:{type(error).__name__}")
        _count_failure(payload, "error")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if output:
        click.echo(output, nl=False)
