# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27480: the hook journal drains by priority class, one record at a time.

Exemplar: tests/nodes/node_hook_drain_probe_compute (golden and error chains over a handler with injected ports).
The journal is an in-memory ProtocolHookJournal; the append outbox is the real one of
omnimarket.handlers.bus_binding.outbox; every broker publish is a test-side wrapper that can raise TimeoutError.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.bus_binding import outbox
from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_hook_emit_drain_effect.handlers.handler_hook_emit_drain import (
    HandlerHookEmitDrain,
)
from omnimarket.nodes.node_hook_emit_drain_effect.models import (
    ModelHookDrainAttemptState,
    ModelHookDrainPolicy,
    ModelHookDrainRequest,
    ModelHookJournalRecord,
)

T0 = datetime(2026, 12, 12, 18, 0, tzinfo=UTC)


def _policy(**over: object) -> ModelHookDrainPolicy:
    base: dict[str, object] = {
        "record_classes": [
            {
                "name": "operator_prompt",
                "event_types": ["prompt.submitted"],
                "priority": 0,
                "sink": "ledger_append",
            },
            {
                "name": "telemetry",
                "event_types": ["*"],
                "priority": 100,
                "sink": "event_emit",
            },
        ],
        "backoff_seconds": 30,
        "quarantine_after_failures": 5,
        "batch_limit": 200,
        "ledger_append": {
            "lane": "operator-capture",
            "kind": "raw",
            "row_template": "STATUS lane={lane} kind={kind} session={session_id} said={said_at} prompt_id={prompt_id} part={n}/{m} {text}",
            "row_cap_chars": 400,
            "requested_by_lane": "hook-emit-drain",
            "requesting_host": "test-host",
        },
    }
    base.update(over)
    return ModelHookDrainPolicy.model_validate(base)


class _Journal:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []
        self.quarantined: dict[str, str] = {}
        self.status: dict[str, object] = {}

    def add(self, event_id: str, event_type: str, text: str = "") -> None:
        self.records.append(
            {
                "event_id": event_id,
                "event_type": event_type,
                "payload": {"session_id": "s1", "prompt_preview": text},
                "correlation_id": None,
                "queued_at": (
                    T0 - timedelta(hours=1, seconds=-len(self.records))
                ).isoformat(),
            }
        )

    def list_pending(self, limit: int | None = None) -> Sequence[Mapping[str, object]]:
        return self.records if limit is None else self.records[:limit]

    def ack(self, event_id: str) -> None:
        self.records = [r for r in self.records if r["event_id"] != event_id]

    def quarantine(self, event_id: str, reason: str) -> None:
        self.quarantined[event_id] = reason
        self.ack(event_id)

    def record_status(self, facts: Mapping[str, object]) -> None:
        self.status = dict(facts)


class _Broker:
    """Test-side fault injector around the bound publisher and the ledger append."""

    def __init__(
        self, state: Path, *, down: bool, poison: frozenset[str] = frozenset()
    ) -> None:
        self.state = state
        self.down = down
        self.poison = poison
        self.published: list[str] = []
        self.appended: list[ModelWorkLedgerAppendRequest] = []

    def publish(self, record: ModelHookJournalRecord) -> None:
        if self.down or record.event_id in self.poison:
            raise TimeoutError("broker publish timed out")
        self.published.append(record.event_id)

    def append_rows(self, request: ModelWorkLedgerAppendRequest) -> None:
        if self.down:
            raise TimeoutError("ledger append timed out")
        self.appended.append(request)

    def queue_rows(self, request: ModelWorkLedgerAppendRequest) -> None:
        outbox.queue_request(self.state, request)


def _drain(
    journal: _Journal,
    broker: _Broker,
    policy: ModelHookDrainPolicy,
    state: ModelHookDrainAttemptState | None = None,
    now: datetime = T0,
):  # type: ignore[no-untyped-def]
    handler = HandlerHookEmitDrain(
        journal=journal,  # type: ignore[arg-type]
        publish=broker.publish,
        append_rows=broker.append_rows,
        queue_rows=broker.queue_rows,
    )
    return handler.handle(
        ModelHookDrainRequest(
            policy=policy,
            attempt_state=state or ModelHookDrainAttemptState(),
            now=now,
        )
    )


def test_prompt_not_blocked_by_head_of_line(tmp_path: Path) -> None:
    """AC1: every publish raises TimeoutError; a prompt behind 5,000 tool events reaches the outbox pending read."""
    journal = _Journal()
    for i in range(5000):
        journal.add(f"tool-{i}", "tool.executed")
    journal.add("prompt-1", "prompt.submitted", "please remember this")
    broker = _Broker(tmp_path, down=True)
    result = _drain(journal, broker, _policy())
    queued = [r for _, r in outbox.pending(tmp_path)]
    assert queued, "the prompt is absent from the outbox pending read"
    assert "prompt_id=prompt-1" in queued[0].rows
    assert result.queued["operator_prompt"] == 1
    assert "prompt-1" not in {r["event_id"] for r in journal.records}


