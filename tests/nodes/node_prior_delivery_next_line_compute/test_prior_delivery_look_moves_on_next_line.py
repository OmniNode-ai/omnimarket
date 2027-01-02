# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28678 AC3 (visible checks): the choice of the next line, over the node's public entry. Frozen."""

from __future__ import annotations

import pytest

from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryCandidate,
    ModelPriorDeliveryCompletedKey,
    ModelPriorDeliveryNextLineComputeRequest,
    ModelPriorDeliveryPlace,
)
from omnimarket.nodes.node_prior_delivery_next_line_compute import (
    HandlerPriorDeliveryNextLineCompute,
)


def candidate(
    line_id: str, position: int, code: bool = True, commit: str | None = "c1"
) -> ModelPriorDeliveryCandidate:
    return ModelPriorDeliveryCandidate(
        line_id=line_id,
        position=position,
        text_digest=f"t-{line_id}",
        code=code,
        commit_key=commit,
    )


def done(
    line_id: str, commit: str = "c1", digest: str | None = None
) -> ModelPriorDeliveryCompletedKey:
    return ModelPriorDeliveryCompletedKey(
        line_id=line_id, text_digest=digest or f"t-{line_id}", commit_key=commit
    )


def choose(
    lines: tuple[ModelPriorDeliveryCandidate, ...],
    completed: tuple[ModelPriorDeliveryCompletedKey, ...] = (),
    place: tuple[str, int] | None = None,
    looked: tuple[str, ...] = (),
) -> tuple[str, int] | None:
    request = ModelPriorDeliveryNextLineComputeRequest(
        lines=lines,
        completed=completed,
        place=ModelPriorDeliveryPlace(line_id=place[0], position=place[1])
        if place
        else None,
        looked=looked,
    )
    chosen = HandlerPriorDeliveryNextLineCompute().handle(request).next_line
    return None if chosen is None else (chosen.line_id, chosen.position)


ABC = (candidate("a", 0), candidate("b", 1), candidate("c", 2))

CASES = [
    ("first", {"lines": ABC}, ("a", 0)),
    ("after_place", {"lines": ABC, "place": ("a", 0)}, ("b", 1)),
    ("goes_round", {"lines": ABC, "place": ("c", 2)}, ("a", 0)),
    ("skips_completed", {"lines": ABC, "completed": (done("a"),)}, ("b", 1)),
    ("skips_looked", {"lines": ABC, "looked": ("a", "b")}, ("c", 2)),
    (
        "skips_not_code",
        {"lines": (candidate("a", 0, code=False), candidate("b", 1))},
        ("b", 1),
    ),
    (
        "changed_text_is_new",
        {"lines": ABC, "completed": (done("a", digest="old"),)},
        ("a", 0),
    ),
    (
        "new_commit_is_new",
        {"lines": ABC, "completed": (done("a", commit="c0"),)},
        ("a", 0),
    ),
    (
        "no_commit_is_never_done",
        {
            "lines": (candidate("a", 0, commit=None),),
            "completed": (done("a", commit=""),),
        },
        ("a", 0),
    ),
    (
        "place_line_gone",
        {"lines": (candidate("a", 0), candidate("c", 1)), "place": ("b", 1)},
        ("c", 1),
    ),
    ("queue_shorter_than_place", {"lines": ABC[:2], "place": ("z", 9)}, ("a", 0)),
    ("none_left", {"lines": ABC, "completed": (done("a"), done("b"), done("c"))}, None),
    ("empty_queue", {"lines": (), "place": ("a", 0)}, None),
]


@pytest.mark.parametrize(
    ("given", "expected"), [(c[1], c[2]) for c in CASES], ids=[c[0] for c in CASES]
)
def test_prior_delivery_look_moves_on_to_the_next_line(
    given: dict[str, object], expected: tuple[str, int] | None
) -> None:
    assert choose(**given) == expected
