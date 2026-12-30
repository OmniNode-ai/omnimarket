# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A claimed start that fails before the launch is settled once, and the ledger alone answers a replay (OMN-28588).

Every case goes through the node's handler over a recording ledger; expected rows and words are written here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_row_grammar import (
    GOVERNED_LEDGER_NAMES,
    refusal_for_payload,
    refusal_for_state,
)
from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_assignment import (
    prelaunch_checkout_word,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    LaneHostPoolUnreadableError,
    ModelRemoteLaneStartReceipt,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.core import (
    FileReceiptSink,
)
from tests.nodes.node_remote_lane_start_orchestrator.placer_start_builders import (
    LANE,
    LEASE_END,
    MICRO,
    Start,
    cell_values,
    identity_digest,
    request,
    run_id,
    run_identity,
)

pytestmark = pytest.mark.unit

(LEDGER_NAME,) = GOVERNED_LEDGER_NAMES
RUN = run_id(run_identity())
CHECKOUT = f"/runs/{RUN}/omnimarket"
WORD = f"worktree=kept:{CHECKOUT}:pre-launch-no-cleanup"
SETTLED = "claimed and settled"
NOT_SETTLED = "claimed, not settled"
NOT_DECIDABLE = "claimed, not decidable"


class Ledger:
    """The real append effect, except for one kind: a test says what gets stored and what comes back."""

    def __init__(
        self,
        inner: Any,
        path: Path,
        kind: str,
        stored: Callable[[str], list[str]],
        answer: str,
    ) -> None:
        self.inner, self.path, self.kind = inner, path, kind
        self.stored, self.answer = stored, answer
        self.sent: list[str] = []

    def handle(self, request: Any, **kwargs: Any) -> Any:
        self.sent.append(request.rows.split(" | ")[1])
        if request.rows.split(" | ")[1] != self.kind:
            return self.inner.handle(request, **kwargs)
        lines = self.stored(request.rows.rstrip("\n"))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("".join(line + "\n" for line in lines))
        if self.answer == "lost":
            raise OSError("the answer was lost")
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus(self.answer),
            exit_code=0,
            message="scripted answer",
            ledger_lines=[],
            ledger_host="leader",
            duration_ms=0,
        )


def stored(
    kind: str, change: Callable[[str], list[str]], answer: str = "accepted"
) -> Callable[[Any, Path], Any]:
    return lambda inner, path: Ledger(inner, path, kind, change, answer)


def swap(row: str, key: str, value: str | None) -> str:
    """The row with its `key=` cell replaced, or left out when ``value`` is None."""
    cells = []
    for cell in row.split(" | "):
        if cell.startswith(f"{key}="):
            if value is None:
                continue
            cell = f"{key}={value}"
        cells.append(cell)
    return " | ".join(cells)


