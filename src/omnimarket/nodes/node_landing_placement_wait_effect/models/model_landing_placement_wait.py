# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the placement wait and not-placed classification."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict


class ModelLandingPlacementWaitRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    worker_dir: Path
    lease: Mapping[str, Any]
    engine_rc: int
    now: str
    log_text: str = ""


class ModelLandingPlacementWaitResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    cause: str
    kind: str = ""
    detail: str = ""
