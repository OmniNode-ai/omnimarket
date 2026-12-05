# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: the board built from the deployment's own settings cites a scheduled run per check.

The board is built over the ten delegation checks, each a probe read from its scheduled run
inside a two hour bound (as the deployment's settings declare them), fed one scheduled run per
check on the bus and a stale cloud failure for every check. Each of the
ten delegation checks reads its own scheduled run's verdict and cites that run's id, and a
run older than two hours reads stale, never a verdict.
"""

from __future__ import annotations

import copy
import re
from datetime import timedelta
from pathlib import Path
from typing import cast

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
    CheckId,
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

TEN = ("C11", "C12", "C13", "C14", "C15", "C16", "C17", "C28", "C29", "C30")
FAILING = {"C13", "C16"}
OLD = {"C30": 300}
RUN_ID = re.compile(r"^(C\d+) scheduled run (c\d+)-(\d{8}T\d{6}Z)-[0-9a-f]{8}$")


def _runtime():
    doc = copy.deepcopy(OVERLAY)
    doc["criteria"] = [
        {
            "id": c,
            "condition": "c",
            "proof": "p",
            "owner_ticket": "OMN-1",
            "probes": [f"{c}-probe"],
        }
        for c in TEN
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
        for c in TEN
    ]
    doc["ledger_readings"] = []
    return load_runtime(
        OWN_CONTRACT, environ={}, overlay=ModelBetaBoardOverlay.model_validate(doc)
    )


def _scheduled(check: str, minutes: int) -> ModelDelegationCheckResult:
    ok = check not in FAILING
    at = NOW - timedelta(minutes=minutes)
    return ModelDelegationCheckResult(
        correlation_id="c",
        check_id=cast(CheckId, check),
        run_id=f"{check.lower()}-{at.strftime('%Y%m%dT%H%M%SZ')}-9347bbd8",
        created_at=at,
        finished_at=at,
        event="schedule",
        status="completed",
        conclusion="success" if ok else "failure",
        verdict=EnumCheckVerdict.PASS if ok else EnumCheckVerdict.FAIL,
        clauses=(ModelCheckClause(name="receipt_identity", ok=ok, detail="d"),),
    )


def test_the_published_board_cites_each_checks_scheduled_run_and_its_verdict(
    tmp_path: Path,
) -> None:
    rt = _runtime()
    source = FakeCheckResultSource(
        records=[
            _scheduled(c, OLD.get(c, 10)).model_dump(mode="json", exclude={"emitted"})
            for c in TEN
        ]
    )
    cloud_red = run_list_answer([("completed", "failure", ago(minutes=5))])
    cloud_calls: list[list[str]] = []

    def run(argv, _timeout):
        cloud_calls.append(list(argv))
        return 0, cloud_red + "\n", ""

    reads = refresh_probes(rt, tmp_path, NOW, run, lambda: NOW, check_results=source)
    assert cloud_calls == []
    board = build_board(rt.overlay, {r.source_id: r for r in reads.reads}, NOW)
    rows = {c.id: c for c in board.criteria}
    for check in TEN:
        legs = [s for s in rows[check].sources if s.kind == "gateway_leg"]
        assert len(legs) == 1, check
        cited = RUN_ID.match(legs[0].ref or "")
        assert cited, (check, legs[0].ref)
        assert cited.group(1) == check
        if check in OLD:
            assert rows[check].state == "stale"
            assert legs[0].observed_at == NOW - timedelta(minutes=OLD[check])
        else:
            assert rows[check].state == ("fail" if check in FAILING else "pass")
