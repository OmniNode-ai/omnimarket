# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex metering`` names the provider of each recorded run (OMN-26688 AC3).

Failure modes, listed before the tests:
  M1  a run on a saved key has no provider in the text, or in ``--json``
  M2  one model through two providers is one entry, or its spend lands on the wrong one
  M3  one of the ten has another name than its docs use, or Local Provider shows a raw id
  M4  a run with no backend id, an unknown one or a "not routed" one is given a provider
  M5  runs recorded before stay unnamed after the next delegation, are counted twice, or
      every row is rebuilt again at the second delegation
  M6  the runs, tokens or spend of ``by_provider`` do not add up to the row's totals
  M7  a store without the ``backend_id`` column can no longer be read
  M8  a row of the shared store changes in any way
  M9  ``by_model`` or a total changes, or a row stored before can no longer be read
  M10 ``--json`` no longer prints a row that a later version stored, as it did before
  M11 the backend id reaches the pricing of a run: its spend changes, and each run of a
      saved key is looked up in the price lists on every read (100 times slower)

The runs are real local dispatches with only the provider's answer made here, and the
command is the real ``onex metering`` on the store they were written to.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_metering import metering_command
from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_provider_backends
from omnimarket.handlers.routing.local_byok_route import registered_local_model_routes
from omnimarket.local_deployment import tenant_identity
from omnimarket.nodes.node_metering_summary_compute import (
    METERING_COLUMNS,
    METERING_SHARED_STORE_COLUMNS,
    ModelCounterfactualBaseline,
    ModelMeteringSummary,
    metering_record_from_row,
)
from omnimarket.nodes.node_projection_metering_summary import (
    HandlerProjectionMeteringSummary,
    ModelMeteringSummaryFoldRequest,
)
from omnimarket.nodes.node_projection_metering_summary.metering_incremental_fold import (
    merge_summaries,
)
from omnimarket.pricing import resolve_baseline_model
from omnimarket.projection import sqlite_metering_summary
from omnimarket.projection.sqlite_metering_reader import read_metering_records
from tests.unit.routing.test_omn26688_ten_providers import (
    _MODEL,
    KEYED,
    LOCAL,
    _add_all_ten,
    _delegate,
    _index,
    _Lists,
    _route,
    lists,
    local_server,
    state,
)

__all__ = ["lists", "local_server", "state"]  # fixtures, used by name below

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]


