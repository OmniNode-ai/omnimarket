# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the decisions list after real terminal writes in both arrival orders."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from omnimarket.events.topics import (
    DELEGATION_COMPLETED_TOPIC_V1,
    TASK_DELEGATED_TOPIC_V1,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    NO_NAMED_TEST_RUN_REASON,
    NO_NAMED_TESTS_UNTESTED_REASON,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    TABLE,
    HandlerProjectionDelegation,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.projection.test_omn19919_failure_cause_served import (
    TENANT,
    TENANT_SLUG,
    TOPIC,
    RecordingPublisher,
    served,
    store,
)
from tests.test_omn19559_terminal_precedence import (
    CORRELATION_ID,
    _inner_completed,
    _outer_terminal,
)
from tests.unit.delegation.test_omn28293_code_without_test_undetermined import (
    _ANSWER,
    _gate_terminal,
)

pytestmark = pytest.mark.unit

_REASON = NO_NAMED_TESTS_UNTESTED_REASON
_OTHER = "UNTESTED: other reason"


def _rule(
    detail: str | None = _REASON, rule: str = "passes_existing_tests"
) -> dict[str, object]:
    return {
        "rule": rule,
        "enforcement": "scored",
        "passed": detail is None,
        "detail": detail,
    }


def _code(skill: bool, *rules: dict[str, object]) -> dict[str, Any]:
    payload = _outer_terminal() if skill else _inner_completed()
    if not skill:
        payload["_event_type"] = DELEGATION_COMPLETED_TOPIC_V1
    return {**payload, "task_type": "code_generation", "rule_evaluations": list(rules)}


