# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expected hosts of the capture silence watch are a declared setting of the settings store (OMN-28247)."""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_documents.model_capture_expected_hosts_overlay import (
    ModelCaptureExpectedHostsOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, live_record

pytestmark = pytest.mark.unit

OVERLAY_ID = "capture_expected_hosts"


def _request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": "hosts", "value": value, "actor": ACTOR}
    )


async def test_expected_list_must_be_read_as_it_was_set() -> None:
    handler, bus, _ = build(live={})
    value = [
        {"name": "harbor-finch", "aliases": ["harbor-finch.local"]},
        {"name": "quartz-heron"},
    ]
    result = await handler.handle(_request(value))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY_ID
    read = ModelCaptureExpectedHostsOverlay.model_validate(record["document"])
    assert [(h.name, h.aliases) for h in read.hosts] == [
        ("harbor-finch", ("harbor-finch.local",)),
        ("quartz-heron", ()),
    ]


@pytest.mark.parametrize(
    "value",
    [
        [],
        "harbor-finch",
        [{"name": "a"}, {"name": "a"}],
        [{"name": "a", "aliases": ["x"]}, {"name": "b", "aliases": ["x"]}],
        [{"name": "a"}, {"name": "b", "aliases": ["a"]}],
        [{"name": "a", "aliases": [""]}],
        [{"name": ""}],
        [{"name": "a", "extra": 1}],
    ],
)
async def test_expected_list_must_be_read_refuses_a_bad_value(value: object) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []


async def test_look_beyond_window_and_the_host_list_keep_each_other() -> None:
    record = live_record({"hosts": [{"name": "harbor-finch"}]})
    record["overlay_id"] = OVERLAY_ID

    async def write(document: dict[str, object], key: str, value: object) -> object:
        live = live_record(document)
        live["overlay_id"] = OVERLAY_ID
        handler, bus, _ = build(live={OVERLAY_ID: live})
        result = await handler.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
            )
        )
        return json.loads(bus.on(result.loaded_topic)[-1][1])["document"]

    document = record["document"]
    for value in (True, False):
        document = await write(document, "look_beyond_window", value)
        read = ModelCaptureExpectedHostsOverlay.model_validate(document)
        assert [h.name for h in read.hosts] == ["harbor-finch"]
        assert read.look_beyond_window is value
    document = await write(document, "look_beyond_window", True)
    document = await write(document, "hosts", [{"name": "quartz-heron"}])
    read = ModelCaptureExpectedHostsOverlay.model_validate(document)
    assert [h.name for h in read.hosts] == ["quartz-heron"]
    assert read.look_beyond_window is True
