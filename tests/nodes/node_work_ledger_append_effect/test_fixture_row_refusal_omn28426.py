# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger writer refuses a test fixture row before the lock (OMN-28426).

The writer (``HandlerWorkLedgerAppendEffect``) refuses, in file mode and in bus mode, a row whose
ticket is in the declared fixture range, and a ``delegation=na:sandbox-fixture`` row from a
principal that is not a declared sandbox. Nothing is appended and the append lock is never taken.
The in-memory store stands for the record; no test here reaches a live ledger.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    InMemoryLedgerAppendLock,
    LocalLedgerFile,
    ModelAppendCommandResult,
)

pytestmark = pytest.mark.unit

PRINCIPAL = "dev-lane-principal"
SANDBOX = "declared-sandbox-principal"
REQUEST_ID = UUID("7d0d0c3e-6a53-4c0e-9a6e-0d1a3c4f2b10")
ERROR_NAME = "LEDGER-FIXTURE-ROW-REFUSED"
MARKER = "delegation=na:sandbox-fixture"


def _status(*cells: str, text: str = "text") -> str:
    body = " | ".join(("lane=lane-a", *cells, f"req={REQUEST_ID}", text))
    return f"2026-12-27T00:00:00Z | STATUS | {body}"


class _FileRunner:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls += 1
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class _CountingLock(InMemoryLedgerAppendLock):
    def __init__(self) -> None:
        super().__init__()
        self.holds = 0

    @contextmanager
    def hold(self) -> Iterator[None]:
        self.holds += 1
        with super().hold():
            yield


class _Seam:
    def __init__(
        self, mode: str, tmp_path: Path, *, sandboxes: tuple[str, ...] | None = None
    ) -> None:
        self.path = tmp_path / "ledger.md"
        self.path.write_text("", encoding="utf-8")
        self.runner = _FileRunner(self.path)
        self.store = InMemoryBusLedgerStore()
        self.lock = _CountingLock()
        extra: dict[str, Any] = {}
        if sandboxes is not None:
            from omnimarket.handlers.ledger_fixture_row_refusal import (
                load_fixture_row_policy,
            )

            extra["fixture_policy"] = load_fixture_row_policy().model_copy(
                update={"sandbox_principals": sandboxes}
            )
        self.handler = HandlerWorkLedgerAppendEffect(
            self.runner,
            LocalLedgerFile(self.path),
            "ledger",
            writer_principals=(PRINCIPAL, SANDBOX),
            operator_principal="operator",
            append_lock=self.lock,
            fence=LedgerFlipFence(),
            bus_store=self.store,
            bus_judge=InMemoryBusLedgerJudge(),
            **extra,
        )
        if mode == "bus":
            assert self.handler.flip_to_bus(drain_timeout_s=5).flipped is True
        self.lock.holds = 0

    def send(
        self, rows: str, principal: str = PRINCIPAL
    ) -> ModelWorkLedgerAppendReceipt:
        return self.handler.handle(
            ModelWorkLedgerAppendRequest(
                request_id=REQUEST_ID,
                rows=rows,
                requested_by_lane="lane-a",
                requesting_host="lab-host",
                requested_at=datetime.now(UTC),
            ),
            writer_principal=principal,
        )

    def landed(self) -> str:
        return self.path.read_text(encoding="utf-8") + self.store.text()

    def assert_refused(self, receipt: ModelWorkLedgerAppendReceipt) -> None:
        assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED, receipt.message
        assert receipt.exit_code == 65
        assert ERROR_NAME in receipt.message
        assert self.landed() == ""
        assert self.runner.calls == 0
        assert self.lock.holds == 0


@pytest.fixture(params=["file", "bus"])
def mode(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def seam(mode: str, tmp_path: Path) -> _Seam:
    return _Seam(mode, tmp_path)


@pytest.mark.parametrize(
    "cell",
    [
        "ticket=OMN-990021",
        "ticket=OMN-990018",
        "ticket=OMN-990000",
        "ticket=OMN-17427,OMN-990011",
        "existing=OMN-990002",
    ],
)
def test_a_fixture_ticket_is_refused_and_nothing_lands(seam: _Seam, cell: str) -> None:
    receipt = seam.send(_status(cell))
    seam.assert_refused(receipt)
    assert "OMN-990" in receipt.message


@pytest.mark.parametrize("cell", [MARKER, f"delegated=0 {MARKER}"])
def test_the_sandbox_marker_from_an_ordinary_principal_is_refused(
    seam: _Seam, cell: str
) -> None:
    seam.assert_refused(seam.send(_status("ticket=OMN-17427", cell)))


def test_one_fixture_row_refuses_the_whole_payload_and_names_its_number(
    seam: _Seam,
) -> None:
    receipt = seam.send(
        f"{_status('ticket=OMN-17427')}\n{_status('ticket=OMN-990021')}"
    )
    seam.assert_refused(receipt)
    assert "row 2" in receipt.message


@pytest.mark.parametrize(
    "row",
    [
        _status("ticket=OMN-17427"),
        _status("ticket=OMN-989999"),
        _status(
            "ticket=OMN-28426",
            text=f"the writer refuses ticket=OMN-990021 and a {MARKER} cell",
        ),
    ],
    ids=["real-ticket", "below-the-range", "prose-that-names-the-fixtures"],
)
def test_a_real_row_still_lands(seam: _Seam, row: str) -> None:
    receipt = seam.send(row)
    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message
    assert "lane=lane-a" in seam.landed()


def test_a_declared_sandbox_may_carry_the_marker(mode: str, tmp_path: Path) -> None:
    seam = _Seam(mode, tmp_path, sandboxes=(SANDBOX,))
    receipt = seam.send(_status("ticket=OMN-17427", MARKER), principal=SANDBOX)
    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message
    assert MARKER in seam.landed()


def test_a_declared_sandbox_still_cannot_write_a_fixture_ticket(
    mode: str, tmp_path: Path
) -> None:
    seam = _Seam(mode, tmp_path, sandboxes=(SANDBOX,))
    seam.assert_refused(seam.send(_status("ticket=OMN-990021"), principal=SANDBOX))


def test_the_contract_declares_the_range_and_no_sandbox() -> None:
    from omnimarket.handlers.ledger_fixture_row_refusal import load_fixture_row_policy

    policy = load_fixture_row_policy()
    assert (policy.ticket_number_min, policy.ticket_number_max) == (990000, 999999)
    assert policy.sandbox_principals == ()
