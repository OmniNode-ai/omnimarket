# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC10: the model spread counts the places a house request can use.

A house request never names a reserved slot, so on a 2 slot server with a reserve of
1 it waits as soon as one call runs, while the reserved slot sits free. The load read
must count slot count less the reserve, so that server ranks behind one with a free
house place. Each case has a positive control: with no reserve the order is as before.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.handlers.routing import spread_load_snapshot
from omnimarket.handlers.routing.endpoint_load_pick import pick_least_busy_index
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    customer_reserved_slots as reserve,
)
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    ModelOwnMachineSettings,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG

pytestmark = pytest.mark.unit

_FULL = "local-first"
_FREE = "local-second"
_TARGETS = {
    _FULL: "http://localhost:8000/v1/chat/completions",
    _FREE: "http://localhost:8001/v1/chat/completions",
}


@pytest.fixture(autouse=True)
def _fresh_caches() -> Iterator[None]:
    reserve.reset_caches()
    yield
    reserve.reset_caches()


def _props(url: str, slots: tuple[int | None, int | None]) -> dict[str, int] | None:
    count = slots[0] if ":8000/" in url else slots[1]
    return None if count is None else {"total_slots": count}


def _read(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reserved: int,
    running: tuple[int, int],
    slots: tuple[int | None, int | None] = (2, 2),
    waiting: tuple[int, int] = (0, 0),
    tenant_id: str | None = None,
) -> ModelEndpointLoadSnapshot:
    monkeypatch.setattr(
        spread_load_snapshot, "spread_load_targets", lambda **_: _TARGETS
    )
    monkeypatch.setattr(
        reserve,
        "load_own_machine_settings",
        lambda _path, **_read: ModelOwnMachineSettings(
            customer_reserved_slots=reserved
        ),
    )
    # Neither a declared store nor a lane store: a host that has one must not be read.
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        declared_source, "resolve_lane_overlay_store", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        reserve,
        "read_responder_json",
        lambda url, _timeout: _props(url, slots),
    )
    by_port = {
        ":8000/": (running[0], waiting[0]),
        ":8001/": (running[1], waiting[1]),
    }

    def fetch(url: str) -> str:
        busy, queued = next(n for port, n in by_port.items() if port in url)
        return (
            f"llamacpp:requests_processing {busy}\n"
            f"llamacpp:requests_deferred {queued}\n"
        )

    tenant = {} if tenant_id is None else {"tenant_id": tenant_id}
    snapshot = spread_load_snapshot.read_spread_load_snapshot(fetch=fetch, **tenant)
    assert snapshot is not None
    return snapshot


def _pick(snapshot: ModelEndpointLoadSnapshot) -> str:
    index = pick_least_busy_index((_FULL, _FREE), snapshot)
    assert index is not None
    return (_FULL, _FREE)[index]


@pytest.mark.parametrize("tenant_id", [None, HOUSE_TENANT_SLUG])
def test_spread_reserve_two_slots_one_reserved_one_running_reads_as_full(
    monkeypatch: pytest.MonkeyPatch, tenant_id: str | None
) -> None:
    """The second server runs more calls than the first, but it has a free house place."""
    snapshot = _read(
        monkeypatch, reserved=1, running=(1, 2), slots=(2, 4), tenant_id=tenant_id
    )
    assert _pick(snapshot) == _FREE
    first = snapshot.load_of(_FULL)
    assert first is not None
    assert first.house_places == 1
    assert first.full


def test_spread_reserve_calls_waiting_on_a_server_count_against_its_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two house places, one running and one waiting: nothing is left."""
    snapshot = _read(
        monkeypatch, reserved=1, running=(1, 1), slots=(3, 3), waiting=(1, 0)
    )
    first, second = snapshot.load_of(_FULL), snapshot.load_of(_FREE)
    assert first is not None
    assert second is not None
    assert first.full
    assert not second.full


def test_spread_reserve_of_zero_leaves_the_order_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _read(monkeypatch, reserved=0, running=(1, 1))
    assert [load.house_places for load in snapshot.loads] == [None, None]
    assert not any(load.full for load in snapshot.loads)
    assert _pick(snapshot) == _FULL


def test_spread_reserve_does_not_apply_to_a_customer_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _read(monkeypatch, reserved=1, running=(1, 1), tenant_id=str(uuid4()))
    assert [load.house_places for load in snapshot.loads] == [None, None]


def test_spread_reserve_is_not_guessed_for_a_server_stating_no_slot_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _read(monkeypatch, reserved=1, running=(1, 0), slots=(None, None))
    assert [load.house_places for load in snapshot.loads] == [None, None]


def test_spread_reserve_that_leaves_no_slot_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _read(monkeypatch, reserved=2, running=(1, 0))
    assert [load.house_places for load in snapshot.loads] == [None, None]


def test_spread_reserve_places_are_named_in_the_decision_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = _read(monkeypatch, reserved=1, running=(1, 0)).describe()
    assert f"{_FULL}=0 (+1 running, 1 house places)" in line
