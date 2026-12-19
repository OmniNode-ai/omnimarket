import asyncio
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery_orchestrator import (
    HandlerSessionRecoveryOrchestrator,
    validate_reviewed_range,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery import (
    ModelCaptureItem,
    ModelPromiseItem,
    ModelSessionRecoveryRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolCaptureReader,
    ProtocolDueReader,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
FIXTURE_DIR = REPO / "tests" / "fixtures" / "session_recovery"


class FakeCaptureReader:
    def __init__(self, captures):
        self._captures = captures
        self.read_log = []

    def read_captures(self, since: str):
        self.read_log.append(("read_captures", since))
        return self._captures


class FakeDueReader:
    def __init__(self, promises):
        self._promises = promises
        self.read_log = []

    def read_promises(self, lane: str, as_of: str):
        self.read_log.append(("read_promises", lane, as_of))
        return self._promises


def _load_ledger_rows():
    ledger_path = FIXTURE_DIR / "RECOVERY_WINDOW_LEDGER.md"
    text = ledger_path.read_text(encoding="utf-8")
    return tuple(
        line for line in text.splitlines() if line.strip() and not line.startswith("#")
    )


def _make_captures():
    return (
        ModelCaptureItem(
            prompt_id="aaaaaaaa-0000-0000-0000-000000000001",
            said_at="2026-10-29T09:00:00Z",
            kind="chat",
            text="some chat message",
        ),
        ModelCaptureItem(
            prompt_id="aaaaaaaa-0000-0000-0000-000000000002",
            said_at="2026-10-29T09:01:00Z",
            kind=None,
            text="unruled capture text",
        ),
        ModelCaptureItem(
            prompt_id="aaaaaaaa-0000-0000-0000-000000000003",
            said_at="2026-10-29T09:02:00Z",
            kind="rule",
            text="x" * 8984 + " ALWAYS USE THE LAB.",
        ),
    )


def _make_promises():
    return (
        ModelPromiseItem(
            stamp="2026-10-29T08:30:00Z",
            state="overdue",
            due="2026-10-29T08:00:00Z",
            condition=None,
            text="overdue promise text",
        ),
        ModelPromiseItem(
            stamp="2026-10-29T08:31:00Z",
            state="pending",
            due="2026-10-29T09:00:00Z",
            condition=None,
            text="pending promise text",
        ),
        ModelPromiseItem(
            stamp="2026-10-29T08:32:00Z",
            state="conditional",
            due=None,
            condition="after=PR1",
            text="conditional promise text",
        ),
        ModelPromiseItem(
            stamp="2026-10-29T08:33:00Z",
            state="acked",
            due=None,
            condition=None,
            text="acked promise text",
        ),
    )


def _make_request(**overrides: Any) -> ModelSessionRecoveryRequest:
    defaults: dict[str, Any] = {
        "ledger_rows": _load_ledger_rows(),
        "session_lane": "sess-a",
        "window_from": "2026-10-29T06:00:00Z",
        "as_of": "2026-10-29T12:00:00Z",
        "ledger_seq": 1,
        "soft_budget_tokens": 6000,
        "render_ceiling_tokens": 12000,
        "hard_limit_tokens": 20000,
        "prompt_ids": (),
    }
    defaults.update(overrides)
    return ModelSessionRecoveryRequest(**defaults)


def _make_handler(captures=None, promises=None):
    capture_reader = FakeCaptureReader(
        captures if captures is not None else _make_captures()
    )
    due_reader = FakeDueReader(promises if promises is not None else _make_promises())
    container = ModelONEXContainer()
    registry = container.service_registry
    asyncio.run(registry.register_instance(ProtocolCaptureReader, capture_reader))
    asyncio.run(registry.register_instance(ProtocolDueReader, due_reader))
    handler = HandlerSessionRecoveryOrchestrator(container)
    return handler, capture_reader, due_reader


def test_block_contains_every_item():
    handler, _, _ = _make_handler()
    request = _make_request()
    result = handler.handle(request)

    block = result.block
    assert "2026-10-28T20:00:00Z-lane-old" in block
    assert "2026-10-29T07:20:00Z-lane-live" in block
    assert "2026-10-29T07:30:00Z" in block
    assert "2026-10-29T07:40:00Z" in block
    assert "2026-10-29T07:50:00Z" in block
    assert "amended wording" in block
    assert "2026-10-29T08:00:00Z" in block
    assert "2026-10-29T08:10:00Z-lane-a" in block


def test_closed_items_absent():
    handler, _, _ = _make_handler()
    request = _make_request()
    result = handler.handle(request)

    block = result.block
    assert "2026-10-28T20:05:00Z-lane-rel" not in block
    assert "2026-10-29T07:10:00Z-lane-exp" not in block
    assert "2026-10-28T10:00:00Z" not in block
    assert "2026-10-29T07:31:00Z" not in block
    assert "2026-10-29T08:11:00Z-lane-a" not in block
    assert "lane-shut" not in block


def test_mandatory_kinds_survive_budget():
    handler, _, _ = _make_handler()
    request = _make_request(soft_budget_tokens=50)
    result = handler.handle(request)

    block = result.block
    assert "2026-10-28T20:00:00Z-lane-old" in block
    assert "2026-10-29T07:20:00Z-lane-live" in block
    assert "2026-10-29T07:30:00Z" in block
    assert "2026-10-29T07:40:00Z" in block
    assert "2026-10-29T07:50:00Z" in block
    assert "2026-10-29T08:00:00Z" in block
    assert "2026-10-29T08:10:00Z-lane-a" in block

    assert "open_claim" in result.counted_by_kind
    assert result.counted_by_kind["open_claim"] > 0
    assert "lane-open" not in block


def test_hard_limit_bounds_block_and_counts_drops():
    base_rows = _load_ledger_rows()
    extra_rows = tuple(
        f"2026-10-29T{10 + i // 3600:02d}:{(i % 3600) // 60:02d}:{i % 60:02d}Z | RULING"
        " | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001"
        f' | question=Synthetic {i} | kind=decision | "synthetic {i}" | synthetic ruling'
        for i in range(2000)
    )
    extended_rows = base_rows + extra_rows

    handler, _, _ = _make_handler()
    request = _make_request(ledger_rows=extended_rows, hard_limit_tokens=3000)
    result = handler.handle(request)

    block = result.block
    assert len(block) // 4 <= 3000
    assert result.dropped_by_kind.get("ruling", 0) > 0

    trailer = result.trailer
    assert trailer in block
    body_without_trailer = block[: block.rfind(trailer)]
    body_lines = [line for line in body_without_trailer.splitlines() if line.strip()]
    assert len(body_lines) > 0
    last_body_line = body_lines[-1]
    assert "reader" in last_body_line.lower() or "command" in last_body_line.lower()


def test_misclassified_chat_rule_present():
    handler, _, _ = _make_handler()
    request = _make_request()
    result = handler.handle(request)

    block = result.block
    assert "2026-10-29T09:00:00Z" in block
    assert "2026-10-29T09:01:00Z" in block
    assert "unruled capture text" in block


def test_rule_in_last_sentence_survives():
    handler, _, _ = _make_handler()
    request = _make_request()
    result = handler.handle(request)

    block = result.block
    assert "ALWAYS USE THE LAB." in block


def test_trailer_accepted_by_reviewed():
    captures = _make_captures()
    handler, _, _ = _make_handler(captures=captures)
    request = _make_request()
    result = handler.handle(request)

    reviewed = result.reviewed_range
    assert reviewed is not None

    sorted_captures = sorted(captures, key=lambda c: c.said_at)
    first_id = sorted_captures[0].prompt_id
    last_id = sorted_captures[-1].prompt_id
    expected_range = f"{first_id}..{last_id}"
    assert reviewed == expected_range

    trailer = result.trailer
    assert reviewed in trailer

    prompt_ids = tuple(c.prompt_id for c in captures)
    validate_reviewed_range(reviewed, prompt_ids)

    with pytest.raises(ValueError, match="is not an operator prompt"):
        validate_reviewed_range(reviewed, ("not-a-valid-id",))

    with pytest.raises(ValueError, match="is not an operator prompt"):
        validate_reviewed_range(
            f"{first_id}..aaaaaaaa-0000-0000-0000-00000000ffff", prompt_ids
        )

    with pytest.raises(ValueError, match="ends before it starts"):
        validate_reviewed_range(f"{last_id}..{first_id}", prompt_ids)


def test_no_ledger_write_in_sync_phase():
    handler, capture_reader, due_reader = _make_handler()
    original_rows = _load_ledger_rows()
    request = _make_request()
    handler.handle(request)

    for entry in capture_reader.read_log:
        assert entry[0] == "read_captures"
    for entry in due_reader.read_log:
        assert entry[0] == "read_promises"

    assert request.ledger_rows == original_rows
