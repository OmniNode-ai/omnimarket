# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A code answer with no named test is stored as undetermined (OMN-28293).

Replays the recorded prompt and answer of run
``f774a692-d85b-42e6-bc26-671ecfb61dcd``: the real contract gate and answer
gate decide it, the real delegate-skill terminal builder states it, and the
real projection writes the row that is read back. Both writers are replayed: the
local store's, and the ``DelegationProjectionRunner`` the runtime composes, over
a recording database. The answer changes behaviour
(``dups([1, 1, 1])`` gives ``[1, 1]``) and no test was named, so the stored row
must not read passed with a score of 1.000. The answer stays accepted.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from omnibase_core.models.delegation.wire import ModelDelegationCompleted

from omnimarket.handlers.handler_modelled_terminal_savings import (
    modelled_terminal_savings,
)
from omnimarket.models.delegation.wire.model_answer_gate_request import (
    EnumAnswerGateKind,
    ModelAnswerGateRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.delegation.wire.model_named_test_run import ModelNamedTestRun
from omnimarket.models.delegation.wire.model_quality_gate import ModelQualityGateInput
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    _caller_reply,
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.handler_delegation_answer_gate import (
    HandlerDelegationAnswerGate,
    gate_as_quality_gate_result,
)
from omnimarket.nodes.node_delegation_model_compare_effect.handlers.runner_model_compare import (
    parse_receipt,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute import (
    NodeDelegationReceiptVerdictCompute,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_client_terminal import (
    ModelClientTerminal,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_receipt_verdict_request import (
    ModelReceiptVerdictRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    mock_tenant_registry,
)
from tests.nodes.node_delegation_receipt_verdict_compute import (
    test_golden_chain_receipt_verdict as exchange,
)
from tests.unit.nodes.node_delegate_skill_orchestrator import (
    test_restart_recovery_omn20117 as restart,
)

pytestmark = pytest.mark.unit

_RUN = UUID("f774a692-d85b-42e6-bc26-671ecfb61dcd")
_PROMPT = (
    "Refactor this Python function so it uses a set and no nested loop, return "
    "only the code: def dups(a): return [x for i,x in enumerate(a) for y in a[:i] "
    "if x==y]"
)
_ANSWER = """```python
def dups(a):
    seen = set()
    result = []
    for x in a:
        if x in seen:
            result.append(x)
        else:
            seen.add(x)
    return result
```"""


def _gate_terminal(
    correlation_id: UUID, task_type: str, content: str, run: ModelNamedTestRun | None
) -> dict[str, Any]:
    """The terminal values the gates give ``content``; ``run`` is the named tests'."""
    deterministic, heuristic = resolve_task_class_dod_checks(task_type, prompt=_PROMPT)
    contract = delta(
        ModelQualityGateInput(
            correlation_id=correlation_id,
            task_type=task_type,
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=_PROMPT,
        named_test_run=run,
        named_tests_requested=run is not None,
    )
    gate = HandlerDelegationAnswerGate().handle(
        ModelAnswerGateRequest(
            correlation_id=correlation_id,
            task_type=task_type,
            gate_kind=EnumAnswerGateKind.CODE,
            producer_model_id="producer-model",
            contract_gate=contract,
            named_test_run=run,
        )
    )
    gated = gate_as_quality_gate_result(contract, gate)
    assert gated.passed, gated.failure_reasons
    return {
        "status": "completed",
        "content": content,
        "model_name": "producer-model",
        "delegated_to": "local",
        "quality_gate_passed": gated.passed,
        "quality_score": gated.quality_score,
        "required_quality_bar": 0.85,
        "score_vs_required_bar": "at_or_above_bar",
        "rule_evaluations": [e.model_dump(mode="json") for e in gated.rule_evaluations],
    }


def _terminal_payload(
    correlation_id: UUID, result: dict[str, Any], tenant_id: str
) -> dict[str, Any]:
    """The delegate-skill terminal the real builder states for ``result``."""
    return _response_from_result(
        ModelDelegateSkillRequest(
            prompt=_PROMPT,
            task_type="refactor",
            source="claude-code",
            correlation_id=correlation_id,
        ),
        result,
        tenant_id=tenant_id,
        queue_wait_ms=None,
        execution_duration_ms=10,
        budget_evidence=None,
    ).model_dump(mode="json")


def _project(db_path: Path, correlation_id: UUID, result: dict[str, Any]) -> None:
    """Build the delegate-skill terminal from ``result`` and write its row."""
    HandlerProjectionDelegation().project_delegate_skill_terminal(
        ModelDelegateSkillTerminalProjection.from_payload(
            _terminal_payload(correlation_id, result, "omninode")
        ),
        SqliteDatabaseAdapter(db_path),
    )


def _runner_insert(payload: dict[str, Any]) -> dict[str, object]:
    """The columns the runtime's writer binds when it inserts ``payload``'s row."""
    runner = DelegationProjectionRunner()
    db = AsyncMock()
    db.execute = AsyncMock(return_value=[])
    mock_tenant_registry(db)
    runner._db = db
    meta = MessageMeta(partition=0, offset=0, fallback_id=str(_RUN))
    assert asyncio.run(
        runner.project_event(runner._topic_delegate_skill_completed, payload, meta)
    )
    (insert,) = [
        call.args
        for call in db.execute.await_args_list
        if str(call.args[0]).strip().startswith("INSERT INTO delegation_events")
    ]
    sql = str(insert[0])
    columns = sql.split("(", 1)[1].split(")", 1)[0].split(",")
    slots = sql.split("VALUES (", 1)[1].split(")", 1)[0].split(",")
    bound = [
        column.strip()
        for column, slot in zip(columns, slots, strict=True)
        if slot.strip().startswith("$")
    ]
    return dict(zip(bound, insert[1:], strict=True))


def _row(db_path: Path, correlation_id: UUID) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        found = conn.execute(
            "SELECT * FROM delegation_events WHERE correlation_id = ?",
            (str(correlation_id),),
        ).fetchone()
    finally:
        conn.close()
    assert found is not None
    return dict(found)


def test_recorded_run_without_a_named_test_is_stored_undetermined(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "delegation.db"

    _project(db_path, _RUN, _gate_terminal(_RUN, "refactor", _ANSWER, None))

    row = _row(db_path, _RUN)
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None
    assert row["content_verdict"] == "undetermined"
    # The answer stays accepted: this changes the stored verdict, not a refusal.
    assert row["terminal_ok"] == 1
    assert "def dups(a):" in row["response_text"]


def test_the_runtime_writer_stores_the_recorded_run_undetermined() -> None:
    payload = _terminal_payload(
        _RUN,
        _gate_terminal(_RUN, "refactor", _ANSWER, None),
        PROJECTION_TENANT_SLUG,
    )

    columns = _runner_insert(payload)

    assert columns["content_verdict"] == "undetermined"
    assert columns.get("quality_gate_passed") is None
    assert columns.get("actual_score") is None


def test_a_later_terminal_without_rules_keeps_the_row_undetermined(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "delegation.db"
    terminal = _gate_terminal(_RUN, "refactor", _ANSWER, None)
    _project(db_path, _RUN, terminal)

    _project(db_path, _RUN, {**terminal, "rule_evaluations": []})

    row = _row(db_path, _RUN)
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None
    assert row["content_verdict"] == "undetermined"


def test_a_passed_row_stored_first_is_replaced_by_undetermined(tmp_path: Path) -> None:
    db_path = tmp_path / "delegation.db"
    terminal = _gate_terminal(_RUN, "refactor", _ANSWER, None)
    _project(db_path, _RUN, {**terminal, "rule_evaluations": []})

    _project(db_path, _RUN, terminal)

    row = _row(db_path, _RUN)
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None


def test_a_code_answer_whose_named_test_passed_is_still_passed(tmp_path: Path) -> None:
    db_path = tmp_path / "delegation.db"
    run = ModelNamedTestRun(test_ids=("test_dups",), exit_code=0, failed_test_ids=())

    _project(db_path, _RUN, _gate_terminal(_RUN, "refactor", _ANSWER, run))

    row = _row(db_path, _RUN)
    assert row["quality_gate_passed"] == 1
    assert row.get("content_verdict") != "undetermined"


# The table the omniclaude delegation SQLite adapter creates, cut to the
# columns it declares NOT NULL or indexes; a view stands for the ones an
# earlier open of the same store left behind.
_OMNICLAUDE_STORE = """
CREATE TABLE delegation_events (
    "id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "correlation_id" TEXT NOT NULL UNIQUE,
    "session_id" TEXT,
    "task_type" TEXT NOT NULL DEFAULT '',
    "delegated_to" TEXT NOT NULL DEFAULT '',
    "model_name" TEXT NOT NULL DEFAULT '',
    "quality_gate_passed" INTEGER NOT NULL DEFAULT 0,
    "input_redaction_policy" TEXT NOT NULL DEFAULT 'hash_only',
    "contract_version" TEXT NOT NULL DEFAULT 'v1',
    "created_at" REAL NOT NULL DEFAULT (strftime('%s', 'now'))
);
CREATE INDEX idx_session ON delegation_events (session_id);
CREATE VIEW earlier_gate_view AS
    SELECT correlation_id, quality_gate_passed FROM delegation_events;
INSERT INTO delegation_events (id, correlation_id, quality_gate_passed)
    VALUES (7, 'earlier-run', 1);
"""


def test_a_store_the_omniclaude_adapter_created_takes_an_undetermined_row(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "delegation.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(_OMNICLAUDE_STORE)
    conn.close()

    _project(db_path, _RUN, _gate_terminal(_RUN, "refactor", _ANSWER, None))

    row = _row(db_path, _RUN)
    assert row["quality_gate_passed"] is None
    assert row["content_verdict"] == "undetermined"
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(
            "SELECT id, quality_gate_passed FROM delegation_events "
            "WHERE correlation_id = 'earlier-run'"
        ).fetchone() == (7, 1)
        assert conn.execute(
            "SELECT quality_gate_passed FROM earlier_gate_view "
            "WHERE correlation_id = 'earlier-run'"
        ).fetchone() == (1,)
        names = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        assert "idx_session" in names
        # A writer that omits the column still gets the old default.
        conn.execute("INSERT INTO delegation_events (correlation_id) VALUES ('x')")
        assert conn.execute(
            "SELECT quality_gate_passed FROM delegation_events "
            "WHERE correlation_id = 'x'"
        ).fetchone() == (0,)
    finally:
        conn.close()


def _reply(
    run: ModelNamedTestRun | None, tenant_id: str = PROJECTION_TENANT_SLUG
) -> dict[str, Any]:
    """What the caller is sent: the terminal variant the handler returns."""
    return _caller_reply(
        _response_from_result(
            ModelDelegateSkillRequest(
                prompt=_PROMPT,
                task_type="refactor",
                source="claude-code",
                correlation_id=_RUN,
            ),
            _gate_terminal(_RUN, "refactor", _ANSWER, run),
            tenant_id=tenant_id,
            queue_wait_ms=None,
            execution_duration_ms=10,
            budget_evidence=None,
        )
    ).model_dump(mode="json")


def test_the_reply_states_what_the_row_stores() -> None:
    reply = _reply(None)

    assert reply["status"] == "completed"
    assert reply["quality_gate_passed"] is None
    assert reply["quality_score"] is None
    assert "score_vs_required_bar" not in reply
    assert "def dups(a):" in reply["response"]


def test_the_reply_of_a_passed_named_test_still_says_passed() -> None:
    run = ModelNamedTestRun(test_ids=("test_dups",), exit_code=0, failed_test_ids=())

    reply = _reply(run)

    assert reply["quality_gate_passed"] is True
    assert reply["quality_score"] is not None


def test_the_reply_is_stored_as_it_reads(tmp_path: Path) -> None:
    db_path = tmp_path / "delegation.db"
    HandlerProjectionDelegation().project_delegate_skill_terminal(
        ModelDelegateSkillTerminalProjection.from_payload(_reply(None, "omninode")),
        SqliteDatabaseAdapter(db_path),
    )
    columns = _runner_insert(_reply(None))

    row = _row(db_path, _RUN)
    for stored in (row, columns):
        assert stored.get("quality_gate_passed") is None
        assert stored.get("actual_score") is None
        assert stored["content_verdict"] == "undetermined"
    assert row["terminal_ok"] == 1
    assert "def dups(a):" in row["response_text"]


def test_a_waiting_client_still_accepts_the_reply() -> None:
    terminal = ModelClientTerminal.model_validate(
        {
            **_reply(None),
            "admitted": True,
            "effective_mode": "required",
            "client_call_key": "a" * 64,
            "request_fingerprint": "b" * 64,
        }
    )

    assert terminal.status == "completed"
    assert terminal.quality_gate_passed is None


class _AnswersUntested:
    """A dispatch port that hands back what the gates give the recorded answer."""

    async def dispatch(self, **_kwargs: object) -> dict[str, object]:
        return _gate_terminal(_RUN, "refactor", _ANSWER, None)


async def test_the_reply_of_handle_carries_no_pass_flag() -> None:
    handler = HandlerDelegateSkill(
        dispatch_port=_AnswersUntested(),
        idempotency_port=DelegationClaimPort(database=InmemoryDatabaseAdapter()),
    )

    reply = await handler.handle(
        ModelDelegateSkillRequest(
            prompt=_PROMPT, task_type="refactor", source="claude-code"
        )
    )

    assert reply is not None
    assert reply.status == "completed"
    assert reply.quality_gate_passed is None
    assert reply.quality_score is None


async def test_the_reply_of_a_recovered_run_carries_no_pass_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, port, request, delivery_id, _ctx = await restart._restart(
        tmp_path, monkeypatch
    )
    gated = _gate_terminal(request.correlation_id, "refactor", _ANSWER, None)
    inner = ModelDelegationCompleted.model_validate(
        {
            **restart._inner(request).model_dump(mode="python"),
            "content": _ANSWER,
            "quality_score": gated["quality_score"],
            "required_quality_bar": gated["required_quality_bar"],
            "score_vs_required_bar": gated["score_vs_required_bar"],
            "rule_evaluations": gated["rule_evaluations"],
        }
    )

    reply = await restart._recover(
        HandlerDelegationRecovery(port=port), inner, delivery_id
    )

    assert reply is not None
    assert reply.status == "completed"
    assert reply.quality_gate_passed is None
    assert reply.quality_score is None


def test_a_waiting_client_is_answered_with_an_untested_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exchange._serve_settings(monkeypatch, {"allowlisted_task_types": ["research"]})
    payload = exchange.request(
        (
            exchange.receipt(exchange.ADMISSION, exchange.admission()),
            exchange.receipt(
                exchange.COMPLETED, exchange.terminal(quality_gate_passed=None)
            ),
        ),
        published=True,
    )

    result = NodeDelegationReceiptVerdictCompute().handle(
        ModelReceiptVerdictRequest.model_validate(payload)
    )

    assert result.hook_output == {"result": "verified answer"}


def _projected(**extra: object) -> ModelDelegateSkillTerminalProjection:
    return ModelDelegateSkillTerminalProjection.from_payload(
        {**_reply(None, "omninode"), **extra}
    )


def test_an_untested_reply_still_has_a_modelled_saving() -> None:
    saving = modelled_terminal_savings(
        _projected(
            baseline_state="RESOLVED",
            metrics={
                "input_tokens": 1000,
                "output_tokens": 1000,
                "total_tokens": 2000,
                "cost_usd": 0.0,
            },
        )
    )

    assert saving is not None


def test_the_ledger_reason_of_an_untested_reply_is_none() -> None:
    # A completed run names no failure, whatever its ladder holds.
    request = HandlerWorkLedgerDelegationMirror().handle(
        _projected(quality_gates_failed=["contract:shape"])
    )

    assert "reason=none" in request.rows.split(" | ")


def _receipt_of(reply: dict[str, Any]) -> str:
    payload = {**reply, "attempts": [{"backend_id": "local-a"}]}
    return json.dumps(
        {"run_id": str(_RUN), "result": {"terminal_payload": {"payload": payload}}}
    )


@pytest.mark.parametrize("task_type", ["code_generation", "refactor", "test"])
def test_the_comparison_counts_an_untested_reply_as_accepted(task_type: str) -> None:
    record = parse_receipt(
        _receipt_of(_reply(None)), "local-a", task_type=task_type, task_id="t"
    )

    assert record.outcome == "accepted"


def test_the_comparison_still_rejects_a_reply_that_did_not_pass() -> None:
    reply = {**_reply(None), "quality_gate_passed": False}

    assert parse_receipt(_receipt_of(reply), "local-a").outcome == "rejected"


def test_the_comparison_reads_a_dropped_null_flag_as_null() -> None:
    reply = _reply(None)
    del reply["quality_gate_passed"]

    assert parse_receipt(_receipt_of(reply), "local-a").outcome == "accepted"
