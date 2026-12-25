import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery import (
    HandlerSessionRecovery,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models import (
    ModelCapture,
    ModelPromise,
    ModelSessionRecoveryRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolCaptureReader,
    ProtocolPromiseReader,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WINDOW_FROM = datetime(2026, 12, 18, 8, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 19, 8, 0, 0, tzinfo=UTC)
SESSION_LANE = "lane-s"

IN_FORCE_STAMPS = [
    "2026-12-01T08:00:00Z",  # HOLD older than window
    "2026-12-18T14:00:00Z",  # HOLD
    "2026-12-18T12:00:00Z",  # RULING
    "2026-12-18T12:30:00Z",  # amendment of the ruling
    "2026-12-18T15:00:00Z",  # OPERATOR-CONSENT
    "2026-12-18T16:00:00Z",  # OPERATOR-CONSENT
    "2026-12-18T13:00:00Z",  # open question
    "2026-12-18T18:00:00Z",  # overdue promise
    "2026-12-18T18:10:00Z",  # pending promise
    "2026-12-18T18:20:00Z",  # conditional promise
    "2026-12-18T19:00:00Z",  # unruled capture, kind 'rule'
    "2026-12-18T19:10:00Z",  # unruled capture, kind 'chat'
    "2026-12-18T19:20:00Z",  # unruled capture, kind ''
]

ABSENT_STAMPS = [
    "2026-12-18T09:00:00Z",  # released HOLD
    "2026-12-18T09:30:00Z",  # expired HOLD
    "2026-12-18T11:00:00Z",  # superseded RULING
    "2026-12-18T15:30:00Z",  # superseded consent
    "2026-12-18T13:10:00Z",  # answered question
    "2026-12-18T17:05:00Z",  # closed claim
    "2026-12-18T18:30:00Z",  # ACKed promise
    "2026-12-18T19:30:00Z",  # capture cited by a RULING row
]

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeCaptureReader:
    """Stand-in for the capture reader (RC.3)."""

    def __init__(self, captures: tuple[ModelCapture, ...]) -> None:
        self._captures = captures

    def captures(self, since: datetime) -> tuple[ModelCapture, ...]:
        return self._captures


class FakePromiseReader:
    """Stand-in for the due reader (RC.5)."""

    def __init__(self, promises: tuple[ModelPromise, ...]) -> None:
        self._promises = promises

    def promises(self, lane: str, now: datetime) -> tuple[ModelPromise, ...]:
        return self._promises


class StubContainer:
    """The one container call the handler makes: a service lookup by protocol."""

    def __init__(self, services: dict[object, object]) -> None:
        self._services = services

    def get_service(self, protocol: object) -> object:
        return self._services[protocol]


def make_handler(
    captures: tuple[ModelCapture, ...], promises: tuple[ModelPromise, ...]
) -> HandlerSessionRecovery:
    container = StubContainer(
        {
            ProtocolCaptureReader: FakeCaptureReader(captures),
            ProtocolPromiseReader: FakePromiseReader(promises),
        }
    )
    return HandlerSessionRecovery(cast(ModelONEXContainer, container))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ledger_text() -> str:
    path = (
        Path(__file__).parents[2]
        / "fixtures"
        / "session_recovery"
        / "RECOVERY_WINDOW_LEDGER.md"
    )
    return path.read_text(encoding="utf-8")


@pytest.fixture
def base_captures() -> tuple[ModelCapture, ...]:
    return (
        ModelCapture(
            stamp="2026-12-18T19:00:00Z",
            prompt_id=str(uuid.uuid4()),
            kind="rule",
            text="Always validate input before processing.",
        ),
        ModelCapture(
            stamp="2026-12-18T19:10:00Z",
            prompt_id=str(uuid.uuid4()),
            kind="chat",
            text="We discussed the timeline for the migration.",
        ),
        ModelCapture(
            stamp="2026-12-18T19:20:00Z",
            prompt_id=str(uuid.uuid4()),
            kind="",
            text="Unclassified note about the deployment.",
        ),
        ModelCapture(
            stamp="2026-12-18T19:30:00Z",
            prompt_id=str(uuid.uuid4()),
            kind="rule",
            text="This capture is cited by a RULING row and must be absent.",
        ),
    )


@pytest.fixture
def base_promises() -> tuple[ModelPromise, ...]:
    return (
        ModelPromise(
            stamp="2026-12-18T18:00:00Z",
            status="overdue",
            due="2026-12-18T17:50:00Z",
            condition=None,
            text="Ship the migration plan.",
        ),
        ModelPromise(
            stamp="2026-12-18T18:10:00Z",
            status="pending",
            due="2026-12-19T12:00:00Z",
            condition=None,
            text="Review the staging config.",
        ),
        ModelPromise(
            stamp="2026-12-18T18:20:00Z",
            status="conditional",
            due=None,
            condition="CI green",
            text="Deploy to production.",
        ),
        ModelPromise(
            stamp="2026-12-18T18:30:00Z",
            status="acked",
            due=None,
            condition=None,
            text="This promise is ACKed and must be absent.",
        ),
    )


@pytest.fixture
def ledger_with_extra_ruling(
    ledger_text: str, base_captures: tuple[ModelCapture, ...]
) -> str:
    """Append a RULING row that cites the capture at 19:30 so it is excluded."""
    cited_pid = base_captures[3].prompt_id
    extra = (
        "2026-12-18T19:35:00Z | RULING | lane=lane-r | principal=fixture-op-dev | "
        f"ticket=OMN-9000002 | question=Capture ruling | kind=decision | capture={cited_pid} | "
        '"ruling citing a capture"'
    )
    return ledger_text + "\n" + extra


@pytest.fixture
def handler(
    ledger_with_extra_ruling: str,
    base_captures: tuple[ModelCapture, ...],
    base_promises: tuple[ModelPromise, ...],
) -> HandlerSessionRecovery:
    return make_handler(base_captures, base_promises)


@pytest.fixture
def recovery_request(ledger_with_extra_ruling: str) -> ModelSessionRecoveryRequest:
    return ModelSessionRecoveryRequest(
        ledger_text=ledger_with_extra_ruling,
        session_lane=SESSION_LANE,
        window_from=WINDOW_FROM,
        now=NOW,
    )


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def check_reviewed(reviewed_range: str, order: list[str]) -> None:
    """Mirror of the reviewed-range validator.

    The range must be '<uuid>..<uuid>'. Both ids must appear in *order*,
    and the first index must be <= the last index. Raises ValueError
    otherwise.
    """
    parts = reviewed_range.split("..")
    if len(parts) != 2:
        raise ValueError(f"Invalid reviewed range format: {reviewed_range!r}")
    first_id, last_id = parts[0].strip(), parts[1].strip()
    if first_id not in order:
        raise ValueError(f"First id {first_id!r} not in captured order")
    if last_id not in order:
        raise ValueError(f"Last id {last_id!r} not in captured order")
    if order.index(first_id) > order.index(last_id):
        raise ValueError(
            f"First id index {order.index(first_id)} > last id index {order.index(last_id)}"
        )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_block_contains_every_item(
    handler: HandlerSessionRecovery, recovery_request: ModelSessionRecoveryRequest
) -> None:
    result = handler.handle(recovery_request)
    for stamp in IN_FORCE_STAMPS:
        assert stamp in result.stamps, f"Stamp {stamp} missing from result.stamps"
        assert stamp in result.block, f"Stamp {stamp} missing from result.block"


def test_closed_items_absent(
    handler: HandlerSessionRecovery, recovery_request: ModelSessionRecoveryRequest
) -> None:
    result = handler.handle(recovery_request)
    for stamp in ABSENT_STAMPS:
        assert stamp not in result.block, (
            f"Stamp {stamp} should be absent from result.block"
        )


def test_mandatory_kinds_survive_budget(
    ledger_with_extra_ruling: str,
    base_captures: tuple[ModelCapture, ...],
    base_promises: tuple[ModelPromise, ...],
) -> None:
    handler = make_handler(base_captures, base_promises)
    request = ModelSessionRecoveryRequest(
        ledger_text=ledger_with_extra_ruling,
        session_lane=SESSION_LANE,
        window_from=WINDOW_FROM,
        now=NOW,
        soft_budget_tokens=50,
    )
    result = handler.handle(request)

    # Every in-force stamp must still appear despite the tiny budget.
    for stamp in IN_FORCE_STAMPS:
        assert stamp in result.stamps, f"Stamp {stamp} missing from result.stamps"
        assert stamp in result.block, f"Stamp {stamp} missing from result.block"

    # The open claim at 17:00 is cut to a count.
    assert "2026-12-18T17:00:00Z" not in result.block, (
        "Open claim stamp should be cut from the block"
    )
    assert result.dropped.get("open_claim") == 1, (
        f"Expected dropped['open_claim'] == 1, got {result.dropped.get('open_claim')}"
    )


def test_hard_limit_bounds_block_and_counts_drops(
    ledger_with_extra_ruling: str,
    base_promises: tuple[ModelPromise, ...],
) -> None:
    # Build 2000 unruled captures with 400-character texts.
    bulk_captures = tuple(
        ModelCapture(
            stamp=(
                datetime(2026, 12, 18, 20, tzinfo=UTC) + timedelta(minutes=i)
            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            prompt_id=str(uuid.uuid4()),
            kind="rule",
            text="A" * 400,
        )
        for i in range(2000)
    )
    handler = make_handler(bulk_captures, base_promises)
    request = ModelSessionRecoveryRequest(
        ledger_text=ledger_with_extra_ruling,
        session_lane=SESSION_LANE,
        window_from=WINDOW_FROM,
        now=NOW,
        hard_limit_tokens=20000,
    )
    result = handler.handle(request)

    # Block must fit within the hard limit.
    assert len(result.block) // 4 <= 20000, (
        f"Block token estimate {len(result.block) // 4} exceeds hard limit 20000"
    )

    # Some items must have been dropped.
    assert sum(result.dropped.values()) > 0, "Expected at least one dropped item"

    # The block names the count by kind (e.g. 'rule: N dropped' or similar).
    assert any(
        kind in result.block and str(count) in result.block
        for kind, count in result.dropped.items()
    ), "Block should name the dropped count by kind"

    # Every stamp in result.stamps must appear in the block.
    for stamp in result.stamps:
        assert stamp in result.block, (
            f"Stamp {stamp} in result.stamps but missing from block"
        )


def test_misclassified_chat_rule_present(
    ledger_with_extra_ruling: str,
    base_promises: tuple[ModelPromise, ...],
) -> None:
    chat_capture = ModelCapture(
        stamp="2026-12-18T20:00:00Z",
        prompt_id=str(uuid.uuid4()),
        kind="chat",
        text="we always do X",
    )
    handler = make_handler((chat_capture,), base_promises)
    request = ModelSessionRecoveryRequest(
        ledger_text=ledger_with_extra_ruling,
        session_lane=SESSION_LANE,
        window_from=WINDOW_FROM,
        now=NOW,
    )
    result = handler.handle(request)

    assert "2026-12-18T20:00:00Z" in result.block, (
        "Misclassified chat capture stamp should be present in the block"
    )
    assert "we always do X" in result.block, (
        "Misclassified chat capture text should be present in the block"
    )


def test_rule_in_last_sentence_survives(
    ledger_with_extra_ruling: str,
    base_promises: tuple[ModelPromise, ...],
) -> None:
    long_text = "Some padding text. " * 500 + "THE LAST RULE: never skip the check."
    assert len(long_text) >= 9000, "Test text should be at least 9000 characters"

    capture = ModelCapture(
        stamp="2026-12-18T21:00:00Z",
        prompt_id=str(uuid.uuid4()),
        kind="rule",
        text=long_text,
    )
    handler = make_handler((capture,), base_promises)
    request = ModelSessionRecoveryRequest(
        ledger_text=ledger_with_extra_ruling,
        session_lane=SESSION_LANE,
        window_from=WINDOW_FROM,
        now=NOW,
    )
    result = handler.handle(request)

    assert "THE LAST RULE: never skip the check." in result.block, (
        "The last sentence of a long capture must survive in the block"
    )


def test_trailer_accepted_by_reviewed(
    handler: HandlerSessionRecovery,
    recovery_request: ModelSessionRecoveryRequest,
    base_captures: tuple[ModelCapture, ...],
) -> None:
    result = handler.handle(recovery_request)

    # Trailer must be the last lines of block.
    block_lines = result.block.splitlines()
    trailer_lines = result.trailer.splitlines()
    assert block_lines[-len(trailer_lines) :] == trailer_lines, (
        "Trailer should be the last lines of block"
    )

    # Find the 'reviewed: ' line in the trailer.
    reviewed_line = None
    for line in trailer_lines:
        if line.startswith("reviewed: "):
            reviewed_line = line[len("reviewed: ") :]
            break

    assert reviewed_line is not None, "Trailer must contain a 'reviewed: ' line"

    # Build the captured order list from the fake captures.
    order = [c.prompt_id for c in base_captures]

    # The valid range from the fake captures must pass validation.
    check_reviewed(reviewed_line, order)

    # A range with a uuid not in the captures must raise ValueError.
    bogus_id = str(uuid.uuid4())
    with pytest.raises(ValueError, match="not in captured order"):
        check_reviewed(f"{bogus_id}..{bogus_id}", order)
