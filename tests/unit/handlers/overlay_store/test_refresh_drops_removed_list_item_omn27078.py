# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A list row the repository removed is not kept alive by an operator setting on it (OMN-27078).

An operator set ``rows/[name=a]/cap``. When the overlay home later removed the whole row ``a``, the refresh put the
live value back at its path and ``set_at`` created a partial row ``{name, cap}`` with none of the required fields, which
the overlay's readers refuse. The path names an item of a list the repository no longer holds, so there is nothing to
keep it on: the path is dropped, and a path whose item the repository still holds is kept.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.handlers.overlay_store.setting_paths import refresh_document

pytestmark = pytest.mark.unit

CAP_A = "rows/[name=a]/cap"
CAP_B = "rows/[name=b]/cap"


def _live() -> dict[str, Any]:
    return {
        "rows": [
            {"name": "a", "address": "x", "cap": 0},
            {"name": "b", "address": "y", "cap": 9},
        ]
    }


def _repository() -> dict[str, Any]:
    return {"rows": [{"name": "b", "address": "y", "cap": 5}]}


def test_a_removed_row_gets_no_partial_row_from_its_operator_setting() -> None:
    refreshed = refresh_document(_repository(), _live(), [CAP_A, CAP_B])
    assert [row["name"] for row in refreshed.document["rows"]] == ["b"]
    assert refreshed.operator_paths == (CAP_B,)
    assert [found.path for found in refreshed.drift] == [CAP_B]


def test_a_held_row_still_keeps_the_operator_setting_positive_control() -> None:
    refreshed = refresh_document(_repository(), _live(), [CAP_B])
    assert refreshed.document["rows"][0]["cap"] == 9
    assert refreshed.operator_paths == (CAP_B,)
