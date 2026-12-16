# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The orphan-CLAIM judge: a dod-closeout-sweep run the driver killed gets its own CLAIM terminalized (OMN-20655)."""

from __future__ import annotations

import pytest

from omnimarket.models.closer_orphan_claim.model_closer_orphan_claim import (
    ModelCloserOrphanClaimRequest,
    ModelCloserOrphanClaimResult,
)
from omnimarket.nodes.node_closer_orphan_claim_compute.handlers.handler_closer_orphan_claim import (
    HandlerCloserOrphanClaim,
)

pytestmark = pytest.mark.unit

WORKFLOW = "dod-closeout-sweep"
PHASE = "timeout"
EXIT_CODE = 143
DURATION_S = 3600
FIRE_ID = "20261214T183145Z-dod-closeout-sweep"
RUN_KEY = "2026-12-14T1831Z"
STAMP = "2026-12-14T19:00:00Z"
RUN_LOG = "/tmp/dod-closeout-sweep-20261214T183145Z.log"


def _make_request(
    *,
    workflow: str = WORKFLOW,
    phase: str = PHASE,
    exit_code: int = EXIT_CODE,
    duration_s: int = DURATION_S,
    fire_id: str = FIRE_ID,
    stamp: str = STAMP,
    run_log: str = RUN_LOG,
    ledger_lines: tuple[str, ...] = (),
) -> ModelCloserOrphanClaimRequest:
    return ModelCloserOrphanClaimRequest(
        workflow=workflow,
        phase=phase,
        exit_code=exit_code,
        duration_s=duration_s,
        fire_id=fire_id,
        stamp=stamp,
        run_log=run_log,
        ledger_lines=ledger_lines,
    )


def _handle(request: ModelCloserOrphanClaimRequest) -> ModelCloserOrphanClaimResult:
    handler = HandlerCloserOrphanClaim()
    return handler.handle(request)


def _reason(
    phase: str = PHASE,
    exit_code: int = EXIT_CODE,
    duration_s: int = DURATION_S,
    run_log: str = RUN_LOG,
) -> str:
    return (
        f"the driver ended the run: phase={phase} exit={exit_code} "
        f"after {duration_s}s; the workflow catch never ran (run log {run_log})"
    )


def _expected_rows(
    *,
    stamp: str = STAMP,
    run_key: str = RUN_KEY,
    phase: str = PHASE,
    exit_code: int = EXIT_CODE,
    duration_s: int = DURATION_S,
    run_log: str = RUN_LOG,
) -> str:
    r = _reason(
        phase=phase, exit_code=exit_code, duration_s=duration_s, run_log=run_log
    )
    row1 = (
        f"{stamp} | FRICTION | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep "
        f"| run={run_key} | existing=OMN-20718 | class=run-threw "
        f"| cost=est ~1.5 lane-hours (this run's declared scheduled closer budget, lost) "
        f"| {r}\n"
    )
    row2 = (
        f"{stamp} | TERMINAL | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep "
        f"| failed_run={run_key} | ticket=OMN-17427 | worktree=none | outcome=failed "
        f"| friction={stamp} lane=dod-closeout-sweep | {r}\n"
    )
    return row1 + row2


# ── 1. killed run (phase timeout) with an open CLAIM → terminalize ──────────


def test_killed_run_with_open_claim_terminalizes() -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-14T1831Z",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "terminalize"
    assert result.run_key == RUN_KEY
    assert result.rows == _expected_rows()


# ── 2. each of the three phases terminalizes ────────────────────────────────


