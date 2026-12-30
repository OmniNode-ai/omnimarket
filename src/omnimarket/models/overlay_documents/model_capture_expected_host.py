# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One host the capture silence watch expects to hear from (OMN-28247)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictStr


class ModelExpectedHost(BaseModel):
    """A canonical name and every other spelling the same machine emits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: StrictStr
    aliases: tuple[StrictStr, ...] = ()
