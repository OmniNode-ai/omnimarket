# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC53 records each routing decision and reports how many came back to Claude."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_hook_delegate_effect.routing_log import (
    Outcome,
    Route,
    routing_counts,
)
from omnimarket.nodes.node_onex_setup_effect.cli_delegation import delegation_group
from omnimarket.projection import sqlite_database

pytestmark = pytest.mark.unit

_SESSION = "session-private-81837"
_DECISIONS: tuple[tuple[str, Route, str, str, Outcome | None], ...] = (
    (
        "Write a haiku about café windows.",
        "delegated",
        "self_contained",
        "write",
        "answered",
    ),
    (
        "Explain why snow reflects light.",
        "delegated",
        "self_contained",
        "explain",
        "returned_to_claude",
    ),
    (
        "Read yesterday's notes from /tmp/notes.",
        "claude",
        "not_self_contained",
        "file_reference",
        None,
    ),
    (
        "Do the same as last Tuesday.",
        "claude",
        "not_self_contained",
        "prior_turn",
        None,
    ),
)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "delegation.sqlite"
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", path)
    return path


def _record_four() -> None:
    from omnimarket.nodes.node_hook_delegate_effect.routing_log import (
        record_routing_decision,
    )

    for i, (prompt, route, reason, rule, outcome) in enumerate(_DECISIONS):
        record_routing_decision(
            session_id=_SESSION,
            prompt=prompt,
            route=route,
            reason_code=reason,
            rule=rule,
            model="test-model" if outcome else None,
            run_id=f"run-{i}" if outcome else None,
            outcome=outcome,
        )


def test_one_private_row_per_decision(store: Path) -> None:
    _record_four()
    with closing(sqlite3.connect(store)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM hook_routing_decisions ORDER BY rowid"
        ).fetchall()
    assert len(rows) == 4
    fields = [str(value) for row in rows for value in row]
    for private in (_SESSION, *(prompt for prompt, *_ in _DECISIONS)):
        assert all(private not in field for field in fields)
    for i, (row, (prompt, route, reason, rule, outcome)) in enumerate(
        zip(rows, _DECISIONS, strict=True)
    ):
        assert (row["route"], row["reason_code"], row["rule"]) == (route, reason, rule)
        assert datetime.fromisoformat(row["recorded_at"]).utcoffset() == timedelta(0)
        assert row["session_sha256"] == hashlib.sha256(_SESSION.encode()).hexdigest()
        digest = hashlib.sha256(prompt.encode()).hexdigest()
        assert row["prompt_sha256"] == digest
        assert row["prompt_length"] == len(prompt)
        assert row["outcome"] == outcome
        assert row["model"] == ("test-model" if outcome else None)
        assert row["run_id"] == (f"run-{i}" if outcome else None)


def test_log_counts_routes_reasons_outcomes_and_candidates(store: Path) -> None:
    _record_four()
    runner = CliRunner()
    result = runner.invoke(delegation_group, ["log", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "by_route": {"delegated": 2, "claude": 2},
        "by_reason": {"self_contained": 2, "not_self_contained": 2},
        "by_rule": {"write": 1, "explain": 1, "file_reference": 1, "prior_turn": 1},
        "by_outcome": {"answered": 1, "returned_to_claude": 1},
        "misroute_candidates": 1,
    }
    plain = runner.invoke(delegation_group, ["log"])
    assert plain.exit_code == 0, plain.output
    for count in (
        "delegated: 2",
        "not_self_contained: 2",
        "Rule:",
        "file_reference: 1",
        "prior_turn: 1",
        "returned_to_claude: 1",
        "Misroute candidates: 1",
    ):
        assert count in plain.output


def test_declines_and_returns_are_both_misroute_candidates(store: Path) -> None:
    from omnimarket.nodes.node_hook_delegate_effect.routing_log import (
        record_routing_decision,
    )

    _record_four()
    record_routing_decision(
        session_id=_SESSION,
        prompt="Explain amber glass.",
        route="delegated",
        reason_code="self_contained",
        rule="explain",
        model="test-model",
        run_id="run-d",
        outcome="declined",
    )
    result = CliRunner().invoke(delegation_group, ["log", "--json"])
    assert result.exit_code == 0, result.output
    counts = json.loads(result.output)
    assert counts["by_outcome"] == {
        "answered": 1,
        "declined": 1,
        "returned_to_claude": 1,
    }
    assert counts["misroute_candidates"] == 2
    assert routing_counts()["by_rule"] == {
        "explain": 2,
        "write": 1,
        "file_reference": 1,
        "prior_turn": 1,
    }


@pytest.mark.parametrize("legacy", [False, True], ids=["no-store", "pre-routing-store"])
def test_empty_log_can_be_read_before_first_decision(store: Path, legacy: bool) -> None:
    if legacy:
        with closing(sqlite3.connect(store)) as conn:
            conn.execute("CREATE TABLE delegation_events (id INTEGER PRIMARY KEY)")
    before_bytes = store.read_bytes() if legacy else None
    before_mtime = store.stat().st_mtime_ns if legacy else None
    result = CliRunner().invoke(delegation_group, ["log", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "by_route": {},
        "by_reason": {},
        "by_rule": {},
        "by_outcome": {},
        "misroute_candidates": 0,
    }
    assert (store.read_bytes() if store.exists() else None) == before_bytes
    assert (store.stat().st_mtime_ns if store.exists() else None) == before_mtime


def test_older_read_only_store_still_serves_existing_projection_rows(
    store: Path,
) -> None:
    adapter = sqlite_database.SqliteDatabaseAdapter(store)
    adapter.upsert(
        "delegation_events", "correlation_id", {"correlation_id": "previous-run"}
    )
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("DROP TABLE hook_routing_decisions")
        conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps WHERE step = ?",
            ("omn23413_hook_routing_decisions",),
        )
        conn.commit()
    store.chmod(0o444)
    try:
        # Prove this process really cannot write the pre-routing store.
        with (
            closing(sqlite3.connect(store)) as conn,
            pytest.raises(sqlite3.OperationalError, match="readonly"),
        ):
            conn.execute("CREATE TABLE write_control (id INTEGER)")
        assert [r["correlation_id"] for r in adapter.query("delegation_events")] == [
            "previous-run"
        ]
        expected = {
            "by_route": {},
            "by_reason": {},
            "by_rule": {},
            "by_outcome": {},
            "misroute_candidates": 0,
        }
        assert routing_counts() == expected
        result = CliRunner().invoke(delegation_group, ["log", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == expected
        with closing(sqlite3.connect(store)) as conn:
            assert not conn.execute(
                "PRAGMA table_info(hook_routing_decisions)"
            ).fetchall()
    finally:
        store.chmod(0o600)
    _record_four()
    assert len(adapter.query("hook_routing_decisions")) == 4
