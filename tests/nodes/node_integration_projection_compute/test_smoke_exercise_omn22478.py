# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerSmokeExercise exercises changed nodes between builds (OMN-22478)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.integration_reading import (
    EnumSmokeExerciseOutcome,
    ModelSmokeExerciseChange,
    ModelSmokeExerciseRequest,
    ModelSmokeExerciseResult,
)
from omnimarket.models.model_smoke_request import parse_contract_smoke_request
from omnimarket.nodes.node_integration_projection_compute.handlers.handler_smoke_exercise import (
    HandlerSmokeExercise,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
PUBLISH = "node_integration_reading_publish_effect"


def declared_cell() -> dict[str, object]:
    contract = yaml.safe_load((NODES / PUBLISH / "contract.yaml").read_text())
    cell = parse_contract_smoke_request(contract)
    assert cell is not None
    return cell.model_dump()


PAYLOAD = {
    "as_of": "2026-12-14T00:00:00Z",
    "origin": "reading-lane:test",
    "readings": [],
}

BUILD_TAG = "build-2"
PREVIOUS_BUILD_TAG = "build-1"


def handle(**fields: object) -> ModelSmokeExerciseResult:
    base: dict[str, object] = {
        "build_tag": BUILD_TAG,
        "previous_build_tag": PREVIOUS_BUILD_TAG,
        "changes": (),
        "correlation_id": "corr-1",
    }
    return HandlerSmokeExercise().handle(
        ModelSmokeExerciseRequest.model_validate({**base, **fields})
    )


def test_same_build_tag_exercises_nothing() -> None:
    result = handle(build_tag="same", previous_build_tag="same")
    assert result.exercised is False
    assert len(result.commands) == 0
    assert len(result.rows) == 0


def test_changed_build_tag_with_no_merged_changes_has_no_rows() -> None:
    result = handle()
    assert result.exercised is True
    assert result.commands == ()
    assert result.rows == ()


def test_change_with_no_smoke_request_produces_no_smoke_request_row() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=None,
        payload=PAYLOAD,
        run_line="run-1",
    )
    result = handle(changes=(change,))
    assert result.exercised is True
    assert len(result.rows) == 1
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST
    assert PUBLISH in result.rows[0].detail
    assert len(result.commands) == 0


def test_change_with_valid_cell_and_payload_produces_command_and_ran_row() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload=PAYLOAD,
        run_line="run-1",
    )
    result = handle(changes=(change,))
    assert result.exercised is True
    assert len(result.commands) == 1
    assert len(result.rows) == 1
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.RAN
    assert result.rows[0].node == PUBLISH
    assert result.rows[0].pr == "pr-1"
    cmd = result.commands[0]
    assert cmd.topic == "onex.cmd.omnimarket.integration-reading-publish-requested.v1"
    assert cmd.service_principal_ref == "settings:smoke/integration-reading-publish"
    assert cmd.payload == PAYLOAD
    assert cmd.correlation_id == "corr-1"


def test_change_with_valid_cell_but_empty_run_line_produces_no_run_line_row() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload=PAYLOAD,
        run_line="",
    )
    result = handle(changes=(change,))
    assert result.exercised is True
    assert len(result.commands) == 1
    assert len(result.rows) == 1
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.NO_RUN_LINE


def test_change_with_payload_off_declared_shape_produces_no_command() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload={"as_of": "2026-12-14T00:00:00Z"},
        run_line="run-1",
    )
    result = handle(changes=(change,))
    assert result.exercised is True
    assert len(result.commands) == 0
    assert len(result.rows) == 1
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST
    assert "origin" in result.rows[0].detail
    assert "readings" in result.rows[0].detail


def test_change_with_extra_payload_key_produces_no_command() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload={**PAYLOAD, "extra": 1},
        run_line="run-1",
    )
    result = handle(changes=(change,))
    assert result.exercised is True
    assert len(result.commands) == 0
    assert len(result.rows) == 1
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST
    assert "extra" in result.rows[0].detail


def test_rows_preserve_input_order() -> None:
    change_a = ModelSmokeExerciseChange(
        pr="pr-a",
        node="node-a",
        smoke_request=None,
        payload=PAYLOAD,
        run_line="run-a",
    )
    change_b = ModelSmokeExerciseChange(
        pr="pr-b",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload=PAYLOAD,
        run_line="run-b",
    )
    change_c = ModelSmokeExerciseChange(
        pr="pr-c",
        node="node-c",
        smoke_request=None,
        payload=PAYLOAD,
        run_line="run-c",
    )
    result = handle(changes=(change_a, change_b, change_c))
    assert result.exercised is True
    assert len(result.rows) == 3
    assert result.rows[0].pr == "pr-a"
    assert result.rows[1].pr == "pr-b"
    assert result.rows[2].pr == "pr-c"
    assert result.rows[0].outcome == EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST
    assert result.rows[1].outcome == EnumSmokeExerciseOutcome.RAN
    assert result.rows[2].outcome == EnumSmokeExerciseOutcome.NO_SMOKE_REQUEST


def test_the_command_carries_the_settings_reference_never_a_value() -> None:
    change = ModelSmokeExerciseChange(
        pr="pr-1",
        node=PUBLISH,
        smoke_request=declared_cell(),
        payload=PAYLOAD,
        run_line="run-1",
    )
    result = handle(changes=(change,))
    assert [c.service_principal_ref for c in result.commands] == [
        "settings:smoke/integration-reading-publish"
    ]
    with pytest.raises(ValueError, match="service_principal_ref"):
        ModelSmokeExerciseChange(
            pr="pr-1",
            node=PUBLISH,
            smoke_request={**declared_cell(), "service_principal_ref": "a-secret"},
            payload=PAYLOAD,
        )
