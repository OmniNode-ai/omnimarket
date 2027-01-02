# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The optional ``generation_budget`` of a code edit result (OMN-28340)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.model_delegated_code_edit import ModelCodeEditResult
from omnimarket.models.model_generation_budget import (
    ModelGenerationBudget,
    ModelGenerationLimit,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
)

pytestmark = pytest.mark.unit

SHA = "0123456789abcdef0123456789abcdef01234567"


def limit(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "requested_seconds": 120,
        "declared_seconds": 90,
        "effective_seconds": 90,
        "field": "call_seconds",
        "source": "caller",
        "reason": "invented limit",
        "refused": False,
    }
    data.update(overrides)
    return data


def budget(**overrides: Any) -> ModelGenerationBudget:
    data: dict[str, Any] = {
        "call": ModelGenerationLimit(**limit()),
        "loop": ModelGenerationLimit(**limit(field="loop_seconds")),
        "elapsed_ms": 250,
    }
    data.update(overrides)
    return ModelGenerationBudget(**data)


def result_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "loop_run_id": "run-42",
        "status": "accepted",
        "turns": 3,
    }
    data.update(overrides)
    return data


def result(**overrides: Any) -> ModelCodeEditResult:
    return ModelCodeEditResult(**result_payload(**overrides))


def receipt_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "work_unit_id": "unit-42",
        "target_host": "target-1",
        "host": "host-1",
        "repo": "owner/repo",
        "commit_sha": SHA,
        "status": "completed",
        "exit_code": 0,
    }
    data.update(overrides)
    return data


def receipt(**overrides: Any) -> ModelLabWorkUnitReceipt:
    return ModelLabWorkUnitReceipt(**receipt_payload(**overrides))


def test_result_without_budget_reads_back_and_writes_no_key() -> None:
    got = result()
    assert got.generation_budget is None
    assert "generation_budget" not in json.loads(got.model_dump_json())
    assert "generation_budget" not in json.loads(got.model_dump_json(indent=2))
    assert "generation_budget" not in got.model_dump()


def test_result_with_null_budget_is_accepted_and_writes_no_key() -> None:
    got = ModelCodeEditResult.model_validate_json(
        json.dumps(result_payload(generation_budget=None))
    )
    assert got.generation_budget is None
    assert "generation_budget" not in json.loads(got.model_dump_json())
    assert "generation_budget" not in json.loads(got.model_dump_json(indent=2))
    assert "generation_budget" not in got.model_dump()


def test_result_with_budget_round_trips_through_json() -> None:
    got = result(generation_budget=budget())
    restored = ModelCodeEditResult.model_validate_json(got.model_dump_json())
    assert restored == got
    assert restored.generation_budget == budget()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("requested_seconds", 0),
        ("requested_seconds", -1),
        ("declared_seconds", 0),
        ("declared_seconds", -1),
        ("effective_seconds", 0),
        ("effective_seconds", -1),
    ],
)
def test_budget_limit_of_zero_or_negative_seconds_is_refused(
    field: str, value: int
) -> None:
    with pytest.raises(ValidationError):
        ModelGenerationLimit(**limit(**{field: value}))


def test_budget_with_negative_elapsed_ms_is_refused() -> None:
    with pytest.raises(ValidationError):
        budget(elapsed_ms=-1)


def test_result_with_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelCodeEditResult(**result_payload(unexpected="value"))


def test_receipt_without_budget_writes_no_key_in_code_edit_result() -> None:
    got = receipt(code_edit_result=result())
    assert got.code_edit_result is not None
    assert got.code_edit_result.generation_budget is None
    compact = json.loads(got.model_dump_json())
    indented = json.loads(got.model_dump_json(indent=2))
    assert "generation_budget" not in compact["code_edit_result"]
    assert "generation_budget" not in indented["code_edit_result"]
    assert "generation_budget" not in got.model_dump()["code_edit_result"]


def test_receipt_with_budget_round_trips_through_json() -> None:
    got = receipt(code_edit_result=result(generation_budget=budget()))
    restored = ModelLabWorkUnitReceipt.model_validate_json(got.model_dump_json())
    assert restored == got
    assert restored.code_edit_result is not None
    assert restored.code_edit_result.generation_budget == budget()


def test_receipt_with_unknown_field_in_code_edit_result_is_refused() -> None:
    payload = receipt_payload(code_edit_result=result_payload(unexpected="value"))
    with pytest.raises(ValidationError):
        ModelLabWorkUnitReceipt(**payload)
