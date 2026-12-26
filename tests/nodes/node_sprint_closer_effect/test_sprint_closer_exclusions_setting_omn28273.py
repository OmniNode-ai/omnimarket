# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's exclusion list is set through the settings setter and read back by the closer (OMN-28273).

Exemplar followed: tests/nodes/node_overlay_setting_set_effect/test_p0_checks_setting_omn28115.py.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    EXCLUSION_SETTING_ID,
    read_exclusions,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": EXCLUSION_SETTING_ID,
            "key": "excluded_ticket_ids",
            "value": value,
            "actor": ACTOR,
        }
    )


@pytest.mark.parametrize("tickets", [["OMN-1", "OMN-2"], []])
async def test_a_list_set_through_the_setter_is_read_by_the_closer(
    tickets: list[str],
) -> None:
    handler, _, loop = build({})
    assert await asyncio.to_thread(read_exclusions, loop.store) is None
    await handler.handle(_request(list(tickets)))
    assert await asyncio.to_thread(read_exclusions, loop.store) == tuple(tickets)


async def test_a_plain_string_is_refused_and_nothing_is_written() -> None:
    handler, bus, loop = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("OMN-1"))
    assert bus.published == []
    assert await asyncio.to_thread(read_exclusions, loop.store) is None
