# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC38: a run naming a shared backend reads load and is picked.

The ladder, the two servers and the load readings are those of the OMN-26534
load-aware pick tests, so the named run and the unnamed run are read against one
fixture.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.models.model_tenant_routing_overlay_backend import (
    ModelTenantRoutingOverlayBackend,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port,
)
from omnimarket.nodes.node_delegation_routing_reducer import routing_intent_decider
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_routing_intent as pick,
)
from tests.unit.routing.test_load_aware_local_pick_omn26534 import (
    _AS_OF,
    _KEYS,
    _PEER,
    _PEER_URL,
    _RUNG,
    _bifrost_yaml,
    _bound,
    _request,
    _reset,
    _snapshot,
)

pytestmark = pytest.mark.unit

__all__ = ["_bound"]

_UNSHARED = "cloud-x"
_UNDECLARED = "undeclared-backend"


def _share(monkeypatch: pytest.MonkeyPatch, *refs: str) -> None:
    monkeypatch.setattr(pick, "shared_when_named", lambda: frozenset(refs))


def _reads(
    monkeypatch: pytest.MonkeyPatch, snapshot: ModelEndpointLoadSnapshot | None
) -> list[str | None]:
    """The tenant of every load reading taken."""
    reads: list[str | None] = []

    def read(*, tenant_id: str | None = None) -> ModelEndpointLoadSnapshot | None:
        reads.append(tenant_id)
        return snapshot

    monkeypatch.setattr(pick, "read_spread_load_snapshot", read)
    monkeypatch.setattr(routing_intent_decider, "read_spread_load_snapshot", read)
    monkeypatch.setattr(
        routing_intent_decider, "resolve_tenant_overlay", lambda *_a, **_k: None
    )
    return reads


def _deployed(named: str) -> tuple[Counter[str], list[str]]:
    """The backends the contract's handler decides on for every key, and why."""
    handler = pick.HandlerRoutingIntent(ModelONEXContainer())
    picks: Counter[str] = Counter()
    rationales: list[str] = []
    for key in _KEYS:
        payload = _request(key).model_copy(update={"backend_id": named})
        decision = asyncio.run(handler.handle(ModelRoutingIntent(payload=payload)))
        picks[str(decision.selected_backend_ref)] += 1
        rationales.append(decision.rationale)
    return picks, rationales


def test_the_packaged_contract_shares_the_local_coder_name() -> None:
    assert "local-coder" in pick.shared_when_named()


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_the_deployed_decision_shares_a_named_rung_by_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _share(monkeypatch, _RUNG)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    picks, rationales = _deployed(_RUNG)
    assert picks == {_PEER: len(_KEYS)}
    assert len(reads) == len(_KEYS)
    assert all(f"Caller-named: backend_ref='{_RUNG}'" in text for text in rationales)
    _reads(monkeypatch, _snapshot(rung=0, peer=16))
    picks, rationales = _deployed(_RUNG)
    assert picks == {_RUNG: len(_KEYS)}
    assert not any("taken by" in text for text in rationales)


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_with_no_reading_a_named_rung_is_shared_by_the_spread_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _share(monkeypatch, _RUNG)
    _reads(monkeypatch, None)
    assert set(_deployed(_RUNG)[0]) == {_RUNG, _PEER}


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
@pytest.mark.parametrize(
    ("shared", "named"), [((), _RUNG), ((_PEER,), _PEER), ((), _UNSHARED)]
)
def test_an_unshared_or_peerless_name_is_kept_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, shared: tuple[str, ...], named: str
) -> None:
    _share(monkeypatch, *shared)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert _deployed(named)[0] == {named: len(_KEYS)}
    assert reads == []


@pytest.mark.usefixtures("_bound")
def test_an_excluded_named_rung_keeps_its_name_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _share(monkeypatch, _RUNG)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert (
        pick.member_for_named_rung(
            _RUNG,
            "document",
            str(_KEYS[0]),
            "Summarize: ok.",
            excluded_backend_refs=frozenset({_RUNG}),
        )
        == _RUNG
    )
    assert reads == []


@pytest.mark.parametrize(
    ("named", "spread_key"), [(_RUNG, None), (_UNDECLARED, str(_KEYS[0]))]
)
@pytest.mark.usefixtures("_bound")
def test_no_spread_key_or_an_undeclared_name_keeps_the_name(
    monkeypatch: pytest.MonkeyPatch, named: str, spread_key: str | None
) -> None:
    _share(monkeypatch, named)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert (
        pick.member_for_named_rung(named, "document", spread_key, "Summarize: ok.")
        == named
    )
    assert reads == []


