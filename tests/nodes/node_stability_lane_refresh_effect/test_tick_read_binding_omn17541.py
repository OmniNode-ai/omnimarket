# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled lane refresh tick has its declared read binding, and fails with one named reason without it (OMN-17541).

The tick is node_lane_mirror_refresh_scheduled_effect. Its contract declares which settings document names the
database by reference; the settings store is faked, so nothing here needs a database or a bus.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.adapters.projection_lane_receipt_reader import (
    LaneReceiptReadError,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.handlers import (
    handler_lane_refresh_schedule as mod,
)

pytestmark = pytest.mark.unit

NODE = "node_lane_mirror_refresh_scheduled_effect"
REASON = "lane-refresh-read-binding-missing"
DSN_VARIABLE = "LANE_REFRESH_TEST_READ_DSN"
IN_WINDOW = datetime(2026, 12, 13, 6, 40, tzinfo=UTC)


class _Store:
    def __init__(self, documents: Mapping[str, Any], *, broken: bool = False) -> None:
        self.documents = dict(documents)
        self.broken = broken

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if self.broken:
            raise ConnectionError("store down")
        document = self.documents.get(overlay_id)
        return None if document is None else {"document": document}


def _declared(name: str = DSN_VARIABLE) -> _Store:
    return _Store({NODE: {"read_database_ref": f"env:{name}"}})


def _contract(node: str) -> dict[str, Any]:
    text = (
        files(f"omnimarket.nodes.{node}").joinpath("contract.yaml").read_text("utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


@pytest.fixture(autouse=True)
def _no_other_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "resolve_projection_read_binding", lambda: None)


def test_the_contract_declares_the_read_binding_and_the_setting_is_settable() -> None:
    declared = _contract(NODE)["read_binding"]
    assert declared == {
        "settings_overlay_id": NODE,
        "settings_key": "read_database_ref",
        "missing_reason": REASON,
    }
    settable = _contract("node_overlay_setting_set_effect")
    rows = [r for r in _rows(settable) if r.get("overlay_id") == NODE]
    assert [(r["key"], r["path"]) for r in rows] == [
        ("read_database_ref", "read_database_ref")
    ]


def _rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        own = [value] if "overlay_id" in value else []
        return own + [r for v in value.values() for r in _rows(v)]
    if isinstance(value, list):
        return [r for v in value for r in _rows(v)]
    return []


def test_the_declared_setting_opens_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_VARIABLE, "postgresql://u:***REDACTED***@h:5432/d")
    reader = mod.open_projection_reader(store=_declared())
    assert type(reader).__name__ == "PostgresReadDatabaseAdapter"


@pytest.mark.parametrize(
    "store",
    [
        _Store({}),
        _declared(),
        _Store({NODE: {"read_database_ref": "postgresql://inline"}}),
        _Store({}, broken=True),
    ],
    ids=["no-record", "variable-unset", "malformed-record", "store-down"],
)
def test_without_a_binding_every_cause_fails_with_the_one_named_reason(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DSN_VARIABLE, raising=False)
    with pytest.raises(mod.LaneReceiptBindingError) as raised:
        mod.open_projection_reader(store=store)
    assert raised.value.reason == REASON
    assert str(raised.value).startswith(f"{REASON}: ")


def test_a_null_reference_takes_the_setting_back_to_the_runtime_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A record is never emptied by a removal, so null is how the setting is taken back.
    class _Binding:
        def resolve_database_url(self) -> str:
            return "postgresql://u:p@h:5432/runtime"

    monkeypatch.setattr(mod, "resolve_projection_read_binding", _Binding)
    reader = mod.open_projection_reader(
        store=_Store({NODE: {"read_database_ref": None}})
    )
    assert type(reader).__name__ == "PostgresReadDatabaseAdapter"


def test_a_null_reference_with_no_runtime_binding_fails_with_the_named_reason() -> None:
    with pytest.raises(mod.LaneReceiptBindingError) as raised:
        mod.open_projection_reader(store=_Store({NODE: {"read_database_ref": None}}))
    assert raised.value.reason == REASON


def test_a_tick_without_a_binding_names_the_reason_in_the_error_the_runtime_logs() -> (
    None
):
    tick = ModelRuntimeTick(
        tick_id=uuid4(),
        now=IN_WINDOW,
        scheduled_at=IN_WINDOW,
        sequence_number=1,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )
    with pytest.raises(LaneReceiptReadError) as raised:
        mod.HandlerLaneRefreshTick().handle(tick)
    assert REASON in str(raised.value)
