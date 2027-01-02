# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stored margin alone cannot make a packaged model ceiling site evidence."""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_core.enums.enum_delegation_ceiling_source import (
    EnumDelegationCeilingSource,
)

from omnimarket.handlers import execution_budget_overlay as budgets
from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.models.delegation.model_delegate_skill_time_budget import (
    ModelDelegateSkillTimeBudget,
)
from omnimarket.models.delegation.model_execution_budget_overlay import (
    ModelExecutionBudgetOverlay,
    ModelExecutionBudgetOverride,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("explicit", "stored_total", "from_store"),
    [
        pytest.param(False, None, False, id="margin-only"),
        pytest.param(True, None, True, id="explicit-even-if-equal-to-packaged"),
        pytest.param(False, 401, True, id="total-less-delivery"),
        pytest.param(True, 401, True, id="explicit-wins-over-total"),
    ],
)
def test_generation_ceiling_evidence(
    monkeypatch: pytest.MonkeyPatch,
    explicit: bool,
    stored_total: int | None,
    from_store: bool,
) -> None:
    authority = load_task_class_authority()
    task = "code_generation"
    packaged = authority.execution_budgets[task].task_class_timeout_ceiling_seconds
    margin = 61
    overlay = ModelExecutionBudgetOverlay(
        execution_budgets={
            task: ModelExecutionBudgetOverride(
                terminal_delivery_margin_seconds=margin,
                task_class_timeout_ceiling_seconds=packaged if explicit else None,
            )
        }
    )
    total = (
        ModelDelegateSkillTimeBudget(time_budget_seconds=stored_total)
        if stored_total is not None
        else None
    )
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: total)
    monkeypatch.setattr(budgets, "load_store_setting", lambda *_: overlay)
    resolved = budgets.resolve_for_authority(authority, task)
    evidence = budgets.budget_evidence_for(resolved.budget, resolved.source, None)
    assert evidence.terminal_delivery_margin_seconds == margin
    assert evidence.task_class_timeout_ceiling_seconds == (
        packaged if explicit or stored_total is None else stored_total - margin
    )
    # A non-edit caller retains its existing document-level attribution.
    assert evidence.ceiling_source == EnumDelegationCeilingSource.OVERLAY
    assert evidence.ceiling_overlay_ref is not None

    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        HandlerDelegatedCodeEditOrchestrator,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _interrupted_ports,
        _request,
    )

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    result = HandlerDelegatedCodeEditOrchestrator(_interrupted_ports()).run(_request())
    assert result.generation_budget is not None
    call = result.generation_budget.call
    assert call.source == ("settings_store" if from_store else "packaged")
    assert call.effective_seconds == evidence.task_class_timeout_ceiling_seconds
    assert call.declared_seconds == (call.effective_seconds if from_store else None)
    assert call.reason == ("stored" if from_store else "missing_setting")
    if not explicit and stored_total is not None:
        assert call.field == f"{budgets.TIME_BUDGET_OVERLAY_ID}.time_budget_seconds"
    else:
        assert (
            call.field
            == f"delegation_budgets.execution_budgets.{task}.task_class_timeout_ceiling_seconds"
        )


@pytest.mark.parametrize("requested", [250, 550])
def test_caller_difference_is_visible_without_changing_the_run(
    monkeypatch: pytest.MonkeyPatch, requested: int
) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.models.model_code_edit_loop_overlay import CODE_EDIT_LOOP_OVERLAY_ID
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        EnumCodeEditStatus,
        HandlerDelegatedCodeEditOrchestrator,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        FIX,
        FakePorts,
        _a,
        _reply,
        _request,
    )

    documents = {
        CODE_EDIT_LOOP_OVERLAY_ID: {
            "max_turns": 6,
            "check_timeout_seconds": 35,
            "max_no_change_finishes": 2,
            "wall_budget_seconds": 400,
        },
        "delegation_budgets": {
            "execution_budgets": {
                "code_generation": {
                    "task_class_timeout_ceiling_seconds": 200,
                }
            }
        },
    }
    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: documents)
    monkeypatch.setattr(
        settings, "document_from_store", lambda store, key: store.get(key)
    )
    ports = FakePorts(
        [
            _reply(1, _a("write", file_path="src/m.py", content=FIX)),
            _reply(2, _a("finish")),
        ],
        check_passes=[True],
    )
    request = _request(max_turns=2, wall_budget_seconds=requested)
    result = HandlerDelegatedCodeEditOrchestrator(ports).run(request)
    assert result.status == EnumCodeEditStatus.ACCEPTED
    assert ports.delegate_turns == [1, 2]
    evidence = result.model_dump(mode="json")["generation_budget"]["loop"]
    assert evidence["requested_seconds"] == requested
    assert evidence["declared_seconds"] == 400
    assert evidence["effective_seconds"] == requested
    assert evidence["reason"] == "caller_differs"


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize(
    "broken", ["delegation_budgets", "node_delegated_code_edit_orchestrator"]
)
@pytest.mark.parametrize("fault", ["invalid", "unreadable"])
def test_bad_store_prevents_first_call(
    monkeypatch: pytest.MonkeyPatch, resume: bool, broken: str, fault: str
) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.handlers.overlay_store.overlay_errors import (
        NodeOverlayStoreUnansweredError,
    )
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        EnumCodeEditStatus,
        HandlerDelegatedCodeEditOrchestrator,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _interrupted_ports,
        _request,
    )

    ports = _interrupted_ports()
    request = _request()
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: None)
    if resume:
        interrupted = handler.run(request)
        assert interrupted.resumable
    previous = list(ports.delegate_turns)

    def read(store: object, key: str) -> object:
        if key != broken:
            return None
        if fault == "unreadable":
            raise NodeOverlayStoreUnansweredError("offline fixture", overlay_id=key)
        return {"bad_field": 1}

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: object())
    monkeypatch.setattr(settings, "document_from_store", read)
    result = handler.run(request, resume=resume)
    assert result.status == EnumCodeEditStatus.INFRA_ERROR
    assert broken in result.detail
    assert fault in result.detail
    assert ports.delegate_turns == previous


