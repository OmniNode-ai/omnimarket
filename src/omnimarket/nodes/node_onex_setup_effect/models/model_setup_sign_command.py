# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex login` or `onex logout` run from the onex TUI, and how it ended (OMN-25070)."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

__all__ = [
    "LOGGED_LINES",
    "LOGIN_ARGV",
    "ModelSetupSignCommand",
    "ModelSetupSignCommandResult",
]

#: The sign-in that shows its link and its code.
LOGIN_ARGV: Final[tuple[str, ...]] = ("login", "--code")
#: How much of a command's output is kept for the DEBUG log.
LOGGED_LINES: Final = 20


class ModelSetupSignCommand(BaseModel):
    """The command of the TUI."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: Literal["login", "logout"]


class ModelSetupSignCommandResult(BaseModel):
    """What the TUI says of it, as keys of its words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["done", "failed", "unconfirmed"]
    words: str
    #: The words when it is the second failure in a row; the same when the cause is known.
    words_again: str
    #: What `onex logout` says of a connection of this computer that may go on; empty without one.
    own_computer: str = ""