def _runtime(db: SqliteDatabaseAdapter) -> DelegationProjectionRunner:
    """Run the writer's SELECT and conflict SQL on the same store the list reads."""

    async def execute(
        sql: str, *args: object, **kwargs: object
    ) -> list[dict[str, Any]]:
        if sql.startswith("SELECT $1::text AS"):
            return []  # Aggregate views are separate from the decisions list.
        with closing(sqlite3.connect(db.db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            if sql.startswith(f"INSERT INTO {TABLE} "):
                columns = sql.split("(", 1)[1].split(")", 1)[0].split(", ")
                columns.extend(sql.split(" RETURNING ")[1].split(", "))
                db._ensure_columns(conn, TABLE, dict.fromkeys(columns))
            statement = (
                sql.replace("::jsonb", "")
                .replace("NOW()", "CURRENT_TIMESTAMP")
                .replace("CURRENT_USER", "'fixture'")
            )
            values = {str(i): db._encode("", value) for i, value in enumerate(args, 1)}
            return [dict(row) for row in conn.execute(statement, values)]

    db.reconcile()
    runner = DelegationProjectionRunner(publish_fn=AsyncMock())
    runner.publish_snapshot_delta = AsyncMock()
    runner._db = AsyncMock()
    runner._db.fetchval.return_value = UUID(TENANT)
    runner._db.execute.side_effect = execute
    return runner


@pytest.fixture(params=["local", "runtime"])
def project(request: pytest.FixtureRequest, tmp_path: Path):
    async def write(*events: dict[str, Any]) -> dict[str, Any]:
        db = store(tmp_path)
        publisher = RecordingPublisher()
        local = HandlerProjectionDelegation(publisher=publisher)
        runner = _runtime(db) if request.param == "runtime" else None
        for offset, event in enumerate(events):
            payload = {**event, "tenant_id": TENANT_SLUG}
            if runner is None:
                assert local.handle({**payload, "_db": db})["rows_upserted"] == 1
            else:
                meta = MessageMeta(
                    partition=0, offset=offset, fallback_id=CORRELATION_ID
                )
                topic = payload.pop("_event_type")
                assert await runner.project_event(topic, payload, meta)
        row = served(tmp_path)[CORRELATION_ID]
        if runner is None:
            published = publisher.rows[CORRELATION_ID]
        else:
            published = [
                call.kwargs["row"]
                for call in runner.publish_snapshot_delta.await_args_list
                if call.args[0].topic == TOPIC
            ][-1]
        for column in (
            "quality_gate_detail",
            "quality_gate_passed",
            "actual_score",
            "task_type",
            "terminal_ok",
        ):
            assert published[column] == row[column]
        # The lean list exposes gate, score and detail. Read the verdict on the same row.
        (stored,) = db.query(TABLE, {"correlation_id": CORRELATION_ID})
        return {**row, "content_verdict": stored.get("content_verdict")}

    return write


def _assert_untested(row: dict[str, Any], detail: str = _REASON) -> None:
    assert row["task_type"] == "code_generation"
    assert row["terminal_ok"] == 1
    assert row["terminal_failure_cause"] is None
    assert row["content_verdict"] == "undetermined"
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None
    assert row["quality_gate_detail"] == detail


def test_untested_reason_served_wording_matches_runs_page() -> None:
    assert _REASON == (
        "UNTESTED: passes_existing_tests: the request named no tests, so the code "
        "answer was decided by its contract checks alone and was not run; name "
        "tests to have it graded on them"
    ), "Keep the Runs page's exact reason in sync with the decisions list"


@pytest.mark.parametrize("skill", [False, True], ids=["canonical", "skill"])
@pytest.mark.parametrize("rule", ["passes_existing_tests", "named_tests_passed"])
@pytest.mark.parametrize(
    "detail", [_REASON, _OTHER, _REASON + " extra"], ids=["exact", "other", "suffix"]
)
async def test_untested_reason_served_from_own_rule(
    project, skill, rule, detail
) -> None:
    _assert_untested(await project(_code(skill, _rule(detail, rule))), detail)


@pytest.mark.parametrize("skill", [False, True], ids=["canonical", "skill"])
async def test_untested_reason_served_real_gate(project, skill, tmp_path) -> None:
    result = _gate_terminal(UUID(CORRELATION_ID), "refactor", _ANSWER, None)
    event = _code(skill, *result["rule_evaluations"])
    event["task_type"] = "refactor"
    row = await project(event)
    assert row["quality_gate_detail"] == _REASON
    assert row["quality_gate_passed"] is None
    with closing(sqlite3.connect(tmp_path / "runs.sqlite")) as conn:
        (categories,) = conn.execute(
            "SELECT failure_categories FROM projection_delegation_quality_gate"
        ).fetchone()
    assert categories == "[]"


@pytest.mark.parametrize("skill", [False, True], ids=["canonical", "skill"])
@pytest.mark.parametrize(
    "case",
    ["split", "not-run", "document", "reported", "reported-suffix", "failed"],
)
async def test_untested_reason_served_controls(project, skill, case) -> None:
    terminal = _code(skill, _rule())
    field = "error_message" if skill else "failure_reason"
    expected = "original detail"
    if case == "split":
        terminal = _code(skill, _rule(None), _rule(_REASON, "unrecognised"))
    elif case == "not-run":
        terminal = _code(skill, _rule(NO_NAMED_TEST_RUN_REASON))
        expected = "named test could not start"
    elif case == "document":
        terminal["task_type"] = "document"
    elif case == "reported":
        terminal = _code(skill)
        expected = f"reported: {_REASON}"
    elif case == "reported-suffix":
        terminal = _code(skill)
        expected = _REASON + " extra"
    else:
        if skill:
            terminal.update(
                _outer_terminal("provider_error"), task_type="code_generation"
            )
        else:
            # Even a canonical terminal claiming a gate pass can name a typed cause.
            terminal["terminal_failure_cause"] = "provider_error"
        expected = "provider failed"
    terminal[field] = _REASON if case == "reported" else expected
    row = await project(terminal)
    assert row["quality_gate_detail"] == expected
    if case == "failed":
        assert row["terminal_ok"] == 0
        assert row["terminal_failure_cause"] == "provider_error"
    if case == "split":
        assert row["quality_gate_passed"] == 1


@pytest.mark.parametrize("construction", [False, True])
async def test_untested_reason_served_unrelated_undetermined(
    project, construction
) -> None:
    event = _code(False)
    event.update(content_verdict="undetermined", failure_reason=_OTHER)
    if construction:
        event["rule_evaluations"] = [_rule()]
        event.update(
            operational_outcome="terminal_construction_failed", quality_passed=False
        )
    row = await project(event)
    assert row["content_verdict"] == "undetermined"
    assert row["quality_gate_detail"] == _OTHER


async def test_untested_reason_served_exact_among_other_rules(project) -> None:
    event = _code(False, _rule(_OTHER), _rule(_REASON, "named_tests_passed"))
    _assert_untested(await project(event))


@pytest.mark.parametrize("first", [True, False], ids=["success-first", "success-last"])
@pytest.mark.parametrize("sparse_type", [None, "", "  ", "unknown", "code_generation"])
async def test_untested_reason_merge_order_sparse(project, first, sparse_type) -> None:
    success = _code(True, _rule())
    sparse = _code(False)
    sparse["failure_reason"] = "completed"
    if sparse_type is None:
        del sparse["task_type"]
    else:
        sparse["task_type"] = sparse_type
    events = (success, sparse) if first else (sparse, success)
    _assert_untested(await project(*events))


async def test_untested_reason_merge_order_sparse_legacy(project) -> None:
    # A compatibility update need not repeat the stored terminal's ok flag.
    sparse = {
        "_event_type": TASK_DELEGATED_TOPIC_V1,
        "correlation_id": CORRELATION_ID,
        "task_type": "unknown",
        "delegated_to": "local",
        "quality_gate_detail": "completed",
    }
    _assert_untested(await project(_code(True, _rule()), sparse))


@pytest.mark.parametrize("first", [True, False], ids=["success-first", "success-last"])
async def test_untested_reason_merge_order_handler_timeout(project, first) -> None:
    success = _code(True, _rule())
    timeout = {**_outer_terminal("timeout"), "task_type": "code_generation"}
    events = (success, timeout) if first else (timeout, success)
    _assert_untested(await project(*events))


@pytest.mark.parametrize("first", [True, False])
async def test_untested_reason_merge_order_canonical_evidence(project, first) -> None:
    success = _code(False, _rule())
    sparse = dict(_code(True), task_type="unknown")
    _assert_untested(
        await project(*((success, sparse) if first else (sparse, success)))
    )


@pytest.mark.parametrize("detail", [_OTHER, _REASON + " extra"])
async def test_untested_reason_merge_order_only_exact_is_sticky(
    project, detail
) -> None:
    row = await project(_code(False, _rule(detail)), _code(True))
    _assert_untested(row, "completed")


async def test_untested_reason_served_usable_without_gate(project) -> None:
    event = _code(True)
    event.update(
        quality_gate_passed=None,
        operational_outcome="completed",
        content_verdict="usable",
        error_message=_REASON,
    )
    row = await project(event)
    assert row["content_verdict"] == "usable"
    assert row["quality_gate_passed"] is None
    assert row["quality_gate_detail"] == f"reported: {_REASON}"


async def test_untested_reason_served_no_model_reached(project) -> None:
    event = _code(True, _rule())
    event.update(_outer_terminal("timeout"), task_type="code_generation")
    row = await project(event)
    assert row["terminal_ok"] == 0
    assert row["quality_gate_passed"] == 0
    assert row["quality_gate_detail"] == "timeout"


@pytest.mark.parametrize("ok", [True, False, None])
async def test_untested_reason_served_external_detail(project, ok) -> None:
    event = {
        "_event_type": TASK_DELEGATED_TOPIC_V1,
        "correlation_id": CORRELATION_ID,
        "task_type": "code_generation",
        "delegated_to": "local",
        "terminal_ok": ok,
        "content_verdict": "undetermined",
        "quality_gate_passed": True,
        "quality_gate_detail": _REASON,
    }
    row = await project(event)
    assert row["quality_gate_detail"] == f"reported: {_REASON}"


@pytest.mark.parametrize("first", [True, False])
async def test_untested_reason_merge_order_provider_failure(project, first) -> None:
    success = _code(True, _rule())
    failure = {
        **_outer_terminal("provider_error"),
        "task_type": "unknown",
        "error_message": "provider failed",
    }
    row = await project(*((success, failure) if first else (failure, success)))
    assert row["task_type"] == "code_generation"
    assert row["terminal_ok"] == 0
    assert row["quality_gate_passed"] == 0
    assert row["quality_gate_detail"] == "provider failed"


_FLAGS = ("request_override_applied", "override_within_bounds")


async def _stored_flags(
    writer: str, tmp_path: Path, *events: dict[str, Any]
) -> dict[str, Any]:
    """Write on a store that reads a boolean back as a boolean, as PostgreSQL does."""
    if writer == "local":
        memory = InmemoryDatabaseAdapter()
        handler = HandlerProjectionDelegation()
        for event in events:
            assert handler.handle({**event, "_db": memory})["rows_upserted"] == 1
        (row,) = memory.query(TABLE)
        return row
    db = store(tmp_path)
    runner = _runtime(db)
    execute = runner._db.execute.side_effect

    async def booleans(sql: str, *args: object, **kwargs: object) -> list[Any]:
        return [
            {k: bool(v) if k in _FLAGS and v is not None else v for k, v in r.items()}
            for r in await execute(sql, *args, **kwargs)
        ]

    runner._db.execute.side_effect = booleans
    for offset, event in enumerate(events):
        payload = {**event, "tenant_id": TENANT_SLUG}
        topic = payload.pop("_event_type")
        meta = MessageMeta(partition=0, offset=offset, fallback_id=CORRELATION_ID)
        assert await runner.project_event(topic, payload, meta)
    (row,) = db.query(TABLE, {"correlation_id": CORRELATION_ID})
    return row


@pytest.mark.parametrize("writer", ["local", "runtime"])
@pytest.mark.parametrize(
    ("field", "merge"),
    [("request_override_applied", any), ("override_within_bounds", all)],
    ids=_FLAGS,
)
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("second", [True, False])
async def test_override_flags_are_sticky_in_both_orders(
    tmp_path, writer, field, merge, first, second
) -> None:
    """A stored "override applied" and a stored "out of bounds" survive a later
    terminal of the same run, whichever of the two arrived first."""
    row = await _stored_flags(
        writer,
        tmp_path,
        {**_code(False), field: first},
        {**_code(False), field: second},
    )
    assert bool(row[field]) is merge((first, second))