@pytest.mark.parametrize("phase", ["timeout", "abandoned_background", "failed"])
def test_each_terminal_phase_terminalizes(phase: str) -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-14T1831Z",
    )
    request = _make_request(phase=phase, ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "terminalize"
    assert result.run_key == RUN_KEY
    assert result.rows == _expected_rows(phase=phase)


# ── 3. CLAIM already followed by TERMINAL → no_open_claim ───────────────────


def test_claim_followed_by_terminal_is_no_open_claim() -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-14T1831Z",
        "2026-12-14T18:45:00Z | TERMINAL | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | failed_run=2026-12-14T1831Z",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "no_open_claim"
    assert result.run_key == RUN_KEY
    assert result.rows == ""


# ── 4. CLAIM of a different run key → no_open_claim ─────────────────────────


def test_claim_of_different_run_key_is_no_open_claim() -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-13T0900Z",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "no_open_claim"
    assert result.run_key == RUN_KEY
    assert result.rows == ""


# ── 5. CLAIM of another lane with the same run → no_open_claim ──────────────


def test_claim_of_other_lane_is_no_open_claim() -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=other | actor=launchd:other | run=2026-12-14T1831Z",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "no_open_claim"
    assert result.run_key == RUN_KEY
    assert result.rows == ""


# ── 6. completed phase and non-dod workflow → not_applicable ────────────────


def test_completed_phase_is_not_applicable() -> None:
    request = _make_request(phase="completed")
    result = _handle(request)

    assert result.state == "not_applicable"
    assert result.rows == ""


def test_non_dod_workflow_is_not_applicable() -> None:
    request = _make_request(workflow="some-other-workflow")
    result = _handle(request)

    assert result.state == "not_applicable"
    assert result.rows == ""


# ── 7. bad fire_id → no_run_key ─────────────────────────────────────────────


def test_bad_fire_id_yields_no_run_key() -> None:
    request = _make_request(fire_id="not-a-valid-fire-id")
    result = _handle(request)

    assert result.state == "no_run_key"
    assert result.run_key is None
    assert result.rows == ""


# ── 8. round-trip: terminalize rows fed back → no_open_claim ────────────────


def test_terminalize_rows_fed_back_close_the_claim() -> None:
    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-14T1831Z",
    )
    request = _make_request(ledger_lines=ledger)
    result = _handle(request)

    assert result.state == "terminalize"

    # Feed the produced rows back as ledger lines (after the original claim).
    produced_lines = tuple(line for line in result.rows.split("\n") if line)
    extended_ledger = ledger + produced_lines
    request2 = _make_request(ledger_lines=extended_ledger)
    result2 = _handle(request2)

    assert result2.state == "no_open_claim"
    assert result2.run_key == RUN_KEY
    assert result2.rows == ""


# ── 9. the packaged contract and the command line the tick calls ────────────


def test_golden_chain_contract_is_in_process_only() -> None:
    from importlib.resources import files

    import yaml

    text = (
        files("omnimarket.nodes.node_closer_orphan_claim_compute")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract = yaml.safe_load(text)
    assert contract["name"] == "node_closer_orphan_claim_compute"
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    (binding,) = contract["handler_routing"]["handlers"]
    assert binding["operation"] == "judge_closer_orphan_claim"
    assert binding["handler"]["name"] == "HandlerCloserOrphanClaim"


def test_command_line_prints_the_result_and_refuses_a_bad_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import io

    from omnimarket.nodes.node_closer_orphan_claim_compute.__main__ import main

    ledger = (
        "2026-12-14T18:32:00Z | CLAIM | lane=dod-closeout-sweep | actor=launchd:dod-closeout-sweep | run=2026-12-14T1831Z",
    )
    request = _make_request(ledger_lines=ledger)
    out = io.StringIO()
    assert main(stdin=io.StringIO(request.model_dump_json()), stdout=out) == 0
    printed = ModelCloserOrphanClaimResult.model_validate_json(out.getvalue())
    assert printed == _handle(request)
    assert main(stdin=io.StringIO("{}"), stdout=io.StringIO()) == 78
    assert "REFUSED" in capsys.readouterr().err


def test_contract_declares_the_judged_terminal_event_and_no_bus_topic() -> None:
    from pathlib import Path

    import yaml

    import omnimarket.nodes.node_closer_orphan_claim_compute as node_pkg

    contract = yaml.safe_load(
        (Path(node_pkg.__file__).parent / "contract.yaml").read_text()
    )
    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.closer-orphan-claim-judged.v1"
    )
    assert contract["event_bus"]["publish_topics"] == []
    assert contract["event_bus"]["subscribe_topics"] == []
