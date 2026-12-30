# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The exclusion list and the verdict a person reopened each have one stored source (OMN-28273).

The exclusion list is the settings store's ``sprint_closer_exclusions`` record. The verdict a Done rested on
is the closer's ``closer-done-verdicts.json`` in its state directory. A source that cannot be read holds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    COUNTS,
    TICKET,
    VERDICT_FILE,
    Linear,
    World,
    assert_done,
    assert_held,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def test_closer_stored_facts_exclusion_list_holds_a_listed_ticket(
    world: World,
) -> None:
    world.exclude("omn-1 ")
    linear = Linear()
    assert_held(world.run(linear), linear, "exclusion:listed")


class _Silent:
    """A settings store that does not answer."""

    async def read_current(self, overlay_id: str) -> None:
        raise ConnectionError(overlay_id)


@pytest.mark.parametrize(
    "document",
    [{"excluded_ticket_ids": "nope"}, {"other": []}],
    ids=["not-a-list", "no-list"],
)
def test_closer_stored_facts_exclusion_record_unreadable_holds(
    world: World, document: dict[str, object]
) -> None:
    world.load_exclusions(document)
    linear = Linear()
    assert_held(world.run(linear), linear, "exclusion:unread")


@pytest.mark.parametrize("how", ["no-record", "no-answer", "no-store"])
def test_closer_stored_facts_exclusion_list_unread_holds(
    world: World, how: str
) -> None:
    empty: dict[str, object] = {
        "no-record": InMemoryOverlayStore(),
        "no-answer": _Silent(),
        "no-store": None,
    }
    world.store = cast(Any, empty[how])
    linear = Linear()
    assert_held(world.run(linear), linear, "exclusion:unread")


@pytest.mark.parametrize(
    "document", ["not json", json.dumps({TICKET: {"total_checks": "x"}}), "[]"]
)
def test_closer_stored_facts_stored_verdicts_unread_holds(
    world: World, document: str
) -> None:
    (world.state_dir / VERDICT_FILE).write_text(document, encoding="utf-8")
    linear = Linear()
    assert_held(world.run(linear), linear, "stored verdicts were not read")


def test_closer_stored_facts_a_done_records_the_verdict_it_rested_on(
    world: World,
) -> None:
    first = Linear()
    assert_done(world.run(first), first)
    stored = json.loads((world.state_dir / VERDICT_FILE).read_text(encoding="utf-8"))
    assert stored == {TICKET: COUNTS}
    # A person reopens it; the same verdict does not set it Done again.
    second = Linear(reopened=True)
    assert_held(world.run(second), second, "reopened:unchanged")


def test_closer_stored_facts_a_changed_verdict_closes_a_reopened_ticket(
    world: World,
) -> None:
    world.store_verdict(total_checks=2, verified_count=2)
    linear = Linear(reopened=True)
    assert_done(world.run(linear), linear)


def test_closer_stored_facts_a_refused_done_keeps_the_earlier_record(
    world: World,
) -> None:
    world.store_verdict(total_checks=2, verified_count=2)
    linear = Linear(reopened=True)
    linear.refuse = True
    with pytest.raises(RuntimeError, match="done_write_refused"):
        world.run(linear)
    stored = json.loads((world.state_dir / VERDICT_FILE).read_text(encoding="utf-8"))
    assert stored == {TICKET: {**COUNTS, "total_checks": 2, "verified_count": 2}}
