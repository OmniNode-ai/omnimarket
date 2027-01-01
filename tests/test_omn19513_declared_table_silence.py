# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19513: every table a node contract declares a write for is graded."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers import (
    handler_projection_freshness_alert as handler_module,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.classify_table_silence import (
    has_consumer,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_declared_tables import (
    load_declared_tables,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    EnumFreshnessState,
    ModelCoverageObservation,
    ModelFreshnessObservation,
    ModelFreshnessTrigger,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelBrokerDemand,
)

pytestmark = pytest.mark.unit
NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"
NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
BOUND = 3600


def _writer_group_name() -> str:
    path = NODES / "node_projection_freshness_alert_effect" / "contract.yaml"
    document = yaml.safe_load(path.read_text())
    return str(document["declared_table_check"]["writer_group_name"])


def _contract(
    root: Path,
    node: str,
    table: str,
    *,
    topics: tuple[str, ...],
    database_ref: str = "application",
    extra: dict[str, Any] | None = None,
) -> None:
    (root / f"node_{node}").mkdir()
    document = {
        "name": node,
        "event_bus": {"subscribe_topics": list(topics)},
        "db_io": {
            "db_tables": [
                {
                    "name": table,
                    "schema": "omninode_internal",
                    "database_ref": database_ref,
                    "access": "write",
                }
            ]
        },
        **(extra or {}),
    }
    (root / f"node_{node}" / "contract.yaml").write_text(yaml.safe_dump(document))


class _Reader:
    """Last write per table; an exception instance is raised as the read."""

    def __init__(self, writes: dict[str, Any]) -> None:
        self.writes = writes
        self.read_tables: list[str] = []

    def read(self, check: Any) -> ModelFreshnessObservation:
        return ModelFreshnessObservation(supply_newest_at=NOW, demand_distinct_active=0)

    def read_coverage(self, check: Any) -> ModelCoverageObservation:
        return ModelCoverageObservation(demand_done_tickets=0, unprojected_tickets=0)

    def read_last_write(self, *, table_name: str, **_: Any) -> datetime | None:
        self.read_tables.append(table_name)
        value = self.writes[table_name]
        if isinstance(value, Exception):
            raise value
        return value


class _Broker:
    def __init__(
        self,
        records: dict[str, int] | None = None,
        groups: tuple[str, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.records, self.groups, self.error = records or {}, groups, error
        self.calls = 0

    def __call__(self, *, topics: frozenset[str], **_: Any) -> ModelBrokerDemand:
        self.calls += 1
        if self.error:
            raise self.error
        return ModelBrokerDemand(
            records_by_topic={t: self.records.get(t, 0) for t in topics},
            live_groups=self.groups,
        )


def _store(document: dict[str, Any] | None) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    if document is not None:
        store._records["projection_declared_table_silence"] = {
            "overlay_id": "projection_declared_table_silence",
            "document": document,
        }
    return store


_SETTINGS = {"max_silence_seconds": BOUND, "read_timeout_seconds": 5}


def _group(node: str) -> str:
    return f"dev.omnimarket.{node}.consume.1.0.0.__t.topic"


def _run(
    monkeypatch: pytest.MonkeyPatch,
    nodes_dir: Path,
    reader: _Reader,
    broker: _Broker,
    settings: dict[str, Any] | None = _SETTINGS,
) -> tuple[Any, list[str]]:
    monkeypatch.setattr(
        handler_module,
        "resolve_api_key_loop_safe",
        lambda *_a, **_k: SecretStr("channel"),
    )
    published: list[str] = []
    store = _store(settings)
    handler = handler_module.HandlerProjectionFreshnessAlert(
        event_publisher=lambda _topic, body: published.append(body.decode()),
        reader=reader,
        clock=NOW.timestamp,
        store_resolver=lambda: store,
        broker_reader=broker,
        nodes_dir=nodes_dir,
    )
    result = handler.handle(ModelFreshnessTrigger(correlation_id=UUID(int=1)))
    return result, published


def test_silent_table_with_records_raises_one_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contract(tmp_path, "alpha", "alpha_rows", topics=("evt.a",))
    last = NOW - timedelta(seconds=BOUND + 1)
    result, published = _run(
        monkeypatch,
        tmp_path,
        _Reader({"alpha_rows": last}),
        _Broker({"evt.a": 3}, (_group("alpha"),)),
    )
    assert [v.state for v in result.table_verdicts] == [EnumFreshnessState.STALE]
    assert len(published) == 1
    for fact in ("omninode_internal.alpha_rows", "`alpha`", last.isoformat()):
        assert fact in published[0]
    assert [d.check_id for d in result.deliveries] == [
        "table:omninode_internal.alpha_rows"
    ]


@pytest.mark.parametrize(
    ("age", "records", "consuming", "expected"),
    [
        (BOUND, 3, True, EnumFreshnessState.FRESH),
        (BOUND + 1, 0, True, EnumFreshnessState.IDLE),
        (BOUND + 1, 0, False, EnumFreshnessState.STALE),
        (None, 0, False, EnumFreshnessState.STALE),
        (1, 3, False, EnumFreshnessState.FRESH),
    ],
)
def test_grading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    age: int | None,
    records: int,
    consuming: bool,
    expected: EnumFreshnessState,
) -> None:
    _contract(tmp_path, "alpha", "alpha_rows", topics=("evt.a",))
    last = None if age is None else NOW - timedelta(seconds=age)
    result, published = _run(
        monkeypatch,
        tmp_path,
        _Reader({"alpha_rows": last}),
        _Broker({"evt.a": records}, (_group("alpha"),) if consuming else ()),
    )
    assert result.table_verdicts[0].state is expected
    assert len(published) == (expected is EnumFreshnessState.STALE)


@pytest.mark.parametrize("owed", [("evt.a",), ("evt.b",)])
def test_contract_names_the_event_that_owes_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owed: tuple[str, ...]
) -> None:
    _contract(
        tmp_path,
        "alpha",
        "alpha_rows",
        topics=("evt.a", "evt.b"),
        extra={"table_silence": {"alpha_rows": {"owed_by": list(owed)}}},
    )
    result, _ = _run(
        monkeypatch,
        tmp_path,
        _Reader({"alpha_rows": None}),
        _Broker({"evt.a": 2}, (_group("alpha"),)),
    )
    assert result.table_verdicts[0].state is (
        EnumFreshnessState.STALE if owed == ("evt.a",) else EnumFreshnessState.IDLE
    )


@pytest.mark.parametrize("settings", [None, {"max_silence_seconds": BOUND}])
def test_no_stored_limits_is_unknown_and_reads_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, Any] | None,
) -> None:
    _contract(tmp_path, "alpha", "alpha_rows", topics=("evt.a",))
    reader, broker = _Reader({}), _Broker()
    result, published = _run(monkeypatch, tmp_path, reader, broker, settings)
    assert result.table_verdicts[0].state is EnumFreshnessState.UNKNOWN
    assert (published, reader.read_tables, broker.calls) == ([], [], 0)


