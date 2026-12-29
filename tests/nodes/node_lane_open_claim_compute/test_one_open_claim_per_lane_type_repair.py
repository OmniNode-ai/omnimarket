# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The program that types a model's body without changing what it runs (OMN-28694)."""

from __future__ import annotations

import pytest

from tests.nodes.node_lane_open_claim_compute.examples.type_repair import repair

pytestmark = pytest.mark.unit

_BODY = """from __future__ import annotations


def f(rows: list[int | None]) -> list[int | None]:
    by_id = {}
    for row in rows:
        by_id.setdefault(row, row)
    return sorted(by_id, key=lambda item: item)
"""


def test_one_open_claim_per_lane_type_repair_annotates_and_casts() -> None:
    typed = repair(_BODY, "--annotate", "by_id", "dict[int | None, int | None]")
    assert "    by_id: dict[int | None, int | None] = {}\n" in typed
    cast_too = repair(typed, "--cast", "item", "int")
    assert "from typing import cast\n" in cast_too
    assert "lambda item: cast(int, item))" in cast_too


def test_one_open_claim_per_lane_type_repair_refuses_without_one_place() -> None:
    for what in ("absent", "row"):
        with pytest.raises(SystemExit):
            repair(_BODY, "--annotate", what, "int")


def test_one_open_claim_per_lane_type_repair_refuses_a_changed_meaning() -> None:
    with pytest.raises((SystemExit, SyntaxError)):
        repair(_BODY, "--annotate", "by_id", "int = 1 or")
