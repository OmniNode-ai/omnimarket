# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sprint closer reads SEEN RUNNING from the floor_integration_rows projection, not from a ledger file or argv reader."""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    read_seen_running,
)

pytestmark = pytest.mark.unit


def _pub(number: int, title: str, state: str, as_of: str) -> bytes:
    row = {
        "key": f"omnimarket#{number}",
        "repository": "omnimarket",
        "number": number,
        "title": title,
        "state": state,
        "as_of": as_of,
    }
    return json.dumps({"row": row}).encode("utf-8")


NEW = "2026-12-09T20:00:00+00:00"


def test_a_running_row_naming_the_ticket_is_a_reading() -> None:
    hits = read_seen_running(
        "OMN-26316",
        [
            _pub(1, "OMN-26316: wire the reader", "running", NEW),
            _pub(2, "OMN-26316: not yet", "not_running", NEW),
            _pub(3, "OMN-99: another ticket", "running", NEW),
        ],
    )
    assert hits == ("integration row omnimarket#1",)


def test_no_projection_read_leaves_the_ticket_open() -> None:
    """Failing control: a closer that read nothing as a reading would close tickets with no run seen."""
    assert read_seen_running("OMN-26316", None) == ()
    assert read_seen_running("OMN-26316", []) == ()


def test_a_ticket_id_that_is_a_prefix_of_another_is_not_a_reading() -> None:
    assert read_seen_running("OMN-263", [_pub(1, "OMN-26316: x", "running", NEW)]) == ()
