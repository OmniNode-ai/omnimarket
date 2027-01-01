# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The factory floor cost panel's time limit can be supplied without replacing the publisher's deployment facts."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    NODE_NAME,
    load_runtime,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_publish import (
    ModelFactoryFloorPublishOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingBaseRevisionStaleError,
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_factory_floor_publish_effect.limits_support import TEST_LIMITS
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit

KEY = "limits.step_timeout_seconds.cost_throughput"


def _record(cycle_bound: int = 360) -> dict[str, Any]:
    steps: dict[str, JsonValue] = dict(TEST_LIMITS.step_timeout_seconds)
    del steps["cost_throughput"]
    steps["floor_simple"] = 120
    document: dict[str, JsonValue] = {
        "limits": {"cycle_bound_seconds": cycle_bound, "step_timeout_seconds": steps},
        "ssh_target": "lab-web",
        "remote_dir": "/srv/site",
        "serve_url": "http://example.invalid/",
        "bus_lane": "lane-x",
        "history_root": "/srv/kept",
        "owner_login": "owner@example.invalid",
    }
    return ModelOverlayStoreRecord(
        overlay_id=NODE_NAME,
        digest=document_digest(document),
        document=document,
        source_ref=f"{NODE_NAME}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(value: JsonValue, key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest(
        overlay_id=NODE_NAME, key=key, value=value, actor=ACTOR
    )


@pytest.mark.parametrize(("seconds", "longest"), [(21, 338), (30, 338), (112, 360)])
async def test_cost_step_resolves_without_changing_hosts_or_other_limits(
    seconds: int, longest: int
) -> None:
    record = _record()
    document = record["document"]
    runtime = load_runtime()
    before = runtime.with_limits(
        ModelFactoryFloorPublishOverlay.model_validate(document).limits
    )
    assert not next(
        s for s in before.steps if s.name == "cost_throughput"
    ).limit_resolved

    handler, _, loop = build({NODE_NAME: record})
    result = await handler.handle(_request(seconds))
    assert result.setting_path == KEY.replace(".", "/")
    assert not result.previous_present
    snapshot = await loop.read_current(NODE_NAME)
    assert snapshot is not None
    assert snapshot["revision"] == result.revision
    stored = snapshot["document"]
    expected = _record()["document"]
    expected["limits"]["step_timeout_seconds"]["cost_throughput"] = seconds
    assert stored == expected
    after = runtime.with_limits(
        ModelFactoryFloorPublishOverlay.model_validate(stored).limits
    )
    assert (
        next(s for s in after.steps if s.name == "cost_throughput").seconds == seconds
    )
    assert sum(after.declared_longest_path().values()) == longest
    assert after.bound() == before.bound()


async def test_cost_limit_uses_the_stored_cycle_bound() -> None:
    # The same 113 s step rejected at 360 s fits when the publisher is allowed 361 s.
    handler, _, _ = build({NODE_NAME: _record(cycle_bound=361)})
    result = await handler.handle(_request(113))
    assert result.new_value == 113


@pytest.mark.parametrize("value", [0, -1, True, "30", 4.5, None, [], 19, 20, 113, 240])
async def test_bad_timeout_publishes_nothing(value: JsonValue) -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert not bus.published


async def test_missing_deployment_stale_revision_and_sibling_settings_are_refused() -> (
    None
):
    empty, empty_bus, _ = build({})
    with pytest.raises(OverlayNotInStoreError):
        await empty.handle(_request(30))
    assert not empty_bus.published
    handler, bus, _ = build({NODE_NAME: _record()})
    with pytest.raises(SettingBaseRevisionStaleError):
        await handler.handle(_request(30).model_copy(update={"expected_revision": 999}))
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(
            _request(30, key="limits.step_timeout_seconds.factory_floor")
        )
    assert not bus.published
