# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the orphan-CLAIM judge (OMN-20655).

The morning tick has already read the ledger rows and how the fire ended; it hands them over
as facts. The judge reads no file, no clock and no bus.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__: list[str] = ["ModelCloserOrphanClaimRequest", "ModelCloserOrphanClaimResult"]


class ModelCloserOrphanClaimRequest(BaseModel):
    """One fire as the morning tick saw it, with the ledger rows to read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow: str
    phase: str
    exit_code: int
    duration_s: int
    fire_id: str
    stamp: str
    run_log: str
    ledger_lines: tuple[str, ...] = ()


class ModelCloserOrphanClaimResult(BaseModel):
    """What the tick does about the fire's CLAIM: nothing, or append `rows`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["not_applicable", "no_run_key", "no_open_claim", "terminalize"]
    run_key: str | None = None
    rows: str = ""