@pytest.fixture(autouse=True)
def _own_identity(state: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The store's own tenant, minted by the first run and read by the command."""
    monkeypatch.setattr(
        tenant_identity, "default_evidence_db_path", lambda: state / "records.sqlite"
    )
    tenant_identity.reset_local_tenant_identity_cache()
    yield
    tenant_identity.reset_local_tenant_identity_cache()


def _run(backend_id: str, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _delegate(backend_id, state, monkeypatch, tenant_id=None)


def _metering(state: Path, *args: str) -> Any:
    done = CliRunner().invoke(
        metering_command, ["--db", str(state / "records.sqlite"), *args]
    )
    assert done.exit_code == 0, (done.output, done.exception)
    return done


def _json(state: Path) -> dict[str, Any]:
    return dict(json.loads(_metering(state, "--json").stdout))


def _provider_block(text: str) -> list[str]:
    """The lines under "By provider", without its column titles."""
    lines = text.splitlines()
    assert "By provider" in lines, text
    rest = lines[lines.index("By provider") + 2 :]
    end = next((n for n, line in enumerate(rest) if not line.startswith("  ")), None)
    return rest[:end]


@contextlib.contextmanager
def _records(state: Path) -> Any:
    with contextlib.closing(sqlite3.connect(state / "records.sqlite")) as conn, conn:
        yield conn


def _forget_providers(state: Path) -> None:
    """The stored rows as the version before this change wrote them."""
    with _records(state) as conn:
        for rowid, text in conn.execute(
            "SELECT rowid, summary_json FROM metering_summary"
        ).fetchall():
            summary = json.loads(text)
            summary.pop("by_provider", None)
            conn.execute(
                "UPDATE metering_summary SET summary_json = ? WHERE rowid = ?",
                (json.dumps(summary, sort_keys=True, separators=(",", ":")), rowid),
            )


def test_ac3_metering_names_the_provider_of_a_run_on_each_of_the_ten(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1, M3, and M2 for the runs: the ten run the same model, once each."""
    _add_all_ten(local_server)
    (local,) = registered_local_model_routes("research")
    for backend_id in (*(_route(p.stored).backend_id for p in KEYED), local.backend_id):
        _run(backend_id, state, monkeypatch)

    named = {p.stored: p.label for p in KEYED} | {LOCAL[0]: LOCAL[1]}
    row = _json(state)
    assert {r["provider"]: r["name"] for r in row["by_provider"]} == named
    assert [r["runs"] for r in row["by_provider"]] == [1] * 10
    assert {r["model"] for r in row["by_provider"]} == {_MODEL}
    assert [r["runs"] for r in row["by_model"]] == [10]

    block = _provider_block(_metering(state).stdout)
    assert len(block) == 10
    for label in named.values():
        assert [line for line in block if line.startswith(f"  {label} ")], label
    assert len(_provider_block(_metering(state, "--top", "2").stdout)) == 2
    cut = json.loads(_metering(state, "--top", "2", "--json").stdout)
    assert len(cut["by_provider"]) == 10  # --top never cuts the JSON


def test_ac3_one_model_through_two_providers_keeps_each_its_own_spend(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M2, M6: 11 tokens in and 22 out for each run; models.dev states one price for
    Reflection AI and twice that for OpenCode, and none for the third. The model is one
    that metering has a named price for, so what each run cost is its spend."""
    index = _index({("reflection", _MODEL): 0.4, ("opencode", _MODEL): 0.8})
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    _add_all_ten(local_server)
    for provider in ("reflection", "opencode", "opencode", "openai_compatible"):
        _run(_route(provider).backend_id, state, monkeypatch)
    with _records(state) as conn:
        conn.execute(
            "UPDATE delegation_events SET model_name = ?",
            (resolve_baseline_model(overlay={}, store={}).model,),
        )
    _forget_providers(state)
    _run(_route("gemini").backend_id, state, monkeypatch)

    row = _json(state)
    entries = {r["provider"]: r for r in row["by_provider"]}
    assert {p: r["runs"] for p, r in entries.items()} == {
        "reflection": 1,
        "opencode": 2,
        "openai_compatible": 1,
        "gemini": 1,
    }
    assert Decimal(entries["reflection"]["spend_usd"]) == Decimal("0.0000132")
    assert Decimal(entries["opencode"]["spend_usd"]) == Decimal("0.0000528")
    assert entries["openai_compatible"]["spend_usd"] is None, "unknown, never zero"
    assert entries["openai_compatible"]["savings_usd"] is None

    for one, total in (
        ("runs", "runs_total"),
        ("runs_measured", "runs_measured"),
        ("tokens_in", "tokens_in"),
        ("tokens_out", "tokens_out"),
    ):
        assert sum(r[one] for r in entries.values()) == row[total], one
    for money in ("spend_usd", "savings_usd"):
        parts = [Decimal(r[money]) for r in entries.values() if r[money] is not None]
        assert sum(parts) == Decimal(row[money]), money


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (None, "not recorded"),
        ("", "not recorded"),
        ("not routed", "no provider called"),
        ("connection-lab-box-1", "connection-lab-box-1"),
        # A backend may be called anything, also what a provider is called.
        ("openai", "openai"),
        ("local", "local"),
    ],
)
def test_ac3_a_run_with_no_known_provider_is_not_given_one(
    stored: str | None,
    shown: str,
    lists: _Lists,
    local_server: str,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M4: the backend id in the run's record is the only thing that differs."""
    _add_all_ten(local_server)
    _run(_route("openai").backend_id, state, monkeypatch)
    with _records(state) as conn:
        conn.execute("UPDATE delegation_events SET backend_id = ?", (stored,))
    _forget_providers(state)
    _run(_route("gemini").backend_id, state, monkeypatch)

    (entry,) = [r for r in _json(state)["by_provider"] if r["provider"] != "gemini"]
    assert (entry["provider"], entry["name"], entry["runs"]) == (None, shown, 1)
    block = _provider_block(_metering(state).stdout)
    assert [line for line in block if line.startswith(f"  {shown} ")]


def test_ac3_runs_recorded_before_are_named_once_by_the_next_delegation(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M5, M9: the rows of the version before are read, and say what is missing."""
    _add_all_ten(local_server)
    _run(_route("openai").backend_id, state, monkeypatch)
    _forget_providers(state)

    before = _metering(state)
    assert "By provider" not in before.stdout.splitlines()
    assert "next onex delegate" in before.output
    asked = _metering(state, "--json")
    assert not json.loads(asked.stdout).get("by_provider")
    assert "next onex delegate" in asked.stderr

    folded: list[Any] = []
    publish = sqlite_metering_summary.InProcessMeteringRefreshPublisher.publish

    def recorded(
        self: Any, topic: str, request: ModelMeteringSummaryFoldRequest
    ) -> None:
        folded.append(request.days)
        publish(self, topic, request)

    monkeypatch.setattr(
        sqlite_metering_summary.InProcessMeteringRefreshPublisher, "publish", recorded
    )
    _run(_route("gemini").backend_id, state, monkeypatch)
    after = _json(state)
    named = Counter({r["provider"]: r["runs"] for r in after["by_provider"]})
    assert named == {"openai": 1, "gemini": 1}
    assert after["runs_total"] == 2
    assert "next onex delegate" not in _metering(state).output

    _run(_route("gemini").backend_id, state, monkeypatch)
    assert folded[0] is None, "the first run after the change names every recorded day"
    assert len(folded) == 2
    assert folded[1] is not None, "every row was rebuilt again"


@pytest.mark.parametrize("list_price", [0.4, 0.0])
def test_ac3_naming_the_provider_changes_no_figure(
    list_price: float,
    lists: _Lists,
    local_server: str,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M9, M11: every run reads the same as from a store that has no backend id, which
    is what the version before this change read, and no price list is asked."""
    index = _index({("reflection", _MODEL): list_price})
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    _add_all_ten(local_server)
    for provider in ("reflection", "opencode"):
        _run(_route(provider).backend_id, state, monkeypatch)
    with _records(state) as conn:
        conn.execute("UPDATE delegation_events SET cost_usd = 0.5")
    asked: list[object] = []
    price = byok_provider_backends.byok_model_price_with_source

    def counted(*args: Any, **more: Any) -> Any:
        asked.append(args)
        return price(*args, **more)

    monkeypatch.setattr(byok_provider_backends, "byok_model_price_with_source", counted)
    named = read_metering_records(db_path=state / "records.sqlite")
    assert {r.called_provider.provider for r in named if r.called_provider} == {
        "reflection",
        "opencode",
    }

    with _records(state) as conn:
        conn.execute("ALTER TABLE delegation_events DROP COLUMN backend_id")
    unnamed = read_metering_records(db_path=state / "records.sqlite")
    assert len(unnamed) == 2
    assert [r.model_copy(update={"called_provider": None}) for r in named] == [*unnamed]
    assert asked == [], "a price list was asked while the store was read"


def test_ac3_a_store_without_the_backend_column_is_still_read(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M7."""
    _add_all_ten(local_server)
    _run(_route("openai").backend_id, state, monkeypatch)
    with _records(state) as conn:
        conn.execute("ALTER TABLE delegation_events DROP COLUMN backend_id")

    (record,) = read_metering_records(db_path=state / "records.sqlite")
    assert (record.model, record.tokens_in, record.tokens_out) == (_MODEL, 11, 22)
    assert _json(state)["runs_total"] == 1


def test_ac3_json_prints_a_row_that_a_later_version_stored(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M10: --json prints the stored row as it is, also one with a key this version
    does not know, and still names the providers."""
    _add_all_ten(local_server)
    _run(_route("openai").backend_id, state, monkeypatch)
    with _records(state) as conn:
        conn.execute(
            "UPDATE metering_summary SET summary_json = "
            "json_set(summary_json, '$.of_a_later_version', 7)"
        )
    stored = _json(state)
    assert stored["of_a_later_version"] == 7
    assert [entry["name"] for entry in stored["by_provider"]] == ["OpenAI"]

    later = [{"provider": "openai"}, {"provider": 7, "backend_id": None, "new": 1}]
    with _records(state) as conn:
        conn.execute(
            "UPDATE metering_summary SET summary_json = "
            "json_set(summary_json, '$.by_provider', json(?))",
            (json.dumps(later),),
        )
    printed = _json(state)["by_provider"]
    assert [{k: v for k, v in e.items() if k != "name"} for e in printed] == later
    assert printed[0]["name"] == "OpenAI"


#: What the version before this change makes of the row below, byte for byte.
_SHARED_RECORD = (
    '{"correlation_id":"r1","occurred_at":"2026-12-01T10:00:00Z","model":"m1",'
    '"backend":"byok-reflection","task_type":"research","tokens_in":11,'
    '"tokens_out":22,"spend_usd":null,"recorded_savings_usd":"0",'
    '"returned_to_caller":false,"failure_cause":null,"usage_measured":true}'
)
_SHARED_SUMMARY = (
    '{"baseline":{"as_of":"2026-01-01","model":"b","price_in_per_1k":"0.005",'
    '"price_out_per_1k":"0.025","pricing_manifest_version":"1",'
    '"source":"pricing_manifest"},"baseline_state":"resolved","by_model":'
    '[{"backends":["byok-reflection"],"model":"m1","runs":1,"runs_measured":0,'
    '"savings_usd":null,"spend_usd":null,"tokens_in":11,"tokens_out":22}],'
    '"counterfactual_usd":null,"reconciliation":'
    '{"recorded_savings_baseline_available":false,"recorded_savings_runs":1,'
    '"recorded_savings_usd":"0"},"run_duration":{"column":"execution_ms",'
    '"definition":"Milliseconds the handler spent on the run, from pickup to its '
    'terminal event. Absent means not measured.","label":"Duration"},"runs_failed":0,'
    '"runs_measured":0,"runs_total":1,"runs_unknown_spend":1,"runs_unknown_tokens":0,'
    '"savings_usd":null,"spend_usd":null,"tokens_in":11,"tokens_out":22,'
    '"window":{"end":"2026-12-02T00:00:00Z","label":"all","start":null}}'
)


def test_ac3_a_row_of_the_shared_store_stays_the_same_byte_for_byte() -> None:
    """M8: the shared read does not take the column, so nothing new is stored or sent."""
    columns = (*METERING_COLUMNS, *METERING_SHARED_STORE_COLUMNS)
    assert "backend_id" not in columns
    values = {
        "correlation_id": "r1",
        "created_at": datetime(2026, 12, 1, 10, tzinfo=UTC),
        "delegated_to": "byok-reflection",
        "model_name": "m1",
        "task_type": "research",
        "tokens_input": 11,
        "tokens_output": 22,
        "cost_usd": Decimal("0.0000132"),
        "cost_savings_usd": Decimal("0"),
        "cost_tier_name": "byok",
        "cost_measurement_source": "models.dev",
        "cost_tier_type": "metered",
    }
    record = metering_record_from_row({c: values.get(c) for c in columns})
    assert record is not None
    baseline = ModelCounterfactualBaseline(
        model="b",
        price_in_per_1k=Decimal("0.005"),
        price_out_per_1k=Decimal("0.025"),
        as_of="2026-01-01",
        pricing_manifest_version="1",
        source="pricing_manifest",
    )
    request = ModelMeteringSummaryFoldRequest(
        tenant_id="t",
        records=(record,),
        baseline=baseline,
        baseline_model="b",
        as_of=datetime(2026, 12, 2, tzinfo=UTC),
        days=None,
    )

    assert record.model_dump_json() == _SHARED_RECORD
    assert _SHARED_RECORD in request.model_dump_json()
    rows = HandlerProjectionMeteringSummary().handle(request).rows
    assert rows[0].summary_json == _SHARED_SUMMARY
    # The shared refresh adds new runs to a stored summary instead of folding all again.
    stored = ModelMeteringSummary.model_validate_json(_SHARED_SUMMARY)
    both = merge_summaries(stored, stored, window=stored.window)
    assert both.runs_total == 2
    assert "by_provider" not in both.model_dump(mode="json")
