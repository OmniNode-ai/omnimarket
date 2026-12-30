# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lab work command as it arrives at its host, and what the host does with it (OMN-28708)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_lab_place_admission import EnumLabPlaceVerdict
from omnimarket.models.model_lab_work_unit import LabUnitRefusal


class ModelLabPlaceArrivalRequest(BaseModel):
    """The facts of one arriving command addressed to this host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The command's envelope id, empty when it has none.
    command_id: str
    #: The token of a ``start_now`` request, None for an ordinary one.
    start_now: str | None
    #: The queued message, by identity: the place it takes is left by the same one.
    message_key: int


class ModelLabPlaceArrivalResult(BaseModel):
    """The verdict and, for a refusal, the word it is told with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumLabPlaceVerdict
    refusal: LabUnitRefusal | None = None


__all__ = ["ModelLabPlaceArrivalRequest", "ModelLabPlaceArrivalResult"]
