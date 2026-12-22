# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The escalation plan of the landing pass, from the controller's recorded escalation rows.

One row per kind and outcome the controller's tick receipts recorded for ticks 16464 to 16763 (escalation_decide
spawned and head-moved, escalation_triage spawned, escalation_conflict spawned, escalation_superseded not_superseded
and moved, cause_refused cause_not_shared). The decision log was not readable on the host that built this test, so each
row is built from the landing controller script's own code (``escalation_plan``, ``escalation_actions``,
``superseded_close``, ``release_misparked_causes``) and the tick that recorded the kind and outcome is named per case.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_escalation_plan_compute import (
    HandlerPrLandingEscalationDeliver,
    HandlerPrLandingEscalationPlan,
    HandlerPrLandingMisparkedRelease,
)
from omnimarket.nodes.node_pr_landing_escalation_plan_compute.models.model_escalation_plan import (
    ModelEscalationDeliverRequest,
    ModelEscalationPlanRequest,
    ModelMisparkedReleaseRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-14T06:00:00Z"
HEAD = "a" * 40
MOVED = "b" * 40
POLICY = {
    "max_workers": 4,
    "max_workers_per_repo": 2,
    "lease_seconds": 2700,
    "load_pause_threshold": 20,
}


def _plan_request(
    stage: str, short: str = "omnimarket#7001"
) -> ModelEscalationPlanRequest:
    return ModelEscalationPlanRequest.model_validate(
        {
            "now": NOW,
            "policy": POLICY,
            "available_engines": ["codex"],
            "escalation_engine": "codex",
            "load1": 1.0,
            "next_lease_id": 9100,
            "candidates": [
                {
                    "short": short,
                    "head": HEAD,
                    "base": "dev",
                    "stage": stage,
                    "why": "head_cap",
                }
            ],
        }
    )


def _spawn(lease_id: int, pid: int | None = 4242) -> dict[str, Any]:
    return {
        "lease_id": lease_id,
        "pid": pid,
        "error": "" if pid else "no host had room",
    }


# (kind recorded, outcome recorded, ticks of the log that recorded it, stage planned, live head at delivery)
SPAWNED = [
    ("escalation_decide", "spawned", (16471, 16473), "decide"),
    ("escalation_triage", "spawned", (16464, 16477), "triage"),
    ("escalation_conflict", "spawned", (16472, 16491), "conflict"),
]


@pytest.mark.parametrize(("kind", "outcome", "ticks", "stage"), SPAWNED)
def test_escplan_spawned_rows(
    kind: str, outcome: str, ticks: tuple[int, ...], stage: str
) -> None:
    plan = HandlerPrLandingEscalationPlan().handle(_plan_request(stage))
    assert [(i.stage, i.short, i.head) for i in plan.plan] == [
        (stage, "omnimarket#7001", HEAD)
    ]
    item = plan.plan[0]
    assert item.lease_id == 9100
    assert plan.next_lease_id == 9101
    assert plan.leases[-1].pr == "OmniNode-ai/omnimarket#7001"
    assert (
        plan.leases[-1].brief_class
        == {
            "conflict": "conflict_substantive",
            "triage": "real_red",
            "decide": "real_red",
        }[stage]
    )
    assert item.action is not None
    assert item.action.brief.brief_class == f"head_cap_{stage}"
    rows = (
        HandlerPrLandingEscalationDeliver()
        .handle(
            ModelEscalationDeliverRequest.model_validate(
                {
                    "plan": [i.model_dump() for i in plan.plan],
                    "live_heads": {"omnimarket#7001": HEAD},
                    "spawns": [_spawn(9100)],
                }
            )
        )
        .rows
    )
    assert [(r.kind, r.outcome, r.subject, r.head_sha) for r in rows] == [
        (kind, outcome, "omnimarket#7001", HEAD)
    ]
    assert ticks  # the recorded ticks this row is the kind and outcome of


def test_escplan_decide_head_moved_row() -> None:
    """Tick 16663: the head moved between the plan and the delivery, so no worker starts."""
    plan = HandlerPrLandingEscalationPlan().handle(_plan_request("decide"))
    out = HandlerPrLandingEscalationDeliver().handle(
        ModelEscalationDeliverRequest.model_validate(
            {
                "plan": [i.model_dump() for i in plan.plan],
                "live_heads": {"omnimarket#7001": MOVED},
                "spawns": [],
            }
        )
    )
    assert [(r.kind, r.outcome) for r in out.rows] == [
        ("escalation_decide", "head-moved")
    ]
    assert out.rows[0].detail.startswith(
        "omnimarket#7001 is at bbbbbbbbbb, not the aaaaaaaaaa"
    )
    assert out.spawn_leases == ()


def _superseded(facts: dict[str, Any]) -> list[Any]:
    plan = HandlerPrLandingEscalationPlan().handle(_plan_request("superseded"))
    assert [(i.stage, i.base, i.action) for i in plan.plan] == [
        ("superseded", "dev", None)
    ]
    assert plan.leases == ()
    return list(
        HandlerPrLandingEscalationDeliver()
        .handle(
            ModelEscalationDeliverRequest.model_validate(
                {
                    "plan": [i.model_dump() for i in plan.plan],
                    "live_heads": {},
                    "superseded": {"omnimarket#7001": facts},
                }
            )
        )
        .rows
    )


OPEN = {
    "state": "OPEN",
    "head": HEAD,
    "additions": 12,
    "deletions": 3,
    "changed_files": 2,
}


def test_escplan_superseded_not_superseded_row() -> None:
    """Ticks 16471 and 16476: the change is not on the base, so the PR stays for the next stage."""
    rows = _superseded({**OPEN, "on_base": False})
    assert [(r.kind, r.outcome, r.detail) for r in rows] == [
        ("escalation_superseded", "not_superseded", "its change is not on the base")
    ]
    unread = _superseded({**OPEN, "on_base": None})
    assert unread[0].detail == "whether its change is on the base could not be read"


def test_escplan_superseded_moved_row() -> None:
    """Ticks 16483 and 16500: the PR is no longer open at the planned head."""
    rows = _superseded({**OPEN, "head": MOVED, "on_base": True})
    assert [(r.kind, r.outcome) for r in rows] == [("escalation_superseded", "moved")]
    assert rows[0].detail == "state OPEN head bbbbbbbbbbbb"


def test_escplan_superseded_empty_diff_asks_the_close_operation() -> None:
    out = HandlerPrLandingEscalationDeliver().handle(
        ModelEscalationDeliverRequest.model_validate(
            {
                "plan": [
                    i.model_dump()
                    for i in HandlerPrLandingEscalationPlan()
                    .handle(_plan_request("superseded"))
                    .plan
                ],
                "live_heads": {},
                "superseded": {
                    "omnimarket#7001": {
                        **OPEN,
                        "additions": 0,
                        "deletions": 0,
                        "on_base": None,
                    }
                },
            }
        )
    )
    assert [(r.kind, r.outcome) for r in out.rows] == [
        ("escalation_superseded", "close_requested")
    ]
    assert out.closes[0].short == "omnimarket#7001"
    assert "its net diff against its base is empty" in out.closes[0].why


def test_escplan_cause_refused_cause_not_shared_row() -> None:
    """Tick 16483: a cause parked on a result the controller refuses is released to per-PR workers."""
    out = HandlerPrLandingMisparkedRelease().handle(
        ModelMisparkedReleaseRequest.model_validate(
            {
                "leased": [],
                "causes": [
                    {
                        "key": "cause:OmniNode-ai/omnimarket:ci",
                        "outcome": "external_blocker",
                        "parked_until": None,
                        "last_kind": "external_blocker",
                        "refused": True,
                        "vet_refusal": "",
                        "members": ["omnimarket#7001", "omnimarket#7002"],
                    }
                ],
            }
        )
    )
    assert out.released == ("cause:OmniNode-ai/omnimarket:ci",)
    assert [(r.kind, r.outcome) for r in out.rows] == [
        ("cause_refused", "cause_not_shared")
    ]
    assert out.members_reset == ("omnimarket#7001", "omnimarket#7002")


def test_escplan_leased_cause_and_vetted_result_are_left() -> None:
    out = HandlerPrLandingMisparkedRelease().handle(
        ModelMisparkedReleaseRequest.model_validate(
            {
                "leased": ["cause:OmniNode-ai/omnimarket:ci"],
                "causes": [
                    {
                        "key": "cause:OmniNode-ai/omnimarket:ci",
                        "outcome": "external_blocker",
                        "last_kind": "external_blocker",
                        "refused": True,
                    },
                    {
                        "key": "cause:OmniNode-ai/omnimarket:lint",
                        "outcome": "external_blocker",
                        "last_kind": "external_blocker",
                        "refused": False,
                        "vet_refusal": "",
                    },
                ],
            }
        )
    )
    assert out.released == ()
    assert out.rows == ()


def test_escplan_slot_bounds_defer_a_stage() -> None:
    held = _plan_request("triage").model_copy(update={"fixer_hold": ("all",)})
    out = HandlerPrLandingEscalationPlan().handle(held)
    assert out.plan == ()
    assert out.summary.waiting == ("omnimarket#7001:fixer_hold",)
    assert out.next_lease_id == 9100
