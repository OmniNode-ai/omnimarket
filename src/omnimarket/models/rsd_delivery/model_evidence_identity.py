# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The identity and the people of one change, as the sources hold them."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_evidence_reading import ModelSourceReading


class ChangeState(StrEnum):
    """One closed set of the protocol."""

    open = "open"
    merged = "merged"
    closed_without_merge = "closed_without_merge"


class ModelIdentity(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    head_source_one: ModelSourceReading
    head_source_two: ModelSourceReading
    head_after: ModelSourceReading
    base: str | None
    ticket_candidates: tuple[str, ...]
    draft: bool
    state: ChangeState
    merge_revision: str | None


class ModelPeople(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    writer_lane: str | None
    owner_candidates: tuple[str, ...]
