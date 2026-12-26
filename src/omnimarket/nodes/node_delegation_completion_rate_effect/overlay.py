# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_delegation_completion_rate_effect: where the rows are read and where the row is appended, none in code.

Read from the injected settings store (OMN-27465), never from an overlay file or root. The
bounds, the window and the row words are the compute node's overlay (``node_delegation_completion_rate_compute``), loaded beside
this one. Nothing here has a default: an absent key refuses the load and names it.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_delegation_completion_rate import (
    ModelDelegationRateOverlay,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelLedgerAppendRoute

NODE_NAME = "node_delegation_completion_rate_effect"
COMPUTE_NODE_NAME = "node_delegation_completion_rate_compute"
_ENV_NAME = r"^[A-Za-z_][A-Za-z0-9_]*$"
_IDENT = r"^[A-Za-z_][A-Za-z0-9_-]*$"


class ModelDelegationEventsSource(BaseModel):
    """Where delegation_events is read: in its postgres container on the dev lane host, over ssh, in a read only transaction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh_host_env: str = Field(pattern=_ENV_NAME)
    compose_project: str = Field(pattern=_IDENT)
    service: str = Field(pattern=_IDENT)
    database: str = Field(pattern=_IDENT)
    db_user: str = Field(pattern=_IDENT)
    read_timeout_seconds: int = Field(ge=1)


class ModelDelegationProjectionSource(BaseModel):
    """The projection API read of the rows (OMN-18925). The address is the stored projection address; no login is needed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    max_pages: int = Field(ge=2)


class ModelDelegationRatePublish(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    actor: str = Field(min_length=1)


class ModelDelegationRateEffectOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    events_source: ModelDelegationEventsSource
    #: When set, the rate reads its rows here and not over ssh. The burn reading keeps the ssh source.
    projection: ModelDelegationProjectionSource | None = None
    ledger_append: ModelLedgerAppendRoute
    publish: ModelDelegationRatePublish


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelDelegationRateEffectOverlay:
    return load_store_setting(
        NODE_NAME, ModelDelegationRateEffectOverlay, environ, store=store
    )


def load_rate_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelDelegationRateOverlay:
    """The compute node's overlay: the window, the row words and the floor owner's bounds."""
    return load_store_setting(
        COMPUTE_NODE_NAME, ModelDelegationRateOverlay, environ, store=store
    )


__all__ = [
    "COMPUTE_NODE_NAME",
    "NODE_NAME",
    "ModelDelegationEventsSource",
    "ModelDelegationProjectionSource",
    "ModelDelegationRateEffectOverlay",
    "ModelDelegationRatePublish",
    "load_overlay",
    "load_rate_overlay",
]
