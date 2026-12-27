# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one input model of node_lab_fill_unit_reducer (OMN-28431)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitRequest


class ModelLabFillUnitEvent(BaseModel):
    """The fields of a planned or refused event, a unit receipt or a failure."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    work_unit_id: str = ""
    lane: str = ""
    ticket: str = ""
    command: ModelLabWorkUnitRequest | None = None
    host: str | None = None
    status: str | None = None
    exit_code: int | None = None
    error_message: str | None = None
    refused_reason: str | None = None
    taken_by: str | None = None
    #: A taken record's answer to a later command for the unit (OMN-28560).
    answer: str = ""
    #: The digest of the request a taken record or a result answers.
    request_digest: str = ""
    repo: str = ""
    commit_sha: str = ""
    target_host: str | None = None
    tick_now: int | None = None
    limit_seconds: int | None = None

    @property
    def plan_unit_key(self) -> str:
        """The row key the runtime reads before it calls the handler."""
        return self.work_unit_id


__all__: list[str] = ["ModelLabFillUnitEvent"]
