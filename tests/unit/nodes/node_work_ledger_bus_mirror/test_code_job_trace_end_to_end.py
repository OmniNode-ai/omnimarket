# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bytes one announcer publishes at a job's end become one ledger row (OMN-28875).

No broker stands between them: the traced payload the sender published is handed
to the mirror's own ``handle_payload`` unchanged, and the row holds exactly the
attempts and checks that job had.
"""

from __future__ import annotations

import copy

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    ModelDeclaredCheck,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    TRACED,
    answer,
    cut,
    drive,
)

pytestmark = pytest.mark.unit

CHECKS = (
    ModelDeclaredCheck(
        name="tests",
        argv=("pytest", "tests/test_m.py"),
        targets=("tests/test_m.py",),
    ),
    ModelDeclaredCheck(
        name="lint",
        argv=("ruff", "check", "src/"),
        targets=("src/",),
    ),
)


def test_code_job_trace_end_to_end_announcer_bytes_to_ledger_row() -> None:
    result, _, publisher, request = drive(
        [cut(1), answer(2)],
        check_passes=(True, True),
        checks=CHECKS,
        caller_lane="dev",
        ticket="OMN-9",
    )
    assert result.status == "accepted"
    topic, payload = publisher.sent[-1]
    assert topic == TRACED
    before = copy.deepcopy(payload)

    append = HandlerWorkLedgerDelegationMirror().handle_payload(
        payload,
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )

    assert payload == before
    cells = append.rows.split(" | ")
    assert f"run={request.correlation_id}" in cells
    for cell in (
        "lane=dev",
        "src=rsd",
        "step=code-edit",
        "outcome=accepted",
        "attempts=2",
        "models=served-model",
        "tokens_in=0",
        "tokens_out=0",
        "attempt_list=1,unreported,unreported,0/0,cut_off;2,run-2,served-model,0/0,answered",
        "checks=tests:passed,lint:passed",
        "ticket=OMN-9",
    ):
        assert cell in cells, cell
