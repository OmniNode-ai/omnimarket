# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- hosts of different age exchange these messages and both models
forbid unknown fields, so an unset field never travels on any route.

The old shapes below are the request and receipt fields as they stood before
this change."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_host_hygiene_unit_command import (
    ModelHostHygieneUnitCommand,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

pytestmark = pytest.mark.unit


class _OldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_unit_id: str
    target_host: str
    repo: str
    commit_sha: str
    argv: list[str]
    kind: str = "other"
    timeout_seconds: int = 1800
    lane: str
    need_tools: list[str] = Field(default_factory=list)
    code_draft: dict[str, Any] | None = None


class _OldReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_unit_id: str
    target_host: str
    host: str
    repo: str
    commit_sha: str
    lane: str = ""
    kind: str = "other"
    status: str
    exit_code: int | None = None
    log_path: str = ""
    output_tail: str = Field(default="", max_length=8000)
    duration_seconds: float = 0.0
    detail: str = Field(default="", max_length=2000)
    diff: str = ""
    diff_truncated: bool = False
    code_edit_result: dict[str, Any] | None = None


class _Holder(BaseModel):
    unit: ModelLabWorkUnitRequest | None = None
    answer: ModelLabWorkUnitReceipt | None = None


def _unit(**changes: Any) -> ModelLabWorkUnitRequest:
    fields: dict[str, Any] = {
        "work_unit_id": "lw-0123456789abcdef",
        "target_host": "h1",
        "repo": "OmniNode-ai/omnimarket",
        "commit_sha": "a" * 40,
        "argv": ["uv", "run"],
        "lane": "lane-x",
    }
    return ModelLabWorkUnitRequest.model_validate({**fields, **changes})


def _routes(unit: ModelLabWorkUnitRequest) -> dict[str, dict[str, Any]]:
    """The final request payload of every route that publishes one."""

    def enveloped(payload: Any) -> dict[str, Any]:
        envelope = ModelEventEnvelope[Any](
            payload=payload, correlation_id=uuid.uuid4(), event_type="omnimarket.x"
        )
        wire = json.loads(json.dumps(envelope.model_dump(mode="json")))
        return dict(wire["payload"])

    hygiene = ModelHostHygieneUnitCommand.model_validate(unit.model_dump())
    return {
        # lab_work/bus.py, LabWorkCaller.dispatch
        "caller": enveloped(unit.model_dump(mode="json", exclude_none=True)),
        # lane work orchestrator and code eval trial leg: the model as the payload
        "published_model": enveloped(unit),
        "plain_dump": enveloped(unit.model_dump(mode="json")),
        # host hygiene tick route
        "host_hygiene": enveloped(hygiene),
    }


@pytest.mark.parametrize("unset", [{}, {"receipt_output_bytes": None}])
def test_an_unset_byte_count_reaches_no_route(unset: dict[str, Any]) -> None:
    unit = _unit(**unset)
    for name, payload in _routes(unit).items():
        assert "receipt_output_bytes" not in payload, name
        _OldRequest.model_validate(payload)
    nested = _Holder(unit=unit)
    for mode in ("json", "python"):
        assert "receipt_output_bytes" not in unit.model_dump(mode=mode)
        assert "receipt_output_bytes" not in nested.model_dump(mode=mode)["unit"]


def test_a_named_byte_count_travels_on_every_route() -> None:
    for name, payload in _routes(_unit(receipt_output_bytes=12)).items():
        assert payload["receipt_output_bytes"] == 12, name


def test_a_receipt_without_facts_is_the_old_receipt() -> None:
    answer = ModelLabWorkUnitReceipt(
        work_unit_id="lw-0123456789abcdef",
        target_host="h1",
        host="h1",
        repo="OmniNode-ai/omnimarket",
        commit_sha="a" * 40,
        status="completed",
        exit_code=0,
        output_tail="done",
    )
    nested = _Holder(answer=answer)
    for mode in ("json", "python"):
        assert "output_facts" not in answer.model_dump(mode=mode)
        assert "output_facts" not in nested.model_dump(mode=mode)["answer"]
    assert "output_facts" not in json.loads(answer.model_dump_json())
    _OldReceipt.model_validate(answer.model_dump(mode="json"))
    assert list(answer.model_dump(mode="json")) == list(_OldReceipt.model_fields)
