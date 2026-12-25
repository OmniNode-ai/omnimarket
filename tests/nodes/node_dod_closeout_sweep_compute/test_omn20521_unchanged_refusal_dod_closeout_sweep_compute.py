# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20521: the closer skips a candidate whose refusal is unchanged, comments it once, and reads
a selected=0 run after a deferred backlog as a read failure.

Recorded runs (five whys 2026-12-11T09:32Z): every run since 12-09 read selected=12 open=12
held=200, the deferred count rose from 2963 to 3023 and the zero-flip streak reached 366. The
hold the closer already had keyed on the newest closer comment's time, so a ticket whose refusal
was recorded without a new comment never read as unchanged and was selected again each fire.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.dod_closeout_sweep import (
    ModelDodCloseoutDecisionRequest,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_rules import (
    scope_bundle,
    scope_examined_memory,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from tests.nodes.node_dod_closeout_sweep_compute.clear_guard_facts import (
    with_clear_facts,
)

pytestmark = pytest.mark.unit

SHA = "0123456789abcdef"
REFUSAL = "AC1:binding refused (test-selector-not-a-test-id)"


def _scope(n: int, *, sha: str = SHA) -> tuple[list[Any], list[Any], list[Any]]:
    ids = [f"OMN-{i:02d}" for i in range(1, n + 1)]
    candidates = [{"id": i, "state": "In Review", "sources": ["started"]} for i in ids]
    prs = [{"id": i, "merged": ["omnimarket#1"], "open": [], "error": ""} for i in ids]
    # No closer comment is readable for any of them: the refusal was never commented.
    text = [
        {
            "id": i,
            "text_sha": sha,
            "last_closeout_comment_at": "",
            "held_text_sha": "",
            "waiting_on": [],
        }
        for i in ids
    ]
    return candidates, prs, text


def _contracts(n: int) -> list[Any]:
    return [{"id": f"OMN-{i:02d}", "has_contract": True} for i in range(1, n + 1)]


def test_unchanged_refusal_is_skipped_on_the_next_run_with_recorded_numbers() -> None:
    """12 selected on run one; run two reads the same 12 refusals unchanged and selects none."""
    overlay = load_scope_overlay()
    scope = _scope(20)
    contracts = _contracts(20)
    first = scope_bundle(*scope, contracts, 12, overlay, examined={})
    selected = [c["id"] for c in first["candidates"]]
    assert len(selected) == 12
    refusals = [{"id": i, "signature": REFUSAL} for i in selected]
    memory = scope_examined_memory(
        *scope,
        contracts,
        12,
        overlay,
        {},
        "2026-12-11T09:00:00.000Z",
        refusals=refusals,
    )
    second = scope_bundle(*scope, contracts, 12, overlay, examined=memory)
    again = [c["id"] for c in second["candidates"]]
    assert not set(again) & set(selected)
    assert set(selected) <= set(second["held"])
    assert len(again) == 8


def test_changed_description_releases_the_skipped_candidate() -> None:
    overlay = load_scope_overlay()
    scope = _scope(1)
    contracts = _contracts(1)
    memory = scope_examined_memory(
        *scope,
        contracts,
        1,
        overlay,
        {},
        "2026-12-11T09:00:00.000Z",
        refusals=[{"id": "OMN-01", "signature": REFUSAL}],
    )
    held = scope_bundle(*scope, contracts, 1, overlay, examined=memory)
    assert held["held"] == ["OMN-01"]
    changed = _scope(1, sha="fedcba9876543210")
    freed = scope_bundle(*changed, contracts, 1, overlay, examined=memory)
    assert [c["id"] for c in freed["candidates"]] == ["OMN-01"]


def test_a_candidate_with_no_recorded_refusal_is_not_skipped() -> None:
    # CONTROL: selection alone, with no refusal recorded, holds nothing without a comment.
    overlay = load_scope_overlay()
    scope = _scope(2)
    contracts = _contracts(2)
    memory = scope_examined_memory(
        *scope, contracts, 2, overlay, {}, "2026-12-11T09:00:00.000Z"
    )
    bundle = scope_bundle(*scope, contracts, 2, overlay, examined=memory)
    assert bundle["held"] == []


def _decide(prior: str) -> Any:
    return HandlerDodCloseoutSweep().handle(
        ModelDodCloseoutDecisionRequest.model_validate(
            with_clear_facts(
                {
                    "kind": "decide_ticket",
                    "date": "2026-12-11",
                    "ticket_id": "OMN-20124",
                    "run_key": "2026-12-11T0945Z",
                    "acs": [
                        {
                            "label": "AC1",
                            "proposed": True,
                            "refused": "no-repo",
                            "accepted": False,
                        }
                    ],
                    "prior_signature": prior,
                }
            )
        )
    )


def test_a_refusal_is_commented_once_actor_line_first() -> None:
    first = _decide("")
    assert first.comment_due is True
    assert first.comment_text is not None
    assert first.comment_text.splitlines()[0].startswith("actor: ")
    assert first.signature is not None
    second = _decide(first.signature)
    assert second.comment_due is False
    assert second.comment_text is None
    assert second.signature == first.signature


def test_a_different_refusal_is_commented_again() -> None:
    first = _decide("")
    other = _decide("signature=AC9:something else")
    assert first.comment_due is True
    assert other.comment_due is True
    assert other.comment_text is not None