def test_expired_time_survives_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        EnumCodeEditStatus,
        HandlerDelegatedCodeEditOrchestrator,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _interrupted_ports,
        _request,
    )

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: None)
    ports = _interrupted_ports()
    request = _request(wall_budget_seconds=10)
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    interrupted = handler.run(request)
    assert interrupted.resumable
    previous = list(ports.delegate_turns)
    result_record = ports.receipts[request.correlation_id]["result"]
    assert isinstance(result_record, dict)
    result_record["generation_budget"]["elapsed_ms"] = 10000
    result = handler.run(request, resume=True)
    assert result.status == EnumCodeEditStatus.BUDGET_EXHAUSTED
    assert ports.delegate_turns == previous
    assert result.generation_budget is not None
    assert result.generation_budget.elapsed_ms >= 10000


@pytest.mark.parametrize("given", [None, 620])
def test_cli_inherited_limit_is_not_a_caller_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: int | None
) -> None:
    from omnimarket.handlers import code_edit_request_builder as builder
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        HandlerDelegatedCodeEditOrchestrator,
        ModelDelegatedCodeEditRequest,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _a,
        _interrupted_ports,
        _reply,
    )
    from tests.unit.cli.test_cli_code_edit_wall_budget import _build, _overlay

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: None)
    monkeypatch.setattr(
        builder,
        "load_code_edit_loop_overlay",
        lambda: _overlay(wall_budget_seconds=620),
    )
    request = _build(tmp_path, given)
    ports = _interrupted_ports()
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    first = handler.run(request)
    assert first.resumable
    assert first.generation_budget is not None
    limit = first.generation_budget.loop
    assert limit.requested_seconds == given
    assert limit.effective_seconds == 620
    assert limit.source == ("caller" if given else "overlay")
    assert limit.reason == "missing_setting"
    ports.turns = [_reply(3, _a("finish", summary="fixed"))]
    ports.check_passes = [True]
    resumed = handler.run(
        ModelDelegatedCodeEditRequest.model_validate_json(request.model_dump_json()),
        resume=True,
    )
    assert resumed.generation_budget is not None
    assert resumed.generation_budget.loop == limit
    assert resumed.generation_budget.elapsed_ms >= first.generation_budget.elapsed_ms


def test_invalid_resume_time_refuses_before_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        HandlerDelegatedCodeEditOrchestrator,
        ResumeRefusedError,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _interrupted_ports,
        _request,
    )

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: None)
    request = _request()
    ports = _interrupted_ports()
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    interrupted = handler.run(request)
    assert interrupted.resumable
    previous = list(ports.delegate_turns)
    record = ports.receipts[request.correlation_id]["result"]
    assert isinstance(record, dict)
    record["generation_budget"]["elapsed_ms"] = -1
    with pytest.raises(ResumeRefusedError, match="elapsed"):
        handler.run(request, resume=True)
    assert not ports.archived
    assert ports.delegate_turns == previous


def test_negative_wall_ms_of_an_earlier_receipt_refuses_before_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings as settings
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        HandlerDelegatedCodeEditOrchestrator,
        ResumeRefusedError,
    )
    from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
        _interrupted_ports,
        _request,
    )

    monkeypatch.setattr(settings, "declared_store_from_inputs", lambda *_: None)
    monkeypatch.setattr(budgets, "stored_delegate_skill_time_budget", lambda: None)
    request = _request()
    ports = _interrupted_ports()
    handler = HandlerDelegatedCodeEditOrchestrator(ports)
    interrupted = handler.run(request)
    assert interrupted.resumable
    previous = list(ports.delegate_turns)
    record = ports.receipts[request.correlation_id]["result"]
    assert isinstance(record, dict)
    record.pop("generation_budget", None)
    record["wall_ms"] = -1
    with pytest.raises(ResumeRefusedError, match="elapsed"):
        handler.run(request, resume=True)
    assert not ports.archived
    assert ports.delegate_turns == previous
