# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The standup_milestone overlay's p0_checks list is a settable setting (OMN-28115).

Exemplar followed: test_comment_author_logins_setting_omn27927.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_standup_milestone_overlay import (
    ModelStandupMilestoneOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "standup_milestone"
KEY = "p0_checks"
MODEL = "omnimarket.models.overlay_documents.model_standup_milestone_overlay:ModelStandupMilestoneOverlay"

GOOD: list[dict[str, Any]] = [
    {
        "id": "staging-delegation",
        "kind": "workflow_run",
        "repo": "OmniNode-ai/synthetic",
        "workflow": "synthetic.yml",
        "event": "schedule",
        "covers": "a delegation through staging reaches its routing record",
        "plain_fail": "a delegation on staging does not complete",
    },
    {
        "id": "prod-deploy",
        "kind": "board_probe",
        "probe": "synthetic-probe",
        "covers": "the cloud is deployed on production",
    },
]


def _request(value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_p0_checks_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert (KEY, KEY, MODEL) in rows


def test_p0_checks_model_accepts_the_three_kinds_and_keeps_their_fields() -> None:
    document = ModelStandupMilestoneOverlay.model_validate(
        {
            "p0_checks": [
                *GOOD,
                {
                    "id": "gateway",
                    "kind": "http",
                    "url": "https://synthetic.test/health",
                    "covers": "the gateway answers",
                },
            ]
        }
    )
    dumped = [c.model_dump(mode="json") for c in document.p0_checks]
    assert dumped[0]["workflow"] == "synthetic.yml"
    assert dumped[0]["event"] == "schedule"
    assert dumped[2]["url"] == "https://synthetic.test/health"


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x", "kind": "board_probe", "covers": "no probe named"},
        {"id": "x", "kind": "workflow_run", "repo": "o/r", "covers": "no workflow"},
        {"id": "x", "kind": "http", "url": "https://a.test"},
        {"id": "x", "kind": "ssh", "covers": "an unknown kind"},
        {"id": "Bad Id", "kind": "board_probe", "probe": "p", "covers": "c"},
    ],
)
def test_p0_checks_model_refuses_a_check_that_cannot_be_read(
    bad: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ModelStandupMilestoneOverlay.model_validate({"p0_checks": [bad]})


def test_p0_checks_model_refuses_a_repeated_id() -> None:
    with pytest.raises(ValidationError):
        ModelStandupMilestoneOverlay.model_validate({"p0_checks": [GOOD[0], GOOD[0]]})


async def test_p0_checks_set_is_admitted_as_the_overlays_first_record() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request(GOOD))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert [c["id"] for c in record["document"]["p0_checks"]] == [
        "staging-delegation",
        "prod-deploy",
    ]


async def test_p0_checks_neighbouring_undeclared_key_is_refused() -> None:
    handler, bus, _ = build({})
    request = ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OVERLAY,
            "key": "p0_checks_extra",
            "value": GOOD,
            "actor": ACTOR,
        }
    )
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request)
    assert bus.published == []
