# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation cloud forwarder's intake (OMN-27910).

Each record of a runtime's delegation terminal topic is a ModelEventEnvelope as the runtime published it. A record
is carried only when its tenant is the one tenant the settings name: the envelope's ``tenant_id`` and the payload's
``tenant_id`` are both producer stamps, so a record that names the tenant in one and another tenant in the other is
not carried, nor is a record that names no tenant at all. The door then binds the tenant from the token alone, so
this check is what keeps another tenant's run on a shared broker out of this tenant's cloud topic.

A carried record goes, value unchanged, into the source topic's own outbox (one forward spool per topic, so the
door topic of every record in an outbox is its source topic), and the broker offsets are saved only after the
records are on disk. The outbox is drained to the door by the hook cloud sender's own handler, keyed by the
envelope's id.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from omnimarket.nodes.node_delegation_cloud_forward_effect.models.model_delegation_cloud_forward import (
    ModelDelegationIntake,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ModelSourceRead,
)


def _tenant_text(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return str(UUID(text))
    except ValueError:
        return text.lower()


def record_tenant(document: dict[str, Any]) -> str | None:
    """The one tenant a delegation terminal names, or ``None`` when it names none or two different ones."""
    stamps = {_tenant_text(document.get("tenant_id"))}
    payload = document.get("payload")
    if isinstance(payload, dict):
        stamps.add(_tenant_text(payload.get("tenant_id")))
    stamps.discard(None)
    if len(stamps) != 1:
        return None
    return stamps.pop()


def terminal_key(raw: bytes) -> str:
    """The terminal's own id: the envelope's ``envelope_id``, else its ``correlation_id``."""
    document = json.loads(raw)
    if isinstance(document, dict):
        for name in ("envelope_id", "correlation_id"):
            value = document.get(name)
            if isinstance(value, str) and value:
                return value
    raise ValueError("record carries no envelope id or correlation id")


def topic_spool(root: Path, topic: str) -> ForwardSpool:
    """The forward spool of one source topic: its own outbox, so every record in it goes to the door under that topic."""
    return ForwardSpool(root / topic)


class HandlerDelegationCloudForward:
    """Keeps one tenant's delegation terminals on disk, one outbox per source topic."""

    def intake(
        self, root: Path, read: ModelSourceRead, topic: str, tenant_id: UUID
    ) -> ModelDelegationIntake:
        """Write the tenant's records to the topic's outbox, then save the offsets."""
        spool = topic_spool(root, topic)
        spool.ensure()
        wanted = str(tenant_id)
        kept = other = unattributed = unreadable = 0
        for record in read.records:
            try:
                document = json.loads(record.value)
            except ValueError:
                unreadable += 1
                continue
            if not isinstance(document, dict):
                unreadable += 1
                continue
            tenant = record_tenant(document)
            if tenant is None:
                unattributed += 1
                continue
            if tenant != wanted:
                other += 1
                continue
            spool.release(spool.hold(record.partition, record.offset, record.value))
            kept += 1
        spool.sync()
        if read.next_offsets:
            spool.write_offsets(topic, read.next_offsets)
        return ModelDelegationIntake(
            kept=kept,
            other_tenant=other,
            unattributed=unattributed,
            unreadable=unreadable,
        )


__all__ = [
    "HandlerDelegationCloudForward",
    "record_tenant",
    "terminal_key",
    "topic_spool",
]
