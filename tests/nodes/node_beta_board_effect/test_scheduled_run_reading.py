# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""beta_board: C16 and C30 read from the newest scheduled run's reading, never a cloud job run, and a reading past its declared freshness reads stale.

The probe tick writes a history line per run. A gateway-only check (C16, C30) has no machine half, so its line carries its whole
verdict as ``gateway_leg``; the board reads that line. A reading past the probe's declared freshness is ``stale``.
"""

from __future__ import annotations

import copy
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.models.overlay_documents.model_delegation_check_probe_overlay import (
    CheckId,
)
from omnimarket.nodes.node_beta_board_effect.handlers.adapter_beta_board_sources import (
    refresh_probes,
)
from omnimarket.nodes.node_beta_board_effect.handlers.compute_beta_board import (
    build_board,
)
from omnimarket.nodes.node_beta_board_effect.handlers.handler_beta_board import (
    OWN_CONTRACT,
    load_runtime,
)
from omnimarket.nodes.node_beta_board_effect.models.model_beta_board import (
    ModelBetaBoardOverlay,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    EnumCheckVerdict,
    ModelCheckClause,
    ModelDelegationCheckResult,
)
from tests.nodes.node_beta_board_effect.support import (
    NOW,
    OVERLAY,
    FakeCheckResultSource,
    ago,
    run_list_answer,
)

CLOUD_RED = run_list_answer([("completed", "failure", ago(minutes=5))])


def _result(
    check: CheckId, verdict: EnumCheckVerdict, minutes: int
) -> ModelDelegationCheckResult:
    ok = verdict is EnumCheckVerdict.PASS
    at = NOW - timedelta(minutes=minutes)
    return ModelDelegationCheckResult(
        correlation_id="c",
        check_id=check,
        run_id=f"run-{check}-{minutes}",
        created_at=at,
        finished_at=at,
        event="schedule",
        status="errored" if verdict is EnumCheckVerdict.ERROR else "completed",
        conclusion="success" if ok else "failure",
        verdict=verdict,
        clauses=(ModelCheckClause(name="receipt_identity", ok=ok, detail="d"),),
    )


def _runtime(check: str):
    doc = copy.deepcopy(OVERLAY)
    doc["criteria"] = [
        {
            "id": check,
            "condition": "c",
            "proof": "p",
            "owner_ticket": "OMN-1",
            "probes": [f"{check}-probe"],
        }
    ]
    doc["probes"] = [
        {
            "id": f"{check}-probe",
            "repository": "Org/cloudrepo",
            "workflow": "cloud.yml",
            "max_age_seconds": 7200,
            "gateway_check": check,
            "events": ["schedule"],
        }
    ]
    doc["ledger_readings"] = []
    return load_runtime(
        OWN_CONTRACT, environ={}, overlay=ModelBetaBoardOverlay.model_validate(doc)
    )


def _board_state(tmp_path: Path, check: str, results: list[ModelDelegationCheckResult]):
    rt = _runtime(check)
    source = FakeCheckResultSource(
        records=[r.model_dump(mode="json", exclude={"emitted"}) for r in results]
    )
    calls: list[list[str]] = []

    def run(argv, _timeout):
        calls.append(list(argv))
        return 0, CLOUD_RED + "\n", ""

    reads = refresh_probes(rt, tmp_path, NOW, run, lambda: NOW, check_results=source)
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    assert calls == [], "a scheduled-run probe never reads the cloud job run"
    assert source.calls == [rt.check_result_topic]
    return board.criteria[0]


@pytest.mark.parametrize("check", ["C16", "C30"])
def test_scheduled_pass_beats_a_stale_cloud_fail(
    tmp_path: Path, check: CheckId
) -> None:
    got = _board_state(tmp_path, check, [_result(check, EnumCheckVerdict.PASS, 10)])
    assert got.state == "pass"


@pytest.mark.parametrize("check", ["C16", "C30"])
def test_scheduled_fail_reads_fail(tmp_path: Path, check: CheckId) -> None:
    got = _board_state(tmp_path, check, [_result(check, EnumCheckVerdict.FAIL, 10)])
    assert got.state == "fail"


@pytest.mark.parametrize(
    "verdict", [EnumCheckVerdict.NOT_MEASURED, EnumCheckVerdict.PRECONDITION_ABSENT]
)
def test_an_unmeasured_run_is_never_a_pass(
    tmp_path: Path, verdict: EnumCheckVerdict
) -> None:
    got = _board_state(tmp_path, "C16", [_result("C16", verdict, 10)])
    assert got.state == "unread"


@pytest.mark.parametrize(
    "verdict", [EnumCheckVerdict.NOT_MEASURED, EnumCheckVerdict.PRECONDITION_ABSENT]
)
def test_an_unmeasured_newest_run_is_not_hidden_by_an_older_pass(
    tmp_path: Path, verdict: EnumCheckVerdict
) -> None:
    """AC1/AC3: the newest scheduled run decides the row; an older pass inside its freshness never stands in for it."""
    got = _board_state(
        tmp_path,
        "C14",
        [_result("C14", EnumCheckVerdict.PASS, 70), _result("C14", verdict, 10)],
    )
    assert got.state == "unread"
    assert got.sources[0].ref == "C14 scheduled run run-C14-10"


@pytest.mark.parametrize(
    ("minutes", "expected"), [(119, "pass"), (121, "stale"), (600, "stale")]
)
def test_a_reading_older_than_its_declared_freshness_is_stale(
    tmp_path: Path, minutes: int, expected: str
) -> None:
    """AC2: past the probe's max_age_seconds a scheduled run reads stale, never green, red or unread."""
    got = _board_state(
        tmp_path, "C30", [_result("C30", EnumCheckVerdict.PASS, minutes)]
    )
    assert got.state == expected


