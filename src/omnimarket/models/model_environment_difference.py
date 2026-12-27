"""Models for node_environment_difference_compute (OMN-28199).

Rows carry names and environment groupings only: no image digest, variable
value, secret name, secret key or store address.
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EnumDeployEnvironment(StrEnum):
    CLOUD_DEV = "cloud_dev"
    STAGING = "staging"
    TEST = "test"
    PRODUCTION = "production"


class EnumEnvironmentDifferenceKind(StrEnum):
    IMAGE_DIGEST = "image_digest"
    VARIABLE_NAME = "variable_name"
    SECRET_REFERENCE = "secret_reference"
    SECRET_STORE_MAPPING = "secret_store_mapping"
    MIGRATION_BUNDLE = "migration_bundle"


class EnumEnvironmentDifferenceStatus(StrEnum):
    COMPARED = "compared"
    ERROR = "error"


class ModelDeclaredEnvironmentDifference(BaseModel):
    """One configured, expected difference.

    A row of the same kind and subject is declared when, with the named
    environments set aside, the remaining environments all agree.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumEnvironmentDifferenceKind
    subject: str = Field(..., min_length=1, description="Exact row subject.")
    environments: list[EnumDeployEnvironment] = Field(
        ...,
        min_length=1,
        max_length=len(EnumDeployEnvironment) - 1,
        description="Environments expected to stand apart.",
    )
    reason: str = Field(..., min_length=1)


class ModelEnvironmentDifferenceRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    correlation_id: UUID | None = Field(default=None)
    manifests: dict[EnumDeployEnvironment, str] = Field(
        ...,
        repr=False,
        description="Rendered multi-document manifest text per environment.",
    )
    declared_differences: list[ModelDeclaredEnvironmentDifference] = Field(
        default_factory=list
    )

    @field_validator("manifests")
    @classmethod
    def _require_every_environment(
        cls, value: dict[EnumDeployEnvironment, str]
    ) -> dict[EnumDeployEnvironment, str]:
        missing = [env.value for env in EnumDeployEnvironment if env not in value]
        if missing:
            raise ValueError("manifests missing for: " + ", ".join(missing))
        return value


class ModelEnvironmentDifferenceRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: EnumEnvironmentDifferenceKind
    subject: str = Field(..., min_length=1)
    present_in: list[EnumDeployEnvironment]
    absent_in: list[EnumDeployEnvironment]
    environment_groups: list[list[EnumDeployEnvironment]] = Field(
        description="Present environments, grouped by identical state."
    )
    declared: bool


class ModelEnvironmentDifferenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumEnvironmentDifferenceStatus
    correlation_id: UUID | None = Field(default=None)
    rows: list[ModelEnvironmentDifferenceRow] = Field(default_factory=list)
    difference_count: int | None = Field(
        default=None, description="None when nothing could be compared."
    )
    undeclared_count: int | None = Field(
        default=None, description="None when nothing could be compared."
    )
    error: str | None = Field(default=None)


__all__ = [
    "EnumDeployEnvironment",
    "EnumEnvironmentDifferenceKind",
    "EnumEnvironmentDifferenceStatus",
    "ModelDeclaredEnvironmentDifference",
    "ModelEnvironmentDifferenceRequest",
    "ModelEnvironmentDifferenceResult",
    "ModelEnvironmentDifferenceRow",
]
