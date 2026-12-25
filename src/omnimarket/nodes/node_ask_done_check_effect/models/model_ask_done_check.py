# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, verdicts and overlay of node_ask_done_check_effect."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_ask_done_check_request import (
    ModelAskDoneCheckRequest,
    ModelAskToCheck,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
    ModelLedgerAppendRoute,
)


class EnumCheckVerdict(StrEnum):
    """TRUE closes the ask; FALSE keeps it open; UNKNOWN is a check that could not read."""

    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


class ModelAskCheckVerdict(BaseModel):
    """One ask's done-check verdict and the ledger row that records it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_id: str
    done_check: str
    verdict: EnumCheckVerdict
    reason: str
    row: str
    written: Literal["yes", "no", "failed"]


class ModelAskDoneCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdicts: tuple[ModelAskCheckVerdict, ...]
    # Set only when the deployment cannot be read; the runtime's failure-terminal guard then
    # publishes the result on the failed topic. None on every checked request.
    terminal_failure_cause: str | None = None


class ModelFloorRoute(BaseModel):
    """The floor's JSON: the URL is deployment data, read from the variable this names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url_env: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1, le=120)
    max_age_seconds: int = Field(ge=1)


class ModelAskDoneCheckOverlay(BaseModel):
    """Every deployment fact; no key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    floor: ModelFloorRoute
    read: ModelCommandLedgerReadRoute
    append: ModelLedgerAppendRoute


__all__ = [
    "EnumCheckVerdict",
    "ModelAskCheckVerdict",
    "ModelAskDoneCheckOverlay",
    "ModelAskDoneCheckRequest",
    "ModelAskDoneCheckResult",
    "ModelAskToCheck",
    "ModelFloorRoute",
]