class Receipts(FileReceiptSink):
    """A receipt file whose updates fail, after a creation that worked."""

    def write(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        raise OSError("the receipt cannot be updated")


def expire_at_claim(start: Start) -> None:
    def late(kind: str) -> None:
        if kind == "CLAIM":
            start.clock.now = LEASE_END

    start.executor.before = late


def failing(
    tmp: Path, failure: str, **kwargs: Any
) -> tuple[Start, ModelRemoteLaneStartResult]:
    """One start that claims and then fails before the launch in one of the three ways."""
    if failure == "receipt-creation":
        sink = FileReceiptSink(str(tmp / "receipts"))
        path = sink.path(
            ModelRemoteLaneStartReceipt(
                lane=LANE, run_id=RUN, ticket="OMN-22848", state="new"
            )
        )
        path.parent.mkdir(parents=True)
        path.write_text("an earlier file\n", encoding="utf-8")
        kwargs["sink"] = sink
    if failure == "receipt-update":
        kwargs["sink"] = Receipts(str(tmp / "receipts"))
    start = Start(tmp, **kwargs)
    if failure == "lease":
        expire_at_claim(start)
    return start, start(request())


FAILURES = ("receipt-creation", "lease", "receipt-update")
REASONS = {
    "receipt-creation": "receipt creation failed",
    "lease": "lease expired at claim acceptance",
    "receipt-update": "receipt update failed",
}


def assert_answer(
    result: ModelRemoteLaneStartResult, phrase: str, *, lines: bool = True
) -> None:
    """What a caller receives for one replay classification."""
    assert result.outcome.value == "already-claimed", result.lines
    assert result.exit_code == 70
    final = phrase == SETTLED
    assert result.receipt.final is final, result.lines
    assert result.receipt.status == ("already-claimed" if final else "ledger-refused")
    assert any(phrase in line for line in result.lines), result.lines


def replay(start: Start, phrase: str) -> None:
    """Twice: the same answer, no row added, no engine, no pool read, no receipt write."""
    rows, engines, reads = start.rows(), start.engines(), list(start.pool.reads)
    written = list(getattr(start.sink, "written", []))
    for _ in range(2):
        assert_answer(start(request()), phrase)
    assert start.rows() == rows
    assert start.engines() == engines
    assert start.pool.reads == reads
    assert getattr(start.sink, "written", []) == written


@pytest.mark.parametrize("failure", FAILURES)
def test_each_failure_before_the_launch_closes_the_claim_with_its_kept_checkout(
    tmp_path: Path, failure: str
) -> None:
    start, result = failing(tmp_path, failure)
    assert start.engines() == 0
    assert result.outcome.value == "start-failed", result.lines
    (claim,) = start.rows("CLAIM")
    (closing,) = start.rows("TERMINAL")
    assert cell_values(claim, "worktree") == [CHECKOUT]
    assert f" | {WORD} | " in closing
    assert closing.endswith(f" | {REASONS[failure]}")
    assert cell_values(closing, "outcome") == ["failed"]
    before = "".join(f"{row}\n" for row in start.rows() if row != closing)
    assert refusal_for_payload(closing, LEDGER_NAME) is None
    assert refusal_for_state(closing, before, LEDGER_NAME) is None
    # The receipt that could not be created or updated is never final; the ledger settles exactly once.
    assert result.receipt.final is (failure == "lease")
    replay(start, SETTLED)
    assert len(start.rows("TERMINAL")) == 1
    if failure == "receipt-creation":
        path = start.sink.path(result.receipt)
        assert path.read_text(encoding="utf-8") == "an earlier file\n"


CORRUPT = {
    "other-ticket": lambda row: [swap(row, "ticket", "OMN-1")],
    "other-lane": lambda row: [swap(row, "lane", "floor-beta-a1")],
    "other-run": lambda row: [swap(row, "run", "asn-other")],
    "other-host": lambda row: [swap(row, "host", "host-b")],
    "other-stamp": lambda row: [swap(row, "closes-CLAIM", "2026-01-01T00:00:00Z")],
    "other-outcome": lambda row: [swap(row, "outcome", "done")],
    "second-outcome": lambda row: [row + " | outcome=done"],
    "no-word": lambda row: [swap(row, "worktree", None)],
    "other-word": lambda row: [
        swap(row, "worktree", f"removed:{CHECKOUT}"),
    ],
    "twice": lambda row: [row, row],
    "status-beside-it": lambda row: [row, row.replace("| TERMINAL |", "| STATUS |")],
    "other-close-id": lambda row: [swap(row, "req", "another")],
}


@pytest.mark.parametrize("answer", ["accepted", "lost", "duplicate", "refused"])
@pytest.mark.parametrize("wrong", sorted(CORRUPT))
def test_a_closing_row_that_does_not_match_leaves_the_receipt_open(
    tmp_path: Path, wrong: str, answer: str
) -> None:
    start, result = failing(
        tmp_path,
        "lease",
        wrap_ledger=stored("TERMINAL", CORRUPT[wrong], answer),
    )
    assert result.receipt.final is False, result.lines
    assert result.exit_code != 0
    assert result.receipt.status == "ledger-refused"
    assert start.engines() == 0
    replay(start, NOT_DECIDABLE)


@pytest.mark.parametrize("answer", ["accepted", "lost", "duplicate", "refused"])
def test_only_the_row_read_back_decides_whatever_the_append_answers(
    tmp_path: Path, answer: str
) -> None:
    start, result = failing(
        tmp_path,
        "lease",
        wrap_ledger=stored("TERMINAL", lambda row: [row], answer),
    )
    assert result.receipt.final is True, result.lines
    replay(start, SETTLED)


@pytest.mark.parametrize("answer", ["accepted", "lost", "duplicate", "refused"])
def test_a_closing_row_that_never_arrived_is_not_settled(
    tmp_path: Path, answer: str
) -> None:
    start, result = failing(
        tmp_path, "lease", wrap_ledger=stored("TERMINAL", lambda _row: [], answer)
    )
    assert result.receipt.final is False
    assert result.exit_code != 0
    assert start.rows("TERMINAL") == []
    replay(start, NOT_SETTLED)


def seeded(tmp: Path) -> tuple[str, str]:
    """A CLAIM and the exact closing row of an earlier failed pass."""
    seed, _ = failing(tmp / "seed", "lease")
    (claim,) = seed.rows("CLAIM")
    (closing,) = seed.rows("TERMINAL")
    return claim, closing


@pytest.fixture
def rows(tmp_path: Path) -> tuple[str, str]:
    (tmp_path / "seed").mkdir()
    return seeded(tmp_path)


LEDGERS: dict[str, tuple[Callable[[str, str], list[str]], str]] = {
    "claim-only": (lambda claim, _closing: [claim], NOT_SETTLED),
    "settled": (lambda claim, closing: [claim, closing], SETTLED),
    "terminal-before-claim": (
        lambda claim, closing: [closing, claim],
        NOT_DECIDABLE,
    ),
    "two-terminals": (
        lambda claim, closing: [claim, closing, closing],
        NOT_DECIDABLE,
    ),
    "second-outcome": (
        lambda claim, closing: [claim, closing + " | outcome=done"],
        NOT_DECIDABLE,
    ),
    "ordinary-terminal": (
        lambda claim, closing: [claim, swap(closing, "outcome", "done")],
        NOT_DECIDABLE,
    ),
    "claim-without-checkout": (
        lambda claim, closing: [swap(claim, "worktree", None), closing],
        NOT_DECIDABLE,
    ),
    "claim-with-another-checkout": (
        lambda claim, closing: [swap(claim, "worktree", "/elsewhere"), closing],
        NOT_DECIDABLE,
    ),
    "second-claim-of-the-same-stamp": (
        lambda claim, closing: [claim, swap(claim, "req", "another"), closing],
        NOT_DECIDABLE,
    ),
}


@pytest.mark.parametrize("name", sorted(LEDGERS))
def test_the_ledger_alone_answers_a_replay(
    tmp_path: Path, rows: tuple[str, str], name: str
) -> None:
    make, phrase = LEDGERS[name]
    start = Start(tmp_path)
    for line in make(*rows):
        start.append_line(line)
    replay(start, phrase)
    assert start.engines() == 0
    assert start.host_calls() == []


def _expired(start: Start) -> None:
    start.clock.now = LEASE_END + MICRO


def _host_gone(start: Start) -> None:
    def gone() -> None:
        raise LaneHostPoolUnreadableError("the host is gone")

    start.on_pool = gone


@pytest.mark.parametrize("gone", [_expired, _host_gone])
@pytest.mark.parametrize("name", ["claim-only", "settled"])
def test_a_claimed_lane_never_answers_final_for_a_lease_or_a_host(
    tmp_path: Path,
    rows: tuple[str, str],
    name: str,
    gone: Callable[[Start], None],
) -> None:
    make, phrase = LEDGERS[name]
    start = Start(tmp_path)
    for line in make(*rows):
        start.append_line(line)
    gone(start)
    replay(start, phrase)


def test_a_new_start_with_an_expired_lease_is_still_refused(tmp_path: Path) -> None:
    start = Start(tmp_path)
    _expired(start)
    result = start(request())
    assert result.refused_field == "lease_ends_at", result.lines
    assert start.rows() == []


def test_a_ledger_that_cannot_be_read_is_not_decidable(tmp_path: Path) -> None:
    class Unreadable:
        def read_text(self) -> str:
            raise OSError("cut off")

    start = Start(tmp_path, reader=Unreadable())
    result = start(request())
    assert result.receipt.final is False, result.lines
    assert any(NOT_DECIDABLE in line for line in result.lines)
    assert start.rows() == []
    assert start.host_calls() == []


def lost_claim(claim_and_closing: list[str]) -> Callable[[Any, Path], Any]:
    return stored("CLAIM", lambda _row: claim_and_closing, "lost")


def duplicate_claim(claim_and_closing: list[str]) -> Callable[[Any, Path], Any]:
    return stored("CLAIM", lambda _row: claim_and_closing, "duplicate")


SECOND_PATH = [
    "claim-only",
    "settled",
    "terminal-before-claim",
    "two-terminals",
    "second-outcome",
]


@pytest.mark.parametrize("how", ["placement", "login", lost_claim, duplicate_claim])
@pytest.mark.parametrize("name", SECOND_PATH)
def test_a_competing_acceptance_after_the_first_look_is_judged_the_same(
    tmp_path: Path,
    rows: tuple[str, str],
    name: str,
    how: str | Callable[[list[str]], Callable[[Any, Path], Any]],
) -> None:
    make, phrase = LEDGERS[name]
    lines = make(*rows)
    if isinstance(how, str):
        start = Start(tmp_path)

        def compete() -> None:
            for line in lines:
                start.append_line(line)

        if how == "placement":
            start.on_pool = compete
        else:
            start.on_draw = compete
    else:
        start = Start(tmp_path, wrap_ledger=how(lines))
    result = start(request())
    assert_answer(result, phrase)
    assert start.engines() == 0
    assert start.rows() == lines
    assert getattr(start.sink, "written", []) == []


SUBSTITUTED = {
    "other-host": lambda row: [swap(row, "host", "host-b")],
    "other-checkout": lambda row: [swap(row, "worktree", "/elsewhere")],
    "no-checkout": lambda row: [swap(row, "worktree", None)],
    "two-checkouts": lambda row: [row + f" | worktree={CHECKOUT}"],
    "digest-alone": lambda row: [swap(row, "assignment", "f" * 64)],
    "two-claims-one-stamp": lambda row: [row, swap(row, "req", "another")],
    "missing": lambda _row: [],
}


@pytest.mark.parametrize("wrong", sorted(SUBSTITUTED))
def test_no_closing_row_is_written_over_a_substituted_claim(
    tmp_path: Path, wrong: str
) -> None:
    """The receipt carries this start's own row; only the ledger says what was accepted."""
    holder: dict[str, Start] = {}

    def substitute(row: str) -> list[str]:
        holder["start"].clock.now = LEASE_END
        return SUBSTITUTED[wrong](row)

    start = holder["start"] = Start(tmp_path, wrap_ledger=stored("CLAIM", substitute))
    result = start(request())
    assert start.engines() == 0
    assert start.rows("TERMINAL") == []
    assert result.outcome.value == "start-failed", result.lines
    assert result.receipt.final is False
    assert result.receipt.status == "ledger-refused"
    assert result.exit_code != 0


def test_observe_keeps_its_answer_over_an_existing_claim(
    tmp_path: Path, rows: tuple[str, str]
) -> None:
    claim, _ = rows
    start = Start(tmp_path, cfg={"start_mode": "observe"})
    start.append_line(claim)
    result = start(request())
    assert result.outcome.value == "observed", result.lines
    assert result.receipt.final is True
    assert start.rows() == [claim]
    assert start.host_calls() == []
    assert getattr(start.sink, "written", []) == []


def test_an_undisturbed_run_still_starts_once(tmp_path: Path) -> None:
    start = Start(tmp_path)
    result = start(request(run=run_identity()))
    assert result.outcome.value == "ended", result.lines
    assert start.engines() == 1
    (claim,) = start.rows("CLAIM")
    assert cell_values(claim, "assignment") == [identity_digest(run_identity())]
    # A second delivery after an ordinary close starts nothing and does not claim what it cannot show.
    replay(start, NOT_DECIDABLE)


def test_the_decision_adds_no_word_for_a_claim_without_a_checkout() -> None:
    assert prelaunch_checkout_word(True, ("none",), "none") == ""
    assert prelaunch_checkout_word(True, (CHECKOUT,), CHECKOUT) == WORD
    assert prelaunch_checkout_word(False, (CHECKOUT,), CHECKOUT) is None
    assert prelaunch_checkout_word(True, (), "none") is None
    assert prelaunch_checkout_word(True, ("none", "none"), "none") is None
    assert prelaunch_checkout_word(True, (CHECKOUT,), "none") is None
    assert prelaunch_checkout_word(True, (f"{CHECKOUT}x",), CHECKOUT) is None


def test_an_assigned_start_without_a_repository_is_refused(tmp_path: Path) -> None:
    start = Start(tmp_path)
    result = start(request(repo=None, owner=None, sha=None))
    assert result.refused_field == "repository", result.lines
    assert start.rows() == []


def test_a_closing_row_already_there_is_read_and_never_written_again(
    tmp_path: Path, rows: tuple[str, str]
) -> None:
    _, closing = rows
    holder: dict[str, Start] = {}

    def with_close(row: str) -> list[str]:
        holder["start"].clock.now = LEASE_END
        return [row, closing]

    ledgers: list[Ledger] = []

    def recording(inner: Any, path: Path) -> Ledger:
        ledgers.append(Ledger(inner, path, "CLAIM", with_close, "accepted"))
        return ledgers[0]

    start = holder["start"] = Start(tmp_path, wrap_ledger=recording)
    result = start(request())
    assert result.receipt.final is True, result.lines
    assert start.rows("TERMINAL") == [closing]
    assert ledgers[0].sent == ["CLAIM"]


@pytest.mark.parametrize("stored_row", ["digest-alone", "two-claims-one-stamp"])
def test_a_conflicting_claim_never_answers_final_for_an_expired_lease(
    tmp_path: Path, rows: tuple[str, str], stored_row: str
) -> None:
    claim, _ = rows
    start = Start(tmp_path)
    lines = {
        "digest-alone": [swap(claim, "assignment", "f" * 64)],
        "two-claims-one-stamp": [claim, claim],
    }[stored_row]
    for line in lines:
        start.append_line(line)
    _expired(start)
    result = start(request())
    assert result.outcome.value == "claim-refused", result.lines
    assert result.receipt.final is False
    assert result.receipt.status == "ledger-refused"
    assert result.exit_code == 70
    assert any(NOT_DECIDABLE in line for line in result.lines)
    assert start.rows() == lines
