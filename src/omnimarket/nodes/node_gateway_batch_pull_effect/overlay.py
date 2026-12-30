# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The batch pull door's settings.

The topics, the bounds and the session topic are this node's contract defaults; a stored record of this node overrides
one key at a time. Who may call is not a setting of its own: the token verifier, the tenant registry and the request
header rules are the batch ingest door's record, read as it is, so the two directions can never disagree about a caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    load_overlay as load_batch_ingest_overlay,
)

NODE_NAME = "node_gateway_batch_pull_effect"
CONTRACT_PATH = Path(__file__).with_name("contract.yaml")


def contract_document() -> dict[str, object]:
    """This node's packaged contract."""
    raw: dict[str, object] = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return raw


def contract_defaults() -> dict[str, object]:
    """The ``overlay.defaults`` block of the contract."""
    overlay = contract_document()["overlay"]
    if not isinstance(overlay, dict) or not isinstance(overlay.get("defaults"), dict):
        raise TypeError(f"{CONTRACT_PATH} declares no overlay.defaults mapping")
    return dict(overlay["defaults"])


class ModelBatchPullSettings(BaseModel):
    """What a pull may read and how much of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topics: tuple[str, ...] = Field(min_length=1)
    session_topic: str = Field(min_length=1)
    response_topic: str = Field(min_length=1)
    attached_window_s: float = Field(gt=0)
    away_window_s: float = Field(gt=0)
    max_records: int = Field(ge=1)
    max_wait_s: float = Field(ge=0)
    max_response_bytes: int = Field(gt=0)
    max_cursor_chars: int = Field(gt=0)
    scan_records: int = Field(ge=1)
    max_inflight_pulls: int = Field(ge=1)
    max_inflight_pulls_per_tenant: int = Field(ge=1)

    @model_validator(mode="before")
    @classmethod
    def _over_the_contract(cls, data: object) -> object:
        return {**contract_defaults(), **data} if isinstance(data, Mapping) else data

    @model_validator(mode="after")
    def _canonical_topics(self) -> Self:
        if len(set(self.topics)) != len(self.topics):
            raise ValueError("topics repeat a topic")
        if any(topic.startswith("tenant-") for topic in self.topics):
            raise ValueError("a topic carries a tenant prefix; the door adds it")
        return self


def load_settings(environ: Mapping[str, str] | None = None) -> ModelBatchPullSettings:
    """This node's stored record over its contract defaults, or the defaults alone."""
    return load_store_setting(
        NODE_NAME,
        ModelBatchPullSettings,
        environ,
        default=ModelBatchPullSettings.model_validate({}),
    )


def load_caller_rules(
    environ: Mapping[str, str] | None = None,
) -> ModelBatchIngestOverlay:
    """The batch ingest door's record; raises NodeOverlayNotFoundError where that door is not configured."""
    return load_batch_ingest_overlay(environ)


__all__ = [
    "CONTRACT_PATH",
    "NODE_NAME",
    "ModelBatchPullSettings",
    "contract_defaults",
    "contract_document",
    "load_caller_rules",
    "load_settings",
]