def test_a_stale_reading_still_names_its_run_and_time(tmp_path: Path) -> None:
    got = _board_state(tmp_path, "C30", [_result("C30", EnumCheckVerdict.PASS, 300)])
    assert got.state == "stale"
    source = got.sources[0]
    assert source.ref == "C30 scheduled run run-C30-300"
    assert source.observed_at == NOW - timedelta(minutes=300)


def test_the_rendered_row_shows_run_id_and_time(tmp_path: Path) -> None:
    """AC1: each delegation row on the page carries its newest scheduled run's id and time."""
    from omnimarket.nodes.node_beta_board_effect.handlers.render_beta_board import (
        render_page,
    )

    rt = _runtime("C16")
    source = FakeCheckResultSource(
        records=[
            _result("C16", EnumCheckVerdict.PASS, 10).model_dump(
                mode="json", exclude={"emitted"}
            )
        ]
    )
    reads = refresh_probes(
        rt, tmp_path, NOW, lambda *_: (0, "", ""), lambda: NOW, check_results=source
    )
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    page = render_page(board, 300)
    assert "run-C16-10" in page
    assert (NOW - timedelta(minutes=10)).strftime("%H:%M") in page


def test_one_scheduled_run_of_ten_passes_shows_ten_of_ten(tmp_path: Path) -> None:
    """The board fed one scheduled run of ten passes reads every check pass, from one bus read."""
    checks = [f"C{n}" for n in (11, 12, 13, 14, 15, 16, 17, 28, 29, 30)]
    doc = copy.deepcopy(OVERLAY)
    doc["criteria"] = [
        {
            "id": c,
            "condition": "c",
            "proof": "p",
            "owner_ticket": "OMN-1",
            "probes": [f"{c}-probe"],
        }
        for c in checks
    ]
    doc["probes"] = [
        {
            "id": f"{c}-probe",
            "repository": "Org/cloudrepo",
            "workflow": "cloud.yml",
            "max_age_seconds": 7200,
            "gateway_check": c,
            "events": ["schedule"],
        }
        for c in checks
    ]
    doc["ledger_readings"] = []
    rt = load_runtime(
        OWN_CONTRACT, environ={}, overlay=ModelBetaBoardOverlay.model_validate(doc)
    )
    source = FakeCheckResultSource(
        records=[
            _result(c, EnumCheckVerdict.PASS, 10).model_dump(
                mode="json", exclude={"emitted"}
            )
            for c in checks
        ]
    )

    def run(argv, _timeout):
        raise AssertionError("no cloud read")

    reads = refresh_probes(rt, tmp_path, NOW, run, lambda: NOW, check_results=source)
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    assert [c.state for c in board.criteria] == ["pass"] * 10
    assert source.calls == [rt.check_result_topic]


