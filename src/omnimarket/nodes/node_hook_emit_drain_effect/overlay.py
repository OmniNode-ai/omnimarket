# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_hook_emit_drain_effect and the contract policy it adjusts (OMN-27480).

Found at ``<root>/node_hook_emit_drain_effect/overlay.yaml`` under a root in ``ONEX_SKILL_OVERLAY_ROOTS``. Every key is
optional: the contract's ``config.hook_emit_drain`` value stands without it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.nodes.node_hook_emit_drain_effect.models import ModelHookDrainPolicy

NODE_NAME = "node_hook_emit_drain_effect"
CONTRACT = Path(__file__).with_name("contract.yaml")


class ModelHookDrainOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    transport: str | None = None
    journal_dir: str | None = None
    batch_limit: int | None = Field(default=None, ge=1)
    poll_seconds: float | None = Field(default=None, gt=0)
    idle_poll_seconds: float | None = Field(default=None, gt=0)
    backoff_seconds: float | None = Field(default=None, ge=0)
    quarantine_after_failures: int | None = Field(default=None, ge=1)
    preserve_backlog: bool | None = None
    pending_read_deadline_seconds: float | None = Field(default=None, gt=0)


def contract_config() -> dict[str, object]:
    """The contract's ``config.hook_emit_drain`` section."""
    raw = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    section: dict[str, object] = raw["config"]["hook_emit_drain"]
    return section


def policy_from_contract() -> ModelHookDrainPolicy:
    config = contract_config()
    isolation = config["isolation"]
    cycle = config["cycle"]
    assert isinstance(isolation, dict)
    assert isinstance(cycle, dict)
    return ModelHookDrainPolicy.model_validate(
        {
            "record_classes": config["record_classes"],
            "backoff_seconds": isolation["backoff_seconds"],
            "quarantine_after_failures": isolation["quarantine_after_failures"],
            "quarantine_requires_peer_publish": isolation[
                "quarantine_requires_peer_publish"
            ],
            "batch_limit": cycle["batch_limit"],
            "ledger_append": {
                k: v
                for k, v in dict(config["ledger_append"]).items()  # type: ignore[call-overload]
                if k != "command_topic"
            },
        }
    )


def apply_overlay(
    policy: ModelHookDrainPolicy, overlay: ModelHookDrainOverlay
) -> ModelHookDrainPolicy:
    changes = {
        key: value
        for key, value in {
            "batch_limit": overlay.batch_limit,
            "backoff_seconds": overlay.backoff_seconds,
            "quarantine_after_failures": overlay.quarantine_after_failures,
        }.items()
        if value is not None
    }
    return policy.model_copy(update=changes)


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelHookDrainOverlay:
    try:
        return load_structured_overlay(NODE_NAME, ModelHookDrainOverlay, environ)
    except NodeOverlayNotFoundError:
        return ModelHookDrainOverlay()
