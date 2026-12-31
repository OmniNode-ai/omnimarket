# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unranked host (rank_free None) places below every ranked host (OMN-20669)."""

from __future__ import annotations

import pytest

from omnimarket.models.remote_lane_placement import (
    ModelRemoteLaneHostReading,
    ModelRemoteLanePlacementRequest,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)


def _reading(
    name: str, rank_free: float | None, *, slots: int = 2, cap: int = 4, placed: int = 0
) -> ModelRemoteLaneHostReading:
    return ModelRemoteLaneHostReading(
        name=name,
        engines=("claude_sonnet", "codex"),
        lane_slots=slots,
        lane_cap=cap,
        placed=placed,
        rank_free=rank_free,
    )


@pytest.mark.unit
@pytest.mark.parametrize("engine", ["codex", "claude_sonnet"])
@pytest.mark.parametrize("ranked", [7.19, 0.0, -3.0])
def test_unranked_host_loses_to_any_ranked_host(engine: str, ranked: float) -> None:
    for readings in (
        (_reading("h101", None), _reading("h202", ranked)),
        (_reading("h202", ranked), _reading("h101", None)),
    ):
        result = HandlerRemoteLanePlacement().handle(
            ModelRemoteLanePlacementRequest(engine=engine, readings=readings)
        )
        assert result.host == "h202"


@pytest.mark.unit
def test_unranked_host_is_still_chosen_when_it_is_the_only_one() -> None:
    result = HandlerRemoteLanePlacement().handle(
        ModelRemoteLanePlacementRequest(
            engine="codex", readings=(_reading("h101", None),)
        )
    )
    assert result.host == "h101"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        pytest.param(
            _reading("wide", 50, slots=1, cap=9, placed=8),
            _reading("roomy", 12, slots=4, cap=8, placed=4),
            "roomy",
            id="more-places-before-spare-cores",
        ),
        pytest.param(
            _reading("wide", 50, slots=4, placed=3),
            _reading("roomy", 12),
            "roomy",
            id="stale-slots-bounded-by-remaining-cap",
        ),
        pytest.param(
            _reading("wide", 50, slots=1),
            _reading("roomy", 12),
            "roomy",
            id="resource-limit-below-cap",
        ),
        pytest.param(
            _reading("alpha", 50),
            _reading("beta", 12),
            "alpha",
            id="equal-places-use-spare-cores",
        ),
        pytest.param(
            _reading("alpha", 12).model_copy(update={"mem_avail_gb": 20.0}),
            _reading("beta", 12),
            "alpha",
            id="equal-cores-use-memory",
        ),
        pytest.param(
            _reading("alpha", 12),
            _reading("beta", 12),
            "beta",
            id="equal-memory-use-name",
        ),
        pytest.param(
            _reading("wide", None, slots=4),
            _reading("roomy", -1, slots=1),
            "roomy",
            id="unranked-loses-to-measured",
        ),
    ],
)
def test_placement_picks_free_place_by_usable_slots(
    first: ModelRemoteLaneHostReading,
    second: ModelRemoteLaneHostReading,
    expected: str,
) -> None:
    for readings in ((first, second), (second, first)):
        result = HandlerRemoteLanePlacement().handle(
            ModelRemoteLanePlacementRequest(engine="codex", readings=readings)
        )
        assert result.host == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "full",
    [
        _reading("full", 50, slots=0),
        _reading("full", 50, slots=0, cap=0),
        _reading("full", 50, slots=1, cap=0),
        _reading("full", 50, slots=1, placed=4),
        _reading("full", 50, slots=1, placed=5),
    ],
    ids=["zero-slots", "both-zero", "zero-cap", "last-place-taken", "over-cap"],
)
def test_placement_picks_free_place_or_refuses(
    full: ModelRemoteLaneHostReading,
) -> None:
    handler = HandlerRemoteLanePlacement()
    free = _reading("free", 1, slots=1)
    for readings, pin, expected in (
        ((full, free), None, "free"),
        ((full, free), "full", None),
        ((full,), None, None),
    ):
        result = handler.handle(
            ModelRemoteLanePlacementRequest(
                engine="codex", readings=readings, pinned_host=pin
            )
        )
        assert result.host == expected
        assert result.verdicts[0].reason == "no-lane-slot"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        ({}, "alpha"),
        ({"lane_cap": 2, "placed": 1}, "alpha"),
        ({"lane_cap": 2, "placed": 2}, "beta"),
        ({"lane_slots": 1}, "alpha"),
        ({"lane_slots": 0}, "beta"),
    ],
    ids=["legacy", "cap-only", "cap-full", "slots-only", "slots-full"],
)
def test_placement_picks_free_place_after_wire_round_trip(
    bounds: dict[str, int], expected: str
) -> None:
    # A legacy producer may supply only the Codex bar. Keep an omitted bound
    # distinct from an explicit zero when the node serializes its request.
    request = ModelRemoteLanePlacementRequest(
        engine="codex",
        readings=(
            ModelRemoteLaneHostReading.model_validate(
                {"name": "alpha", "rank_free": 2, **bounds}
            ),
            ModelRemoteLaneHostReading(name="beta", rank_free=1),
        ),
    )
    result = HandlerRemoteLanePlacement().handle(
        ModelRemoteLanePlacementRequest.model_validate_json(request.model_dump_json())
    )
    assert result.host == expected
