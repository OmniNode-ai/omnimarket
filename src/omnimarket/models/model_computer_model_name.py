# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One model name before and after the rule for what a computer sends (OMN-28737 AC10)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

LONGEST_MODEL_NAME = 200


class ModelComputerModelName(BaseModel):
    """A model as the computer calls it. It may be a file path."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: str


class ModelComputerModelNameToSend(BaseModel):
    """The name that may go up, or None when the model is left out."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None
