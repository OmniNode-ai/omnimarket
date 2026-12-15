# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One knowledge base document: its path and full text."""

from pydantic import BaseModel, ConfigDict


class ModelKbDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    text: str
