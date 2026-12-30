# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The accepted Codex ids are a settable setting, and the model node reads the stored record (OMN-26773).

Exemplars followed: test_customer_reserved_slots_setting_omn18925.py (the set over the loopback store) and
tests/unit/routing/test_customer_reserved_slots.py (a host that declares no store and finds the lane's).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.nodes.node_codex_model_compute.handlers import handler_codex_model as h
from omnimarket.nodes.node_codex_model_compute.models.model_codex_model import (
    ModelCodexModelRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.node_overlay_support import install_node_overlay
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    NOW,
    SetBus,
    build,
    live_record,
)

pytestmark = pytest.mark.unit

NODE = h.NODE
FILE_IDS = ["from-the-file"]
STORED_IDS = ["gpt-6.2-sol", "gpt-6.2-astra"]


class _Store:
    """The settings store: one record of the node's overlay, none, or no answer."""

    def __init__(
        self, document: Mapping[str, object] | None, *, answers: bool = True
    ) -> None:
        self.document = document
        self.answers = answers

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if not self.answers:
            raise ConnectionError("no answer")
        if overlay_id != NODE or self.document is None:
            return None
        return {"overlay_id": overlay_id, "document": dict(self.document)}


def _lane_lookup(store: _Store) -> Callable[..., object]:
    """A host that declares no root: the lane's store is found only when the host's files are searched."""

    def resolve(*_a: object, files: bool = False, **_k: object) -> object:
        if not files:
            return None
        return declared_source.LaneStore(
            store=cast("declared_source.BusSnapshotOverlayStore", store), name="lane"
        )

    return resolve


@pytest.fixture(autouse=True)
def file_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_node_overlay(
        monkeypatch, tmp_path / "file", NODE, {"codex_models": FILE_IDS}
    )


def _no_declared_store(
    monkeypatch: pytest.MonkeyPatch, lane: Callable[..., object]
) -> None:
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a, **_k: None
    )
    monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", lane)


def _lane_holds(monkeypatch: pytest.MonkeyPatch, store: _Store) -> None:
    _no_declared_store(monkeypatch, _lane_lookup(store))


def _request(value: object, key: str = "codex_models") -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE, "key": key, "value": value, "actor": ACTOR}
    )


def _written(bus: SetBus, topic: str) -> dict[str, Any]:
    _key, raw = bus.on(topic)[-1]
    record: dict[str, Any] = json.loads(raw)
    return record


async def _set_document(value: object) -> dict[str, Any]:
    handler, bus, _ = build({})
    result = await handler.handle(_request(value))
    document: dict[str, Any] = _written(bus, result.loaded_topic)["document"]
    return document


async def test_the_first_set_writes_the_ids_and_no_initial_model() -> None:
    assert await _set_document(STORED_IDS) == {"codex_models": STORED_IDS}


async def test_the_node_reads_what_the_set_wrote_over_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = await _set_document(STORED_IDS)
    _lane_holds(monkeypatch, _Store(document))
    result = h.HandlerCodexModel().handle(
        ModelCodexModelRequest(codex_model="gpt-6.2-astra")
    )
    assert (result.accepted, result.model) == (True, "gpt-6.2-astra")
    assert result.declared == tuple(STORED_IDS)
    assert h.HandlerCodexModel().handle(ModelCodexModelRequest()).model is None


async def test_setting_the_ids_twice_keeps_the_last_set() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request(STORED_IDS))
    result = await handler.handle(_request(["gpt-x"]))
    assert _written(bus, result.loaded_topic)["document"] == {"codex_models": ["gpt-x"]}


def _held(document: dict[str, Any], age: timedelta) -> dict[str, dict[str, Any]]:
    """A store that already holds a record of the node, loaded ``age`` ago."""
    record = live_record(document, loaded_at=NOW - age)
    record["overlay_id"] = NODE
    return {NODE: record}


async def test_an_old_record_can_still_be_set() -> None:
    handler, bus, _ = build(_held({"codex_models": ["gpt-x"]}, timedelta(days=30)))
    result = await handler.handle(_request(STORED_IDS))
    assert _written(bus, result.loaded_topic)["document"] == {
        "codex_models": STORED_IDS
    }


