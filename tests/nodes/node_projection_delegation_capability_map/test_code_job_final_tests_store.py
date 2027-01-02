# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28279 AC7: the store keeps the final-tests word and refuses a contradicting event."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_code_job import EnumCodeFit
from omnimarket.models.model_code_job_event import ModelCodeJobEnded
from omnimarket.nodes.contract_topics import code_job_topic
from omnimarket.nodes.node_projection_delegation_capability_map.handlers import (
    HandlerDelegationCapabilityMapWriter,
    code_job_count,
)
from tests.nodes.node_projection_delegation_capability_map.test_code_job_size_band import (
    _SqliteStore,
)

pytestmark = pytest.mark.unit

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_delegation_capability_map/migrations"
    / "0005_add_delegation_capability_code_jobs_final_tests.sql"
)


def _writer() -> tuple[HandlerDelegationCapabilityMapWriter, _SqliteStore]:
    writer = HandlerDelegationCapabilityMapWriter()
    store = _SqliteStore()
    writer.__dict__["_db"] = store
    return writer, store


def _payload(cid: str = "a", **changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "correlation_id": cid,
        "observed_at": datetime(2026, 10, 1, tzinfo=UTC),
        "size_of_work": 100,
        "limit_used": "unknown",
        "fit": EnumCodeFit.LIMIT_UNKNOWN,
        "number_of_parts": 1,
        "model_key": "model-a",
        "backend_id": "backend-a",
        "parent_tests": "passed",
        "end": "passed",
        "status": "accepted",
        "final_tests": "passed",
    }
    fields.update(changes)
    event = ModelCodeJobEnded.model_validate(fields).model_dump(mode="json")
    if fields["final_tests"] is None:
        del event["final_tests"]
    return event | {"_topic": code_job_topic("ended")}


FAILED = {
    "end": "failed",
    "status": "budget_exhausted",
    "final_tests": "failed",
    "parent_tests": "failed",
}


def _rows(store: _SqliteStore) -> list[tuple[Any, ...]]:
    return store._conn.execute(
        "SELECT correlation_id, outcome, final_tests "
        "FROM public.delegation_capability_code_jobs ORDER BY correlation_id"
    ).fetchall()


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "budget_exhausted", "end": "passed", "final_tests": "passed"},
        {"final_tests": "failed"},
        {"final_tests": "no_result"},
        FAILED | {"final_tests": "passed"},
        {"end": "failed"},
        {"status": "cut_off", "end": "failed", "final_tests": "no_result"},
    ],
    ids=[
        "budget-exhausted-as-passed",
        "accepted-but-failed",
        "accepted-without-result",
        "failed-job-passed-suite",
        "accepted-as-failed",
        "cut-off-as-failed",
    ],
)
def test_code_job_final_tests_a_contradicting_event_writes_no_row(
    changes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    writer, store = _writer()
    with caplog.at_level(logging.WARNING):
        result = writer.handle(_payload("job-9", **changes))
    assert result["rows_refused_as_contradicting"] == 1
    assert result["rows_upserted"] == 0
    assert result["correlation_id"] == "job-9"
    assert result["refusal"]
    assert "job-9" in caplog.text
    assert _rows(store) == []


def test_code_job_final_tests_a_legacy_event_stays_readable() -> None:
    writer, store = _writer()
    result = writer.handle(_payload(final_tests=None))
    assert result["rows_upserted"] == 1
    assert _rows(store) == [("a", "passed", None)]


@pytest.mark.parametrize("first_passed", [True, False])
def test_code_job_final_tests_a_second_ending_keeps_the_first_and_is_counted(
    first_passed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    writer, store = _writer()
    passed, failed = _payload(), _payload(**FAILED)
    first, second = (passed, failed) if first_passed else (failed, passed)
    writer.handle(first)
    with caplog.at_level(logging.WARNING):
        result = writer.handle(second)
    assert result["conflicting_end"] == "a"
    assert {"outcome", "status", "final_tests"} <= set(result["differing"])
    assert "conflicting_end" in caplog.text
    assert result["counts"]["passed"] == int(first_passed)
    word = "passed" if first_passed else "failed"
    assert _rows(store) == [("a", word, word)]


def test_code_job_final_tests_the_same_event_twice_is_no_conflict() -> None:
    writer, store = _writer()
    writer.handle(_payload())
    again = writer.handle(_payload())
    assert "conflicting_end" not in again
    assert again["rows_upserted"] == 0
    assert len(_rows(store)) == 1


def test_code_job_final_tests_a_changed_size_threshold_is_no_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, _ = _writer()
    first = writer.handle(_payload())
    monkeypatch.setattr(
        "omnimarket.nodes.node_projection_delegation_capability_map.handlers."
        "handler_delegation_capability_map_writer.code_job_size_band",
        lambda _: "L",
    )
    again = writer.handle(_payload())
    assert "conflicting_end" not in again
    assert again["size_band"] == first["size_band"] == "S"
    assert again["counts"] == first["counts"]


def test_code_job_final_tests_no_other_word_is_stored() -> None:
    with pytest.raises(ValueError, match="final_tests"):
        _payload(final_tests="maybe")
    words = re.search(r"CHECK \(final_tests IN \((.*?)\)\)", _MIGRATION.read_text())
    assert words is not None
    assert set(words.group(1).replace("'", "").split(", ")) == {
        "passed",
        "failed",
        "no_result",
    }
    _, store = _writer()
    with pytest.raises(sqlite3.IntegrityError):
        store._conn.execute(
            "INSERT INTO public.delegation_capability_code_jobs "
            "(tenant_id, correlation_id, model_key, backend_id, size_band, outcome, "
            "status, number_of_parts, observed_at, final_tests) "
            "VALUES ('t','c','m','b','S','passed','accepted',1,'x','maybe')"
        )


def test_code_job_final_tests_the_insert_names_the_column() -> None:
    assert "final_tests" in code_job_count.INSERT_CODE_JOB


def test_code_job_final_tests_a_new_row_is_published_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, _ = _writer()
    published: list[tuple[str, str, dict[str, Any]]] = []

    async def _record(exposure: Any, **kwargs: Any) -> None:
        published.append((exposure.topic, kwargs["op"], kwargs["row"]))

    monkeypatch.setattr(writer, "publish_snapshot_delta", _record)
    writer.handle(_payload())
    writer.handle(_payload())

    ((topic, op, row),) = published
    assert topic == "onex.snapshot.projection.delegation.code-jobs.v1"
    assert op == "upsert"
    assert (row["correlation_id"], row["outcome"], row["final_tests"]) == (
        "a",
        "passed",
        "passed",
    )
