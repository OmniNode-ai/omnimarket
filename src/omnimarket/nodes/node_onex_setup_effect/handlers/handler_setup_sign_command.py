# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run `onex login` or `onex logout` for the onex TUI and say how it ended (OMN-25070)."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Iterable
from typing import Final, Protocol

from omnimarket.nodes.node_onex_setup_effect.models.model_setup_sign_command import (
    LOGGED_LINES,
    LOGIN_ARGV,
    ModelSetupSignCommand,
    ModelSetupSignCommandResult,
)

__all__ = ["HandlerSetupSignCommand", "ProtocolCommandStream"]

#: The log of the onex TUI, which these lines belong to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")

#: `onex logout` exits 0 with this when only this machine is known to be signed out.
_UNCONFIRMED: Final = (
    "The sign-out was done on this machine, but the server-side sign-out "
    "could not be confirmed:"
)

#: `onex logout` begins a line so only when the cloud may still count this computer as connected.
_OWN_COMPUTER: Final = "This computer "


class ProtocolCommandStream(Protocol):
    """Runs one onex command and hands over its output line by line."""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        """The exit code."""
        raise NotImplementedError


class HandlerSetupSignCommand:
    """One sign-in or sign-out. Its raw words go to the DEBUG log only."""

    async def handle(
        self,
        request: ModelSetupSignCommand,
        runner: ProtocolCommandStream,
        log_failed: Callable[[str, int, Iterable[str]], None],
        cause_of: Callable[[str], str | None],
    ) -> ModelSetupSignCommandResult:
        """Run it to its end; a cancel goes through."""
        login = request.command == "login"
        said: deque[str] = deque(maxlen=LOGGED_LINES)
        try:
            code = await runner.stream(
                LOGIN_ARGV if login else (request.command,), said.append
            )
            failed = bool(code)
            if failed:
                log_failed(request.command, code, said)
        except OSError:
            _LOG.debug("onex %s could not start", request.command, exc_info=True)
            failed = True
        if failed:
            words = "login_failed" if login else "logout_failed"
            cause = cause_of("\n".join(said)) if login else None
            if cause:  # A23 f8 (AC134): the cause, in the same words as the gate's
                words = cause.replace("gate_failed_", "login_failed_")
            return ModelSetupSignCommandResult(
                outcome="failed",
                words=words,
                words_again=words if cause else f"{words}_again",
            )
        line = next((x for x in said if x.startswith(_UNCONFIRMED)), "")
        if line:
            _LOG.debug("onex logout: %s", line)
            words = "logout_unconfirmed"
        else:
            words = "signed_in_toast" if login else "signed_out_toast"
        return ModelSetupSignCommandResult(
            outcome="unconfirmed" if line else "done",
            words=words,
            words_again=words,
            own_computer=""
            if login
            else next((x for x in said if x.startswith(_OWN_COMPUTER)), ""),
        )
