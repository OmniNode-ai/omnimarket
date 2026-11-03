# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane start sequence: CLAIM first, early refusals, close, supervise (plan task T15, AC2, AC4, AC5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from omnibase_spi.contracts.services import (
    ModelLaneStartEngineResult,
    ModelLaneStopEngineResult,
)

from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    EnumRemoteLaneStartStatus as Status,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
    FINAL_PR,
    LANE,
    build_rig,
    engine_ok_logs,
    exits,
    host_reading,
    install_overlay,
    new_append_effect,
    pool_with,
    run_request,
)

pytestmark = pytest.mark.unit

ENGINE_CALLS = ("host:start_engine_detached",)


def _claim_rows(ledger: Path) -> list[str]:
    return [
        r for r in ledger.read_text(encoding="utf-8").splitlines() if " | CLAIM | " in r
    ]


def _rows(ledger: Path, kind: str) -> list[str]:
    if not ledger.exists():
        return []
    return [
        r
        for r in ledger.read_text(encoding="utf-8").splitlines()
        if f" | {kind} | " in r
    ]


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    install_overlay(monkeypatch, tmp_path)
    return tmp_path


def test_placed_engine_exits_zero_closes_with_one_terminal(root: Path) -> None:
    rig = build_rig(
        root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
    )
    result = rig.handler.handle(run_request())
    assert result.status is Status.DONE
    assert result.exit_code == 0
    assert result.host == "host-a"
    assert len(_claim_rows(rig.ledger)) == 1
    terminals = _rows(rig.ledger, "TERMINAL")
    assert len(terminals) == 1
    assert "outcome=handed-off" in terminals[0]
    assert f"closes-CLAIM={result.claim_stamp}" in terminals[0]
    assert result.terminal_kind == "TERMINAL"
    assert result.host_commands[:2] == (
        "host:prepare_worktree",
        "host:start_engine_detached",
    )
    json.loads(
        next(iter((root / "receipts" / LANE).glob("*.json"))).read_text(
            encoding="utf-8"
        )
    )


def test_claim_before_engine(root: Path) -> None:
    rig = build_rig(
        root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
    )
    rig.handler.handle(run_request())
    assert rig.calls.index("ledger:append") < rig.calls.index(
        "host:start_engine_detached"
    )
    assert rig.calls.index("ledger:append") < rig.calls.index("host:prepare_worktree")


def test_claim_refused_starts_nothing(root: Path) -> None:
    rig = build_rig(root, refuse_claim=True)
    result = rig.handler.handle(run_request())
    assert result.status is Status.CLAIM_REFUSED
    assert result.exit_code == 70
    assert result.host_commands == ()
    assert [c for c in rig.calls if c.startswith("host:")] == []
    assert _rows(rig.ledger, "TERMINAL") == []


def test_claim_request_id_dedup(root: Path) -> None:
    first = build_rig(
        root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
    )
    first.handler.handle(run_request())
    replay = build_rig(root)
    result = replay.handler.handle(run_request())
    assert result.status is Status.ALREADY_CLAIMED
    assert result.exit_code == 70
    assert result.host_commands == ()
    assert replay.calls.count("host:start_engine_detached") == 0
    assert len(_claim_rows(replay.ledger)) == 1


def test_claim_dedup_survives_restart(root: Path) -> None:
    ledger_calls: list[str] = []
    ledger = Path(str(root / "ledger.md"))
    first = new_append_effect(ledger, ledger_calls)
    rig = build_rig(
        root,
        append=first,
        transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()},
    )
    rig.handler.handle(run_request())
    # A recreated effect (a restarted process) replays the same request id against the same file.
    restarted = build_rig(root, append=new_append_effect(ledger, ledger_calls))
    result = restarted.handler.handle(run_request())
    assert result.status is Status.ALREADY_CLAIMED
    assert len(_claim_rows(ledger)) == 1
    assert restarted.transport.calls == []


@pytest.mark.parametrize(
    ("changes", "pool_readings"),
    [
        pytest.param({}, (), id="no-host"),
        pytest.param({"placement": "cloud"}, None, id="cloud-placement"),
        pytest.param({"engine": "codex_high"}, None, id="other-engine-codex"),
        pytest.param({"engine": "code_edit"}, None, id="other-engine-code-edit"),
    ],
)
def test_early_refusals_write_nothing(
    root: Path, changes: dict[str, object], pool_readings: tuple[object, ...] | None
) -> None:
    pool = pool_with() if pool_readings is not None else pool_with(host_reading())
    rig = build_rig(root, pool=pool)
    result = rig.handler.handle(run_request(**changes))
    assert result.status in (Status.UNPLACED, Status.UNSUPPORTED_SHAPE)
    assert result.exit_code == (75 if result.status is Status.UNPLACED else 2)
    assert not rig.ledger.exists() or rig.ledger.read_text(encoding="utf-8") == ""
    assert result.host_commands == ()
    assert rig.calls == []


