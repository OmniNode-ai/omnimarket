# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab hook forwarder's intake and release (OMN-27000 phase 2).

Intake: each record of the lab broker's hook event topic whose ``host`` the settings name is written to the
forwarder's ``held/`` spool, value unchanged (full payload, no redaction step, RULING 2026-12-06T22:19:23Z);
the broker offsets are saved only after the records are on disk. Every other record is skipped.

Release (handler_hook_cloud_forward_release): the route of the host that sent a held record decides whether it
goes to the door.
The outbox is drained to the door by the hook cloud sender's own handler, keyed by the hook event's id.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from omnimarket.models.model_hook_cloud_forward import (
    ModelSourceRead,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)


def lab_event_key(raw: bytes) -> str:
    """The hook event's own id: the ``event_id`` of the lab record (a ModelClaudeHookEvent)."""
    document = json.loads(raw)
    if isinstance(document, dict) and isinstance(document.get("event_id"), str):
        return str(document["event_id"])
    raise ValueError("record carries no event id")


def emitted_at(raw: bytes) -> float | None:
    """The hook's ``emitted_at`` as epoch seconds, or ``None`` when the record names none."""
    try:
        document = json.loads(raw)
    except ValueError:
        return None
    value = document.get("emitted_at") if isinstance(document, dict) else None
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class HandlerHookCloudForward:
    """Keeps the named hosts' hook events on disk and releases them as the route says."""

    def __init__(self, spool: ForwardSpool) -> None:
        self._spool = spool

    def intake(
        self, read: ModelSourceRead, topic: str, hosts: tuple[str, ...]
    ) -> tuple[int, int]:
        """Write the named hosts' records to ``held/``, then save the offsets. Returns (kept, unreadable)."""
        self._spool.ensure()
        wanted = frozenset(hosts)
        kept = unreadable = 0
        for record in read.records:
            try:
                document = json.loads(record.value)
            except ValueError:
                unreadable += 1
                continue
            if not isinstance(document, dict) or document.get("host") not in wanted:
                continue
            self._spool.hold(record.partition, record.offset, record.value)
            kept += 1
        self._spool.sync()
        if read.next_offsets:
            self._spool.write_offsets(topic, read.next_offsets)
        return kept, unreadable

    @property
    def outbox_dir(self) -> Path:
        return self._spool.outbox.directory


__all__ = [
    "HandlerHookCloudForward",
    "emitted_at",
    "lab_event_key",
]
