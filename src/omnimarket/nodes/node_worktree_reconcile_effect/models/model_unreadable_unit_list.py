# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored list of system units whose environment file the run user may not read (OMN-28167)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

_UNIT_NAME = r"^[A-Za-z0-9_][A-Za-z0-9_.@:\\-]*\.service$"


class ModelUnreadableUnitList(BaseModel):
    """System unit names passed over when their environment file cannot be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    units_with_unreadable_environment: tuple[
        Annotated[str, Field(pattern=_UNIT_NAME)], ...
    ] = ()


__all__ = ["ModelUnreadableUnitList"]
