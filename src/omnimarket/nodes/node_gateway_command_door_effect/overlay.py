# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door's overlay: the token verifier, the tenant registry and the queue bounds, all values and no defaults."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelTenantBinding,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelClaimsOverlay,
)

NODE_NAME = "node_gateway_command_door_effect"
OVERLAY_FILE_ENV = "GATEWAY_COMMAND_DOOR_OVERLAY_FILE"


class ModelCommandLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_body_bytes: int = Field(gt=0)
    max_wait_s: float = Field(gt=0)
    lease_s: float = Field(gt=0)
    result_ttl_s: float = Field(gt=0)
    max_pending_per_runtime: int = Field(gt=0)
    max_stored_commands: int = Field(gt=0)
    allowed_kinds: tuple[str, ...] = Field(min_length=1)


class ModelCommandDoorOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: ModelClaimsOverlay
    tenants: tuple[ModelTenantBinding, ...] = Field(min_length=1)
    limits: ModelCommandLimits

    @model_validator(mode="after")
    def _registry(self) -> ModelCommandDoorOverlay:
        ids = [t.tenant_id for t in self.tenants]
        if len(set(ids)) != len(ids):
            raise ValueError("tenants repeat a tenant_id")
        return self


def load_overlay(
    environ: Mapping[str, str] | None = None, *, explicit: object | None = None
) -> ModelCommandDoorOverlay:
    return load_structured_overlay(
        NODE_NAME,
        ModelCommandDoorOverlay,
        environ,
        explicit=explicit,
        file_env=OVERLAY_FILE_ENV,
    )


__all__ = [
    "NODE_NAME",
    "OVERLAY_FILE_ENV",
    "ModelCommandDoorOverlay",
    "ModelCommandLimits",
    "load_overlay",
]
