# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Journal this node's own records in the hook emit journal.

Each goes in the same atomic envelope the session barrier uses, under an event type the emit
registry declares as owned by this node, and the resident drainer delivers it. A write costs
the hook no bus round trip.

An additive call's miss record (OMN-22016, TC.11) is the profile, the reason and the elapsed
time and nothing else, under ``additive.miss``.

The restore measure command (OMN-27492) is queued under ``compaction.restore.requested`` after
a compaction restore. It carries what the recovery path holds: the session, the time and the
injected text. It holds no ledger rows and no precompact or compact item, so its consumer reads
it INCOMPLETE and publishes no share. A restore that injected no block carries no restore event.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from uuid import uuid4

import yaml

from omnimarket.models.claude_code_binding import ModelAdditiveMissRecord
from omnimarket.nodes.node_claude_code_hook_adapter_effect.handlers.handler_session_barrier_journal import (
    JOURNAL_DIR_ENV,
    STATE_DIR_ENV,
)

MISS_EVENT_TYPE = "additive.miss"
RESTORE_EVENT_TYPE = "compaction.restore.requested"
# The consumer's contract holds the overlay its caller resolves into the request.
_RESTORE_CONSUMER = "omnimarket.nodes.node_compaction_loss_compute"


class AdditiveMissJournal:
    """Each call writes one envelope file; nothing else is written."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        time_ns: Callable[[], int] = time.time_ns,
    ) -> None:
        self._environ = os.environ if environ is None else environ
        self._time_ns = time_ns

    def journal(self, record: ModelAdditiveMissRecord, correlation_id: str) -> None:
        self._write(MISS_EVENT_TYPE, record.model_dump(mode="json"), correlation_id)

    def journal_restore(
        self, session_id: str, compaction_id: str, injected_text: str | None
    ) -> None:
        now = datetime.now(UTC).isoformat()
        contract = resources.files(_RESTORE_CONSUMER).joinpath("contract.yaml")
        overlay = yaml.safe_load(contract.read_text(encoding="utf-8"))["config"]
        payload: dict[str, object] = {
            "session_id": session_id,
            "compaction_id": compaction_id,
            "compacted_at": now,
            "overlay": overlay["compaction_restore"],
        }
        if injected_text is not None:
            payload["restored"] = {
                "session_id": session_id,
                "restored_at": now,
                "injected_text": injected_text,
            }
        self._write(RESTORE_EVENT_TYPE, payload, compaction_id)

    def _write(
        self, event_type: str, payload: dict[str, object], correlation_id: str
    ) -> None:
        journal_dir = self._journal_dir()
        journal_dir.mkdir(parents=True, exist_ok=True)
        event_id = str(uuid4())
        name = f"{self._time_ns():020d}_{event_id}.json"
        temporary = journal_dir / f".{name}.tmp"
        temporary.write_text(
            json.dumps(
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "payload": payload,
                    "correlation_id": correlation_id,
                    "queued_at": datetime.now(UTC).isoformat(),
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(temporary, journal_dir / name)

    def _journal_dir(self) -> Path:
        if directory := self._environ.get(JOURNAL_DIR_ENV):
            return Path(directory)
        if state_dir := self._environ.get(STATE_DIR_ENV):
            return Path(state_dir) / "hook_emit_journal"
        return Path.home() / ".onex_state" / "hook_emit_journal"
