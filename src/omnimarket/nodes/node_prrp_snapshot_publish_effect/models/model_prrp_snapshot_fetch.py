# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the fetch step that fills the hook's snapshot file from the settings store."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelPrrpSnapshotFetchRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    destination: Path
    # The hook's own bound; a record or file older than this does not answer.
    max_age_hours: float = 24.0


class ModelPrrpSnapshotFetchResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["kept-local", "fetched", "refused"]
    detail: str = ""
    captured_at: str | None = None
