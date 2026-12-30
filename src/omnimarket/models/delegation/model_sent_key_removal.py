# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the shared handler that cuts sent keys (OMN-28736)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: How a provider masks the middle of a key: "sk-proj-...WxYz", "fw_Q7a****9Zk2".
MASK_JOIN = r"(?:\.{2,}|\u2026|\*+)"


class ModelSentKeyRemovalRequest(BaseModel):
    """What the server answered, and the keys the call was made with.

    It is made and read inside one process and never published, because it holds keys. So
    neither its text form nor an error about it shows what it holds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    value: Any = Field(..., repr=False)
    secrets: tuple[str, ...] = Field(..., repr=False)


class ModelSentKeyRemovalResult(BaseModel):
    """The same answer without the keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Any = Field(..., repr=False)
