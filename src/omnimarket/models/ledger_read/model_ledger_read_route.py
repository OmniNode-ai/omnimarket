# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a node reads rows of the work record: the routes an overlay may declare, shared by the nodes that read it."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLedgerReadRoute(BaseModel):
    """How rows are read: the ledger file and its rolls, or a configured read command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_seconds: int = Field(ge=1)
    row_limit: int = Field(ge=1)


class ModelFileLedgerReadRoute(ModelLedgerReadRoute):
    """Read a live ledger file and optionally its sibling archive directory."""

    route: Literal["file"]
    path_env: str = Field(min_length=1)
    archive_subdir: str | None = None


class ModelCommandLedgerReadRoute(ModelLedgerReadRoute):
    """Read typed query responses from the command named in the overlay."""

    route: Literal["command"]
    command_env: str = Field(min_length=1)
