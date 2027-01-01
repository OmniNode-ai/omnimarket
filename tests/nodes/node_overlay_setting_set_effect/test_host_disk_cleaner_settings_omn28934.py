# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host disk orchestrator's settings and its decision policy are declared settings of the store (OMN-28934)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

ORCHESTRATOR = "node_host_disk_orchestrator"
POLICY = "node_host_disk_decision_compute"

# Synthetic values: what a deployment stores is the deployment's.
ORCHESTRATOR_DOCUMENT: dict[str, Any] = {
    "job_id": "host_disk",
    "run_interval_seconds": 3600,
    "grace_seconds": 600,
    "practice_mode": True,
    "result_deadline_seconds": 300,
    "alarm_channel": "CEXAMPLE0001",
}
POLICY_DOCUMENT: dict[str, Any] = {
    "max_reading_age_seconds": 5400,
    "defaults": {"floor_free_bytes": 1000, "volume_path": "/", "classes": {}},
    "hosts": {"host-a": {}},
    "fill": {
        "classes": ["lab_run"],
        "start_used_fraction": 0.5,
        "fail_used_fraction": 0.6,
        "job_name_patterns": ["run-(?P<job>.+)"],
        "large_folder_bytes": 1000,
    },
}


def _request(overlay_id: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": "document", "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize(
    ("overlay_id", "document"),
    [(ORCHESTRATOR, ORCHESTRATOR_DOCUMENT), (POLICY, POLICY_DOCUMENT)],
)
async def test_the_whole_document_is_set_on_a_store_with_no_record(
    overlay_id: str, document: dict[str, Any]
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_request(overlay_id, document))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == overlay_id
    assert record["document"] == document


@pytest.mark.parametrize(
    ("overlay_id", "document"),
    [
        (ORCHESTRATOR, {"job_id": "host_disk"}),
        (POLICY, {**POLICY_DOCUMENT, "defaults": {"volume_path": "/"}}),
        (
            POLICY,
            {
                **POLICY_DOCUMENT,
                "fill": {**POLICY_DOCUMENT["fill"], "start_used_fraction": 0.9},
            },
        ),
    ],
    ids=["partial-orchestrator", "host-without-floor", "start-over-fail"],
)
async def test_a_document_the_model_refuses_writes_nothing(
    overlay_id: str, document: dict[str, Any]
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(overlay_id, document))
    assert bus.published == []
