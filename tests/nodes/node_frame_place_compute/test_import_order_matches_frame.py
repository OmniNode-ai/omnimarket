# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order of imported names stands in two nodes; this holds them equal (OMN-28743).

``node_frame_place_compute`` keeps its own ordering decision, ``ordered_names``. A handler
may not import a sibling node's handler, so nothing but this comparison with the frame
node's ``import_key`` keeps the two from drifting apart.
"""

from __future__ import annotations

import random
import string

import pytest

from omnimarket.nodes.node_frame_place_compute.handlers.handler_frame_place_compute import (
    ordered_names,
)
from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    import_key,
)

pytestmark = pytest.mark.unit

_TABLE = (
    "ACME",
    "MAX_B",
    "MAX_A",
    "MAX10",
    "MAX9",
    "A",
    "B",
    "a",
    "b",
    "Item2",
    "Item02",
    "Item10",
    "item2",
    "ITEM2",
    "Model9",
    "Model10",
    "ModelA",
    "Modela",
    "modela",
    "Zeta",
    "alpha",
    "beta",
    "_private",
    "_Private",
    "__dunder__",
    "a_1",
    "a1",
    "a1b",
    "a_b",
    "A_1",
    "v2_10",
    "v2_9",
    "v10_1",
    "X1",
    "x1",
)


def _made_up(count: int, seed: int) -> tuple[str, ...]:
    draw = random.Random(seed)
    first = string.ascii_letters + "_"
    other = first + string.digits * 3
    names: list[str] = []
    while len(names) < count:
        name = draw.choice(first) + "".join(
            draw.choice(other) for _ in range(draw.randrange(0, 7))
        )
        shape = draw.randrange(6)
        if shape == 0:
            name = name.upper()
        elif shape == 1:
            name = name.lower()
        elif shape == 2:
            name = name[0].upper() + name[1:]
        names.append(name)
        if draw.randrange(8) == 0 and len(names) < count:
            names.append(name.swapcase())
    return tuple(names)


def _frame_order(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(names, key=import_key))


def test_same_order_as_the_frame_over_the_table() -> None:
    assert ordered_names(_TABLE) == _frame_order(_TABLE)
    assert ordered_names(tuple(reversed(_TABLE))) == _frame_order(_TABLE)


def test_same_order_as_the_frame_over_made_up_names() -> None:
    names = _made_up(5000, seed=28743)
    assert len(names) == 5000
    assert ordered_names(names) == _frame_order(names)


def test_equal_numbers_are_settled_by_the_name_itself() -> None:
    assert ordered_names(("Item2", "Item02")) == ("Item02", "Item2")
    assert _frame_order(("Item2", "Item02")) == ("Item02", "Item2")
