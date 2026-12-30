# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26622 AC2/AC3: a run sent through the gateway shows on the local dashboard's Runs page.

``onex cloud delegate`` and ``onex cloud receipt`` end with a receipt the gateway has
verified against the submission. Each now also writes that run into the local store
``onex dashboard`` reads, through the same projection writer ``onex delegate`` uses, so
the Runs page lists it with the receipt's run id, model and tokens. Decisions
(the ticket owner, 2026-12-14): the row carries this install's tenant, its cost is unknown
(never $0) while the receipt carries no price, and both commands write it.

Failure modes each test catches: a cloud run never reaching Runs; the row carrying the
cloud tenant so the local page hides it; an unknown cost shown as $0; a second fetch
adding a second row; ``receipt`` not adding a run the local store missed; a local store
that cannot be written failing a run that succeeded.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.local_deployment.tenant_identity import (
    resolve_local_deployment_tenant_id,
)
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers.handler_local_dashboard_serve import (
    create_dashboard_app,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.unit.cli.test_cli_cloud import (
    _WORKFLOW_ID,
    _factory,
    _logged_in,
    _receipt,
)

pytestmark = pytest.mark.unit

_RUNS = "onex.snapshot.projection.delegation.decisions.v1"
_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
)
_TOPICS = {
    cfg.topic: cfg
    for cfg in load_projection_exposures_from_contract(
        yaml.safe_load(_CONTRACT.read_text(encoding="utf-8")),
        "node_projection_delegation",
        _CONTRACT,
    )
}


@pytest.fixture(autouse=True)
def _runs_as_onex_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    """OMN-27629: plain onex is prod; these runs use the dev gateway, so they run as
    ``onex --dev`` (the same rule test_cli_cloud.py's own fixture applies)."""
    monkeypatch.setenv("ONEX_ENV", "dev")


def _usage(
    *,
    prompt: int | None = 60,
    completion: int | None = 39,
    cost: float | None = 0.0123,
    **receipt_fields: Any,
) -> Any:
    """A receipt as the gateway serves it since OMN-27553: the split and the cost."""
    return _receipt(**receipt_fields).model_copy(
        update={
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cost_usd": cost,
        }
    )


def _local_tenant() -> str:
    return str(resolve_local_deployment_tenant_id(None))


def _runs(store: Path) -> list[dict[str, Any]]:
    source = SqliteTableRowSource(store)
    tenant = _local_tenant()
    client = TestClient(
        create_dashboard_app(
            handler=HandlerProjectionRead(topic_map=_TOPICS, row_source=source),
            tenant=tenant,
            topic_map=_TOPICS,
            row_source=source,
        )
    )
    response = client.get(f"/projection/{_RUNS}?tenant={quote(tenant)}")
    assert response.status_code == 200, response.json()
    rows: list[dict[str, Any]] = response.json()["rows"]
    return rows


def _obj(factory: Any, store: Path) -> dict[str, Any]:
    return {
        "transport_factory": factory,
        "local_evidence_db": SqliteDatabaseAdapter(store),
    }


def _delegate(tmp_path: Path, factory: Any, store: Path, *extra: str) -> Any:
    return CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize what a delegation receipt proves.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(_logged_in(tmp_path)),
            "--poll-interval",
            "0.5",
            *extra,
        ],
        obj=_obj(factory, store),
    )


def _fetch_receipt(tmp_path: Path, factory: Any, store: Path) -> Any:
    home = tmp_path / "onex-home"
    if not home.exists():
        home = _logged_in(tmp_path)
    return CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            _WORKFLOW_ID,
            "--output-dir",
            str(tmp_path / "receipts"),
            "--onex-home",
            str(home),
        ],
        obj=_obj(factory, store),
    )


def _run_id(made: list[Any]) -> str:
    return str(made[-1]._correlation_id)


def test_a_cloud_run_shows_on_the_local_runs_page_with_the_receipts_fields(
    tmp_path: Path,
) -> None:
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage(terminal_model_used="gateway-model-a"))
    result = _delegate(tmp_path, factory, store)
    assert result.exit_code == 0, result.output
    shown = [r for r in _runs(store) if r.get("correlation_id") == _run_id(made)]
    assert len(shown) == 1, _runs(store)
    assert shown[0]["model_name"] == "gateway-model-a"
    assert shown[0]["tokens_input"] == 60
    assert shown[0]["tokens_output"] == 39
    assert shown[0]["cost_usd"] == pytest.approx(0.0123)


def test_a_cloud_run_sent_as_the_onex_tui_sends_it_shows_on_the_runs_page(
    tmp_path: Path,
) -> None:
    """J1, J2 (2026-12-17 local test): the onex TUI sends a cloud task as
    ``onex cloud delegate ... --json`` (cli_cloud_mode.py), and that path returned
    before the run was recorded, so no TUI cloud run reached the Runs page. The run
    is recorded, and stdout stays the one JSON object the TUI parses."""
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage(terminal_model_used="gateway-model-tui"))
    result = _delegate(tmp_path, factory, store, "--json")
    assert result.exit_code == 0, result.output
    shown = [r for r in _runs(store) if r.get("correlation_id") == _run_id(made)]
    assert len(shown) == 1, _runs(store)
    assert shown[0]["model_name"] == "gateway-model-tui"
    said = json.loads(result.stdout)
    assert said["status"] == "completed", said
    assert said["model"] == "gateway-model-tui", said


def test_the_row_carries_this_installs_tenant_not_the_cloud_tenant(
    tmp_path: Path,
) -> None:
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage())
    assert _delegate(tmp_path, factory, store).exit_code == 0
    with SqliteDatabaseAdapter(store)._connect() as conn:
        tenants = [
            row[0]
            for row in conn.execute(
                "SELECT tenant_id FROM delegation_events WHERE correlation_id = ?",
                (_run_id(made),),
            )
        ]
    assert tenants == [_local_tenant()]


