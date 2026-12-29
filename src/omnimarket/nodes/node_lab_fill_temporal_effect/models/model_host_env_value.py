# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One name read from the host's own env file (OMN-25590). The value is a secret: it prints as a mask."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, SecretStr


class ModelHostEnvValueRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    name: str


class ModelHostEnvValueResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Empty when the file is absent, readable by others, or does not hold the name.
    value: SecretStr = SecretStr("")