def test_the_board_shows_each_check_the_verdict_of_the_newest_scheduled_run(
    tmp_path: Path,
) -> None:
    """AC3: with a mixed scheduled run on the bus and a stale cloud failure for every check, the board equals the scheduled run, check by check, for a run three hours old inside its declared day of freshness."""
    checks = [f"C{n}" for n in (11, 12, 13, 14, 15, 16, 17, 28, 29, 30)]
    failing = {"C13", "C30"}
    doc = copy.deepcopy(OVERLAY)
    doc["criteria"] = [
        {
            "id": c,
            "condition": "c",
            "proof": "p",
            "owner_ticket": "OMN-1",
            "probes": [f"{c}-probe"],
        }
        for c in checks
    ]
    doc["probes"] = [
        {
            "id": f"{c}-probe",
            "repository": "Org/cloudrepo",
            "workflow": "cloud.yml",
            "max_age_seconds": 86400,
            "gateway_check": c,
            "events": ["schedule"],
        }
        for c in checks
    ]
    doc["ledger_readings"] = []
    rt = load_runtime(
        OWN_CONTRACT, environ={}, overlay=ModelBetaBoardOverlay.model_validate(doc)
    )
    scheduled = {
        c: EnumCheckVerdict.FAIL if c in failing else EnumCheckVerdict.PASS
        for c in checks
    }
    source = FakeCheckResultSource(
        records=[
            _result(c, v, 180).model_dump(mode="json", exclude={"emitted"})
            for c, v in scheduled.items()
        ]
    )

    def run(argv, _timeout):
        raise AssertionError("no cloud read")

    reads = refresh_probes(rt, tmp_path, NOW, run, lambda: NOW, check_results=source)
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    assert {c.id: c.state for c in board.criteria} == {
        c: "fail" if c in failing else "pass" for c in checks
    }


def test_a_spent_stage_deadline_never_starves_a_scheduled_run_probe(
    tmp_path: Path,
) -> None:
    """The bus read has no source-control round trip, so the deadline that cuts workflow probes short never skips it.

    Live (2026-11-28): six workflow probes spent the stage deadline before C16 and C30 came up in the list, and both showed unread
    beside scheduled runs that read PASS on the bus.
    """
    doc = copy.deepcopy(OVERLAY)
    doc["criteria"] = [
        {
            "id": "C16",
            "condition": "c",
            "proof": "p",
            "owner_ticket": "OMN-1",
            "probes": ["c16-probe"],
        }
    ]
    doc["probes"] = [
        {
            "id": "wf-probe",
            "repository": "Org/cloudrepo",
            "workflow": "wf.yml",
            "max_age_seconds": 7200,
        },
        {
            "id": "c16-probe",
            "repository": "Org/cloudrepo",
            "workflow": "cloud.yml",
            "max_age_seconds": 7200,
            "gateway_check": "C16",
            "events": ["schedule"],
        },
    ]
    doc["ledger_readings"] = []
    rt = load_runtime(
        OWN_CONTRACT, environ={}, overlay=ModelBetaBoardOverlay.model_validate(doc)
    )
    ticks = iter(range(1_000_000))

    def clock():
        # every reading of the clock is one stage deadline later than the last
        return NOW + timedelta(seconds=next(ticks) * rt.stage_deadline_seconds)

    source = FakeCheckResultSource(
        records=[
            _result("C16", EnumCheckVerdict.PASS, 10).model_dump(
                mode="json", exclude={"emitted"}
            )
        ]
    )

    def run(argv, _timeout):
        raise AssertionError("the deadline was spent before any workflow probe")

    reads = refresh_probes(rt, tmp_path, NOW, run, clock, check_results=source)
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    assert board.criteria[0].state == "pass"
