# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One call of the pool's command line, before and after parsing. No value here is a token."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPoolCommandLineRequest(BaseModel):
    """The words of one call, after the module name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: tuple[str, ...]


class ModelPoolCommandLineResult(BaseModel):
    """Every value the call's verb takes, by name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    values: dict[str, str | float | bool | None]


__all__ = ["ModelPoolCommandLineRequest", "ModelPoolCommandLineResult"]
