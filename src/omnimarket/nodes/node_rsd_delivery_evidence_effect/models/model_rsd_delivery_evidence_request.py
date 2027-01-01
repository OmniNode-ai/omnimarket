# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Address one pull request. Callers cannot inject verdicts or source settings."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelRsdDeliveryEvidenceRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    repo: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$")
    number: int = Field(gt=0)
    # `onex node --input` hands over parsed JSON, where the id is a string.
    correlation_id: UUID = Field(strict=False)
