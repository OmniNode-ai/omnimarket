# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node a launcher asks: a waiting lane of one launching host, read from another (OMN-28003)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.handlers import handler_lane_places
from omnimarket.handlers.handler_lane_places import HandlerLanePlaces
from omnimarket.models.lane_place.model_lane_place import (
    EnumLanePlaceOperation,
    ModelLanePlaceRequest,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lane_place_effect.handlers.handler_lane_place import (
    HandlerLanePlace,
    shared_places,
)

pytestmark = pytest.mark.unit


def _waiting(operation: str, launcher: str) -> ModelLanePlaceRequest:
    return ModelLanePlaceRequest(
        operation=EnumLanePlaceOperation(operation),
        lane="q-next",
        launcher=launcher,
        lease_seconds=60,
    )


def test_a_waiting_lane_is_read_from_another_launching_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryFloorStateStore()
    monkeypatch.setattr(
        HandlerLanePlaces, "declared_store", staticmethod(lambda: store)
    )
    node = HandlerLanePlace()
    assert node.handle(_waiting("wait", "launcher-a")).taken
    seen = node.handle(_waiting("waiting", "launcher-b"))
    assert seen.waiting_on == "launcher-a"


@pytest.mark.parametrize(
    ("operation", "fields"),
    [("waiting", {"lane": "q"}), ("clear", {"launcher": "a"}), ("take", {})],
)
def test_a_request_that_names_no_subject_is_refused(
    operation: str, fields: dict[str, str]
) -> None:
    with pytest.raises(ValidationError):
        ModelLanePlaceRequest(operation=EnumLanePlaceOperation(operation), **fields)


def test_the_node_declares_its_window_and_reads_no_store_where_none_is_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handler_lane_places, "overlay_from_roots", dict)
    answer = shared_places().handle(_waiting("waiting", "launcher-b"))
    assert (answer.waiting_on, answer.unreadable) == ("", "")
