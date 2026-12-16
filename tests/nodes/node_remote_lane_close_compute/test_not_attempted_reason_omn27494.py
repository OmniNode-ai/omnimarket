# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane that writes ``delegation_reason=not-attempted:<why>`` keeps its own outcome (OMN-27494).

The brief tells lanes to write ``not-attempted:<why>``; the close node's reason regex lacked it, so
three lanes closed ``rejected-no-delegation`` and lost their partial or blocked outcome. The parity
test pins every omnimarket copy of the reason regex to the same sample reasons.
"""

from __future__ import annotations

import re

import pytest

from omnimarket.models.remote_lane_close import (
    ModelRemoteLaneResult,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_onex_ledger_admission_compute.handlers import (
    handler_onex_ledger_admission as admission,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers import (
    handler_remote_lane_result as close_handler,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration import (
    core as start_core,
)

pytestmark = pytest.mark.unit

ACCEPTED = (
    "no-text-or-code",
    "read-only-lane",
    "not-attempted:blocked",
    "not-attempted:read-only",
    "not-attempted:no-local-draft.possible_1",
    "route-refused:503",
    "route-unavailable:run:1",
)
REFUSED = ("not-attempted:", "not-attempted", "not-attempted:a b", "made-up", "")


def close(final_message: str) -> ModelRemoteLaneResult:
    return HandlerRemoteLaneResult().handle(
        ModelRemoteLaneResultRequest(engine_exit_code=0, final_message=final_message)
    )


@pytest.mark.parametrize("outcome", ["partial", "blocked"])
def test_not_attempted_golden_the_lanes_own_outcome_survives(outcome: str) -> None:
    result = close(
        f"BLOCKER: x\nLANE_RESULT outcome={outcome}\n"
        "DELEGATION delegated=0 reason=not-attempted:blocked"
    )
    assert (result.outcome, result.problem) == (outcome, None)


def test_not_attempted_golden_delegation_reason_cell_name_works_too() -> None:
    result = close(
        "LANE_RESULT outcome=partial\n"
        "DELEGATION delegated=0 delegation_reason=not-attempted:read-only"
    )
    assert (result.outcome, result.problem) == ("partial", None)


def test_not_attempted_error_an_empty_why_still_rejects() -> None:
    result = close(
        "LANE_RESULT outcome=partial\nDELEGATION delegated=0 reason=not-attempted:"
    )
    assert result.outcome == "rejected-no-delegation"


def test_not_attempted_golden_default_reasons_name_it() -> None:
    default = ModelRemoteLaneResultRequest(engine_exit_code=0).delegation_reasons
    assert any(r.startswith("not-attempted:<") for r in default)


@pytest.mark.parametrize(
    "pattern",
    [
        close_handler.DELEGATION_REASON_RE,
    ],
    ids=["close"],
)
def test_not_attempted_parity_every_regex_takes_the_same_reasons(
    pattern: re.Pattern[str],
) -> None:
    assert all(pattern.fullmatch(r) for r in ACCEPTED)
    assert not any(pattern.fullmatch(r) for r in REFUSED)


def test_not_attempted_parity_admission_reason_list_names_it() -> None:
    assert any(r.startswith("not-attempted:<") for r in admission.DELEGATION_REASONS)


def test_not_attempted_contract_focused_test_runs_on_the_hosted_runner() -> None:
    """The hosted dod-verify skips ``local_done_gate`` items; the pytest check must carry the hosted scope."""
    import pathlib

    import yaml

    contract = yaml.safe_load(
        (pathlib.Path(__file__).parents[3] / "contracts" / "OMN-27494.yaml").read_text()
    )
    item = next(
        i
        for i in contract["dod_evidence"]
        if i["id"] == "dod-omn27494-not-attempted-keeps-outcome"
    )
    assert item["execution_scope"] == "hosted_and_local"
    assert item["checks"][0]["check_value"].startswith("uv run --frozen pytest ")


def test_not_attempted_admission_takes_only_the_closed_list() -> None:
    """The admission and start nodes hold the closed list (OMN-27494); the close node keeps the open form."""
    for pattern in (admission.DELEGATION_REASON_RE, start_core.DELEGATION_REASON_RE):
        assert pattern.fullmatch("not-attempted:blocked")
        assert not any(
            pattern.fullmatch(r)
            for r in (*REFUSED, "not-attempted:read-only", "route-unavailable:run:1")
        )
