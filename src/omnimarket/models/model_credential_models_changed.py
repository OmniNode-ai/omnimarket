# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The models-only change of a saved provider key, as it arrives on the bus."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SECRET_SHAPED_KEYS = ("value", "key_value", "secret", "api_key")


class ModelCredentialModelsChangedEvent(BaseModel):
    """Wire shape of ``credential-models-changed``.

    ``expected_version`` is the version of the key's own catalog row. The model
    list follows the rule a registration follows.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    tenant_id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    api_key_ref: str = Field(min_length=1)
    models: list[str] = Field(min_length=1)
    expected_version: int = Field(strict=True, gt=0)

    @model_validator(mode="before")
    @classmethod
    def refuse_secret_shaped_fields(cls, data: object) -> object:
        if isinstance(data, dict) and any(key in data for key in SECRET_SHAPED_KEYS):
            raise ValueError("payload carries a secret-shaped field")
        return data

    @field_validator("models")
    @classmethod
    def distinct_provider_ids(cls, models: list[str]) -> list[str]:
        if any(not model.strip() or len(model) > 200 for model in models) or len(
            set(models)
        ) != len(models):
            raise ValueError("models must be distinct, nonempty provider IDs")
        return models