@pytest.mark.usefixtures("_bound")
def test_the_in_process_caller_shares_a_named_rung_by_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _share(monkeypatch, _RUNG)
    _reads(monkeypatch, _snapshot(rung=5, peer=0))
    monkeypatch.setattr(
        port,
        "resolve_delegation_backend",
        lambda _task_type, *, backend_id=None: backend_id,
    )
    dispatch = port.LocalDelegationDispatchPort.__new__(
        port.LocalDelegationDispatchPort
    )
    armed = port._ACTIVE_PROMPT.set("Summarize: ok.")
    try:
        picks = Counter(
            dispatch._resolve_initial_backend(
                "document", backend_id=_RUNG, spread_key=str(key)
            )
            for key in _KEYS
        )
    finally:
        port._ACTIVE_PROMPT.reset(armed)
    assert picks == {_PEER: len(_KEYS)}


def _rebind(tmp_path: Path, old: str, new: str) -> None:
    """The bound contract with one line of the peer's declaration changed."""
    text = _bifrost_yaml()
    assert old in text
    (tmp_path / "bifrost_delegation.yaml").write_text(text.replace(old, new))
    _reset()


_PEER_ENDPOINT = f'endpoint_url: "{_PEER_URL}"'


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_a_peer_serving_another_model_never_takes_a_named_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = f"{_PEER_ENDPOINT}\n    model_name: "
    _rebind(tmp_path, model, f"{model}other-")
    _share(monkeypatch, _RUNG)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert _deployed(_RUNG)[0] == {_RUNG: len(_KEYS)}
    assert reads == []


@pytest.mark.parametrize(
    "declared",
    [
        f"{_PEER_ENDPOINT}\n    explicit_pin_only: true",
        f"{_PEER_ENDPOINT}\n    api_key_ref: llm.test.api_key",
        'endpoint_url: ""',
    ],
    ids=["pin-only", "credentialed", "no-endpoint"],
)
@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_a_peer_a_named_run_cannot_use_never_takes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: str
) -> None:
    _rebind(tmp_path, _PEER_ENDPOINT, declared)
    _share(monkeypatch, _RUNG)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert _deployed(_RUNG)[0] == {_RUNG: len(_KEYS)}
    assert reads == []


@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_a_named_run_leaves_a_silent_server_for_its_stand_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _rebind(tmp_path, "mode: spread", "mode: fallback")
    _share(monkeypatch, _RUNG)
    silent = ModelEndpointLoadSnapshot(
        as_of=_AS_OF,
        loads=(
            ModelEndpointLoad(backend_ref=_RUNG, answering=False, reason="timeout"),
            ModelEndpointLoad(backend_ref=_PEER, waiting=0),
        ),
    )
    _reads(monkeypatch, silent)
    assert _deployed(_RUNG)[0] == {_PEER: len(_KEYS)}
    _reads(monkeypatch, _snapshot(rung=0, peer=0))
    assert _deployed(_RUNG)[0] == {_RUNG: len(_KEYS)}
    # An idle stand-in takes a run while the named server has a queue.
    _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert _deployed(_RUNG)[0] == {_PEER: len(_KEYS)}


@pytest.mark.parametrize("own", ["tenant-own", _PEER])
@pytest.mark.usefixtures("_bound", "stub_provider_quota_reader")
def test_a_tenant_overlay_run_names_no_server_that_did_not_take_it(
    monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    _share(monkeypatch, _RUNG)
    reads = _reads(monkeypatch, _snapshot(rung=16, peer=0))
    monkeypatch.setattr(
        routing_intent_decider,
        "resolve_tenant_overlay",
        lambda _db, *, tenant_id, task_type, **_k: ModelTenantRoutingOverlayBackend(
            tenant_id=tenant_id,
            task_type=task_type,
            backend_id=own,
            model_name="tenant-model",
            endpoint_url="https://tenant.test/v1/chat/completions",
            secret_ref="tenant-ref",
            provider="openai",
            max_tokens=1024,
        ),
    )
    handler = pick.HandlerRoutingIntent(ModelONEXContainer())
    payload = _request(_KEYS[0]).model_copy(
        update={"backend_id": _RUNG, "tenant_id": "tenant-a"}
    )
    decision = asyncio.run(handler.handle(ModelRoutingIntent(payload=payload)))
    assert decision.selected_backend_ref == own
    assert set(reads) == {"tenant-a"}
    assert "taken by" not in decision.rationale


@pytest.mark.usefixtures("_bound")
def test_an_excluded_peer_does_not_take_a_named_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _share(monkeypatch, _RUNG)
    _reads(monkeypatch, _snapshot(rung=16, peer=0))
    assert (
        pick.member_for_named_rung(
            _RUNG,
            "document",
            str(_KEYS[0]),
            "Summarize: ok.",
            excluded_backend_refs=frozenset({_PEER}),
        )
        == _RUNG
    )
