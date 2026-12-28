# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A customer's request keeps a slot of the shared model server free of factory work (OMN-28167 AC7)."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.models.provider_payload_digest import provider_payload_sha256
from omnimarket.nodes.node_llm_delegation_call_effect import (
    customer_reserved_slots as reserve,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_request import (
    ModelLlmDelegationCallRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    ModelOwnMachineSettings,
    load_own_machine_settings,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG

pytestmark = pytest.mark.usefixtures("stub_provider_quota_reader")

_URL = "http://localhost:8000/v1/chat/completions"
_MODEL = "test-model"
_CONTRACT = Path(reserve.__file__).parent / "contract.yaml"
_ANSWER = {
    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    "model": _MODEL,
}


class _Server:
    """A llama.cpp server as its own /props and /slots state it."""

    def __init__(self, busy: tuple[bool, ...] = (False, False)) -> None:
        self.busy = busy
        self.states_count = True
        self.slots_answer = True
        self.reads: list[str] = []

    def read(self, url: str, timeout_s: float) -> object | None:
        self.reads.append(url.rsplit("/", 1)[1])
        if url.endswith("/props"):
            return {"total_slots": len(self.busy)} if self.states_count else None
        if not self.slots_answer:
            return None
        return [{"id": i, "is_processing": b} for i, b in enumerate(self.busy)]


@pytest.fixture(autouse=True)
def _fresh_caches() -> Iterator[None]:
    reserve.reset_caches()
    yield
    reserve.reset_caches()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    fake = _Server()
    monkeypatch.setattr(reserve, "read_responder_json", fake.read)
    return fake


def _store_reserve(monkeypatch: pytest.MonkeyPatch, value: int) -> None:
    monkeypatch.setattr(
        reserve,
        "load_own_machine_settings",
        lambda _path, **_read: ModelOwnMachineSettings(customer_reserved_slots=value),
    )
    # Neither a declared store nor a lane store: a host that has one must not be read.
    _process_without_a_declared_store(monkeypatch, lambda *_a, **_k: None)


class _SnapshotStore:
    """A lane's snapshot store holding one record of the node's settings, none, or a read that gets no answer."""

    def __init__(self, reserved: object, *, answers: bool = True) -> None:
        self.reserved = reserved
        self.answers = answers
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if not self.answers:
            raise ConnectionError("no broker")
        if self.reserved is None:
            return None
        return {"document": {"customer_reserved_slots": self.reserved}}


def _process_without_a_declared_store(
    monkeypatch: pytest.MonkeyPatch, resolve_lane: Callable[..., object]
) -> None:
    """A delegation run in its caller's own process: no store inputs, only what names the lane's store."""
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a, **_k: None
    )
    monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", resolve_lane)


def _finds(store: _SnapshotStore) -> Callable[..., object]:
    """A lane lookup on a host that declares no root: it finds the store only when the host's files are searched."""

    def resolve(*_a: object, files: bool = False, **_k: object) -> object:
        if not files:
            return None
        return declared_source.LaneStore(
            store=cast("declared_source.BusSnapshotOverlayStore", store), name="lane"
        )

    return resolve


def _lane_of(monkeypatch: pytest.MonkeyPatch, store: _SnapshotStore) -> None:
    _process_without_a_declared_store(monkeypatch, _finds(store))


def _intent_body(monkeypatch: pytest.MonkeyPatch, tenant: str | None) -> dict[str, Any]:
    sent: dict[str, Any] = {}

    def post(_client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        sent.update(kwargs["json"])
        return httpx.Response(200, json=_ANSWER, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", post)
    monkeypatch.setattr(transport, "get_served_model_ids", lambda *_a, **_k: None)
    HandlerInferenceIntent().handle(
        ModelInferenceIntent(
            base_url=_URL,
            model=_MODEL,
            system_prompt="s",
            prompt="p",
            max_tokens=16,
            temperature=0.3,
            timeout_seconds=30.0,
            correlation_id=uuid4(),
            inference_attempt_id=uuid4(),
            tenant_id=tenant,
            task_type="research",
        )
    )
    assert sent, "the call never posted"
    return sent


def _call_body(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> dict[str, Any]:
    sent: dict[str, Any] = {}

    def post(**kwargs: Any) -> transport.ModelTransportResponse:
        sent.update(kwargs["payload"])
        return transport.ModelTransportResponse(
            status_code=200, json_body=_ANSWER, latency_ms=1
        )

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(transport, "probe_health", lambda *_a, **_k: True)
    monkeypatch.setattr(transport, "get_served_model_ids", lambda *_a, **_k: None)
    fields: dict[str, Any] = {
        "request_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "causation_id": str(uuid4()),
        "model_id": _MODEL,
        "endpoint_ref": _URL,
        "prompt": "p",
        "prompt_hash": "",
        "timeout_seconds": 30.0,
    }
    HandlerLlmDelegationCall().handle(
        ModelLlmDelegationCallRequest(**(fields | changes))
    )
    assert sent, "the call never posted"
    return sent


def test_contract_default_reserves_nothing() -> None:
    assert load_own_machine_settings(_CONTRACT, {}).customer_reserved_slots == 0


@pytest.mark.parametrize("tenant", [HOUSE_TENANT_SLUG, None])
def test_factory_intent_names_a_slot_outside_the_reserve(
    monkeypatch: pytest.MonkeyPatch, server: _Server, tenant: str | None
) -> None:
    _store_reserve(monkeypatch, 1)
    assert _intent_body(monkeypatch, tenant)["id_slot"] == 1


def test_factory_call_names_a_slot_and_logs_it(
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _store_reserve(monkeypatch, 1)
    correlation = str(uuid4())
    with caplog.at_level(logging.INFO, logger=reserve.__name__):
        body = _call_body(monkeypatch, correlation_id=correlation)
    assert body["id_slot"] == 1
    assert any(
        correlation in r.getMessage() and "id_slot=1" in r.getMessage()
        for r in caplog.records
    )


def test_an_idle_slot_outside_the_reserve_is_named(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    server.busy = (False, True, False)
    _store_reserve(monkeypatch, 1)
    assert _call_body(monkeypatch)["id_slot"] == 2


def test_with_no_idle_slot_the_first_one_outside_is_named(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    server.busy = (False, True, True)
    _store_reserve(monkeypatch, 1)
    assert _call_body(monkeypatch)["id_slot"] == 1


def test_a_customer_names_no_slot(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    _store_reserve(monkeypatch, 1)
    assert "id_slot" not in _intent_body(monkeypatch, str(uuid4()))
    monkeypatch.setattr(
        HandlerLlmDelegationCall, "_resolve_outbound_headers", lambda *_a: ({}, None)
    )
    assert "id_slot" not in _call_body(
        monkeypatch, secret_ref="cred_abc_openai_" + "0" * 32
    )
    assert server.reads == []


def test_with_no_store_the_body_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    for name in [n for n in os.environ if "SETTINGS_STORE" in n]:
        monkeypatch.delenv(name)
    _process_without_a_declared_store(monkeypatch, lambda *_a, **_k: None)
    assert "id_slot" not in _intent_body(monkeypatch, HOUSE_TENANT_SLUG)
    assert "id_slot" not in _call_body(monkeypatch)
    assert server.reads == []


@pytest.mark.parametrize("broken", ["states_count", "slots_answer"])
def test_a_server_that_does_not_state_its_slots_is_sent_the_body_unchanged(
    monkeypatch: pytest.MonkeyPatch, server: _Server, broken: str
) -> None:
    setattr(server, broken, False)
    _store_reserve(monkeypatch, 1)
    assert "id_slot" not in _call_body(monkeypatch)


def test_a_reserve_as_large_as_the_slot_count_is_refused(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    with pytest.raises(reserve.CustomerReserveRefusedError):
        reserve.check_reserve(2, 2, _URL)
    _store_reserve(monkeypatch, 2)
    assert "id_slot" not in _call_body(monkeypatch)


def test_a_pinned_request_keeps_its_exact_body(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    _store_reserve(monkeypatch, 1)
    monkeypatch.setattr(transport, "probe_served_models", lambda *_a, **_k: {_MODEL})
    payload = _call_body(monkeypatch)
    payload.pop("id_slot")
    pinned = _call_body(
        monkeypatch, expected_payload_sha256=provider_payload_sha256(payload)
    )
    assert pinned == payload


def test_the_slot_count_is_cached_and_idle_slots_read_once_per_request(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    _store_reserve(monkeypatch, 1)
    _call_body(monkeypatch)
    _call_body(monkeypatch)
    assert server.reads == ["props", "slots", "slots"]


def test_a_run_in_its_callers_process_reads_the_reserve_from_the_lane_store(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    _lane_of(monkeypatch, _SnapshotStore(1))
    assert _call_body(monkeypatch)["id_slot"] == 1
    assert _intent_body(monkeypatch, HOUSE_TENANT_SLUG)["id_slot"] == 1
    assert reserve.house_places(_URL) == 1


def test_a_declared_store_is_read_and_the_lane_store_is_not(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_a, **_k: _SnapshotStore(1),
    )
    monkeypatch.setattr(
        declared_source, "resolve_lane_overlay_store", _finds(_SnapshotStore(None))
    )
    assert _call_body(monkeypatch)["id_slot"] == 1


def test_a_reserve_the_store_does_not_answer_for_keeps_a_slot(
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _lane_of(monkeypatch, _SnapshotStore(1, answers=False))
    with caplog.at_level(logging.WARNING, logger=reserve.__name__):
        assert _call_body(monkeypatch)["id_slot"] == 1
    assert any("could not be read" in r.getMessage() for r in caplog.records)


def test_an_unread_reserve_keeps_the_number_the_node_contract_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The contract states 2 here, so a number written into the code would not pass."""
    stated = reserve.packaged_contract_value

    def contract_value(package: str, block: str, name: str) -> object:
        if name == "reserved_slots_when_unread":
            return 2
        return stated(package, block, name)

    monkeypatch.setattr(reserve, "packaged_contract_value", contract_value)
    monkeypatch.setattr(
        reserve, "read_responder_json", _Server((False, False, False)).read
    )
    _lane_of(monkeypatch, _SnapshotStore(1, answers=False))
    assert _call_body(monkeypatch)["id_slot"] == 2
    assert reserve.house_places(_URL) == 1


@pytest.mark.parametrize("stored", [-1, "one"])
def test_a_stored_record_that_is_invalid_keeps_a_slot(
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    caplog: pytest.LogCaptureFixture,
    stored: object,
) -> None:
    """The store answers, but with a count the node cannot use: the reserve is unread, not none."""
    _lane_of(monkeypatch, _SnapshotStore(stored))
    with caplog.at_level(logging.WARNING, logger=reserve.__name__):
        assert _call_body(monkeypatch)["id_slot"] == 1
    assert any("could not be read" in r.getMessage() for r in caplog.records)


def test_a_lane_store_that_cannot_be_named_keeps_a_slot(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    def resolve(*_a: object, **_k: object) -> None:
        raise ValueError("the loader overlay is invalid")

    _process_without_a_declared_store(monkeypatch, resolve)
    assert _call_body(monkeypatch)["id_slot"] == 1


def test_a_lane_store_with_no_record_reserves_nothing_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _lane_of(monkeypatch, _SnapshotStore(None))
    with caplog.at_level(logging.WARNING, logger=reserve.__name__):
        assert "id_slot" not in _call_body(monkeypatch)
    assert any("names no reserved slot" in r.getMessage() for r in caplog.records)


_MARKER = "OMN28167_PROCESS_MARKER"


def test_the_lane_store_lookup_receives_the_process_environment(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    monkeypatch.setenv(_MARKER, "lane")
    seen: list[str | None] = []

    def resolve(environ: Mapping[str, str], **_k: object) -> None:
        seen.append(environ.get(_MARKER))

    _process_without_a_declared_store(monkeypatch, resolve)
    _call_body(monkeypatch)
    assert seen == ["lane"]


def test_the_declared_store_lookup_receives_the_process_environment(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    monkeypatch.setenv(_MARKER, "declared")
    seen: list[str | None] = []

    def declared(
        _overlay_id: str, environ: Mapping[str, str], **_k: object
    ) -> _SnapshotStore:
        seen.append(environ.get(_MARKER))
        return _SnapshotStore(1)

    monkeypatch.setattr(customer_path_settings, "declared_store_from_inputs", declared)
    _call_body(monkeypatch)
    assert seen == ["declared"]


def test_a_declared_store_that_cannot_be_built_keeps_a_slot(
    monkeypatch: pytest.MonkeyPatch,
    server: _Server,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The lane's store holds no record, so falling back to it would keep no slot."""

    def unbuildable(*_a: object, **_k: object) -> None:
        raise RuntimeError("the declared store cannot be built")

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", unbuildable)
    monkeypatch.setattr(
        declared_source, "resolve_lane_overlay_store", _finds(_SnapshotStore(None))
    )
    with caplog.at_level(logging.WARNING, logger=reserve.__name__):
        # One of the two slots is kept. Asked of the reserve alone: the call path reads other settings too.
        assert reserve.house_places(_URL) == 1
    assert any("could not be read" in r.getMessage() for r in caplog.records)


def test_the_reserve_is_read_from_the_record_of_the_model_call_node(
    monkeypatch: pytest.MonkeyPatch, server: _Server
) -> None:
    store = _SnapshotStore(1)
    _lane_of(monkeypatch, store)
    _call_body(monkeypatch)
    assert store.asked == ["node_llm_delegation_call_effect"]
