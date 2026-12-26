# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's freshness alert, its second copy and its table coverage (OMN-27588)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
    ReplicaHost,
    StoreHost,
    build_dump_script,
)
from omnimarket.nodes.node_work_ledger_copy_effect.container.container_work_ledger_copy_effect import (
    create_handler_work_ledger_daily_freshness,
    create_handler_work_ledger_store_snapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily import (
    HandlerWorkLedgerDaily,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily_freshness import (
    HandlerWorkLedgerDailyFreshness,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    LEDGER_TABLES,
    EnumDailyOutcome,
    EnumFreshnessOutcome,
    ModelDailyManifest,
    ModelDailyOverlay,
    ModelDailyRequest,
    ModelDailyResult,
    ModelFreshnessRequest,
    ModelFreshnessResult,
    ModelTableFacts,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    LAB_STORES,
    ModelSqliteStore,
    ModelStoreSnapshotResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError
from tests.unit.nodes.node_work_ledger_copy_effect.test_settings_and_key_store_snapshot import (
    _Lab,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
NODE_DIR = ROOT / "src/omnimarket/nodes/node_work_ledger_copy_effect"
RUN = "20261214T210000Z"
SHA = "a" * 64
NOW = datetime(2026, 12, 15, 21, 0, tzinfo=UTC)


def _overlay() -> ModelDailyOverlay:
    return ModelDailyOverlay.model_validate(
        yaml.safe_load((NODE_DIR / "overlay.daily.example.yaml").read_text())
    )


# --- AC1: the freshness alert -------------------------------------------------------------------------------------


class FakeVerifiedStore:
    def __init__(self, newest: str | None, *, fail: bool = False) -> None:
        self.newest, self.fail = newest, fail

    def newest_verified(self) -> str | None:
        if self.fail:
            raise CopyStepError("transfer", "ssh: connect timed out")
        return self.newest


class FakeStoreMarkers:
    """Every store holds a copy verified one hour before ``NOW``."""

    def declared_stores(self) -> tuple[str, ...]:
        return LAB_STORES

    def newest_verified(self, store: str) -> str | None:
        return "20261215T200000Z"


class FakeFreshnessReporter:
    def __init__(self) -> None:
        self.reports: list[ModelFreshnessResult] = []

    def report_freshness(self, result: ModelFreshnessResult) -> None:
        self.reports.append(result)


def _fresh(
    newest: str | None, *, now: datetime = NOW, fail: bool = False
) -> tuple[ModelFreshnessResult, FakeFreshnessReporter]:
    reporter = FakeFreshnessReporter()
    handler = HandlerWorkLedgerDailyFreshness(
        lanes=None,
        store=FakeVerifiedStore(newest, fail=fail),
        stores=FakeStoreMarkers(),
        reporter=reporter,
        max_age=timedelta(hours=26),
    )
    return handler.handle(ModelFreshnessRequest(now=now)), reporter


def test_a_copy_verified_one_hour_ago_is_fresh_and_raises_nothing() -> None:
    result, reporter = _fresh("20261215T200000Z")
    assert result.outcome is EnumFreshnessOutcome.FRESH
    assert not result.alert
    assert reporter.reports == [result]


def test_exactly_twenty_six_hours_is_fresh_and_one_second_more_is_stale() -> None:
    edge, _ = _fresh("20261214T190000Z")
    assert edge.outcome is EnumFreshnessOutcome.FRESH
    stale, reporter = _fresh("20261214T185959Z")
    assert stale.outcome is EnumFreshnessOutcome.STALE
    assert stale.alert
    assert stale.age_seconds == 26 * 3600 + 1
    assert stale.newest_verified == "20261214T185959Z"
    assert reporter.reports == [stale]


def test_no_verified_copy_and_an_unreadable_store_both_alert() -> None:
    none, _ = _fresh(None)
    assert none.outcome is EnumFreshnessOutcome.NONE_VERIFIED
    assert none.alert
    unreadable, _ = _fresh("20261215T200000Z", fail=True)
    assert unreadable.outcome is EnumFreshnessOutcome.STALE
    assert unreadable.alert
    assert "timed out" in unreadable.detail


def test_a_naive_clock_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ModelFreshnessRequest(now=datetime(2026, 12, 15, 21, 0))


def test_the_freshness_bound_is_a_setting_of_the_overlay() -> None:
    assert _overlay().freshness_max_age_hours == 26


def test_the_alert_row_names_the_stale_copy_and_raises_the_alert() -> None:
    stale, _ = _fresh("20261214T185959Z")
    row = DailyReporter(_overlay()).freshness_row(stale, NOW)
    assert " | STATUS | " in row
    assert "outcome=copy-stale" in row
    assert "alert=raised" in row
    assert "run=20261214T185959Z" in row


def test_the_store_host_names_its_newest_verified_copy_by_marker() -> None:
    calls: list[str] = []

    def run(
        argv: Sequence[str], env: object, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv[-1])
        return subprocess.CompletedProcess(
            list(argv), 0, f"{RUN}\n20261213T210000Z\n", ""
        )

    assert StoreHost(_overlay(), run=run).newest_verified() == RUN
    assert "VERIFIED" in calls[0]


# --- AC6: the settings store and both key stores are judged under the same bound ----------------------------------

FRESH_RUN = "20261215T200000Z"
OLD_RUN = "20261214T185959Z"


class _AppendingHost:
    """Stands in for every child process: ssh marker reads and the ledger append."""

    def __init__(self, stores: dict[str, str | None], *, down: str = "") -> None:
        self.stores, self.down = stores, down
        self.rows: list[str] = []

    def __call__(
        self, argv: Sequence[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        command = argv[-1]
        if argv[0] != "ssh":
            self.rows.append(command)
            return subprocess.CompletedProcess(list(argv), 0, "", "")
        for store, run_id in self.stores.items():
            if f"/srv/store-daily/{store}" in command:
                if store == self.down:
                    return subprocess.CompletedProcess(list(argv), 255, "", "down")
                out = f"{run_id}\n" if run_id else ""
                return subprocess.CompletedProcess(list(argv), 0, out, "")
        return subprocess.CompletedProcess(list(argv), 0, f"{FRESH_RUN}\n", "")


def _tick(
    monkeypatch: pytest.MonkeyPatch,
    host: _AppendingHost,
    *,
    with_stores: bool = True,
) -> ModelFreshnessResult:
    overlay = _overlay()
    if not with_stores:
        overlay = overlay.model_copy(update={"stores": None})
    monkeypatch.setattr(subprocess, "run", host)
    return create_handler_work_ledger_daily_freshness(overlay).handle(
        ModelFreshnessRequest(now=NOW)
    )


@pytest.mark.parametrize("store", LAB_STORES)
@pytest.mark.parametrize("newest", [None, OLD_RUN])
def test_a_store_without_verified_copy_under_the_bound_raises_the_alert_by_name(
    monkeypatch: pytest.MonkeyPatch, store: str, newest: str | None
) -> None:
    held: dict[str, str | None] = dict.fromkeys(LAB_STORES, FRESH_RUN)
    held[store] = newest
    host = _AppendingHost(held)
    result = _tick(monkeypatch, host)
    assert result.alert
    (row,) = host.rows
    assert "alert=raised" in row
    assert "outcome=copy-fresh" not in row
    state = "copy-none-verified" if newest is None else "copy-stale"
    assert f"{store}:{state}:" in row
    for other in set(LAB_STORES) - {store}:
        assert f"{other}:copy-fresh:{FRESH_RUN}" in row


def test_every_store_without_verified_copy_read_failing_leaves_the_others_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: dict[str, str | None] = dict.fromkeys(LAB_STORES, FRESH_RUN)
    held[LAB_STORES[-1]] = None
    host = _AppendingHost(held, down=LAB_STORES[0])
    result = _tick(monkeypatch, host)
    assert result.alert
    (row,) = host.rows
    assert f"{LAB_STORES[0]}:copy-stale:none" in row
    assert f"{LAB_STORES[1]}:copy-fresh:{FRESH_RUN}" in row
    assert f"{LAB_STORES[2]}:copy-none-verified:none" in row


def test_a_declared_workflow_store_with_no_verified_copy_raises_the_alert_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overlay = _overlay()
    assert overlay.stores is not None
    declared = overlay.stores.model_copy(
        update={
            "temporal_store": ModelSqliteStore(
                namespace="workflows", pod="server-0", path="/data/server.db"
            )
        }
    )
    host = _AppendingHost(
        {**dict.fromkeys(LAB_STORES, FRESH_RUN), "temporal_store": None}
    )
    monkeypatch.setattr(subprocess, "run", host)
    result = create_handler_work_ledger_daily_freshness(
        overlay.model_copy(update={"stores": declared})
    ).handle(ModelFreshnessRequest(now=NOW))
    assert result.alert
    (row,) = host.rows
    assert "temporal_store:copy-none-verified:none" in row


def test_a_setting_with_no_stores_is_every_store_without_verified_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _AppendingHost({})
    result = _tick(monkeypatch, host, with_stores=False)
    assert result.alert
    (row,) = host.rows
    assert "alert=raised" in row
    for store in LAB_STORES:
        assert f"{store}:store-not-declared:none" in row


def test_no_store_without_verified_copy_raises_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _AppendingHost(dict.fromkeys(LAB_STORES, FRESH_RUN))
    result = _tick(monkeypatch, host)
    assert not result.alert
    assert result.outcome is EnumFreshnessOutcome.FRESH
    (row,) = host.rows
    assert "alert=none" in row


# --- the second copy ----------------------------------------------------------------------------------------------


MANIFEST = ModelDailyManifest(
    run_id=RUN,
    tables=tuple(
        ModelTableFacts(table=n, row_count=3, newest=f"{n}-last")
        for n, _o, _k in LEDGER_TABLES
    ),
    dump_sha256=SHA,
    dump_bytes=4096,
)


class _Dumper:
    def dump(self, run_id: str) -> ModelDailyManifest:
        return MANIFEST


class _Store:
    marked: list[str]

    def __init__(self) -> None:
        self.marked = []

    def free_bytes(self) -> int:
        return 10**12

    def digest(self, run_id: str) -> tuple[str, int]:
        return SHA, 4096

    def prune(self, keep: int) -> tuple[str, ...]:
        return ()

    def mark_verified(self, run_id: str) -> None:
        self.marked.append(run_id)


class _Restorer:
    def restore(self, run_id: str) -> tuple[ModelTableFacts, ...]:
        return MANIFEST.tables


class _Reporter:
    def __init__(self) -> None:
        self.reports: list[ModelDailyResult] = []

    def report(self, result: ModelDailyResult) -> None:
        self.reports.append(result)


class _Replica:
    def __init__(
        self, digest: tuple[str, int] = (SHA, 4096), fail: bool = False
    ) -> None:
        self._digest, self.fail = digest, fail
        self.calls: list[str] = []

    def replicate(self, run_id: str) -> tuple[str, int]:
        self.calls.append(run_id)
        if self.fail:
            raise CopyStepError("transfer", "replica ssh refused")
        return self._digest


def _daily(
    replica: _Replica | None, *, replica_host: str | None = "replica-host"
) -> tuple[HandlerWorkLedgerDaily, _Store, _Reporter]:
    store, reporter = _Store(), _Reporter()
    handler = HandlerWorkLedgerDaily(
        source_host="db-host",
        store_host="store-host",
        dumper=_Dumper(),
        store=store,
        restorer=_Restorer(),
        reporter=reporter,
        keep=7,
        min_free_bytes=1000,
        replica_host=replica_host,
        replicator=replica,
    )
    return handler, store, reporter


def _go(handler: HandlerWorkLedgerDaily) -> ModelDailyResult:
    return handler.handle(
        ModelDailyRequest(run_id=RUN, started_at=datetime(2026, 12, 14, 21, tzinfo=UTC))
    )


def test_a_verified_run_is_marked_and_read_back_on_the_second_host() -> None:
    replica = _Replica()
    handler, store, _ = _daily(replica)
    result = _go(handler)
    assert result.outcome is EnumDailyOutcome.VERIFIED
    assert replica.calls == [RUN]
    assert store.marked == [RUN]


def test_a_second_copy_that_reads_back_differently_raises_the_alert() -> None:
    handler, _store, reporter = _daily(_Replica(digest=("b" * 64, 4096)))
    result = _go(handler)
    assert result.outcome is EnumDailyOutcome.REPLICA_MISMATCH
    assert result.alert
    assert reporter.reports == [result]


def test_a_second_copy_that_cannot_be_made_raises_the_alert() -> None:
    handler, _, _ = _daily(_Replica(fail=True))
    result = _go(handler)
    assert result.outcome is EnumDailyOutcome.REPLICA_FAILED
    assert result.alert


@pytest.mark.parametrize("host", ["db-host", "store-host", "STORE-HOST"])
def test_a_second_copy_on_the_database_or_the_first_store_host_is_refused(
    host: str,
) -> None:
    replica = _Replica()
    handler, _, _ = _daily(replica, replica_host=host)
    result = _go(handler)
    assert result.outcome is EnumDailyOutcome.REFUSED_SAME_HOST
    assert replica.calls == []


def test_the_replica_host_streams_from_the_store_and_reads_the_digest_back() -> None:
    seen: list[str] = []

    def run(
        argv: Sequence[str], env: object, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        seen.append(argv[-1])
        out = (
            f"{SHA} 4096\n"
            if "sha256sum" in argv[-1]
            else "999999999999\n"
            if "df -B1" in argv[-1]
            else ""
        )
        return subprocess.CompletedProcess(list(argv), 0, out, "")

    assert ReplicaHost(_overlay(), run=run).replicate(RUN) == (SHA, 4096)
    assert any("trigger_functions.sql" in c for c in seen)
    assert not any("password" in c.lower() for c in seen)


# --- the tables the dump holds ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "table",
    [
        "work_ledger_rows",
        "work_ledger_state",
        "work_ledger_latest",
        "work_ledger_seq_conflicts",
        "ledger_line_citation",
    ],
)
def test_each_table_the_cutover_names_is_in_the_dump_command(table: str) -> None:
    script = build_dump_script(_overlay(), RUN)
    assert f"-t example_schema.{table} " in script


def test_the_dump_keeps_the_grants_and_the_schema_is_recreated_for_the_restore() -> (
    None
):
    script = build_dump_script(_overlay(), RUN)
    assert "--no-acl" not in script
    assert " -x " not in script
    assert "--no-privileges" not in script
    assert "trigger_functions.sql" in script


# --- lane databases (OMN-18944 AC12) -------------------------------------------------------------------------------

_DOCKER = r"""
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(["docker", *argv]) + "\n")
if argv[0] == "exec":
    rest = argv[2:] if argv[1] == "-i" else argv[1:]
    name, command = rest[0], rest[1:]
    if command[0] == "pg_restore":
        data = sys.stdin.read()
        if not data.startswith("dump of ") or name in state["restore_fails"]:
            sys.exit(1)
    elif command[0] == "psql":
        for table, count in state["restored"].get(name, state["tables"]).items():
            print(f"T|{table}|{count}")
"""


@pytest.fixture
def lane_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Lab:
    lab = _Lab(tmp_path, monkeypatch)
    docker = tmp_path / "bin" / "fake-docker"
    docker.write_text(f"#!{sys.executable}\n{_DOCKER}")
    docker.chmod(0o755)
    lab.state["databases"] = {"lane-pg-0": ["main_db", "analytics_db", "scratch_db"]}
    return lab


def _lanes(lab: _Lab, **more: object) -> dict[str, object]:
    return {
        "period_hours": 24,
        "age_bound_hours": 48,
        "keep": 3,
        "min_free_bytes": 1,
        "ssh_target": "second-host",
        "directory": str(lab.directory / "lanes"),
        "drill_engine_argv": ["fake-docker"],
        "drill_image": "postgres:16-alpine",
        "drill_memory_limit": "2Gi",
        "timeout_seconds": 30,
        "lanes": [
            {
                "lane": "dev",
                "namespace": "lane-ns",
                "pod": "lane-pg-0",
                "copy_databases": ["main_db", "analytics_db"],
                "throwaway_databases": ["scratch_db"],
            }
        ],
        **more,
    }


def _snapshot(lab: _Lab, run_id: str = "20261214T210000Z") -> ModelStoreSnapshotResult:
    lab.state_file.write_text(json.dumps(lab.state))
    overlay = _overlay().model_copy(
        update={"stores": lab.settings(lane_databases=_lanes(lab))}
    )
    handler = create_handler_work_ledger_store_snapshot(overlay)
    handler._reporter = FakeStoreReporter()
    return handler.handle(ModelDailyRequest(run_id=run_id, started_at=NOW))


class FakeStoreReporter:
    def report_stores(self, result: ModelStoreSnapshotResult) -> None:
        return None


def _judge(lab: _Lab, now: datetime) -> ModelFreshnessResult:
    lab.state_file.write_text(json.dumps(lab.state))
    overlay = _overlay().model_copy(
        update={"stores": lab.settings(lane_databases=_lanes(lab))}
    )
    handler = create_handler_work_ledger_daily_freshness(overlay)
    handler._store = FakeVerifiedStore(now.strftime("%Y%m%dT%H%M%SZ"))
    handler._reporter = FakeFreshnessReporter()
    return handler.handle(ModelFreshnessRequest(now=now))


def _by_store(result: ModelStoreSnapshotResult) -> dict[str, str]:
    return {s.store: s.outcome.value for s in result.stores}


def test_every_listed_lane_database_is_copied_restored_and_counted(
    lane_lab: _Lab,
) -> None:
    result = _snapshot(lane_lab)
    got = _by_store(result)
    assert got["dev.main_db"] == got["dev.analytics_db"] == "store-verified"
    assert "dev.scratch_db" not in got
    assert not result.alert
    run_dir = lane_lab.directory / "lanes" / "dev.main_db" / "20261214T210000Z"
    assert (run_dir / "VERIFIED").exists()
    calls = [json.loads(x) for x in lane_lab.log.read_text().splitlines()]
    assert any(c[:2] == ["docker", "run"] for c in calls)
    assert any(c[:3] == ["docker", "rm", "-f"] for c in calls)
    assert not list((lane_lab.directory / "lanes").glob(".drill.*"))


def test_a_lane_database_restored_with_a_row_missing_raises_the_alert(
    lane_lab: _Lab,
) -> None:
    drill = "store-drill-dev-main-db-20261214t210000z"
    lane_lab.state["restored"] = {drill: {"public.a": 2, "public.b": 0}}
    result = _snapshot(lane_lab)
    assert _by_store(result)["dev.main_db"] == "store-restore-mismatch"
    assert _by_store(result)["dev.analytics_db"] == "store-verified"
    assert result.alert


def test_a_lane_database_in_neither_list_raises_the_alert(lane_lab: _Lab) -> None:
    lane_lab.state["databases"] = {
        "lane-pg-0": ["main_db", "analytics_db", "scratch_db", "new_db"]
    }
    result = _snapshot(lane_lab)
    assert _by_store(result)["dev.new_db"] == "store-unlisted"
    assert result.alert
    judged = _judge(lane_lab, datetime.now(UTC))
    assert {s.store: s.outcome.value for s in judged.stores}["dev.new_db"] == (
        "store-unlisted"
    )
    assert judged.alert


def test_a_lane_database_listing_that_cannot_be_read_raises_the_alert(
    lane_lab: _Lab,
) -> None:
    lane_lab.state["databases"] = {}
    result = _snapshot(lane_lab)
    assert _by_store(result)["dev.*"] == "store-unread"
    assert result.alert


def test_stopping_one_lane_database_copy_raises_the_alarm_after_the_age_bound(
    lane_lab: _Lab,
) -> None:
    """The AC11 falsifier: every other copy stays current and one stops."""
    start = datetime(2026, 12, 14, 21, 0, tzinfo=UTC)
    _snapshot(lane_lab)
    fresh = _judge(lane_lab, start + timedelta(hours=48))
    lane = {s.store: s.outcome for s in fresh.stores if s.store.startswith("dev.")}
    assert lane == dict.fromkeys(
        ("dev.main_db", "dev.analytics_db"), EnumFreshnessOutcome.FRESH
    )
    lane_lab.state["restore_fails"] = ["store-drill-dev-main-db-20261216t200000z"]
    _snapshot(lane_lab, "20261216T200000Z")
    late = _judge(lane_lab, start + timedelta(hours=49))
    lane = {s.store: s.outcome for s in late.stores if s.store.startswith("dev.")}
    assert lane["dev.main_db"] is EnumFreshnessOutcome.STALE
    assert lane["dev.analytics_db"] is EnumFreshnessOutcome.FRESH
    assert late.alert


def test_a_lane_database_age_bound_over_twice_the_period_is_refused(
    lane_lab: _Lab,
) -> None:
    with pytest.raises(ValueError, match="twice"):
        lane_lab.settings(lane_databases=_lanes(lane_lab, age_bound_hours=49))


def test_a_lane_database_in_both_lists_is_refused(lane_lab: _Lab) -> None:
    lane = {
        "lane": "dev",
        "namespace": "lane-ns",
        "pod": "lane-pg-0",
        "copy_databases": ["main_db"],
        "throwaway_databases": ["main_db"],
    }
    lanes = _lanes(lane_lab, lanes=[lane])
    with pytest.raises(ValueError, match="both"):
        lane_lab.settings(lane_databases=lanes)


def _deployment_lane() -> dict[str, object]:
    return {
        "lane": "dev",
        "namespace": "lane-ns",
        "pod": "deployment/lane-pg",
        "copy_databases": ["main_db"],
        "throwaway_databases": [],
    }


@pytest.mark.parametrize("pod", ["lane-pg-6d9f7c8b5-abcde", "lane-pg-77c4b9f6d-zz9qk"])
def test_a_lane_database_on_a_deployment_is_copied_from_whichever_pod_runs(
    lane_lab: _Lab, pod: str
) -> None:
    lane_lab.state["pods"] = ["other-pg-0", "lane-pg-exporter-5b7d8-qqqqq", pod]
    lane_lab.state["databases"] = {pod: ["main_db"]}
    lanes = _lanes(lane_lab, lanes=[_deployment_lane()])
    lane_lab.state_file.write_text(json.dumps(lane_lab.state))
    overlay = _overlay().model_copy(
        update={"stores": lane_lab.settings(lane_databases=lanes)}
    )
    handler = create_handler_work_ledger_store_snapshot(overlay)
    handler._reporter = FakeStoreReporter()
    result = handler.handle(
        ModelDailyRequest(run_id="20261214T210000Z", started_at=NOW)
    )
    assert _by_store(result)["dev.main_db"] == "store-verified"
    assert "dev.*" not in _by_store(result)
    run_dir = lane_lab.directory / "lanes" / "dev.main_db" / "20261214T210000Z"
    assert (run_dir / "store.dump").read_text().startswith(f"dump of {pod}: ")


@pytest.mark.parametrize(
    "pods",
    [[], ["lane-pg-6d9f7c8b5-abcde", "lane-pg-77c4b9f6d-zz9qk"]],
    ids=["no-running-pod", "two-running-pods"],
)
def test_a_lane_database_deployment_without_exactly_one_pod_raises_the_alert(
    lane_lab: _Lab, pods: list[str]
) -> None:
    lane_lab.state["pods"] = pods
    lane_lab.state["databases"] = {p: ["main_db"] for p in pods}
    lanes = _lanes(lane_lab, lanes=[_deployment_lane()])
    lane_lab.state_file.write_text(json.dumps(lane_lab.state))
    overlay = _overlay().model_copy(
        update={"stores": lane_lab.settings(lane_databases=lanes)}
    )
    handler = create_handler_work_ledger_store_snapshot(overlay)
    handler._reporter = FakeStoreReporter()
    result = handler.handle(
        ModelDailyRequest(run_id="20261214T210000Z", started_at=NOW)
    )
    got = _by_store(result)
    assert got["dev.main_db"] == got["dev.*"] == "store-unread"
    assert result.alert
