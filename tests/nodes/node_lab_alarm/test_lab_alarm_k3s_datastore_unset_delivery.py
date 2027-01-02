# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The k3s-datastore reading names a repeat interval or owner route the delivery settings do not hold (OMN-28290, AC3)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions as conditions
from omnimarket.nodes.node_lab_alarm.adapters.k3s_datastore_adapters import (
    InMemoryK3sDatastoreReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_k3s_datastore import (
    HandlerK3sDatastore,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_INTERVAL = "node_lab_alarm_deliver_effect.repeat_interval_minutes"
_ROUTE = "node_lab_alarm_deliver_effect.owner_routes.k3s_datastore"


def _yaml(node: str, name: str) -> dict[str, object]:
    loaded: dict[str, object] = yaml.safe_load(
        (_NODES / node / name).read_text(encoding="utf-8")
    )
    return loaded


def _delivery_settings(*, interval: bool, route: bool) -> ModelDeliveryOverlay:
    raw = _yaml("node_lab_alarm_deliver_effect", "overlay.example.yaml")
    declared_routes = raw["owner_routes"]
    assert isinstance(declared_routes, dict)
    routes = dict(declared_routes)
    if route:
        routes["k3s_datastore"] = routes["example_condition"]
    raw["owner_routes"] = routes
    if interval:
        raw["repeat_interval_minutes"] = 60
    return ModelDeliveryOverlay.model_validate(raw)


def _reading(
    monkeypatch: pytest.MonkeyPatch, settings: ModelDeliveryOverlay, **changes: object
) -> str:
    overlay = ModelLabAlarmOverlay.model_validate(
        _yaml("node_lab_alarm", "overlay.example.yaml") | changes
    )
    assert overlay.k3s_datastore is not None
    monkeypatch.setattr(conditions, "load_delivery_overlay", lambda: settings)
    handler = HandlerK3sDatastore(
        settings=overlay.k3s_datastore,
        reader=InMemoryK3sDatastoreReader(),
        clock=lambda: conditions.datetime.now(conditions.UTC),
        delivery=None,
    )
    lines: list[str] = []
    conditions.run_k3s_datastore(
        "k3s-datastore-probe", overlay=overlay, handler=handler, out=lines.append
    )
    return "".join(lines)


@pytest.mark.parametrize(
    ("interval", "route", "named"),
    [
        (False, False, {_INTERVAL, _ROUTE}),
        (True, False, {_ROUTE}),
        (False, True, {_INTERVAL}),
        (True, True, set()),
    ],
)
def test_the_reading_names_each_unset_delivery_setting(
    monkeypatch: pytest.MonkeyPatch,
    interval: bool,
    route: bool,
    named: set[str],
) -> None:
    text = _reading(
        monkeypatch,
        _delivery_settings(interval=interval, route=route),
        alarm_delivery={"enabled": True},
    )
    assert {key for key in (_INTERVAL, _ROUTE) if key in text} == named


def test_a_delivery_that_is_off_names_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _reading(
        monkeypatch,
        _delivery_settings(interval=False, route=False),
        alarm_delivery=None,
    )
    assert "UNSET" not in text


def test_both_keys_are_declared_settable_in_the_store() -> None:
    declared = {
        spec.key
        for spec in load_settable_settings(
            _yaml("node_overlay_setting_set_effect", "contract.yaml")
        )
        if spec.overlay_id == "node_lab_alarm_deliver_effect"
    }
    assert declared == {"document", "owner_routes", "repeat_interval_minutes"}