def test_unreadable_broker_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contract(tmp_path, "alpha", "alpha_rows", topics=("evt.a",))
    result, published = _run(
        monkeypatch,
        tmp_path,
        _Reader({"alpha_rows": NOW}),
        _Broker(error=TimeoutError()),
    )
    assert result.table_verdicts[0].state is EnumFreshnessState.UNKNOWN
    assert published == []


def test_one_unreadable_table_leaves_the_others_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contract(tmp_path, "alpha", "alpha_rows", topics=("evt.a",))
    _contract(tmp_path, "beta", "beta_rows", topics=("evt.b",))
    _contract(tmp_path, "gamma", "gamma_rows", topics=("evt.c",), database_ref="other")
    reader = _Reader({"alpha_rows": RuntimeError("denied"), "beta_rows": NOW})
    result, published = _run(monkeypatch, tmp_path, reader, _Broker())
    states = {v.relation.split(".")[1]: v.state for v in result.table_verdicts}
    assert states == {
        "alpha_rows": EnumFreshnessState.UNKNOWN,
        "beta_rows": EnumFreshnessState.FRESH,
        "gamma_rows": EnumFreshnessState.UNKNOWN,
    }
    assert "gamma_rows" not in reader.read_tables
    assert published == []


def _writers_owing_nothing(catalogue: tuple[Any, ...]) -> list[str]:
    """Writers with no owing topic whose contract does not declare on-request."""
    return [
        w.node
        for t in catalogue
        for w in t.writers
        if not (w.owing_topics or w.on_request)
    ]


