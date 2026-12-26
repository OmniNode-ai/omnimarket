# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored connection limit of each database pool (OMN-19415).

A pool that opens the shared database reads the overlay
``runtime_database_connection_limits`` when it opens: one entry per service,
holding ``max_connections``. A pool with no entry refuses to open. The numbers
live in the settings store; none stands here.

The types are strict: the setter stores the value as given, and a pool refuses a
limit that is not an integer.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, RootModel, StringConstraints

ServiceName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class ModelDatabaseConnectionLimitEntry(BaseModel):
    """One service's pool limit."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    max_connections: int = Field(ge=1)


class ModelDatabaseConnectionLimitsOverlay(
    RootModel[dict[ServiceName, ModelDatabaseConnectionLimitEntry]]
):
    """The whole document: service name to limit, at least one entry."""

    root: dict[ServiceName, ModelDatabaseConnectionLimitEntry] = Field(min_length=1)


__all__ = [
    "ModelDatabaseConnectionLimitEntry",
    "ModelDatabaseConnectionLimitsOverlay",
]
