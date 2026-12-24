# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21128: computed admission, decided event and registry rows in one process."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.exemplar_admission import (
    ModelExemplarAdmissionDecided,
    ModelExemplarAdmissionResult,
)
from omnimarket.nodes.node_exemplar_admission_compute.handlers.handler_exemplar_admission import (
    HandlerExemplarAdmission,
)
from omnimarket.nodes.node_exemplar_admission_compute.models.model_exemplar_admission import (
    ModelExemplarAdmissionRequest,
)
from omnimarket.nodes.node_exemplar_admission_orchestrator.handlers.handler_exemplar_admission_orchestrator import (
    HandlerExemplarAdmissionOrchestrator,
)
from omnimarket.nodes.node_projection_exemplar_registry.handlers.handler_exemplar_registry_writer import (
    HandlerExemplarRegistryWriter,
)
from omnimarket.projection.runner import BaseProjectionRunner
from tests.nodes.node_exemplar_admission_compute.test_golden_chain_exemplar_admission_compute import (
    GOOD_SOURCE,
    MODELS,
    MODULE,
    candidate,
    request,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"
_WRITER_NODE = _NODES / "node_projection_exemplar_registry"
_ORCHESTRATOR_NODE = _NODES / "node_exemplar_admission_orchestrator"
_COMPUTED = "onex.evt.omnimarket.exemplar-admission-computed.v1"  # onex-topic-allow: asserted against the contract
_DECIDED = "onex.evt.omnimarket.exemplar-admission-decided.v1"  # onex-topic-allow: asserted against the contract
_APPLIED = "onex.evt.omnimarket.projection-exemplar-registry-applied.v1"  # onex-topic-allow: asserted against the contract
_T0 = datetime(2026, 12, 1, tzinfo=UTC)


class _Store:
    """Loop-bound adapter double that keeps the table's key and ordering guard."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    async def connect(self) -> None:
        assert self.loop is None
        self.loop = asyncio.get_running_loop()

    async def close(self) -> None:
        self.loop = None

    async def execute(self, query: str, *params: Any) -> list[dict[str, Any]]:
        assert self.loop is asyncio.get_running_loop()
        assert "omninode_internal.exemplar_registry" in query
        if query.lstrip().startswith("SELECT"):
            return [dict(r) for k, r in self.rows.items() if k[0] == params[0]]
        assert "ON CONFLICT (repository, node_id)" in query
        assert "observed_at < EXCLUDED.observed_at" in query
        columns = query.split("(", 1)[1].split(")", 1)[0].replace("\n", "").split(",")
        row = dict(zip([c.strip() for c in columns], params, strict=True))
        json.loads(row["reason_codes"])
        if row["receipt"] is not None:
            row["receipt"] = json.loads(row["receipt"])
        key = (row["repository"], row["node_id"])
        if key in self.rows and self.rows[key]["observed_at"] >= row["observed_at"]:
            return []
        self.rows[key] = row
        return [{"node_id": row["node_id"]}]


def _writer() -> tuple[HandlerExemplarRegistryWriter, _Store]:
    writer = HandlerExemplarRegistryWriter()
    store = _Store()
    writer.__dict__["_db"] = store
    return writer, store


def _computed(
    observed_at: datetime = _T0, *, broken: tuple[str, ...] = (), **overrides: Any
) -> ModelExemplarAdmissionResult:
    candidates = [
        candidate(node_id=node_id, contract_path=f"nodes/{node_id}/contract.yaml")
        for node_id in ("node_alpha", "node_beta")
    ]
    for item in candidates:
        # The check runs ran on the commit being admitted, else both are refused.
        for run in item["test_receipt"]["check_runs"]:
            run["head_sha"] = overrides.get("commit", "a" * 40)
        if item["node_id"] in broken:
            item["sources"] = {
                **item["sources"],
                MODULE: "import pickle\n" + GOOD_SOURCE,
            }
    return HandlerExemplarAdmission().handle(
        ModelExemplarAdmissionRequest.model_validate(
            request(candidates=candidates, observed_at=observed_at, **overrides)
        )
    )


def _decided(computed: ModelExemplarAdmissionResult) -> ModelExemplarAdmissionDecided:
    return HandlerExemplarAdmissionOrchestrator().handle(computed)


def _deliver(
    writer: HandlerExemplarRegistryWriter, event: ModelExemplarAdmissionDecided
) -> dict[str, Any]:
    payload = json.loads(event.model_dump_json())
    return writer.handle(payload | {"_topic": _DECIDED, "_partition": 0, "_offset": 1})


def test_the_chain_writes_one_row_per_admitted_node() -> None:
    writer, store = _writer()
    event = _decided(_computed())
    result = _deliver(writer, event)
    assert result["rows_upserted"] == 2 == result["rows_handled"] == len(store.rows)
    for (repository, node_id), row in store.rows.items():
        assert repository == "omnimarket"
        assert row["commit_sha"] == "a" * 40
        assert row["node_archetype"] == "compute"
        assert row["contract_path"] == f"nodes/{node_id}/contract.yaml"
        assert len(row["content_sha256"]) == 64
        assert row["state"] == "active"
        assert row["receipt"]["check_run_ids"] == [10, 11]
        assert row["admission_event_id"] == event.admission_event_id
    assert store.loop is None


def test_a_replayed_event_set_keeps_the_counts_and_every_row_names_its_event() -> None:
    events = [
        _decided(_computed()),
        _decided(_computed(_T0 + timedelta(hours=1), commit="c" * 40)),
    ]
    writer, store = _writer()
    first = [_deliver(writer, event) for event in events]
    snapshot = {key: dict(row) for key, row in store.rows.items()}
    again = [_deliver(writer, event) for event in events]
    assert sum(r["rows_upserted"] for r in first) > 0
    assert [r["rows_upserted"] for r in again] == [0, 0]
    assert all(r["rows_handled"] > 0 for r in again)
    assert store.rows == snapshot
    assert {row["admission_event_id"] for row in store.rows.values()} <= {
        event.admission_event_id for event in events
    }
    # Replaying the whole set into an empty table reaches the same rows.
    fresh, rebuilt = _writer()
    assert sum(_deliver(fresh, event)["rows_upserted"] for event in events) > 0
    assert rebuilt.rows == snapshot


def test_an_older_event_never_overwrites_a_newer_row() -> None:
    writer, store = _writer()
    newer = _decided(_computed(_T0, broken=("node_beta",)))
    assert _deliver(writer, newer)["rows_upserted"] == 1
    older = _decided(_computed(_T0 - timedelta(hours=1), commit="d" * 40))
    result = _deliver(writer, older)
    assert result["rows_upserted"] == 0
    assert result["rows_refused_by_ordering_guard"] == result["rows_handled"] > 0
    assert [key[1] for key in store.rows] == ["node_alpha"]
    assert store.rows["omnimarket", "node_alpha"]["commit_sha"] == "a" * 40


def test_a_later_failure_deprecates_the_row_and_drops_its_receipt() -> None:
    writer, store = _writer()
    _deliver(writer, _decided(_computed()))
    later = _decided(
        _computed(_T0 + timedelta(hours=1), broken=("node_beta",), commit="c" * 40)
    )
    assert _deliver(writer, later)["rows_upserted"] == 2
    failed = store.rows["omnimarket", "node_beta"]
    assert failed["state"] == "deprecated"
    assert failed["receipt"] is None
    assert "deny_pickle" in json.loads(failed["reason_codes"])
    assert failed["admission_event_id"] == later.admission_event_id
    kept = store.rows["omnimarket", "node_alpha"]
    assert (kept["state"], kept["commit_sha"]) == ("active", "c" * 40)
    assert kept["receipt"]["commit"] == "c" * 40


def test_a_deprecated_row_keeps_the_commit_and_digest_it_was_admitted_at() -> None:
    writer, store = _writer()
    _deliver(writer, _decided(_computed()))
    original = store.rows["omnimarket", "node_beta"]
    later = _decided(
        _computed(_T0 + timedelta(hours=1), broken=("node_beta",), commit="c" * 40)
    )
    _deliver(writer, later)
    deprecated = store.rows["omnimarket", "node_beta"]
    assert deprecated["commit_sha"] == "a" * 40
    assert deprecated["content_sha256"] == original["content_sha256"]
    assert deprecated["state"] == "deprecated"


def test_an_event_that_owes_no_row_attests_it() -> None:
    writer, _ = _writer()
    event = _decided(_computed(broken=("node_alpha", "node_beta")))
    result = _deliver(writer, event)
    assert result["rows_upserted"] == 0
    assert result["rows_handled"] == 0
    assert result["events_not_applicable"] == 1
    normal = _decided(_computed(_T0 + timedelta(hours=1)))
    assert _deliver(writer, normal)["events_not_applicable"] == 0


def test_an_admitted_entry_without_a_receipt_is_refused_before_any_row() -> None:
    writer, store = _writer()
    payload = json.loads(_decided(_computed()).model_dump_json())
    payload["decisions"][0]["receipt"] = None
    with pytest.raises(ValidationError):
        writer.handle(payload | {"_topic": _DECIDED, "_partition": 0, "_offset": 1})
    assert store.rows == {}


def test_the_decided_event_holds_no_file_text_and_has_a_stable_id() -> None:
    computed = _computed(broken=("node_beta",))
    event = _decided(computed)
    text = event.model_dump_json()
    for fragment in ("class HandlerGood", "import pickle", "BaseModel", MODELS + "\\n"):
        assert fragment not in text
    assert "detail" not in text
    assert _decided(computed).admission_event_id == event.admission_event_id
    assert (
        _decided(_computed(_T0 + timedelta(hours=1))).admission_event_id
        != event.admission_event_id
    )


def test_the_contracts_wire_the_three_steps_and_the_internal_table() -> None:
    orchestrator = yaml.safe_load((_ORCHESTRATOR_NODE / "contract.yaml").read_text())
    assert orchestrator["event_bus"]["subscribe_topics"] == [_COMPUTED]
    assert orchestrator["event_bus"]["publish_topics"] == [_DECIDED]
    writer = yaml.safe_load((_WRITER_NODE / "contract.yaml").read_text())
    assert writer["event_bus"]["subscribe_topics"] == [_DECIDED]
    assert writer["event_bus"]["publish_topics"] == [_APPLIED]
    assert writer["terminal_event"] == _APPLIED
    (table,) = writer["db_io"]["db_tables"]
    assert (table["schema"], table["name"], table["access"], table["database_ref"]) == (
        "omninode_internal",
        "exemplar_registry",
        "read_write",
        "application",
    )
    assert (_WRITER_NODE / "migrations" / table["migration"]).is_file()
    compute = yaml.safe_load(
        (_NODES / "node_exemplar_admission_compute/contract.yaml").read_text()
    )
    assert _COMPUTED not in compute.get("externally_consumed_topics", [])


def test_the_writer_declares_in_process_dispatch() -> None:
    assert issubclass(HandlerExemplarRegistryWriter, BaseProjectionRunner)
    assert HandlerExemplarRegistryWriter.onex_runtime_inprocess_dispatch is True