def test_catalogue_holds_every_declared_write_of_the_shipped_contracts() -> None:
    declared: set[tuple[str, str, str]] = set()
    for path in NODES.glob("*/contract.yaml"):
        io = (yaml.safe_load(path.read_text()) or {}).get("db_io") or {}
        declared |= {
            (t["database_ref"], t["schema"], t["name"])
            for t in io.get("db_tables") or []
            if t.get("access", "write") != "read"
        }
    catalogue = load_declared_tables(NODES, writer_group_name=_writer_group_name())
    assert declared
    assert {
        (t.database_ref, t.schema_name, t.table_name) for t in catalogue
    } == declared
    assert [t.declaration_error for t in catalogue if t.declaration_error] == []
    assert _writers_owing_nothing(catalogue) == []


_ON_DEMAND = {"command": "uv run onex node node_alpha", "owner": "a team"}


@pytest.mark.parametrize(
    ("topics", "dispatch", "on_request", "unowed"),
    [
        ((), {"on_demand": _ON_DEMAND}, True, []),
        ((), None, False, ["alpha"]),
        ((), {"on_demand": {"command": "uv run onex node x"}}, False, ["alpha"]),
        ((), {"on_demand": {"owner": "a team"}}, False, ["alpha"]),
        (("evt.a",), {"on_demand": _ON_DEMAND}, False, []),
    ],
)
def test_only_a_declared_on_request_write_owes_no_topic(
    tmp_path: Path,
    topics: tuple[str, ...],
    dispatch: dict[str, Any] | None,
    on_request: bool,
    unowed: list[str],
) -> None:
    _contract(
        tmp_path,
        "alpha",
        "alpha_rows",
        topics=topics,
        extra={"consumer_group": "alpha-group", "runtime_dispatch": dispatch},
    )
    catalogue = load_declared_tables(tmp_path, writer_group_name=_writer_group_name())
    writer = catalogue[0].writers[0]
    assert (writer.on_request, writer.owing_topics) == (on_request, topics)
    assert _writers_owing_nothing(catalogue) == unowed


def test_deployed_standalone_writer_group_counts_as_consuming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _contract(tmp_path, "projection_alpha_log", "alpha_rows", topics=("evt.a",))
    _contract(
        tmp_path,
        "projection_beta",
        "beta_rows",
        topics=("evt.b",),
        extra={
            "consumer_group_handover": {
                "from_service": "omnimarket-projections",
                "from_node": "gamma-writer",
            }
        },
    )
    last = NOW - timedelta(seconds=BOUND + 1)
    result, published = _run(
        monkeypatch,
        tmp_path,
        _Reader({"alpha_rows": last, "beta_rows": last}),
        _Broker(
            groups=(
                "dev.omnimarket-projections.alpha-log-writer.consume.v1",
                "dev.omnimarket-projections.gamma-writer.consume.v1",
            )
        ),
    )
    assert [v.state for v in result.table_verdicts] == [EnumFreshnessState.IDLE] * 2
    assert published == []


def test_every_deployed_standalone_writer_group_matches_its_table() -> None:
    catalogue = load_declared_tables(NODES, writer_group_name=_writer_group_name())
    for writer in (
        "delegation",
        "hook-ledger",
        "live-events",
        "receipt-gate",
        "registration",
        "run-trace",
        "savings",
        "tenant-credentials",
        "tenant-registry",
    ):
        group = f"dev.omnimarket-projections.{writer}-writer.consume.v1"
        matched = {
            w.node
            for t in catalogue
            for w in t.writers
            if has_consumer(w.consumer_names, (group,))
        }
        assert len(matched) == 1, (writer, matched)
        node = matched.pop()
        assert node.endswith(writer.replace("-", "_"))


def test_unreadable_catalogue_is_unknown_and_keeps_the_other_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "node_broken").mkdir()
    (tmp_path / "node_broken" / "contract.yaml").write_text("db_io: [")
    result, published = _run(monkeypatch, tmp_path, _Reader({}), _Broker())
    assert [v.state for v in result.table_verdicts] == [EnumFreshnessState.UNKNOWN]
    assert result.verdicts
    assert published == []
