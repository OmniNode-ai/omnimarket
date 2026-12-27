# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The 60 changes that were ready on 2026-12-25 before 43 were made drafts by hand (OMN-27100).

The recorded read holds each change's ticket, that ticket's parents and the creation time. The classes below name root
tickets, never a change, so the replay is the rule's own answer and not a copy of the hand list.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.decide_ready_limit import (
    decide_ready_limit,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelReadyPlan,
    ModelTicketParents,
)

pytestmark = pytest.mark.unit

RECORDED = json.loads(
    (Path(__file__).parent / "ready_changes_2026_12_25.json").read_text(
        encoding="utf-8"
    )
)
CLASSES = [
    {"name": "unblocks", "tickets": ["OMN-21269", "OMN-21367"], "opens_ready": True},
    {
        "name": "delegation-runtime",
        "tickets": [
            "OMN-18300",
            "OMN-18852",
            "OMN-18925",
            "OMN-19432",
            "OMN-21430",
            "OMN-22874",
            "OMN-24028",
            "OMN-27099",
            "OMN-27237",
            "OMN-27589",
            "OMN-28013",
        ],
        "opens_ready": True,
    },
    {"name": "beta", "tickets": ["OMN-26044"], "opens_ready": False},
    {"name": "factory", "tickets": [], "opens_ready": False},
]


def _replay(classes: list[dict[str, object]]) -> ModelReadyPlan:
    settings = ModelLandingPriority.model_validate(
        {
            "act": False,
            "authors": ["operator", "writer-app"],
            "classes": classes,
            "repositories": {
                "omnimarket": {
                    "ready": 17,
                    "drafts_per_pass": 60,
                    "returns_per_pass": 3,
                }
            },
            "label": "waits-for-room",
            "near_end_pending": 5,
            "state_max_age_seconds": 900,
            "ticket_max_age_seconds": 3600,
            "ticket_max_depth": 12,
            "hold_window_hours": 720,
            "bus_lane": "dev",
            "bus_timeout_seconds": 60,
        }
    )
    changes = [
        ModelReadyChange(
            number=c["number"],
            head_sha=f"{c['number']:040x}",
            title=c["ticket"],
            author="operator" if c["by_operator"] else "writer-app",
            draft=False,
            created_at=c["created_at"],
            red_checks=1,
            total_checks=1,
        )
        for c in RECORDED["changes"]
    ]
    return decide_ready_limit(
        "omnimarket",
        changes,
        ModelTicketParents(parents=RECORDED["parents"]),
        settings,
    )


def _kept(plan: ModelReadyPlan) -> set[int]:
    return {row.number for row in plan.moved("keep")}


HAND = {c["number"] for c in RECORDED["changes"] if c["kept_by_hand"]}


def test_landing_ready_limit_replay_keeps_seventeen_and_names_each_difference() -> None:
    plan = _replay(CLASSES)
    kept = _kept(plan)

    assert (plan.ready_before, plan.ready_after, len(kept)) == (60, 17, 17)
    assert len(kept & HAND) == 14
    # Under the same delegation root as changes the hand list kept, and older than the two it displaces.
    assert kept - HAND == {9023, 9062, 9069}
    # The two newest of the full second class, and the only change of the third class.
    assert HAND - kept == {8612, 9082, 9083}
    classes = {row.number: row.priority_class for row in plan.rows}
    assert {classes[n] for n in (9023, 9062, 9069, 9082, 9083)} == {
        "delegation-runtime"
    }
    assert classes[8612] == "beta"


def test_replay_without_the_classes_keeps_only_the_oldest() -> None:
    """Negative control: the order comes from the setting, not from the recorded read."""
    kept = _kept(_replay(CLASSES[-1:]))
    assert kept == set(sorted(c["number"] for c in RECORDED["changes"])[:17])
    assert kept != _kept(_replay(CLASSES))
