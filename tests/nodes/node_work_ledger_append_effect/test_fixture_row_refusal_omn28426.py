# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger writer refuses a test fixture row before the lock (OMN-28426).

The writer (``HandlerWorkLedgerAppendEffect``) refuses, in file mode and in bus mode, a row whose
ticket is in the declared fixture range, and a ``delegation=na:sandbox-fixture`` row from a
principal that is not a declared sandbox. Nothing is appended and the append lock is never taken.
The in-memory store stands for the record; no test here reaches a live ledger.
"""

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest
import yaml
from pydantic import ValidationError

import omnimarket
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
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
    load_append_if_absent_policy,
    local_serve_handler,
)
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
OPERATOR = "operator"
# Writers whose names extend or cut short the declared sandbox's name.
NEAR_SANDBOX = (f"{SANDBOX}-other", "declared-sandbox")


def _refusal_module() -> ModuleType:
    # Imported per test, so that without the refusal each case fails on its own.
    return importlib.import_module("omnimarket.handlers.ledger_fixture_row_refusal")


def _row(row_type: str, *cells: str, text: str = "text") -> str:
    body = " | ".join(("lane=lane-a", *cells, f"req={REQUEST_ID}", text))
    return f"2026-12-27T00:00:00Z | {row_type} | {body}"


def _status(*cells: str, text: str = "text") -> str:
    return _row("STATUS", *cells, text=text)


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
            extra["fixture_policy"] = (
                _refusal_module()
                .load_fixture_row_policy()
                .model_copy(update={"sandbox_principals": sandboxes})
            )
        self.handler = HandlerWorkLedgerAppendEffect(
            self.runner,
            LocalLedgerFile(self.path),
            "ledger",
            writer_principals=(PRINCIPAL, SANDBOX, *NEAR_SANDBOX),
            operator_principal=OPERATOR,
            append_lock=self.lock,
            fence=LedgerFlipFence(),
            bus_store=self.store,
            bus_judge=InMemoryBusLedgerJudge(),
            append_if_absent=load_append_if_absent_policy(),
            **extra,
        )
        if mode == "bus":
            assert self.handler.flip_to_bus(drain_timeout_s=5).flipped is True
        self.lock.holds = 0

    def send(
        self,
        rows: str,
        principal: str = PRINCIPAL,
        *,
        row_id: str | None = None,
    ) -> ModelWorkLedgerAppendReceipt:
        return self.handler.handle(
            _request(rows, row_id=row_id), writer_principal=principal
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


def _request(rows: str, *, row_id: str | None = None) -> ModelWorkLedgerAppendRequest:
    return ModelWorkLedgerAppendRequest(
        request_id=REQUEST_ID,
        rows=rows,
        requested_by_lane="lane-a",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
        append_if_absent_row_id=row_id,
    )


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
    policy = _refusal_module().load_fixture_row_policy()
    assert (policy.ticket_number_min, policy.ticket_number_max) == (990000, 999999)
    assert policy.sandbox_principals == ()


@pytest.mark.parametrize(
    "cells",
    [
        ("ticket=OMN-990022",),
        ("ticket=OMN-999999",),
        ("ticket=omn-990021",),
        ("ticket=OMN-17427", "ticket=OMN-990021"),
        ("ticket=OMN-17427, OMN-990021",),
        ("ticket=OMN-17427 , OMN-990021",),
        ("ticket=OMN-17427 OMN-990021",),
        ("existing=OMN-17427, OMN-28426, OMN-990021 and prose",),
    ],
)
def test_every_ticket_a_cell_lists_is_judged_over_the_whole_range_so_nothing_lands(
    seam: _Seam, cells: tuple[str, ...]
) -> None:
    seam.assert_refused(seam.send(_status(*cells)))


@pytest.mark.parametrize(
    "cell",
    [
        "ticket=OMN-1000000",
        "ticket=OMN-17427 replaces OMN-990021",
        "ticket=OMN-17427, see OMN-990021",
    ],
)
def test_a_number_above_the_range_or_named_in_prose_still_lands(
    seam: _Seam, cell: str
) -> None:
    receipt = seam.send(_status(cell))
    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message


@pytest.mark.parametrize(
    "row",
    [
        _row("CLAIM", "ticket=OMN-990021", "actor=codex", "worktree=none"),
        _row("TERMINAL", "ticket=OMN-990021", "outcome=blocked", "friction=none"),
        _row("CLAIM", "ticket=OMN-17427", "actor=codex", MARKER),
        _row("TERMINAL", "ticket=OMN-17427", "outcome=blocked", MARKER),
        _status(MARKER),
    ],
    ids=[
        "claim-fixture-ticket",
        "terminal-fixture-ticket",
        "claim-marker",
        "terminal-marker",
        "marker-without-a-ticket-cell",
    ],
)
def test_every_row_type_is_judged_so_nothing_lands(seam: _Seam, row: str) -> None:
    seam.assert_refused(seam.send(row))


def test_a_fixture_row_deep_in_a_long_payload_is_refused_so_nothing_lands(
    seam: _Seam,
) -> None:
    real = _status("ticket=OMN-17427")
    receipt = seam.send("\n".join((real, real, _status("ticket=OMN-990021"), real)))
    seam.assert_refused(receipt)
    assert "row 3" in receipt.message


def test_an_append_if_absent_request_is_judged_so_nothing_lands(seam: _Seam) -> None:
    row_id_cell = load_append_if_absent_policy().row_id_cell
    row = _status("ticket=OMN-990021", f"{row_id_cell}=row-1")
    seam.assert_refused(seam.send(row, row_id="row-1"))


@pytest.mark.parametrize("cell", ["ticket=OMN-990021", MARKER])
def test_the_operator_principal_is_not_exempt_so_nothing_lands(
    seam: _Seam, cell: str
) -> None:
    seam.assert_refused(seam.send(_status(cell), principal=OPERATOR))


@pytest.mark.parametrize("principal", [PRINCIPAL, OPERATOR, *NEAR_SANDBOX])
def test_only_the_exact_declared_sandbox_may_carry_the_marker_so_nothing_lands(
    mode: str, tmp_path: Path, principal: str
) -> None:
    seam = _Seam(mode, tmp_path, sandboxes=(SANDBOX,))
    seam.assert_refused(seam.send(_status(MARKER), principal=principal))


@pytest.mark.parametrize("cell", ["ticket=OMN-999999", MARKER])
def test_the_file_serve_handler_is_built_refusing_so_nothing_lands(
    tmp_path: Path, cell: str
) -> None:
    path = tmp_path / "ledger.md"
    path.write_text("", encoding="utf-8")
    runner = _FileRunner(path)
    handler = local_serve_handler(runner, path, "ledger", (PRINCIPAL,), OPERATOR)

    receipt = handler.handle(_request(_status(cell)), writer_principal=PRINCIPAL)

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED, receipt.message
    assert ERROR_NAME in receipt.message
    assert runner.calls == 0
    assert path.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("cell", ["ticket=OMN-999999", MARKER])
def test_the_database_serve_handler_is_built_refusing_so_nothing_lands(
    cell: str,
) -> None:
    store = InMemoryBusLedgerStore()
    handler = database_serve_handler("ledger", (PRINCIPAL,), OPERATOR)
    handler.bind_bus(store, InMemoryBusLedgerJudge())

    receipt = handler.handle(_request(_status(cell)), writer_principal=PRINCIPAL)

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED, receipt.message
    assert ERROR_NAME in receipt.message
    assert store.text() == ""


def test_the_range_and_the_sandboxes_are_read_from_the_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = tmp_path / "nodes" / "node_work_ledger_append_effect" / "contract.yaml"
    declared.parent.mkdir(parents=True)
    declared.write_text(
        yaml.safe_dump(
            {
                "fixture_rows": {
                    "ticket_number_min": 10,
                    "ticket_number_max": 20,
                    "sandbox_principals": [SANDBOX],
                }
            }
        ),
        encoding="utf-8",
    )
    # A second copy of the module, so its import-time read is judged too.
    spec = importlib.util.spec_from_file_location(
        "fixture_refusal_second_copy", str(_refusal_module().__file__)
    )
    assert spec is not None
    assert spec.loader is not None
    second = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(resources, "files", lambda _: tmp_path)
    spec.loader.exec_module(second)

    for policy in (
        second.DECLARED_FIXTURE_ROW_POLICY,
        second.load_fixture_row_policy(),
    ):
        assert (policy.ticket_number_min, policy.ticket_number_max) == (10, 20)
        assert policy.sandbox_principals == (SANDBOX,)


def test_a_reversed_range_does_not_load() -> None:
    model = importlib.import_module(
        "omnimarket.models.model_ledger_fixture_row_policy"
    ).ModelLedgerFixtureRowPolicy
    with pytest.raises(ValidationError, match="exceeds"):
        model(ticket_number_min=2, ticket_number_max=1, sandbox_principals=())


def test_the_refusal_module_can_be_the_first_import() -> None:
    source_root = str(Path(omnimarket.__file__).parents[1])
    program = (
        f"import sys; sys.path.insert(0, {source_root!r}); "
        "import omnimarket.handlers.ledger_fixture_row_refusal"
    )
    done = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
