# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex login` or `onex logout` run from the onex TUI, and how it ended (OMN-25070)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__ = ["ModelSetupSignCommand", "ModelSetupSignCommandResult"]


class ModelSetupSignCommand(BaseModel):
    """The command of the TUI and the arguments of onex that run it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: Literal["login", "logout"]
    argv: tuple[str, ...]
    #: How much of its output is kept for the DEBUG log.
    kept_lines: int


class ModelSetupSignCommandResult(BaseModel):
    """What the TUI says of it, as keys of its words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["done", "failed", "unconfirmed"]
    words: str
    #: The words when it is the second failure in a row; the same when the cause is known.
    words_again: str
