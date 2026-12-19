# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner summary leads with the people-decided P0 list and names no other blocker (OMN-27788).

RULING 2026-12-17T15:49:29Z: "stop letting the AI daily report agent dictate blockers; humans should decide what's truly P0".
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_owner_summary_effect.handlers import HandlerOwnerSummary

from .test_omitted_line_contract import _draft, _facts

pytestmark = pytest.mark.unit
HANDLER = HandlerOwnerSummary()

P0_BLOCK = (
    "P0 (decided by people): The new dev build is rolled out and working. Delegation on dev works. "
    "Delegation on staging is not built yet, no check reads it. Delegation in production is not yet proven."
)


def _item(item_id: str, name: str, keywords: list[str], state: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "name": name,
        "keywords": keywords,
        "state": state,
        "check_ids": [],
        "not_built": "",
        "reason": "",
    }


P0: dict[str, Any] = {
    "configured": True,
    "problem": "",
    "source": "the settings store",
    "items": [
        _item(
            "dev-build", "New dev build rolled out to dev", ["new dev build"], "works"
        ),
        _item(
            "dev-delegation", "Delegation works on dev", ["delegation on dev"], "works"
        ),
        _item("staging", "Delegation works on staging", ["staging"], "not_built"),
        _item("prod", "Delegation works in production", ["production"], "not_built"),
    ],
    "fast_follow": [
        {"id": "key-leak", "name": "Key-leak testing", "keywords": ["key-leak"]}
    ],
}


def _with_p0(p0: dict[str, Any] = P0):
    return _facts().model_copy(update={"p0": p0})


def _seen_draft() -> str:
    """The sound draft with its blocked sentences moved into one short 'Seen, not blocking' line."""
    lines = []
    for line in _draft().splitlines():
        if "blocked" in line:
            line = "Seen, not blocking: " + line
        lines.append(line)
    return P0_BLOCK + "\n\n" + "\n".join(lines) + "\n"


def test_a_draft_that_leads_with_the_p0_list_passes() -> None:
    assert HANDLER.check_draft(_seen_draft(), _with_p0()) == []


def test_the_old_draft_with_no_p0_facts_still_passes() -> None:
    assert HANDLER.check_draft(_draft(), _facts()) == []


def test_a_draft_with_no_p0_section_fails() -> None:
    problems = HANDLER.check_draft(_draft(), _with_p0())
    assert any("must open with the P0 section" in p for p in problems)


def test_the_p0_section_must_come_first() -> None:
    text = _draft() + "\n" + P0_BLOCK + "\n(via Owner's agent)\n"
    assert any(
        "must open with the P0 section" in p
        for p in HANDLER.check_draft(text, _with_p0())
    )


def test_every_p0_item_is_named_with_its_live_state() -> None:
    lie = _seen_draft().replace(
        "Delegation in production is not yet proven.", "Delegation in production works."
    )
    problems = HANDLER.check_draft(lie, _with_p0())
    assert any("p0-state" in p for p in problems)
    short = _seen_draft().replace(
        " Delegation on staging is not built yet, no check reads it.", ""
    )
    assert any("p0-item" in p for p in HANDLER.check_draft(short, _with_p0()))


def _plus(sentence: str) -> str:
    """The sound P0 draft with one more line above the Not listed line."""
    return _seen_draft().replace("Not listed:", f"{sentence}\nNot listed:")


def test_an_agent_found_blocker_that_is_not_p0_fails() -> None:
    problems = HANDLER.check_draft(
        _plus("The landing controller is a blocker today."), _with_p0()
    )
    assert any("blocker-not-p0" in p for p in problems)


def test_a_fast_follow_named_as_a_blocker_fails() -> None:
    problems = HANDLER.check_draft(_plus("The key-leak run is blocked."), _with_p0())
    assert any("blocker-fast-follow" in p for p in problems)


def test_a_blocker_that_names_a_p0_item_is_allowed() -> None:
    assert (
        HANDLER.check_draft(
            _plus("Production is blocked until dev passes."), _with_p0()
        )
        == []
    )


def test_a_missing_p0_list_fails_every_draft() -> None:
    facts = _with_p0(
        {"configured": False, "problem": "no p0_items", "items": [], "fast_follow": []}
    )
    assert any(
        "the P0 list is missing" in p for p in HANDLER.check_draft(_seen_draft(), facts)
    )
