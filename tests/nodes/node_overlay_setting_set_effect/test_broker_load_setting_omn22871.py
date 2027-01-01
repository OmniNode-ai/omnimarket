# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker load reading's record is a declared setting of the set node (OMN-22871, AC1).

Exemplar followed: test_item_owner_dispatch_setting_omn25981.py (the contract row, a set over the loopback store, then a read by
the product's own reader). The loopback store is in memory, so a set here writes nothing outside the test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

import omnimarket
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.nodes.node_broker_load_reading_effect.overlay import (
    NODE_NAME,
    ModelBrokerHttpMetricsSource,
    ModelBrokerLoadOverlay,
    load_overlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

MODEL = f"omnimarket.nodes.node_broker_load_reading_effect.overlay:{ModelBrokerLoadOverlay.__name__}"


def _document() -> dict[str, Any]:
    path = (
        Path(omnimarket.__file__).parent / "nodes" / NODE_NAME / "overlay.example.yaml"
    )
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    loaded["metrics_source"] = {
        "metrics_url": "http://broker.example:9644/public_metrics",
        "read_timeout_seconds": 30,
    }
    return loaded


def _request(value: dict[str, Any]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": "document", "value": value, "actor": ACTOR}
    )


def test_broker_load_setting_is_declared_on_the_set_node() -> None:
    rows = [
        row for row in contract()["settable_settings"] if row["overlay_id"] == NODE_NAME
    ]
    assert rows == [
        {
            "overlay_id": NODE_NAME,
            "loader_asserted": False,
            "key": "document",
            "path": "document",
            "document_model": MODEL,
            "first_document": {},
            "whole_document": True,
        }
    ]


def test_broker_load_setting_is_declared_and_listed_by_the_settings_verb() -> None:
    _handler, _bus, loop = build({})
    listed = CliRunner().invoke(
        settings_group, ["list", "--overlay", NODE_NAME], obj={"table": loop}
    )
    assert listed.exit_code == 0, listed.output
    assert listed.output.splitlines() == [f"{NODE_NAME}\tdocument\t<unset>"]


@pytest.mark.parametrize(
    ("section", "name", "match"),
    [
        ("bars", "max_partitions_per_shard", "max_partitions_per_shard"),
        ("metrics_source", "read_timeout_seconds", "metrics_source"),
    ],
)
async def test_broker_load_setting_is_declared_and_refuses_a_partial_value(
    section: str, name: str, match: str
) -> None:
    handler, bus, _loop = build({})
    document = _document()
    del document[section][name]
    with pytest.raises(SettingValueInvalidError, match=match):
        await handler.handle(_request(document))
    assert bus.published == []


async def test_broker_load_setting_is_declared_and_a_dry_run_store_is_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler, _bus, loop = build({})
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.resolve_declared_overlay_store",
        lambda *_a, **_k: loop,
    )
    document = _document()
    document["bars"]["max_partitions_per_shard"] = 42
    result = await handler.handle(_request(document))
    assert result.previous_present is False
    read = load_overlay({"HOME": str(tmp_path)})
    assert isinstance(read.metrics_source, ModelBrokerHttpMetricsSource)
    assert (
        read.metrics_source.metrics_url == "http://broker.example:9644/public_metrics"
    )
    assert (
        read.bars.max_partitions_per_shard
        == document["bars"]["max_partitions_per_shard"]
    )
