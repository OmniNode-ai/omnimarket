# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A try is given back once, and only to the change whose refusal was recorded."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_landing_not_started_effect.handlers import (
    handler_landing_not_started as ns,
)

pytestmark = pytest.mark.unit
NOW = "2030-01-01T01:00:00Z"
FIRST, SECOND = "example#1", "example#2"
HEAD_FIRST, HEAD_SECOND = "a" * 40, "b" * 40


def outcome(lease_id: int, subject: str, head: str) -> dict[str, Any]:
    return {
        "kind": "dispatch_worker",
        "lease_id": lease_id,
        "subject": subject,
        "outcome": "head-moved",
        "detail": "head changed",
        "head_sha": head,
    }


FIRST_REFUSAL = outcome(1, FIRST, HEAD_FIRST)
SAME_KEY_OTHER_CHANGE = outcome(1, SECOND, HEAD_SECOND)


def facts() -> SimpleNamespace:
    """The sidecar arithmetic the landing controller supplies: one stamp and one count back per entry."""

    def refund(
        window: dict[str, list[str]], shorts: list[str], *, now: str
    ) -> dict[str, list[str]]:
        result = {key: list(stamps) for key, stamps in window.items()}
        for key in shorts:
            if now in result.get(key, []):
                result[key].remove(now)
        return result

    def uncount(counts: dict[str, Any], heads: list[tuple[str, str]]) -> dict[str, Any]:
        for key, head in heads:
            if key in counts and counts[key]["head"] == head:
                counts[key]["n"] -= 1
        return counts

    return SimpleNamespace(
        LEASE_REFUSED_OUTCOMES=("head-moved", "claim-refused"),
        short_key=lambda key: key,
        lease_window_refund=refund,
        lease_window_of=lambda side: side.get("lease_window", {}),
        uncount_head_dispatches=uncount,
    )


def seed(state_dir: Path) -> None:
    (state_dir / "sidecar.json").write_text(
        json.dumps(
            {
                "lease_window": {FIRST: [NOW, NOW, NOW], SECOND: [NOW, NOW, NOW]},
                "head_dispatches": {
                    FIRST: {"head": HEAD_FIRST, "n": 3},
                    SECOND: {"head": HEAD_SECOND, "n": 3},
                },
            }
        )
    )


def read(state_dir: Path, message: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return ns.record_not_started(state_dir, message, facts(), now=NOW, tick=1)


def tries(state_dir: Path, subject: str) -> tuple[int, int]:
    """``(lease stamps, head count)`` the sidecar holds for one change."""
    side = json.loads((state_dir / "sidecar.json").read_text())
    return (
        len(side["lease_window"][subject]),
        side["head_dispatches"][subject]["n"],
    )


def test_message_read_twice_gives_the_try_back_once(tmp_path: Path) -> None:
    seed(tmp_path)
    assert [r["pr"] for r in read(tmp_path, [FIRST_REFUSAL])] == [FIRST]
    after_first_read = (tmp_path / "sidecar.json").read_bytes()
    assert tries(tmp_path, FIRST) == (2, 2)

    assert read(tmp_path, [FIRST_REFUSAL]) == []

    assert (tmp_path / "sidecar.json").read_bytes() == after_first_read


def test_refusal_repeated_inside_one_message_gives_the_try_back_once(
    tmp_path: Path,
) -> None:
    seed(tmp_path)
    assert len(read(tmp_path, [FIRST_REFUSAL, FIRST_REFUSAL])) == 1
    assert tries(tmp_path, FIRST) == (2, 2)


def test_later_message_for_another_change_under_the_same_key_leaves_it_untouched(
    tmp_path: Path,
) -> None:
    seed(tmp_path)
    read(tmp_path, [FIRST_REFUSAL])
    recorded = ns.not_started_of(tmp_path, 1)
    before = (tmp_path / "sidecar.json").read_bytes()

    assert read(tmp_path, [SAME_KEY_OTHER_CHANGE]) == []

    assert (tmp_path / "sidecar.json").read_bytes() == before
    assert tries(tmp_path, SECOND) == (3, 3)
    assert ns.not_started_of(tmp_path, 1) == recorded
    assert len((tmp_path / ns.NOT_STARTED_JOURNAL).read_text().splitlines()) == 1


def test_one_message_with_two_changes_under_one_key_gives_back_only_the_first(
    tmp_path: Path,
) -> None:
    seed(tmp_path)
    rows = read(tmp_path, [FIRST_REFUSAL, SAME_KEY_OTHER_CHANGE])
    assert [r["pr"] for r in rows] == [FIRST]
    assert tries(tmp_path, FIRST) == (2, 2)
    assert tries(tmp_path, SECOND) == (3, 3)


def test_unread_refusal_beside_a_read_one_still_gets_its_try_back(
    tmp_path: Path,
) -> None:
    seed(tmp_path)
    read(tmp_path, [FIRST_REFUSAL])

    rows = read(tmp_path, [FIRST_REFUSAL, outcome(2, SECOND, HEAD_SECOND)])

    assert [r["pr"] for r in rows] == [SECOND]
    assert tries(tmp_path, FIRST) == (2, 2)
    assert tries(tmp_path, SECOND) == (2, 2)
