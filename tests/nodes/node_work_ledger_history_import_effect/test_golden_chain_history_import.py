# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The history import runs as a node: it plans from the files, and writes the store only to a database it is allowed to (OMN-19609, plan L3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import omnimarket.nodes.node_work_ledger_history_import_effect as node_package
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    plan_history_import,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.handlers.handler_history_import import (
    HandlerHistoryImport,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.models.model_history_import import (
    ModelHistoryImportRequest,
    ModelHistoryImportResult,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.protocols.protocol_history_importer import (
    InMemoryHistoryImporter,
)
from tests.runtime_local_compat import RuntimeLocal
from tests.unit.nodes.node_projection_work_ledger.ledger_history_fixture import (
    two_day_ledger,
)

pytestmark = pytest.mark.unit
NODE_DIR = Path(node_package.__file__).parent

LOOPBACK = "postgresql://u:p@localhost:5432/x"
SHARED = "postgresql://u:p@db.example.invalid:5432/x"
TERMINAL_TOPIC = "onex.evt.omnimarket.work-ledger-history-import-completed.v1"


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    return two_day_ledger(tmp_path).write()


def _expected(ledger: Path) -> int:
    """The rows the planner itself plans for the files: the count the node must report, and more than zero."""
    plan = plan_history_import(read_ledger_history(ledger, ledger.parent / "archive"))
    assert len(plan.rows) > 0
    return len(plan.rows)


def _request(ledger: Path, **extra: object) -> ModelHistoryImportRequest:
    return ModelHistoryImportRequest.model_validate(
        {"ledger_path": str(ledger), **extra}
    )


def test_plan_only_touches_no_database(ledger: Path) -> None:
    importer = InMemoryHistoryImporter()
    result = HandlerHistoryImport(importer=importer, environ={}).handle(
        _request(ledger)
    )
    assert (result.state, result.exit_code, result.planned_rows) == (
        "PLANNED",
        0,
        _expected(ledger),
    )
    assert importer.calls == []
    assert (
        result.log_line == f"history import: PLANNED planned_rows={_expected(ledger)}"
    )


def test_the_contract_names_the_completed_topic() -> None:
    contract = (NODE_DIR / "contract.yaml").read_text()
    assert f"terminal_event: {TERMINAL_TOPIC}" in contract


def test_apply_refuses_without_dsn_env(ledger: Path) -> None:
    importer = InMemoryHistoryImporter()
    result = HandlerHistoryImport(importer=importer, environ={}).handle(
        _request(ledger, apply=True, dsn_env="WL_DSN")
    )
    assert (result.state, result.exit_code) == ("REFUSED", 2)
    assert importer.calls == []


def test_apply_refuses_a_shared_database_without_its_target_host(
    ledger: Path,
) -> None:
    importer = InMemoryHistoryImporter()
    handler = HandlerHistoryImport(importer=importer, environ={"WL_DSN": SHARED})
    for host in ("", "other.example.invalid"):
        result = handler.handle(
            _request(ledger, apply=True, dsn_env="WL_DSN", target_host=host)
        )
        assert (result.state, result.exit_code) == ("REFUSED", 2)
    assert importer.calls == []


def test_apply_writes_a_shared_database_named_exactly(ledger: Path) -> None:
    importer = InMemoryHistoryImporter(inserted_rows=3)
    result = HandlerHistoryImport(importer=importer, environ={"WL_DSN": SHARED}).handle(
        _request(
            ledger,
            apply=True,
            dsn_env="WL_DSN",
            target_host="DB.example.invalid",
        )
    )
    assert (result.state, result.inserted_rows, result.parity_exact) == (
        "APPLIED",
        3,
        True,
    )
    assert len(importer.calls) == 1
    assert (result.database_rows, result.database_sha256) == (3, "in-memory-3")


def test_apply_writes_a_loopback_database(ledger: Path) -> None:
    importer = InMemoryHistoryImporter(inserted_rows=3)
    result = HandlerHistoryImport(
        importer=importer, environ={"WL_DSN": LOOPBACK}
    ).handle(_request(ledger, apply=True, dsn_env="WL_DSN"))
    assert (result.state, result.exit_code, result.planned_rows) == (
        "APPLIED",
        0,
        _expected(ledger),
    )
    assert importer.calls[0][0] == LOOPBACK


def test_parity_mismatch_fails(ledger: Path) -> None:
    importer = InMemoryHistoryImporter(parity_exact=False)
    result = HandlerHistoryImport(
        importer=importer, environ={"WL_DSN": LOOPBACK}
    ).handle(_request(ledger, apply=True, dsn_env="WL_DSN"))
    assert (result.state, result.exit_code, result.parity_exact) == (
        "FAILED",
        2,
        False,
    )


def test_a_database_error_fails_and_names_it(ledger: Path) -> None:
    importer = InMemoryHistoryImporter(raises=RuntimeError("connection refused"))
    result = HandlerHistoryImport(
        importer=importer, environ={"WL_DSN": LOOPBACK}
    ).handle(_request(ledger, apply=True, dsn_env="WL_DSN"))
    assert result.state == "FAILED"
    assert "connection refused" in result.error_message


def test_a_missing_ledger_fails(tmp_path: Path) -> None:
    result = HandlerHistoryImport(
        importer=InMemoryHistoryImporter(), environ={}
    ).handle(_request(tmp_path / "absent.md"))
    assert (result.state, result.exit_code) == ("FAILED", 2)


# --- a request that carries its rows (OMN-24239) -----------------------------------------------------------------


def test_a_carried_plan_applies_with_no_file(ledger: Path, tmp_path: Path) -> None:
    out = tmp_path / "requests"
    split = HandlerHistoryImport(importer=InMemoryHistoryImporter(), environ={}).handle(
        _request(
            ledger,
            apply=True,
            dsn_env="WL_DSN",
            split_into=str(out),
            rows_per_request=2,
        )
    )
    assert (split.state, split.planned_rows) == ("SPLIT", _expected(ledger))
    files = sorted(out.glob("request-*.json"))
    carried = [
        ModelHistoryImportRequest.model_validate_json(f.read_text()) for f in files
    ]
    assert len(files) == split.requests_written
    assert sum(len(c.plan.rows) for c in carried if c.plan) == _expected(ledger)
    ledger.unlink()
    importer = InMemoryHistoryImporter(inserted_rows=2)
    handler = HandlerHistoryImport(importer=importer, environ={"WL_DSN": LOOPBACK})
    result = handler.handle(carried[0])
    assert (result.state, result.planned_rows) == ("APPLIED", 2)
    assert len(result.file_sha256) == 64
    assert importer.calls[0][1] == carried[0].plan


def test_a_request_names_exactly_one_source_of_rows(ledger: Path) -> None:
    plan = plan_history_import(read_ledger_history(ledger, ledger.parent / "archive"))
    for payload in (
        {},
        {"ledger_path": str(ledger), "plan": plan},
        {"plan": plan, "days": 1},
    ):
        with pytest.raises(ValueError, match=r"exactly one|already sliced"):
            ModelHistoryImportRequest.model_validate(payload)


# --- golden chain over the in-memory bus ------------------------------------------------------------------------


async def _run(tmp_path: Path, payload: dict[str, Any]) -> RuntimeLocal:
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=30,
    )
    await runtime.run_async()
    return runtime


@pytest.mark.asyncio
async def test_golden_chain_plans_the_import_over_the_bus(ledger: Path) -> None:
    runtime = await _run(ledger.parent, {"ledger_path": str(ledger)})
    result = runtime.handler_result
    assert isinstance(result, ModelHistoryImportResult)
    assert (result.state, result.exit_code) == ("PLANNED", 0)
    assert result.planned_rows == _expected(ledger)
    record = json.loads((ledger.parent / "state" / "workflow_result.json").read_text())
    assert record["terminal_payload"]["status"] == "success"


@pytest.mark.asyncio
async def test_golden_chain_refuses_an_apply_with_no_database_over_the_bus(
    ledger: Path,
) -> None:
    runtime = await _run(
        ledger.parent,
        {"ledger_path": str(ledger), "apply": True, "dsn_env": "NO_SUCH_DSN_VARIABLE"},
    )
    result = runtime.handler_result
    assert isinstance(result, ModelHistoryImportResult)
    assert (result.state, result.exit_code) == ("REFUSED", 2)
