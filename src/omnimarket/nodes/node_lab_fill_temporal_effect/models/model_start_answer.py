# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a placement's answer says about the host, apart from the line: the request and the result (OMN-27720)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelStartAnswerRequest(BaseModel):
    """One placement run's exit code and output, and the reason a released line would carry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    output: str
    reason: str = ""


class ModelStartAnswer(BaseModel):
    """Whether the host, not the line, is why nothing started; a released line spends no attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    released: bool = False
    reason: str = ""
    stops_run: bool = False
    #: The line waits one retry delay first: the host's cap stays full for a while.
    waits: bool = False
