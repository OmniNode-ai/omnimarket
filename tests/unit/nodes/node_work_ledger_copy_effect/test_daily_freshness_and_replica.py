# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily snapshot's freshness alert, its second copy and its table coverage (OMN-27588)."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_copy_effect import (
    runtime_work_ledger_daily_freshness as freshness_runtime,
)
from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_daily import (
    DailyReporter,
    ReplicaHost,
    StoreHost,
    build_dump_script,
)
from omnimarket.nodes.node_work_ledger_copy_effect.container.container_work_ledger_copy_effect import (
    create_handler_work_ledger_daily_freshness,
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
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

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

    def why_none_verified(self) -> str:
        return "no run directory in the fake store"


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


# --- AC9: a copy that is not verified names the step that stopped it -----------------------------------------------

_DUMP = "ledger_tables.dump"
_FUNCTIONS = "trigger_functions.sql"
_MARKER = "VERIFIED"


def _local_shell(
    argv: Sequence[str], env: Mapping[str, str] | None, timeout: int
) -> subprocess.CompletedProcess[str]:
    """The store host's command run by this machine's own shell, so the shell text itself is under test."""
    return subprocess.run(
        ["sh", "-c", argv[-1]],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _judge_directory(directory: Path) -> ModelFreshnessResult:
    base = _overlay()
    overlay = base.model_copy(
        update={"store": base.store.model_copy(update={"directory": str(directory)})}
    )
    handler = HandlerWorkLedgerDailyFreshness(
        store=StoreHost(overlay, run=_local_shell),
        stores=FakeStoreMarkers(),
        reporter=FakeFreshnessReporter(),
        max_age=timedelta(hours=26),
    )
    return handler.handle(ModelFreshnessRequest(now=NOW))


def _place_run(directory: Path, run_id: str, *files: str) -> None:
    (directory / run_id).mkdir(parents=True)
    for name in files:
        (directory / run_id / name).write_text("x")


def test_ledger_copy_none_verified_names_its_step_without_a_copy_directory(
    tmp_path: Path,
) -> None:
    result = _judge_directory(tmp_path / "absent")
    assert result.outcome is EnumFreshnessOutcome.NONE_VERIFIED
    assert result.alert
    assert "no copy directory" in result.detail


def test_ledger_copy_none_verified_names_its_step_with_no_run_at_all(
    tmp_path: Path,
) -> None:
    result = _judge_directory(tmp_path)
    assert result.outcome is EnumFreshnessOutcome.NONE_VERIFIED
    assert "no run directory" in result.detail


@pytest.mark.parametrize(
    ("files", "step"),
    [
        ((), "stopped at the dump step"),
        ((_DUMP,), "stopped before the trigger functions were stored"),
        ((_DUMP, _FUNCTIONS), "stopped at the restore, compare or marker step"),
    ],
)
def test_ledger_copy_none_verified_names_its_step_of_the_newest_run(
    tmp_path: Path, files: tuple[str, ...], step: str
) -> None:
    _place_run(tmp_path, "20261214T000000Z", _DUMP, _FUNCTIONS)
    _place_run(tmp_path, "20261215T200000Z", *files)
    # a folder that is no run never stands in for the newest run
    _place_run(tmp_path, "zz-notes", _DUMP)
    result = _judge_directory(tmp_path)
    assert result.outcome is EnumFreshnessOutcome.NONE_VERIFIED, result.detail
    assert result.alert
    assert "20261215T200000Z" in result.detail
    assert step in result.detail
    assert "still running" in result.detail


def test_ledger_copy_none_verified_names_its_step_and_an_old_failed_run_hides_no_copy(
    tmp_path: Path,
) -> None:
    _place_run(tmp_path, "20261214T000000Z", _DUMP)
    _place_run(tmp_path, "20261215T200000Z", _DUMP, _FUNCTIONS, _MARKER)
    result = _judge_directory(tmp_path)
    assert result.outcome is EnumFreshnessOutcome.FRESH, result.detail
    assert result.newest_verified == "20261215T200000Z"


def test_ledger_copy_none_verified_names_its_step_when_the_directory_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ls").write_text("#!/bin/sh\nexit 2\n")
    (bin_dir / "ls").chmod(0o755)
    directory = tmp_path / "copies"
    _place_run(directory, "20261215T200000Z", _DUMP)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    result = _judge_directory(directory)
    assert result.outcome is EnumFreshnessOutcome.NONE_VERIFIED
    assert "the step could not be read" in result.detail
    assert "no run directory" not in result.detail


def test_ledger_copy_none_verified_names_its_step_when_the_step_cannot_be_read() -> (
    None
):
    class _Unreadable(FakeVerifiedStore):
        def why_none_verified(self) -> str:
            raise CopyStepError("transfer", "ssh: connect timed out")

    handler = HandlerWorkLedgerDailyFreshness(
        store=_Unreadable(None),
        stores=FakeStoreMarkers(),
        reporter=FakeFreshnessReporter(),
        max_age=timedelta(hours=26),
    )
    result = handler.handle(ModelFreshnessRequest(now=NOW))
    assert result.outcome is EnumFreshnessOutcome.NONE_VERIFIED
    assert "the step could not be read" in result.detail
    assert "timed out" in result.detail


def test_ledger_copy_none_verified_names_its_step_in_the_unit_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = HandlerWorkLedgerDailyFreshness(
        store=FakeVerifiedStore(None),
        stores=FakeStoreMarkers(),
        reporter=FakeFreshnessReporter(),
        max_age=timedelta(hours=26),
    )
    monkeypatch.setattr(freshness_runtime, "load_daily_overlay", _overlay)
    monkeypatch.setattr(
        freshness_runtime,
        "create_handler_work_ledger_daily_freshness",
        lambda _overlay_read: handler,
    )
    code = freshness_runtime.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")]
    )
    heartbeat = json.loads((tmp_path / "state" / "last-run.json").read_text())
    assert code == 1
    assert "no run directory in the fake store" in heartbeat["result"]["detail"]
