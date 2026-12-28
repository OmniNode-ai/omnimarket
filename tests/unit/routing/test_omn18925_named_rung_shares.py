# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC38: a run naming a rung with a same-model peer reads load and picks.

The ladder, the two servers and the load readings are those of the OMN-26534
load-aware pick tests, so the named run and the unnamed run are read against one
fixture.
"""

from __future__ import annotations

from collections import Counter

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from tests.unit.routing.test_load_aware_local_pick_omn26534 import (
    _KEYS,
    _PEER,
    _RUNG,
    _bound,
    _decide_deployed,
    _request,
    _snapshot,
)

pytestmark = pytest.mark.unit

__all__ = ["_bound"]

_UNSHARED = "cloud-x"


@pytest.fixture
def _rung_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routing, "_shared_when_named", lambda: frozenset({_RUNG}))


def test_the_packaged_contract_shares_the_local_coder_name() -> None:
    assert "local-coder" in routing._shared_when_named()


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_a_rung_the_contract_does_not_share_is_kept_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _decide_deployed(
        monkeypatch, _snapshot(rung=16, peer=0), backend_id=_RUNG
    ) == ({_RUNG: len(_KEYS)}, 0)


@pytest.mark.usefixtures("_bound", "_rung_shared", "stub_provider_quota_reader")
def test_the_deployed_decision_shares_a_named_rung_by_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picks, reads = _decide_deployed(
        monkeypatch, _snapshot(rung=16, peer=0), backend_id=_RUNG
    )
    assert picks == {_PEER: len(_KEYS)}
    assert reads == len(_KEYS)
    assert _decide_deployed(monkeypatch, _snapshot(rung=0, peer=16), backend_id=_RUNG)[
        0
    ] == {_RUNG: len(_KEYS)}


@pytest.mark.usefixtures("_bound", "_rung_shared", "stub_provider_quota_reader")
def test_with_no_reading_a_named_rung_is_shared_by_the_spread_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picks, _ = _decide_deployed(monkeypatch, None, backend_id=_RUNG)
    assert set(picks) == {_RUNG, _PEER}


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
@pytest.mark.parametrize("named", [_PEER, _UNSHARED])
def test_a_backend_with_no_peer_is_kept_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    assert _decide_deployed(
        monkeypatch, _snapshot(rung=0, peer=16), backend_id=named
    ) == ({named: len(_KEYS)}, 0)


@pytest.mark.usefixtures("_bound", "_rung_shared")
def test_an_excluded_named_rung_is_still_refused() -> None:
    request = _request(_KEYS[0]).model_copy(update={"backend_id": _RUNG})
    with pytest.raises(Exception, match=_RUNG):
        routing.delta(
            request,
            excluded_backend_refs=frozenset({_RUNG}),
            load_state=_snapshot(rung=0, peer=0),
        )


@pytest.mark.usefixtures("_bound", "_rung_shared")
def test_the_in_process_caller_shares_a_named_rung_by_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        port, "read_spread_load_snapshot", lambda: _snapshot(rung=5, peer=0)
    )
    monkeypatch.setattr(
        port,
        "resolve_delegation_backend",
        lambda _task_type, *, backend_id=None: backend_id,
    )
    dispatch = port.LocalDelegationDispatchPort.__new__(
        port.LocalDelegationDispatchPort
    )
    token = port._ACTIVE_PROMPT.set("Summarize: ok.")
    try:
        picks = Counter(
            dispatch._resolve_initial_backend(
                "document", backend_id=_RUNG, spread_key=str(key)
            )
            for key in _KEYS
        )
    finally:
        port._ACTIVE_PROMPT.reset(token)
    assert picks == {_PEER: len(_KEYS)}
