# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: the receipt of an answered cloud task names the models that gave no answer.

The real workflow runs to its end, the real writer stores that end, and the real
renderer makes the receipt that the customer's command line prints.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import (
    _rule_evaluation_lines,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.workflow_receipt_render import (
    render_workflow_receipt,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_store import (
    ModelWorkflowRow,
)
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)
from tests.unit.cli.test_cli_cloud import _factory, _logged_in
from tests.unit.delegation.test_customer_model_list_omn28736 import (
    ANSWER,
    BUSY,
    NOT_OFFERED,
    TENANT,
    _Run,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
RULE = "chosen_models_without_answer"


async def _receipt(run: _Run) -> ModelCloudDelegationReceipt:
    """End the answered run, store that end, and read the receipt as the client does."""
    assert run.answered_by is not None
    run.handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=run.id,
            content="### ANSWER\nOK",
            model_used=run.answered_by,
            latency_ms=40,
            prompt_tokens=10,
            completion_tokens=1,
            total_tokens=11,
        )
    )
    events = run.handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=run.id,
            passed=True,
            quality_score=0.95,
            failure_reasons=(),
            fallback_recommended=False,
        )
    )
    (end,) = [e for e in events if type(e).__name__ == "ModelDelegationCompleted"]
    row = FakeRow(UUID(TENANT), run.id)
    await HandlerGatewayWorkflowTerminal(
        FakeTerminalStore([row]), FakeDeadLetter()
    ).handle(
        ModelDelegationTerminalEnvelope(
            topic=COMPLETED, payload=end.model_dump(mode="json")
        )
    )
    assert row.status == "completed"
    stored: dict[str, Any] = row.columns
    now = datetime.now(UTC)
    receipt = render_workflow_receipt(
        ModelWorkflowRow(
            workflow_id=row.workflow_id,
            tenant_id=UUID(TENANT),
            workflow_type="delegate-skill",
            status=row.status,
            envelope_id=uuid4(),
            correlation_id=run.id,
            command_topic="onex.cmd.omnibase-infra.delegation-request.v1",
            submitted_at=now,
            updated_at=now,
            terminal_model_used=stored["model_used"],
            terminal_total_tokens=stored["total_tokens"],
            terminal_latency_ms=stored["latency_ms"],
            terminal_rule_evaluations=stored["rule_evaluations"],
        ),
        "test-runner",
    )
    return ModelCloudDelegationReceipt.model_validate(receipt.model_dump(mode="json"))


def _without_answer(receipt: ModelCloudDelegationReceipt) -> list[str | None]:
    return [e.detail for e in receipt.rule_evaluations if e.rule == RULE]


async def test_the_receipt_names_both_refused_models_and_the_one_that_answered() -> (
    None
):
    refused = {"vendor/a": NOT_OFFERED, "vendor/b": BUSY}
    run = _Run(
        ("vendor/a", "vendor/b", "vendor/c"),
        lambda model, _: refused.get(model, ANSWER),
        # The run is saved and loaded again after each step, as on the cloud.
        stored=lambda _row, _calls: None,
    )
    assert run.called == ["vendor/a", "vendor/b", "vendor/c"]

    receipt = await _receipt(run)

    assert receipt.terminal_model_used == "vendor/c"
    told = "vendor/a: not offered to this key; vendor/b: busy"
    assert _without_answer(receipt) == [told]
    # A person reads which model answered and why the others did not: the answer is
    # good, so nothing says FAIL, and no name of a rule is shown.
    assert _rule_evaluation_lines(receipt)[-3:] == (
        "vendor/c answered. Asked before it, without an answer:",
        "  vendor/a: not offered to this key",
        "  vendor/b: busy",
    )


@pytest.mark.parametrize(
    "refused",
    [
        "供应商/模型-一",
        "поставщик/модель",
        "vendor/" + "a-very-long-name-" * 11 + "end",
    ],
    ids=["Chinese", "Russian", "197 characters"],
)
async def test_the_command_line_names_a_model_in_any_script_and_length(
    refused: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ONEX_ENV", "dev")
    run = _Run(
        (refused, "vendor/b"),
        lambda model, _: NOT_OFFERED if model == refused else ANSWER,
        stored=lambda _row, _calls: None,
    )
    assert run.called == [refused, "vendor/b"]
    factory, _made = _factory(receipt=await _receipt(run))

    said = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Reply with OK.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(_logged_in(tmp_path)),
        ],
        obj={"transport_factory": factory},
    )

    assert said.exit_code == 0, said.output
    lines = said.output.splitlines()
    first = lines.index("vendor/b answered. Asked before it, without an answer:")
    assert lines[first + 1] == f"  {refused}: not offered to this key"
    assert "FAIL" not in said.output
    assert RULE not in said.output
    # The saved receipt still holds the record that a script can read.
    (saved,) = (tmp_path / "runs").glob("*/receipt.json")
    assert [
        e["detail"]
        for e in json.loads(saved.read_text(encoding="utf-8"))["rule_evaluations"]
        if e["rule"] == RULE
    ] == [f"{refused}: not offered to this key"]


async def test_a_model_that_was_busy_once_and_then_answered_is_not_named() -> None:
    run = _Run(
        ("vendor/a", "vendor/b"),
        lambda model, before: (
            NOT_OFFERED if model == "vendor/b" else ANSWER if before else BUSY
        ),
    )
    assert run.called == ["vendor/a", "vendor/b", "vendor/a"]

    receipt = await _receipt(run)

    assert receipt.terminal_model_used == "vendor/a"
    assert _without_answer(receipt) == ["vendor/b: not offered to this key"]


async def test_a_task_that_the_first_model_answers_names_no_other_model() -> None:
    receipt = await _receipt(_Run(("vendor/a", "vendor/b"), lambda _model, _: ANSWER))

    assert receipt.terminal_model_used == "vendor/a"
    assert _without_answer(receipt) == []
