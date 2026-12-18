# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check node keeps its seen record and its dev build history in database tables, never in a file (OMN-17427).

The node's two records were JSON files under the state root: a restarted runtime on a fresh container read an empty seen
file and raised every transition again. They are now the rows of two tables over the injected ``DatabaseAdapter``, the same
pattern as ``node_merge_override_alarm_effect``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.database_stores import (
    DEV_BUILDS,
    SEEN,
    DatabaseDevBuildStore,
    DatabaseSeenStore,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.inmemory_adapters import (
    InMemoryChangeSource,
    InMemoryClaims,
    InMemoryRunSource,
    RecordingPublisher,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ports import (
    open_ports,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_delegation_check_regression import (
    HandlerDelegationCheckRegression,
)
from omnimarket.nodes.node_delegation_check_transition_effect.handlers.handler_dev_build_record import (
    HandlerDevBuildRecord,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    EnumChangeKind,
    ModelRebuildCompletedObserved,
    ModelRegressionScanRequest,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    OVERLAY_FILE_ENV,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.unit.regression_support import T0, TOPICS, runs, settings

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_delegation_check_transition_effect"
)
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


def _scan_handler(
    database: InmemoryDatabaseAdapter, publisher: RecordingPublisher
) -> HandlerDelegationCheckRegression:
    """A handler instance as a restarted runtime would build it: new objects over the same database."""
    return HandlerDelegationCheckRegression(
        settings=settings(),
        runs=InMemoryRunSource({"C14": runs("gggr"), "C13": runs("gggg")}),
        changes=InMemoryChangeSource(),
        claims=InMemoryClaims(),
        seen=DatabaseSeenStore(database),
        publisher=publisher,
        topics=TOPICS,
    )


def test_a_restarted_runtime_does_not_alert_on_a_transition_it_already_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "state"))
    database = InmemoryDatabaseAdapter()
    request = ModelRegressionScanRequest(now=T0 + timedelta(hours=3.2))
    first = _scan_handler(database, RecordingPublisher()).handle(request)
    assert [e.check_id for e in first.events] == ["C14"]
    assert first.skipped_seen == ()
    # a new handler instance, a new store object: the runtime restarted
    second = _scan_handler(database, RecordingPublisher()).handle(request)
    assert second.events == ()
    assert second.skipped_seen == (first.events[0].event_id,)
    assert second.alarms == () or all(not a.alarms for a in second.alarms)
    assert second.fix_lanes == ()
    assert [row["event_id"] for row in database.query(SEEN, None)] == [
        first.events[0].event_id
    ]
    assert list(tmp_path.rglob("*")) == [], "the seen record wrote a file"


def test_a_probe_scan_marks_nothing_seen() -> None:
    database = InmemoryDatabaseAdapter()
    handler = _scan_handler(database, RecordingPublisher())
    result = handler.handle(
        ModelRegressionScanRequest(now=T0 + timedelta(hours=3.2), write=False)
    )
    assert len(result.events) == 1
    assert database.query(SEEN, None) == []


def test_marking_the_same_event_seen_twice_keeps_one_row() -> None:
    database = InmemoryDatabaseAdapter()
    store = DatabaseSeenStore(database)
    store.record("abc")
    store.record("abc")
    assert store.seen("abc") is True
    assert DatabaseSeenStore(database).seen("other") is False
    assert len(database.query(SEEN, None)) == 1


def test_open_ports_keeps_the_seen_record_in_the_database_and_replay_keeps_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    registry_root = tmp_path / "registry"
    registry_root.mkdir()
    ledger = tmp_path / "ledger.md"
    ledger.write_text("", encoding="utf-8")
    monkeypatch.setenv("EXAMPLE_LEDGER_FILE", str(ledger))
    cfg = ModelRegressionSettings.model_validate(
        yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    )
    database = InmemoryDatabaseAdapter()
    with open_ports(
        cfg,
        now=NOW,
        registry_root=registry_root,
        database=database,
        bus="inmemory",
        replay=False,
    ) as ports:
        assert isinstance(ports.seen, DatabaseSeenStore)
        ports.seen.record("kept")
        assert database.query(SEEN, None)[0]["event_id"] == "kept"
    with open_ports(
        cfg,
        now=NOW,
        registry_root=registry_root,
        database=database,
        bus="inmemory",
        replay=True,
    ) as ports:
        assert not isinstance(ports.seen, DatabaseSeenStore)
    assert list(registry_root.rglob("*")) == []


def _build(sha: str, at: datetime, lane: str = "dev") -> ModelRebuildCompletedObserved:
    return ModelRebuildCompletedObserved(
        git_sha=sha * 40, completed_at=at, runtime_lane=lane, requested_git_ref="dev"
    )


def test_the_dev_build_history_is_database_rows_read_between_two_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    database = InmemoryDatabaseAdapter()
    handler = HandlerDevBuildRecord(
        store=DatabaseDevBuildStore(database), runtime_lane="dev"
    )
    assert handler.handle(_build("c", NOW)).recorded is True
    assert handler.handle(_build("d", NOW, lane="stability")).recorded is False
    assert len(database.query(DEV_BUILDS, None)) == 1
    # a second store object over the same database (a restarted runtime) reads the same history
    changes = DatabaseDevBuildStore(database).between(
        NOW - timedelta(minutes=5), NOW + timedelta(minutes=5)
    )
    assert [c.kind for c in changes] == [EnumChangeKind.DEV_BUILD]
    assert changes[0].ref == "c" * 40
    assert changes[0].summary == "dev rebuild at dev"
    assert (
        DatabaseDevBuildStore(database).between(
            NOW + timedelta(minutes=5), NOW + timedelta(hours=1)
        )
        == ()
    )
    assert list(tmp_path.rglob("*")) == []


def test_the_dev_build_handler_made_with_a_database_writes_no_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    document = yaml.safe_load((NODE / "overlay.example.yaml").read_text("utf-8"))
    document["registry_root"] = str(root)
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / "state"))
    database = InmemoryDatabaseAdapter()
    recorded = HandlerDevBuildRecord(database=database).handle(_build("b", NOW))
    assert recorded.recorded is True
    assert len(database.query(DEV_BUILDS, None)) == 1
    assert not (tmp_path / "state").exists()
    assert list(root.rglob("*")) == []


