# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The P0 items' own checks, under the test names the ticket's falsifiers select (OMN-28115). Offline: no network, no gh."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_standup_milestone_overlay import (
    ModelStandupMilestoneOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_standup_milestone_effect.test_standup_milestone import (
    fetcher,
    http,
    overlay,
    read,
    step,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

HTTP = {
    "id": "gateway",
    "kind": "http",
    "url": "https://synthetic.test/health",
    "covers": "the gateway answers",
}
WORKFLOW = {
    "id": "staging-delegation",
    "kind": "workflow_run",
    "repo": "OmniNode-ai/synthetic",
    "workflow": "synthetic.yml",
    "covers": "a delegation on staging reaches its routing record",
    "plain_fail": "a delegation on staging does not complete",
}
BOARD = {
    "id": "prod-deploy",
    "kind": "board_probe",
    "probe": "synthetic-probe",
    "covers": "the cloud is deployed on production",
}


def _without(check: dict[str, str], field: str) -> dict[str, str]:
    return {k: v for k, v in check.items() if k != field}


UNREADABLE = [
    pytest.param(_without(check, field), id=f"{check['kind']}-no-{field}")
    for check, fields in (
        (HTTP, ("covers", "url")),
        (WORKFLOW, ("covers", "repo", "workflow")),
        (BOARD, ("covers", "probe")),
    )
    for field in fields
]


def test_p0_checks_model_validates_a_document_holding_each_kind() -> None:
    document = ModelStandupMilestoneOverlay.model_validate(
        {"p0_checks": [HTTP, WORKFLOW, BOARD]}
    )
    assert [c.id for c in document.p0_checks] == [
        "gateway",
        "staging-delegation",
        "prod-deploy",
    ]


@pytest.mark.parametrize("bad", UNREADABLE)
async def test_p0_checks_model_refusal_writes_nothing(bad: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ModelStandupMilestoneOverlay.model_validate({"p0_checks": [bad]})
    handler, bus, _ = build({})
    request = ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": "standup_milestone",
            "key": "p0_checks",
            "value": [bad],
            "actor": ACTOR,
        }
    )
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request)
    assert bus.published == []


P0 = (
    "p0_items:\n"
    '- {"id": "staging", "name": "Delegation works on staging", "keywords": ["staging"], '
    '"check_ids": ["staging-delegation"]}\n'
    "p0_checks:\n"
    f"- {json.dumps(WORKFLOW)}\n"
)


def _run(conclusion: str) -> tuple[int, str, str]:
    run = {"created_at": "2026-12-06T20:00:00Z", "conclusion": conclusion}
    return 0, json.dumps({"workflow_runs": [run]}), ""


@pytest.mark.parametrize(
    ("state", "answer", "said"),
    [
        ("works", _run("success"), WORKFLOW["covers"]),
        (
            "fails",
            _run("failure"),
            "a delegation on staging does not complete (newest run failure",
        ),
        ("not_built", (1, "", "HTTP 404"), "workflow synthetic.yml does not exist"),
        ("error", (1, "", "boom"), "workflow runs unread: boom"),
    ],
    ids=["works", "fails", "not_built", "error"],
)
def test_p0_checks_state_and_reason_come_from_the_checks_reading(
    tmp_path: Path, state: str, answer: tuple[int, str, str], said: str
) -> None:
    path = overlay(
        tmp_path,
        "P0 states",
        [step("up", "Up", http("health", "https://a.test/health"))],
        P0,
    )
    result = read(
        path,
        runner=lambda _args: answer,
        fetch=fetcher({"https://a.test/health": (200, "", "")}),
    )
    [item] = cast(dict[str, Any], result.p0)["items"]
    assert item["state"] == state
    assert said in item["reason"]
    assert WORKFLOW["covers"] in item["reason"]
    assert result.current_milestone["overall"] == "works"
    assert [s["id"] for s in result.current_milestone["steps"]] == ["up"]
