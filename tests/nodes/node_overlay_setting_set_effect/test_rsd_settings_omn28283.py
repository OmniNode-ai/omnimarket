# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Three settings records become settable through the setter handler (OMN-28283).

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.handlers.code_answer_limits import read_code_answer_limit
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.models.model_code_job import EnumCodeLimitState
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_already_met import (
    ModelAlreadyMetSettings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_rsd_read_first_effect.handlers.handler_rsd_read_first import (
    load_read_first_settings,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit


def _request(overlay_id: str, key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": key, "value": value, "actor": ACTOR}
    )


async def test_rsd_settings_lane_queue_read_first_keys_round_trip() -> None:
    handler, _bus, loop = build({})
    await handler.handle(_request("lane_queue_read_first", "host", "queue.internal"))
    await handler.handle(_request("lane_queue_read_first", "time_limit_seconds", 300))
    settings = load_store_setting(
        "lane_queue_read_first", ModelAlreadyMetSettings, {}, store=loop
    )
    assert settings.host == "queue.internal"
    assert settings.time_limit_seconds == 300


async def test_rsd_settings_lane_queue_read_first_time_limit_is_a_first_record() -> (
    None
):
    handler, _bus, loop = build({})
    await handler.handle(_request("lane_queue_read_first", "time_limit_seconds", 1))
    settings = load_store_setting(
        "lane_queue_read_first", ModelAlreadyMetSettings, {}, store=loop
    )
    assert settings.time_limit_seconds == 1
    assert settings.host == ""


async def test_rsd_settings_lane_queue_read_first_refuses_a_host_that_is_not_text() -> (
    None
):
    handler, bus, _loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("lane_queue_read_first", "host", 5))
    assert bus.published == []


@pytest.mark.parametrize("bad_value", [0, 601])
async def test_rsd_settings_lane_queue_read_first_refuses_bad_time_limit(
    bad_value: int,
) -> None:
    handler, bus, _loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            _request("lane_queue_read_first", "time_limit_seconds", bad_value)
        )
    assert bus.published == []


async def test_rsd_settings_node_rsd_read_first_effect_document_round_trip() -> None:
    handler, _bus, loop = build({})
    await handler.handle(
        _request(
            "node_rsd_read_first_effect",
            "document",
            {
                "time_limit_seconds": 90,
                "allowed_runners": [["uv", "run", "pytest"]],
            },
        )
    )
    settings = load_read_first_settings({}, store=loop)
    assert settings.time_limit_seconds == 90
    assert settings.allowed_runners == (("uv", "run", "pytest"),)


@pytest.mark.parametrize(
    "bad_document",
    [
        {"time_limit_seconds": 0},
        {"allowed_runners": "uv run pytest"},
    ],
)
async def test_rsd_settings_node_rsd_read_first_effect_refuses_bad_document(
    bad_document: dict[str, Any],
) -> None:
    handler, bus, _loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            _request("node_rsd_read_first_effect", "document", bad_document)
        )
    assert bus.published == []


async def test_rsd_settings_code_answer_size_limits_document_round_trip() -> None:
    handler, _bus, loop = build({})
    await handler.handle(
        _request(
            "code_answer_size_limits",
            "document",
            {
                "limits": [
                    {"model": "model-a", "expected_answer_tokens": 4000},
                ]
            },
        )
    )
    result = read_code_answer_limit("model-a", {}, store=loop)
    assert result.state == EnumCodeLimitState.STORED
    assert result.expected_answer_tokens == 4000


@pytest.mark.parametrize(
    "bad_document",
    [
        {"limits": [{"model": "model-a", "expected_answer_tokens": 0}]},
        {"limits": [{"expected_answer_tokens": 4000}]},
        {"limits": [{"model": "", "expected_answer_tokens": 4000}]},
    ],
)
async def test_rsd_settings_code_answer_size_limits_refuses_bad_document(
    bad_document: dict[str, Any],
) -> None:
    handler, bus, _loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            _request("code_answer_size_limits", "document", bad_document)
        )
    assert bus.published == []
