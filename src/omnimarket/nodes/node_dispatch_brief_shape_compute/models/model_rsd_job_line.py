# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order text a code job starts from, and the answer about its `rsd-job:` line."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelRsdJobLineRequest(BaseModel):
    """The whole order text, with the ticket and the repository the start names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    ticket: str | None = None
    repo: str | None = None


class ModelRsdJobLineResult(BaseModel):
    """`applies`: this is a code job. `reason`: why its line is refused, empty when it is accepted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    applies: bool
    kind: str
    reason: str
    detail: str
    live_fault: bool = False
