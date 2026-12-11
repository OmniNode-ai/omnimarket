# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A mechanize lane never runs under an umbrella ticket a class row or the recorded state names."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_exception_queue_effect import handler as exception_queue

pytestmark = pytest.mark.unit


def test_a_class_row_naming_an_umbrella_never_beats_the_recorded_ticket() -> None:
    rows = [{"ticket": "OMN-17427"}]
    assert exception_queue._class_ticket(rows, {"ticket": "OMN-12345"}) == "OMN-12345"


def test_a_newer_umbrella_row_falls_back_to_an_older_own_ticket() -> None:
    rows = [{"ticket": "OMN-12345"}, {"ticket": "OMN-19998"}]
    assert exception_queue._class_ticket(rows, {}) == "OMN-12345"


def test_a_class_with_only_umbrella_tickets_is_held_unsent() -> None:
    rows = [{"ticket": "OMN-20655"}]
    assert exception_queue._class_ticket(rows, {"ticket": "OMN-17427"}) == ""


def test_the_newest_own_ticket_wins() -> None:
    rows = [{"ticket": "OMN-1"}, {"ticket": "OMN-2"}]
    assert exception_queue._class_ticket(rows, {}) == "OMN-2"
