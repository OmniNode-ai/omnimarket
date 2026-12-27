# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One job's delegation runs in flight on one host is a settings store number (OMN-18873)."""

from __future__ import annotations

import inspect
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers import delegation_caller_bound_reader
from omnimarket.handlers.delegation_caller_bound_reader import (
    read_caller_runs_in_flight,
    read_caller_wait_seconds,
)
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.overlay_documents.model_delegate_caller_bound_overlay import (
    ModelDelegateCallerBoundOverlay,
)
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    contract_config,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "delegate_caller_bound"
REFUSED: list[dict[str, object]] = [
    {"runs_in_flight": 0},
    {"runs_in_flight": -1},
    {"runs_in_flight": "3"},
    {"runs_in_flight": 2.5},
    {"runs_in_flight": True},
    {"runs_in_flight": 3, "other": 1},
    {},
]


class _Store:
    def __init__(
        self, record: dict[str, Any] | None = None, error: Exception | None = None
    ) -> None:
        self.record = record
        self.error = error
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.asked.append(overlay_id)
        if self.error is not None:
            raise self.error
        return self.record


def _set(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": "document", "value": value, "actor": ACTOR}
    )


def _declare(monkeypatch: pytest.MonkeyPatch, store: _Store | None) -> None:
    """Stand in for what the install's own inputs declare, with no lane store behind it."""
    monkeypatch.setattr(
        delegation_caller_bound_reader,
        "declared_store_from_inputs",
        lambda *_: store,
    )
    monkeypatch.setattr(
        delegation_caller_bound_reader,
        "resolve_lane_overlay_store",
        lambda *_, **__: None,
        raising=False,
    )


@pytest.mark.parametrize("document", REFUSED)
def test_model_refuses(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ModelDelegateCallerBoundOverlay.model_validate(document)


def test_only_the_number_of_runs_is_required() -> None:
    fields = ModelDelegateCallerBoundOverlay.model_fields
    assert {name: field.is_required() for name, field in fields.items()} == {
        "runs_in_flight": True,
        "wait_seconds": False,
    }


async def test_the_store_accepts_the_number_on_an_empty_store() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_set({"runs_in_flight": 4}))
    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"] == {"runs_in_flight": 4}


@pytest.mark.parametrize("document", REFUSED)
async def test_the_store_refuses(document: dict[str, object]) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set(document))
    assert bus.published == []


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == delegation_caller_bound_reader.__name__
        and record.levelno == logging.WARNING
    ]


def test_the_declared_store_is_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = _Store({"document": {"runs_in_flight": 3}})
    _declare(monkeypatch, store)
    assert read_caller_runs_in_flight() == 3
    assert store.asked == [OVERLAY]
    assert _warnings(caplog) == []


def test_an_install_with_no_store_has_no_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The suite's autouse fixture hands a store to a process that declares none; take the real resolver back.
    wrapped = vars(declared_source.resolve_declared_overlay_store)["__wrapped__"]
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", wrapped)
    assert read_caller_runs_in_flight(environ={}) is None


def _lane_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: _Store
) -> dict[str, str]:
    """A lane host as it is: no store kind declared, only the loader's overlay under a declared root.

    Only the read of the snapshot topic is stood in for; the overlay is found and parsed for real.
    """
    wrapped = vars(declared_source.resolve_declared_overlay_store)["__wrapped__"]
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", wrapped)
    overlay = tmp_path / "node_overlay_store_load_effect" / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("bus: kafka\nbus_lane: dev\nloaded_by: test\n", "utf-8")
    monkeypatch.setattr(
        declared_source,
        "_store_at",
        lambda *_: declared_source.LaneStore(store=store, name="snapshot"),
    )
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}


def test_a_host_that_declares_no_store_kind_reads_what_settings_get_reads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _Store({"document": {"runs_in_flight": 2}})
    environ = _lane_host(monkeypatch, tmp_path, store)
    assert read_caller_runs_in_flight(environ) == 2
    assert store.asked == [OVERLAY]
    assert _warnings(caplog) == []


def test_a_host_that_declares_no_store_kind_reads_the_stored_waiting_time(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store = _Store({"document": {"runs_in_flight": 2, "wait_seconds": 40}})
    environ = _lane_host(monkeypatch, tmp_path, store)
    assert read_caller_wait_seconds(environ) == 40
    assert store.asked == [OVERLAY]


def test_a_lane_host_whose_store_does_not_answer_says_so_and_bounds_to_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _Store(error=ConnectionError("unreachable"))
    environ = _lane_host(monkeypatch, tmp_path, store)
    assert read_caller_runs_in_flight(environ) == 1
    (warning,) = _warnings(caplog)
    assert "store_unanswered" in warning


def test_a_lane_host_with_a_broken_bus_pointer_says_so_and_bounds_to_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    environ = _lane_host(monkeypatch, tmp_path, _Store())
    overlay = tmp_path / "node_overlay_store_load_effect" / "overlay.yaml"
    overlay.write_text("bus: carrier-pigeon\n", "utf-8")
    assert read_caller_runs_in_flight(environ) == 1
    (warning,) = _warnings(caplog)
    assert "store_unanswered" in warning


def test_a_lab_host_that_declares_no_overlay_root_finds_it_where_settings_get_does(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Measured on a lab host: no store kind and no overlay root declared, the overlay in the clone beside the registry."""
    store = _Store({"document": {"runs_in_flight": 2}})
    clone = contract_config()["canonical_clone_relpaths"][0]
    _lane_host(monkeypatch, tmp_path / clone, store)
    environ = {"OMNI_HOME": str(tmp_path / "registry")}
    assert read_caller_runs_in_flight(environ) == 2
    assert store.asked == [OVERLAY]


def test_a_store_with_no_record_has_no_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    _declare(monkeypatch, _Store())
    assert read_caller_runs_in_flight() is None


def test_a_store_that_does_not_answer_bounds_to_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _declare(monkeypatch, _Store(error=ConnectionError("unreachable")))
    assert read_caller_runs_in_flight() == 1
    (warning,) = _warnings(caplog)
    assert "store_unanswered" in warning


def test_a_declared_store_that_cannot_be_built_bounds_to_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(overlay_id: str, *_: object) -> None:
        raise NodeOverlayStoreUnansweredError("unbuildable", overlay_id=overlay_id)

    monkeypatch.setattr(
        delegation_caller_bound_reader, "declared_store_from_inputs", refuse
    )
    assert read_caller_runs_in_flight() == 1
    (warning,) = _warnings(caplog)
    assert "store_unanswered" in warning


def test_an_unreadable_record_bounds_to_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _declare(monkeypatch, _Store({"document": {"runs_in_flight": 0}}))
    assert read_caller_runs_in_flight() == 1
    (warning,) = _warnings(caplog)
    assert "record_invalid" in warning


def test_the_return_annotation_is_int_or_none() -> None:
    """The other repository cannot import this one, so its half of the seam is pinned here."""
    signature = inspect.signature(read_caller_runs_in_flight)
    assert signature.return_annotation == "int | None"
    assert all(p.default is None for p in signature.parameters.values())


def test_the_return_type_is_int_or_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """the client calls int() on it"""
    cases: list[tuple[_Store | None, int | None]] = [
        (None, None),
        (_Store({"document": {"runs_in_flight": 3}}), 3),
        (_Store(error=ConnectionError("unreachable")), 1),
    ]
    for store, expected in cases:
        _declare(monkeypatch, store)
        value = read_caller_runs_in_flight()
        assert value is None or type(value) is int
        assert value == expected