def test_records_stay_queued_none_quarantined(tmp_path: Path) -> None:
    """AC1: the 5,000 tool events stay queued and none is dead-lettered while every publish fails."""
    journal = _Journal()
    for i in range(5000):
        journal.add(f"tool-{i}", "tool.executed")
    journal.add("prompt-1", "prompt.submitted", "hello")
    broker = _Broker(tmp_path, down=True)
    policy = _policy(quarantine_after_failures=1)
    state = ModelHookDrainAttemptState()
    for cycle in range(5):
        result = _drain(
            journal, broker, policy, state, T0 + timedelta(seconds=40 * cycle)
        )
        state = result.attempt_state
    assert journal.quarantined == {}
    assert (
        len([r for r in journal.records if r["event_type"] == "tool.executed"]) == 5000
    )
    assert result.pending["telemetry"] == 5000


def test_poison_quarantined_only_with_peer_publish(tmp_path: Path) -> None:
    journal = _Journal()
    journal.add("poison", "tool.executed")
    journal.add("good", "session.started")
    policy = _policy(quarantine_after_failures=2)
    broker = _Broker(tmp_path, down=False, poison=frozenset({"poison"}))
    state = ModelHookDrainAttemptState()
    for cycle in range(2):
        result = _drain(
            journal, broker, policy, state, T0 + timedelta(seconds=40 * cycle)
        )
        state = result.attempt_state
    # "good" published in cycle 1 and left the journal, so cycle 2 has no peer: nothing quarantined yet.
    assert journal.quarantined == {}
    journal.add("good-2", "session.started")
    result = _drain(journal, broker, policy, state, T0 + timedelta(seconds=120))
    assert "poison" in journal.quarantined
    assert result.quarantined == {"telemetry": 1}


def test_one_raw_row_per_prompt_id_and_parts_fit_row_cap(tmp_path: Path) -> None:
    journal = _Journal()
    journal.add("prompt-9", "prompt.submitted", "word " * 300)
    broker = _Broker(tmp_path, down=False)
    policy = _policy()
    result = _drain(journal, broker, policy)
    rows = [r.rows for r in broker.appended]
    assert len(rows) > 1
    assert all(len(row) <= 400 for row in rows)
    assert sum(1 for row in rows if f"part=1/{len(rows)}" in row) == 1
    assert {f"part={n}/{len(rows)}" for n in range(1, len(rows) + 1)} == {
        next(c for c in row.split() if c.startswith("part=")) for row in rows
    }
    assert len({str(r.request_id) for r in broker.appended}) == len(rows)
    # a second delivery of the same prompt produces the same request ids part by part
    journal.add("prompt-9", "prompt.submitted", "word " * 300)
    broker2 = _Broker(tmp_path, down=False)
    _drain(journal, broker2, policy)
    assert [str(r.request_id) for r in broker2.appended] == [
        str(r.request_id) for r in broker.appended
    ]
    assert result.ledger_rows_written == len(rows)


def test_overlay_changes_cycle_and_quarantine(tmp_path: Path) -> None:
    journal = _Journal()
    for i in range(10):
        journal.add(f"tool-{i}", "tool.executed")
    broker = _Broker(tmp_path, down=True)
    result = _drain(journal, broker, _policy(batch_limit=1))
    assert sum(result.failed.values()) == 1
    assert len(result.attempt_state.attempts) == 1


def test_contract_policy_is_the_drainers_constants_and_overlay_overrides_it() -> None:
    from omnimarket.nodes.node_hook_emit_drain_effect.overlay import (
        ModelHookDrainOverlay,
        apply_overlay,
        policy_from_contract,
    )

    policy = policy_from_contract()
    assert (
        policy.batch_limit,
        policy.backoff_seconds,
        policy.quarantine_after_failures,
    ) == (200, 30, 5)
    assert [c.name for c in policy.record_classes] == ["operator_prompt", "telemetry"]
    over = apply_overlay(
        policy, ModelHookDrainOverlay(batch_limit=1, quarantine_after_failures=2)
    )
    assert (over.batch_limit, over.quarantine_after_failures) == (1, 2)
    assert apply_overlay(policy, ModelHookDrainOverlay()) == policy


def test_publisher_adapter_confirms_through_the_emit_handler_and_raises_when_unconfirmed() -> (
    None
):
    from types import SimpleNamespace

    from omnimarket.nodes.node_hook_emit_drain_effect.handlers.adapter_event_emit_publisher import (
        UnconfirmedPublishError,
        build_publisher,
    )

    seen: list[object] = []

    class _Emit:
        def __init__(self, ok: bool) -> None:
            self.ok = ok

        def handle(self, request: object) -> SimpleNamespace:
            seen.append(request)
            return SimpleNamespace(published=self.ok)

    record = ModelHookJournalRecord(
        event_id="e1", event_type="tool.executed", payload={"a": 1}, queued_at=T0
    )
    build_publisher(_Emit(True))(record)
    assert seen[0].payload["hook_fired_at"] == T0.isoformat()
    with pytest.raises(UnconfirmedPublishError):
        build_publisher(_Emit(False))(record)
