# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily database snapshot: dump to a second host, restore, compare with the manifest (OMN-27588)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_daily import (
    HandlerWorkLedgerDaily,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    LEDGER_TABLES,
    EnumDailyOutcome,
    ModelDailyManifest,
    ModelDailyRequest,
    ModelDailyResult,
    ModelTableFacts,
    find_mismatches,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError

pytestmark = pytest.mark.unit

RUN = "20261214T210000Z"
SHA = "a" * 64
FACTS = tuple(
    ModelTableFacts(table=name, row_count=10 * (i + 1), newest=f"{name}-last")
    for i, (name, _order, _key) in enumerate(LEDGER_TABLES)
)
MANIFEST = ModelDailyManifest(
    run_id=RUN, tables=FACTS, dump_sha256=SHA, dump_bytes=4096
)


class FakeDumper:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def dump(self, run_id: str) -> ModelDailyManifest:
        self.calls += 1
        if self.fail:
            raise CopyStepError("dump", "docker exec exit 1: no such container")
        return MANIFEST


class FakeStore:
    def __init__(
        self,
        *,
        free: int = 10**12,
        digest: tuple[str, int] = (SHA, 4096),
        fail_prune: bool = False,
    ) -> None:
        self.free, self._digest, self.fail_prune = free, digest, fail_prune
        self.pruned_keep: int | None = None

    def free_bytes(self) -> int:
        return self.free

    def digest(self, run_id: str) -> tuple[str, int]:
        return self._digest

    def mark_verified(self, run_id: str) -> None:
        pass

    def prune(self, keep: int) -> tuple[str, ...]:
        if self.fail_prune:
            raise CopyStepError("transfer", "rm: busy")
        self.pruned_keep = keep
        return ("20261213T210000Z",)


class FakeRestorer:
    """Restores what was dumped, with named breaks applied to the restored copy."""

    def __init__(
        self,
        *,
        drop_row_of: str | None = None,
        newest_of: str | None = None,
        drop_table: str | None = None,
        crash: bool = False,
    ) -> None:
        self.drop_row_of, self.newest_of = drop_row_of, newest_of
        self.drop_table, self.crash = drop_table, crash

    def restore(self, run_id: str) -> tuple[ModelTableFacts, ...]:
        if self.crash:
            raise CopyStepError("drill", "pg_restore exit 1: relation already exists")
        out = []
        for facts in FACTS:
            if facts.table == self.drop_table:
                continue
            count = facts.row_count - (1 if facts.table == self.drop_row_of else 0)
            newest = "other" if facts.table == self.newest_of else facts.newest
            out.append(
                ModelTableFacts(table=facts.table, row_count=count, newest=newest)
            )
        return tuple(out)


class FakeReporter:
    def __init__(self) -> None:
        self.reports: list[ModelDailyResult] = []

    def report(self, result: ModelDailyResult) -> None:
        self.reports.append(result)


def _run(
    *,
    dumper: FakeDumper | None = None,
    store: FakeStore | None = None,
    restorer: FakeRestorer | None = None,
    source_host: str = "db-host",
    store_host: str = "store-host",
) -> tuple[ModelDailyResult, FakeReporter, FakeDumper, FakeStore]:
    reporter, dumper, store = (
        FakeReporter(),
        dumper or FakeDumper(),
        store or FakeStore(),
    )
    handler = HandlerWorkLedgerDaily(
        source_host=source_host,
        store_host=store_host,
        dumper=dumper,
        store=store,
        restorer=restorer or FakeRestorer(),
        reporter=reporter,
        keep=7,
        min_free_bytes=1000,
    )
    result = handler.handle(
        ModelDailyRequest(run_id=RUN, started_at=datetime(2026, 12, 14, 21, tzinfo=UTC))
    )
    return result, reporter, dumper, store


def test_manifest_covers_the_five_ledger_tables() -> None:
    assert [name for name, _o, _k in LEDGER_TABLES] == [
        "work_ledger_rows",
        "work_ledger_state",
        "ledger_line_citation",
        "work_ledger_seq_conflicts",
        "work_ledger_latest",
    ]


def test_verified_run_prunes_and_reports_once_without_an_alert() -> None:
    result, reporter, _dumper, store = _run()
    assert result.outcome is EnumDailyOutcome.VERIFIED
    assert result.ok
    assert not result.alert
    assert store.pruned_keep == 7
    assert result.pruned == ("20261213T210000Z",)
    assert reporter.reports == [result]


def test_restored_copy_with_one_row_missing_raises_the_alert() -> None:
    result, reporter, _d, _s = _run(
        restorer=FakeRestorer(drop_row_of="work_ledger_rows")
    )
    assert result.outcome is EnumDailyOutcome.RESTORE_MISMATCH
    assert not result.ok
    assert result.alert
    assert any("work_ledger_rows" in line for line in result.mismatches)
    assert reporter.reports == [result]


@pytest.mark.parametrize("table", [name for name, _o, _k in LEDGER_TABLES])
def test_one_row_missing_from_any_table_is_caught(table: str) -> None:
    result, _r, _d, _s = _run(restorer=FakeRestorer(drop_row_of=table))
    assert result.outcome is EnumDailyOutcome.RESTORE_MISMATCH
    assert any(line.startswith(table) for line in result.mismatches)


def test_a_different_newest_row_or_a_missing_table_is_a_mismatch() -> None:
    newest, *_ = _run(restorer=FakeRestorer(newest_of="work_ledger_latest"))
    assert newest.outcome is EnumDailyOutcome.RESTORE_MISMATCH
    gone, *_ = _run(restorer=FakeRestorer(drop_table="ledger_line_citation"))
    assert gone.outcome is EnumDailyOutcome.RESTORE_MISMATCH
    assert any("not in the restored copy" in line for line in gone.mismatches)


def test_find_mismatches_is_empty_for_equal_facts() -> None:
    assert find_mismatches(FACTS, FACTS) == ()


def test_same_host_is_refused_before_anything_is_dumped() -> None:
    result, reporter, dumper, _s = _run(source_host="DB1.lab", store_host="db1")
    assert result.outcome is EnumDailyOutcome.REFUSED_SAME_HOST
    assert dumper.calls == 0
    assert result.alert
    assert len(reporter.reports) == 1


def test_low_space_is_refused_before_anything_is_dumped() -> None:
    result, _r, dumper, _s = _run(store=FakeStore(free=10))
    assert result.outcome is EnumDailyOutcome.REFUSED_LOW_SPACE
    assert dumper.calls == 0


def test_dump_failure_is_typed_and_alerts() -> None:
    result, reporter, *_ = _run(dumper=FakeDumper(fail=True))
    assert result.outcome is EnumDailyOutcome.DUMP_FAILED
    assert result.alert
    assert len(reporter.reports) == 1


def test_a_dump_that_differs_on_the_store_host_is_a_transfer_mismatch() -> None:
    result, *_ = _run(store=FakeStore(digest=("b" * 64, 4096)))
    assert result.outcome is EnumDailyOutcome.TRANSFER_MISMATCH
    short, *_ = _run(store=FakeStore(digest=(SHA, 100)))
    assert short.outcome is EnumDailyOutcome.TRANSFER_MISMATCH


def test_restore_crash_is_typed_and_alerts() -> None:
    result, *_ = _run(restorer=FakeRestorer(crash=True))
    assert result.outcome is EnumDailyOutcome.RESTORE_FAILED
    assert result.alert


def test_a_failed_prune_leaves_the_run_verified_and_says_so() -> None:
    result, *_ = _run(store=FakeStore(fail_prune=True))
    assert result.ok
    assert "not pruned" in result.detail
