# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One repository-and-branch row of the required-contexts projection, shared by its writer and its read node (OMN-26316)."""

from __future__ import annotations

import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ModelRequiredContextsRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    branch: str
    contexts: tuple[str, ...]
    audited_at: datetime

    def contexts_json(self) -> str:
        return json.dumps(list(self.contexts), separators=(",", ":"))


__all__ = ["ModelRequiredContextsRow"]
