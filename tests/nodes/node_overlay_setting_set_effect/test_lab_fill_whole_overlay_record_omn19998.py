# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill's work sources set and read on a store record that holds the whole overlay (OMN-19998).

The store's record of node_lab_fill_effect is the overlay home's whole document, which the loader publishes; the settable
model once read only a record holding the two settable keys, so every set on the live record was refused and a process
declaring the store would have refused each pass. Exemplar followed: test_mcr_schedule_hosts_setting_omn27926.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue, ValidationError

from omnimarket.models.overlay_documents.model_lab_fill_work_sources_settings_overlay import (
    ModelLabFillSettingsOverlay,
)
from omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick import (
    load_lab_fill_overlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_lab_fill_effect.test_integration_rows_projection_source import (
    TOPIC,
)
from tests.nodes.node_lab_fill_effect.test_lab_fill_integration_rows_store_omn27693 import (
    ROWS_SETTING,
    FakeOverlayStore,
    recorded_sources,
)
from tests.nodes.node_lab_fill_effect.test_runtime_lab_fill_tick import (
    tick_overlay,
    write_unit,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, live_record

pytestmark = pytest.mark.unit

OVERLAY = "node_lab_fill_effect"


def _whole(tmp_path: Path) -> dict[str, JsonValue]:
    document: dict[str, JsonValue] = json.loads(
        json.dumps(tick_overlay(tmp_path, work_sources=recorded_sources(tmp_path)))
    )
    return document


def _record(document: dict[str, JsonValue]) -> dict[str, Any]:
    record = live_record(document, source_ref=f"{OVERLAY}@abc123")
    record["overlay_id"] = OVERLAY
    return record


def _request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("work_sources.integration_rows", ROWS_SETTING),
        ("work_sources.integration_ledger", None),
    ],
)
async def test_a_work_source_is_set_on_a_record_holding_the_whole_overlay(
    tmp_path: Path, key: str, value: JsonValue
) -> None:
    document = _whole(tmp_path)
    handler, bus, _ = build({OVERLAY: _record(document)})
    await handler.handle(_request(key, value))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    written = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    name = key.partition(".")[2]
    assert written["document"]["work_sources"][name] == value
    # every other fact of the record is kept
    assert written["document"]["landing_lane"] == document["landing_lane"]


async def test_a_wrong_rows_topic_is_refused_on_the_whole_record(
    tmp_path: Path,
) -> None:
    handler, bus, _ = build({OVERLAY: _record(_whole(tmp_path))})
    # onex-topic-allow: the refused wrong topic
    wrong = "onex.snapshot.projection.floor-integration.v1"
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            _request("work_sources.integration_rows", {**ROWS_SETTING, "topic": wrong})
        )
    assert bus.published == []


def test_the_home_s_ledger_in_a_whole_record_is_not_a_removal(tmp_path: Path) -> None:
    held = ModelLabFillSettingsOverlay.model_validate(_whole(tmp_path))
    assert held.work_sources.model_fields_set == set()


@pytest.mark.parametrize("broken", ["unknown-key", "missing-key"])
def test_a_broken_whole_record_is_still_refused(tmp_path: Path, broken: str) -> None:
    document = _whole(tmp_path)
    if broken == "unknown-key":
        document["undeclared"] = "x"
    else:
        del document["landing_lane"]
    with pytest.raises(ValidationError):
        ModelLabFillSettingsOverlay.model_validate(document)


def test_the_tick_takes_the_set_work_sources_from_a_whole_record(
    tmp_path: Path,
) -> None:
    env = write_unit(tmp_path, work_sources=recorded_sources(tmp_path))
    document = _whole(tmp_path)
    untouched = load_lab_fill_overlay(
        env, store=FakeOverlayStore({"document": document})
    )
    assert untouched.work_sources is not None
    assert untouched.work_sources.integration_ledger is not None
    sources = document["work_sources"]
    assert isinstance(sources, dict)
    sources["integration_rows"] = ROWS_SETTING
    sources["integration_ledger"] = None
    held = load_lab_fill_overlay(env, store=FakeOverlayStore({"document": document}))
    assert held.work_sources is not None
    assert held.work_sources.integration_ledger is None
    assert held.work_sources.integration_rows is not None
    assert held.work_sources.integration_rows.topic == TOPIC