def test_a_cloud_runs_cost_is_unknown_never_zero(tmp_path: Path) -> None:
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage(cost=None))
    assert _delegate(tmp_path, factory, store).exit_code == 0
    shown = [r for r in _runs(store) if r.get("correlation_id") == _run_id(made)]
    assert len(shown) == 1
    assert shown[0]["cost_usd"] is None, shown[0]


def _row_count(store: Path) -> int:
    with SqliteDatabaseAdapter(store)._connect() as conn:
        return int(conn.execute("SELECT count(*) FROM delegation_events").fetchone()[0])


def test_fetching_the_receipt_again_adds_no_second_row(tmp_path: Path) -> None:
    # The second fetch returns the SAME run (its id pinned to the first one's), so a
    # duplicate row for it would be visible. A factory that mints a new id per call
    # could never show one.
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage())
    assert _delegate(tmp_path, factory, store).exit_code == 0
    run = uuid.UUID(_run_id(made))
    assert _row_count(store) == 1
    same_run, _ = _factory(receipt=_usage(), receipt_correlation_id=run)
    again = _fetch_receipt(tmp_path, same_run, store)
    assert again.exit_code == 0, again.output
    assert _row_count(store) == 1
    rows = [r for r in _runs(store) if r.get("correlation_id") == str(run)]
    assert len(rows) == 1
    # ``receipt`` knows no task type; it must not overwrite the one ``delegate`` set.
    assert rows[0]["task_type"] == "summarization", rows[0]


def test_a_measured_zero_cost_stays_zero_not_unknown(tmp_path: Path) -> None:
    # A gateway that priced the run at exactly 0.0 measured it; only a missing
    # cost reads Not measured. The two must not be the same row.
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage(cost=0.0))
    assert _delegate(tmp_path, factory, store).exit_code == 0
    shown = [r for r in _runs(store) if r.get("correlation_id") == _run_id(made)]
    assert len(shown) == 1
    assert shown[0]["cost_usd"] == 0.0, shown[0]
    assert shown[0]["cost_usd"] is not None


def test_a_split_that_does_not_add_up_to_the_total_is_not_written(
    tmp_path: Path,
) -> None:
    # _usage's receipt has total 99; 1 + 39 does not add up to it.
    store = tmp_path / "local.sqlite"
    factory, _made = _factory(receipt=_usage(prompt=1, completion=39))
    result = _delegate(tmp_path, factory, store)
    assert result.exit_code == 0, result.output
    if store.exists():
        assert _row_count(store) == 0
    assert "does not add up" in result.stderr


def test_a_run_already_in_the_store_returns_silently_even_with_no_projection_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The projection handler loads its contract when it is built. A run that is already
    # stored needs no handler, so a missing contract must not turn a repeat fetch into
    # a "not added" note: the earlier code returned before touching the handler.
    from omnimarket.nodes.node_projection_delegation.handlers import (
        handler_projection_delegation as handler_module,
    )

    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage())
    assert _delegate(tmp_path, factory, store).exit_code == 0
    run = uuid.UUID(_run_id(made))
    monkeypatch.setattr(
        handler_module, "_CONTRACT_PATH", tmp_path / "no-such-contract.yaml"
    )
    same_run, _ = _factory(receipt=_usage(), receipt_correlation_id=run)
    again = _fetch_receipt(tmp_path, same_run, store)
    assert again.exit_code == 0, again.output
    assert "not added to the local dashboard" not in again.stderr, again.stderr
    assert _row_count(store) == 1


def test_onex_cloud_receipt_adds_a_run_the_local_store_missed(tmp_path: Path) -> None:
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage())
    result = _fetch_receipt(tmp_path, factory, store)
    assert result.exit_code == 0, result.output
    assert [r for r in _runs(store) if r.get("correlation_id") == _run_id(made)]


def test_a_local_store_that_cannot_be_written_does_not_fail_the_run(
    tmp_path: Path,
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory")
    store = blocked / "local.sqlite"
    factory, _made = _factory(receipt=_usage())
    result = _delegate(tmp_path, factory, store)
    assert result.exit_code == 0, result.output
    assert (tmp_path / "runs" / _WORKFLOW_ID / "receipt.json").exists()
    assert "local dashboard" in result.stderr


def test_a_receipt_without_the_token_split_is_not_written_and_says_why(
    tmp_path: Path,
) -> None:
    # An older gateway sends only the total. Writing it as tokens in with 0 out
    # would show a figure nobody measured, so the run is left off and the cause named.
    store = tmp_path / "local.sqlite"
    factory, made = _factory(receipt=_usage(prompt=None, completion=None, cost=None))
    result = _delegate(tmp_path, factory, store)
    assert result.exit_code == 0, result.output
    if store.exists():
        with SqliteDatabaseAdapter(store)._connect() as conn:
            rows = conn.execute(
                "SELECT 1 FROM delegation_events WHERE correlation_id = ?",
                (_run_id(made),),
            ).fetchall()
        assert rows == []
    assert "no prompt/completion token split" in result.stderr


def test_the_old_failure_attribution_name_still_imports_from_cli_cloud() -> None:
    """The helper moved to node_onex_setup_effect/handlers/cloud_receipt.py; its old name stays.

    ``cli_cloud._failure_attribution_lines`` existed before that move, and anything
    importing it must keep working.
    """
    from omnimarket.cli.cli_cloud import _failure_attribution_lines

    lines = _failure_attribution_lines(
        _receipt(terminal_failure_code="no_key", terminal_failure_class="refused")
    )
    assert lines == ("    code: no_key", "   class: refused")
