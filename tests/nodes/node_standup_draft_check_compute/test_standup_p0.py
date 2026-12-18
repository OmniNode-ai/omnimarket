# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The people-decided P0 list leads every standup and no other blocker is allowed (OMN-27788).

RULING 2026-12-17T15:49:29Z: "stop letting the AI daily report agent dictate blockers; humans should decide what's truly P0".
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_standup_draft_check_compute.handlers.handler_standup_draft_check import (
    check,
)

pytestmark = pytest.mark.unit

MILESTONE = "Milestone: Cloud dev working. It works. A customer can sign in, connect, send work and get a result."
P0_LINE = (
    "P0: Gateway fixes on dev are rolled out and working. Delegation on dev works. Delegation on staging is not built yet, "
    "no check reads it. Delegation in production is not yet proven; it waits on dev testing."
)
BLOCKED = (
    "Still blocked: production waits on dev testing; Jake runs the move once it passes."
)


def _item(
    item_id: str, name: str, keywords: list[str], state: str
) -> dict[str, object]:
    return {
        "id": item_id,
        "name": name,
        "keywords": keywords,
        "when": "",
        "check_ids": [],
        "not_built": "",
        "state": state,
        "reason": "",
    }


FACTS: dict[str, object] = {
    "current_milestone": {
        "configured": True,
        "name": "Cloud dev working",
        "overall": "works",
        "steps": [],
        "date": {"source": "ledger_ruling", "ref": "cloud-dev-working", "value": ""},
    },
    "milestone_work": {
        "read": True,
        "linked_changes": 0,
        "merged_total": 0,
        "linked_tickets": {},
    },
    "p0": {
        "configured": True,
        "problem": "",
        "source": "the settings store",
        "items": [
            _item(
                "dev-build",
                "Gateway fixes rolled out to dev",
                ["gateway fixes", "new dev build"],
                "works",
            ),
            _item(
                "dev-delegation",
                "Delegation works on dev",
                ["delegation on dev", "dev testing"],
                "works",
            ),
            _item("staging", "Delegation works on staging", ["staging"], "not_built"),
            _item(
                "prod",
                "Delegation works in production",
                ["production", "prod "],
                "not_built",
            ),
        ],
        "fast_follow": [
            {
                "id": "key-leak",
                "name": "Key-leak testing",
                "keywords": ["key-leak", "key leak"],
            },
            {
                "id": "dashboard-gaps",
                "name": "Dashboard data gaps",
                "keywords": ["dashboard data"],
            },
        ],
    },
}


def draft(
    p0: str | None = P0_LINE, blocked: str = BLOCKED, milestone: str = MILESTONE
) -> str:
    lead = f"{p0}\n\n" if p0 else ""
    return f"{lead}{milestone}\n\nDelegation readiness: 5 of 5 ready.\n\n{blocked}\n"


def rules(text: str, facts: dict[str, object] | None = None) -> list[str]:
    return [f.rule for f in check(text, FACTS if facts is None else facts).findings]


def test_the_reference_p0_draft_passes() -> None:
    assert rules(draft()) == []


def test_a_draft_with_no_p0_paragraph_fails() -> None:
    assert "p0-line" in rules(draft(p0=None))


def test_the_p0_paragraph_must_come_first() -> None:
    text = f"{MILESTONE}\n\n{P0_LINE}\n\nDelegation readiness: 5 of 5 ready.\n\n{BLOCKED}\n"
    assert "p0-first" in rules(text)


def test_every_p0_item_is_named_in_the_p0_paragraph() -> None:
    short = "P0: Delegation on dev works. Delegation in production is not yet proven."
    found = rules(draft(p0=short))
    assert found.count("p0-item") == 2  # the gateway fixes and staging are absent


def test_an_item_state_that_disagrees_with_the_facts_fails() -> None:
    lie = P0_LINE.replace(
        "Delegation in production is not yet proven",
        "Delegation in production works",
    )
    assert "p0-state" in rules(draft(p0=lie))


def test_a_blocker_that_is_not_on_the_p0_list_fails() -> None:
    blocked = (
        "Still blocked: the installer download is slow; the automatic checks time out."
    )
    assert "blocker-not-p0" in rules(draft(blocked=blocked))


def test_a_fast_follow_named_as_a_blocker_fails() -> None:
    blocked = "Still blocked: key-leak testing has not run."
    assert rules(draft(blocked=blocked)).count("blocker-fast-follow") == 1
    assert "blocker-not-p0" not in rules(draft(blocked=blocked))


def test_a_fast_follow_in_a_seen_not_blocking_line_passes() -> None:
    blocked = (
        "Still blocked: production waits on dev testing. "
        "Seen, not blocking: key-leak testing and dashboard data gaps."
    )
    assert rules(draft(blocked=blocked)) == []


def test_a_long_seen_not_blocking_line_fails() -> None:
    filler = " ".join(["word"] * 40)
    blocked = f"Still blocked: nothing. Seen, not blocking: {filler}."
    assert "seen-not-blocking-long" in rules(draft(blocked=blocked))


def test_still_blocked_nothing_passes() -> None:
    assert rules(draft(blocked="Still blocked: nothing.")) == []


def test_a_blocker_named_outside_the_final_paragraph_fails() -> None:
    milestone = MILESTONE + " The slow installer is a blocker for every customer."
    assert "blocker-not-p0" in rules(draft(milestone=milestone))


def test_a_missing_p0_setting_fails_every_draft() -> None:
    facts = {
        **FACTS,
        "p0": {
            "configured": False,
            "problem": "no p0_items",
            "items": [],
            "fast_follow": [],
        },
    }
    assert "p0-setting" in rules(draft(), facts)


def test_facts_without_a_p0_section_keep_the_old_rules() -> None:
    facts = {k: v for k, v in FACTS.items() if k != "p0"}
    old = (
        f"{MILESTONE}\n\nDelegation readiness: 5 of 5 ready.\n\n"
        "Still blocked: the installer download is slow.\n"
    )
    assert not any(r.startswith(("p0", "blocker")) for r in rules(old, facts))