async def test_dropping_the_stored_initial_model_from_the_list_is_refused() -> None:
    held = {"codex_models": ["gpt-x"], "initial_model": "gpt-x"}
    handler, bus, _ = build(_held(held, timedelta(minutes=5)))
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(STORED_IDS))
    assert bus.published == []


async def test_removing_the_only_setting_is_refused() -> None:
    handler, bus, _ = build(_held({"codex_models": STORED_IDS}, timedelta(minutes=5)))
    request = ModelOverlaySettingSetRequest(
        overlay_id=NODE, key="codex_models", remove=True, actor=ACTOR
    )
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request)
    assert bus.published == []


async def test_a_very_long_list_is_written_whole() -> None:
    ids = [f"model-{n}" for n in range(10_000)]
    assert await _set_document(ids) == {"codex_models": ids}


def test_a_store_with_no_record_leaves_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _lane_holds(monkeypatch, _Store(None))
    assert h.load_declaration().codex_models == tuple(FILE_IDS)


def test_a_host_with_neither_store_reads_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_declared_store(monkeypatch, lambda *_a, **_k: None)
    assert h.load_declaration().codex_models == tuple(FILE_IDS)


def test_a_store_named_by_the_bootstrap_file_is_still_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store({"codex_models": STORED_IDS})
    _no_declared_store(monkeypatch, lambda *_a, **_k: None)
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        lambda *_a, **k: None if k.get("bootstrap_overlay") is False else store,
    )
    assert h.load_declaration().codex_models == tuple(STORED_IDS)


def test_the_caller_environment_names_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Mapping[str, str]] = []

    def declared(_overlay_id: str, environ: Mapping[str, str], **_k: object) -> _Store:
        seen.append(environ)
        return _Store({"codex_models": STORED_IDS})

    monkeypatch.setattr(customer_path_settings, "declared_store_from_inputs", declared)
    given = {"ONEX_SKILL_OVERLAY_ROOTS": "nowhere"}
    assert h.load_declaration(given).codex_models == tuple(STORED_IDS)
    assert seen == [given]


def test_a_store_that_does_not_answer_refuses_instead_of_reading_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _lane_holds(monkeypatch, _Store(None, answers=False))
    with pytest.raises(NodeOverlayStoreUnansweredError):
        h.HandlerCodexModel()


def test_a_store_pointer_that_cannot_be_used_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_a: object, **_k: object) -> object:
        raise ValueError("bad pointer")

    _no_declared_store(monkeypatch, broken)
    with pytest.raises(NodeOverlayStoreUnansweredError):
        h.HandlerCodexModel()


@pytest.mark.parametrize(
    "document",
    [
        pytest.param({}, id="empty record"),
        pytest.param({"codex_models": []}, id="no id"),
        pytest.param({"codex_models": [""]}, id="blank id"),
        pytest.param({"codex_models": STORED_IDS, "other": 1}, id="unknown field"),
    ],
)
def test_a_stored_record_the_node_cannot_use_refuses(
    monkeypatch: pytest.MonkeyPatch, document: dict[str, object]
) -> None:
    _lane_holds(monkeypatch, _Store(document))
    with pytest.raises(NodeOverlayError):
        h.HandlerCodexModel()


@pytest.mark.parametrize(
    "value",
    [
        pytest.param([], id="empty list"),
        pytest.param(None, id="null"),
        pytest.param("gpt-6.2-sol", id="a bare word"),
        pytest.param([1], id="a number"),
        pytest.param([""], id="a blank id"),
        pytest.param(["  "], id="spaces"),
        pytest.param(["gpt-6.2-sol "], id="a trailing space"),
        pytest.param({"gpt-6.2-sol": 1}, id="a mapping"),
    ],
)
async def test_a_value_the_node_cannot_use_is_refused_and_nothing_is_written(
    value: object,
) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []


async def test_only_the_id_list_is_settable() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(_request("gpt-6.2-sol", key="initial_model"))
    assert bus.published == []


def test_no_record_and_no_file_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    _lane_holds(monkeypatch, _Store(None))
    with pytest.raises(NodeOverlayNotFoundError):
        h.HandlerCodexModel()
