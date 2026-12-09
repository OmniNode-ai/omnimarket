# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller orders dispatch and merges by the landing_priority setting (OMN-27100).

Exemplar: test_landing_shared_red_cause_pr.py, whose one-worker-slot and action-order tests this follows.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.models.overlay_documents.model_landing_priority_overlay import (
    LANDING_CLASSES,
    ModelLandingPriorityOverlay,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)

REPO = "OmniNode-ai/omnimarket"
ORDINARY = f"{REPO}#100"
RED_BASE_FIX = f"{REPO}#200"
T0 = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
DECLARED = list(LANDING_CLASSES)


def sha(label: str) -> str:
    return hashlib.sha1(label.encode()).hexdigest()


def pr(key: str, head: str, **fields: Any) -> dict[str, Any]:
    return {
        "pr": key,
        "head_sha": sha(head),
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "suspensions": [],
        "collaborator": False,
        "created_at": "2026-12-09T09:00:00Z",
        **fields,
    }


def red(key: str, head: str, **fields: Any) -> dict[str, Any]:
    return pr(key, head, ci="red", red_class="product", red_checks=["Unit"], **fields)


def facts(
    prs: list[dict[str, Any]], priority: list[str], **policy: int
) -> ModelLandingFacts:
    return ModelLandingFacts.model_validate(
        {
            "tick": 100,
            "observed_at": T0.isoformat(),
            "prs": prs,
            "state": {"last_tick": 99},
            "policy": policy,
            "base_heads": [{"repo": REPO, "head_sha": sha("b1")}],
            "landing_priority": priority,
        }
    )


def subjects(facts_in: ModelLandingFacts, kind: EnumLandingActionKind) -> list[str]:
    return [a.subject for a in decide_landing(facts_in).actions if a.kind is kind]


def ready_pair() -> list[dict[str, Any]]:
    """An older ordinary PR and a newer red-base fix, both ready."""
    return [
        pr(ORDINARY, "o1"),
        pr(
            RED_BASE_FIX,
            "r1",
            landing_class="red_base_fix",
            created_at="2026-12-09T10:00:00Z",
        ),
    ]


@pytest.mark.unit
def test_landing_priority_order_merges_the_red_base_fix_first() -> None:
    for order in (ready_pair(), list(reversed(ready_pair()))):
        merges = subjects(facts(order, DECLARED), EnumLandingActionKind.MERGE)
        assert merges[0] == RED_BASE_FIX
        assert ORDINARY in merges


@pytest.mark.unit
def test_landing_priority_order_dispatches_the_red_base_fix_first() -> None:
    prs = [
        red(ORDINARY, "o1", lacks_base_head=False),
        red(
            RED_BASE_FIX,
            "r1",
            lacks_base_head=False,
            landing_class="red_base_fix",
            created_at="2026-12-09T10:00:00Z",
        ),
    ]
    dispatched = subjects(
        facts(prs, DECLARED, max_workers=1), EnumLandingActionKind.DISPATCH_WORKER
    )
    assert dispatched == [RED_BASE_FIX]


@pytest.mark.unit
def test_landing_priority_order_control_no_setting_keeps_age_order() -> None:
    prs = [
        red(ORDINARY, "o1", lacks_base_head=False),
        red(
            RED_BASE_FIX,
            "r1",
            lacks_base_head=False,
            landing_class="red_base_fix",
            created_at="2026-12-09T10:00:00Z",
        ),
    ]
    dispatched = subjects(
        facts(prs, [], max_workers=1), EnumLandingActionKind.DISPATCH_WORKER
    )
    assert dispatched == [ORDINARY]


@pytest.mark.unit
def test_landing_priority_from_setting_a_changed_setting_changes_the_order() -> None:
    prs = [
        red(ORDINARY, "o1", lacks_base_head=False, landing_class="other"),
        red(
            RED_BASE_FIX,
            "r1",
            lacks_base_head=False,
            landing_class="red_base_fix",
            created_at="2026-12-09T10:00:00Z",
        ),
    ]
    declared = subjects(
        facts(prs, DECLARED, max_workers=1), EnumLandingActionKind.DISPATCH_WORKER
    )
    flipped = subjects(
        facts(prs, ["other", *[c for c in DECLARED if c != "other"]], max_workers=1),
        EnumLandingActionKind.DISPATCH_WORKER,
    )
    assert declared == [RED_BASE_FIX]
    assert flipped == [ORDINARY]


@pytest.mark.unit
def test_landing_priority_from_setting_document_validates_the_five_classes() -> None:
    doc = {
        "overlay_version": "1.0.0",
        "ticket": "OMN-27100",
        "landing_priority": DECLARED,
    }
    assert (
        list(ModelLandingPriorityOverlay.model_validate(doc).landing_priority)
        == DECLARED
    )
    for bad in (DECLARED[:-1], [*DECLARED, "other"], [*DECLARED[:-1], "invented"]):
        with pytest.raises(ValueError, match="landing_priority must name each"):
            ModelLandingPriorityOverlay.model_validate({**doc, "landing_priority": bad})


@pytest.mark.unit
def test_landing_priority_from_setting_is_a_declared_store_setting() -> None:
    from tests.unit.nodes.node_overlay_setting_set.support import contract

    rows = [
        r
        for r in contract()["settable_settings"]
        if r["overlay_id"] == "landing_priority"
    ]
    assert [r["key"] for r in rows] == ["landing_priority"]