def test_sigterm_closes_once(root: Path) -> None:
    rig = build_rig(
        root,
        transport_kwargs={
            "exits": exits(None, None),
            "stop": ModelLaneStopEngineResult(confirmed=True, exit_code=143),
        },
    )
    rig.handler.sleep = lambda _seconds: (
        rig.handler.request_stop()
    )  # the SIGTERM arrives during the first poll interval
    result = rig.handler.handle(run_request())
    assert result.status is Status.STOPPED
    assert result.exit_code == 143
    (terminal,) = _rows(rig.ledger, "TERMINAL")
    assert "outcome=stopped" in terminal
    assert result.host_commands.count("host:stop_engine") == 1
    # The TERMINAL is appended after the stop confirmed the exit.
    assert rig.calls.index("host:stop_engine") < len(rig.calls) - 1


def test_sigterm_survivor_no_terminal(root: Path) -> None:
    rig = build_rig(
        root,
        transport_kwargs={
            "exits": exits(None),
            "stop": ModelLaneStopEngineResult(confirmed=False, detail="still running"),
        },
    )
    rig.handler.sleep = lambda _s: rig.handler.request_stop()
    result = rig.handler.handle(run_request())
    assert result.status is Status.STOP_REFUSED
    assert result.exit_code == 143
    assert result.receipt["status"] == "stop-refused"
    assert len(_claim_rows(rig.ledger)) == 1
    assert _rows(rig.ledger, "TERMINAL") == []


def test_start_unresolved_no_terminal(root: Path) -> None:
    rig = build_rig(
        root, transport_kwargs={"start": ModelLaneStartEngineResult(state="unresolved")}
    )
    result = rig.handler.handle(run_request())
    assert result.status is Status.START_UNRESOLVED
    assert result.exit_code == 1
    assert len(_claim_rows(rig.ledger)) == 1
    assert _rows(rig.ledger, "TERMINAL") == []


def test_no_double_terminal(root: Path) -> None:
    """A lane that wrote its own closing row gets a STATUS and no second TERMINAL."""
    rig = build_rig(
        root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
    )
    rig.store.lane_wrote_own_terminal = True
    result = rig.handler.handle(run_request())
    assert result.terminal_kind == "STATUS"
    assert _rows(rig.ledger, "TERMINAL") == []
    assert len(_rows(rig.ledger, "STATUS")) == 1


def test_engine_fails_is_lane_error_with_failed_terminal(root: Path) -> None:
    rig = build_rig(root, transport_kwargs={"exits": exits(3)})
    result = rig.handler.handle(run_request())
    assert result.status is Status.LANE_ERROR
    assert result.exit_code == 1
    (terminal,) = _rows(rig.ledger, "TERMINAL")
    assert "outcome=failed" in terminal


def test_queued_rows_are_relayed_before_the_close(root: Path) -> None:
    queued = (f"2026-11-02T12:10:00Z | STATUS | lane={LANE} | ticket=OMN-1 | progress",)
    rig = build_rig(
        root,
        queued=queued,
        transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()},
    )
    result = rig.handler.handle(run_request())
    rows = rig.ledger.read_text(encoding="utf-8").splitlines()
    status_at = next(i for i, r in enumerate(rows) if " | STATUS | " in r)
    terminal_at = next(i for i, r in enumerate(rows) if " | TERMINAL | " in r)
    assert status_at < terminal_at
    assert result.receipt["relayed_rows"] == 1


def test_final_message_is_read_from_the_engine_log() -> None:
    from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration import core

    assert "LANE_RESULT outcome=handed-off" in (
        core.engine_result([FINAL_PR]).final_message or ""
    )


def test_boot_handler_resolves_every_seam_from_the_container(root: Path) -> None:
    from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
    from omnibase_spi.protocols.lane import (
        ProtocolLaneHostPool,
        ProtocolLaneHostTransport,
        ProtocolWorkLedgerStore,
    )

    from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start_orchestrator import (
        HandlerRemoteLaneStartOrchestrator,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
        FileLedgerStore,
        SteppingClock,
    )

    rig = build_rig(root)
    seams: dict[object, object] = {
        ProtocolLaneHostPool: pool_with(),
        ProtocolLaneHostTransport: rig.transport,
        ProtocolWorkLedgerStore: FileLedgerStore(rig.ledger),
        ProtocolClock: SteppingClock(),
    }

    class Container:
        def get_service(self, key: object) -> object:
            return seams[key]

    result = HandlerRemoteLaneStartOrchestrator(cast(Any, Container())).handle(
        run_request()
    )
    assert result.status is Status.UNPLACED
