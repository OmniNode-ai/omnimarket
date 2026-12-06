# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request the provision handler takes: the verified subject, nothing from the body."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_bearer_subject import ModelBearerSubject


class ModelAuthProvisionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: ModelBearerSubject


__all__: list[str] = ["ModelAuthProvisionRequest"]
