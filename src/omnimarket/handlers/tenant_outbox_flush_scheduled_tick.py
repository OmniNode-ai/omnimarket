# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant outbox flush pass, composed here for the scheduled tick.

run_tenant_outbox_flush_tick reads the flush node's own overlay (store and bus), builds the flush handler from it with the contract's publish topic, runs one pass with that overlay's batch limit, then closes what it opened. A close that fails writes only its exception type to stderr. It answers failed for every outcome other than flushed or nothing-to-flush, with the outcome value and detail as text. Overlay and pass exceptions propagate for the scheduled node to classify. Owning the composition here keeps the scheduled node from importing another node's private model or handler package.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import NamedTuple
from uuid import uuid4

from omnimarket.nodes.node_tenant_outbox_flush_effect.handlers.handler_tenant_outbox_flush import (
    publish_topic_from_contract,
)
from omnimarket.nodes.node_tenant_outbox_flush_effect.models.model_tenant_outbox_flush import (
    EnumTenantOutboxFlushOutcome,
    ModelTenantOutboxFlushCommand,
)
from omnimarket.nodes.node_tenant_outbox_flush_effect.overlay import (
    build_flush,
    load_overlay,
)

_OK_OUTCOMES = frozenset(
    {
        EnumTenantOutboxFlushOutcome.FLUSHED,
        EnumTenantOutboxFlushOutcome.NOTHING_TO_FLUSH,
    }
)


class ModelTenantOutboxFlushTickOutcome(NamedTuple):
    """One flush pass: the typed answer."""

    failed: bool
    detail: str


async def run_tenant_outbox_flush_tick(
    *, environ: Mapping[str, str] | None
) -> ModelTenantOutboxFlushTickOutcome:
    """Read the flush node's overlay, connect, run one pass, close what was opened."""
    overlay = load_overlay(environ)
    handler, closers = build_flush(overlay, topic=publish_topic_from_contract())
    try:
        result = await handler.handle(
            ModelTenantOutboxFlushCommand(
                command_id=uuid4(), batch_limit=overlay.batch_limit
            )
        )
    finally:
        for close in closers:
            try:
                await close()
            except Exception as exc:
                sys.stderr.write(f"close failed: {type(exc).__name__}\n")
    return ModelTenantOutboxFlushTickOutcome(
        failed=result.outcome not in _OK_OUTCOMES,
        detail=f"{result.outcome.value}: {result.detail}",
    )


__all__: list[str] = [
    "ModelTenantOutboxFlushTickOutcome",
    "run_tenant_outbox_flush_tick",
]