def test_a_handler_with_no_database_refuses_instead_of_keeping_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
        handler_delegation_check_regression as module,
    )

    monkeypatch.chdir(tmp_path)
    cfg = settings(registry_root=tmp_path)
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    monkeypatch.setattr(module, "REFUSED_AT", {})
    result = HandlerDelegationCheckRegression().handle(
        ModelRegressionScanRequest(now=NOW)
    )
    assert result.events == ()
    assert len(module.REFUSED_AT) == 1
    with pytest.raises(RuntimeError, match="no DatabaseAdapter"):
        HandlerDevBuildRecord().handle(_build("b", NOW))
    assert list(tmp_path.rglob("*")) == []


def test_the_scan_handler_with_a_database_opens_its_ports_on_that_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_delegation_check_transition_effect.handlers import (
        handler_delegation_check_regression as module,
    )

    database = InmemoryDatabaseAdapter()
    seen_kwargs: list[object] = []

    def refusing_open_ports(*_: object, **kwargs: object) -> object:
        seen_kwargs.append(kwargs["database"])
        raise module.LedgerRouteError("stop here")

    cfg = settings(registry_root=Path("/nonexistent-registry-root"))
    monkeypatch.setattr(module, "load_settings", lambda: cfg)
    monkeypatch.setattr(module, "open_ports", refusing_open_ports)
    monkeypatch.setattr(module, "REFUSED_AT", {})
    result = HandlerDelegationCheckRegression(database=database).handle(
        ModelRegressionScanRequest(now=NOW)
    )
    assert seen_kwargs == [database]
    assert result.events == ()


def test_the_contract_declares_both_tables_with_a_migration_that_creates_them() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text("utf-8"))
    tables = {t["name"]: t for t in contract["db_io"]["db_tables"]}
    assert set(tables) == {SEEN, DEV_BUILDS}
    for name, table in tables.items():
        assert table["schema"] == "omninode_internal"
        assert table["access"] == "read_write"
        migration = NODE / "migrations" / table["migration"]
        assert migration.is_file()
        assert f"omninode_internal.{name}" in migration.read_text("utf-8")
    grant = (
        NODE / "migrations" / "0002_grant_omninode_runtime_delegation_check_tables.sql"
    ).read_text("utf-8")
    statements = [
        line for line in grant.splitlines() if not line.lstrip().startswith("--")
    ]
    assert "GRANT SELECT, INSERT, UPDATE" in statements
    assert not any("DELETE" in line for line in statements)
    assert contract["writes_source"]["schema"] == "omninode_internal"
    assert "state-file-write" not in contract["descriptor"]["side_effects"]
