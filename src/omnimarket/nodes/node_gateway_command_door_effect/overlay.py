# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door's settings: queue bounds default in the contract, claims and tenants come from the settings store.

Ruling 2026-12-11T22:33:08Z: no overlay entry. ``limits`` are the contract's ``overlay.defaults`` (a stored value
overrides one key at a time); ``claims`` and ``tenants`` are the contract's ``overlay.store_refs`` and have no default.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import overload

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
)
from omnimarket.models.model_gateway_tenant import (
    ModelTenantBinding,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelClaimsOverlay,
)

NODE_NAME = "node_gateway_command_door_effect"
OVERLAY_FILE_ENV = "GATEWAY_COMMAND_DOOR_OVERLAY_FILE"
_CONTRACT = Path(__file__).with_name("contract.yaml")


def contract_limits() -> dict[str, object]:
    """The ``overlay.defaults.limits`` block of this node's packaged contract."""
    raw = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return dict(raw["overlay"]["defaults"]["limits"])


class ModelCommandLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_body_bytes: int = Field(gt=0)
    max_wait_s: float = Field(gt=0)
    lease_s: float = Field(gt=0)
    result_ttl_s: float = Field(gt=0)
    max_pending_per_runtime: int = Field(gt=0)
    max_stored_commands: int = Field(gt=0)
    allowed_kinds: tuple[str, ...] = Field(min_length=1)


class ModelCommandDoorDefaults(BaseModel):
    """What the door runs on when no overlay document exists: the contract's own default limits, no tenants, no claims."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limits: ModelCommandLimits

    @classmethod
    def from_contract(cls) -> ModelCommandDoorDefaults:
        return cls(limits=ModelCommandLimits.model_validate(contract_limits()))


class ModelCommandDoorOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: ModelClaimsOverlay
    tenants: tuple[ModelTenantBinding, ...] = Field(min_length=1)
    limits: ModelCommandLimits

    @model_validator(mode="before")
    @classmethod
    def _contract_limits(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        given = data.get("limits")
        if given is not None and not isinstance(given, Mapping):
            return data
        return {**data, "limits": {**contract_limits(), **(given or {})}}

    @model_validator(mode="after")
    def _registry(self) -> ModelCommandDoorOverlay:
        ids = [t.tenant_id for t in self.tenants]
        if len(set(ids)) != len(ids):
            raise ValueError("tenants repeat a tenant_id")
        return self


@overload
def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    store: ProtocolOverlayStore | None = None,
    default: None = None,
) -> ModelCommandDoorOverlay: ...


@overload
def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    store: ProtocolOverlayStore | None = None,
    default: ModelCommandDoorDefaults,
) -> ModelCommandDoorOverlay | ModelCommandDoorDefaults: ...


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    store: ProtocolOverlayStore | None = None,
    default: ModelCommandDoorDefaults | None = None,
) -> ModelCommandDoorOverlay | ModelCommandDoorDefaults:
    """The overlay document when one exists; ``default`` when none does (a document that exists but is invalid still refuses)."""
    env = os.environ if environ is None else environ
    if store is None and env.get(KIND_INPUT, "").strip():
        store = build_overlay_store(env)
    try:
        return load_structured_overlay(
            NODE_NAME,
            ModelCommandDoorOverlay,
            environ,
            explicit=explicit,
            file_env=OVERLAY_FILE_ENV,
            store=store,
        )
    except NodeOverlayNotFoundError:
        if default is None:
            raise
        return default


__all__ = [
    "NODE_NAME",
    "OVERLAY_FILE_ENV",
    "ModelCommandDoorDefaults",
    "ModelCommandDoorOverlay",
    "ModelCommandLimits",
    "contract_limits",
    "load_overlay",
]
