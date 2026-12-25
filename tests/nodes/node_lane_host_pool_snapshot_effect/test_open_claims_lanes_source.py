# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool snapshot counts running lanes from the ledger node's open-claims answer, not from the raw rows of the lookback (OMN-24417).

Measured on h053 on 2026-11-14: the lane rows read (TERMINAL, RELEASE and CLAIM rows of a six hour window, about two thousand rows) was refused by the
ledger node ("the rows answer would be 1095380 bytes against the bound of 917516 bytes") or ran past the 30 s read limit (TimeoutExpired), and the
pass ended failed with lanes_unread and hosts 0, as the Mac unit did. One open-claims query with claims_since answered 53 open claims, each with its host.

Golden: the answer's OPEN-CLAIM lines count per host (a lane once, a claim with no host skipped, both pages of a cursor read), the shipped redpanda
profile wires the source through the real bus read command route, and the real handler records the counts. Error: an answer error, a cursor that does
not advance, a refused read command and an unset command variable end in the typed lanes_unread failure or a refused wiring. Failing controls: the rows
read of the same stub is refused where the open-claims read answers; an overlay naming both reads, or neither, is refused.
"""

from __future__ import annotations

import json
import shlex
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.models.model_work_ledger_reader import ModelPointAnswer
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_ports import (
    InMemoryPoolSnapshotPublisher,
    InMemoryPoolSnapshotStore,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_sources import (
    LedgerOpenClaimsLanesSource,
    LedgerRunningLanesSource,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_wiring import (
    build_pool_snapshot_ports,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.snapshot_errors import (
    PoolSnapshotReadTimedOutError,
    PoolSnapshotSourceError,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot import (
    EnumPoolSnapshotFailureReason,
    EnumPoolSnapshotStatus,
    ModelPoolSnapshotFailedEvent,
    ModelPoolSnapshotResult,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot_overlay import (
    ModelPoolSnapshotOverlay,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerRowSource,
)
from tests.nodes.node_lane_host_pool_snapshot_effect.pool_inputs import (
    T0,
    accounts,
    advertisement,
    handler,
    host_row,
    overlay,
    pool_request,
)

pytestmark = pytest.mark.unit

PROFILE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lane_host_pool_snapshot_effect/overlay.redpanda.example.yaml"
)


def _claim(lane: str, host: str) -> str:
    return (
        f"OPEN-CLAIM lane={lane} claim=2026-11-14T08:00:00Z db:1 ticket=OMN-1 newest-row=2026-11-14T08:30:00Z "
        f"kind=STATUS age=30m rows=3 host={host} run=none leases=none liveness=unknown"
    )


_HEADER = "open-claims since=2026-11-14T03:00:00Z claims=5 open=5 ledger-newest=2026-11-14T08:50:00Z now=2026-11-14T09:00:00Z"


class ScriptedPointRead:
    """A point read answering one scripted answer per call, and logging each query."""

    def __init__(self, *answers: ModelPointAnswer) -> None:
        self._answers = list(answers)
        self.queries: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.queries.append(query)
        return self._answers.pop(0)


def test_golden_open_claims_count_per_host_over_two_pages() -> None:
    read = ScriptedPointRead(
        ModelPointAnswer(
            lines=(
                _HEADER,
                _claim("lane-a", "h1"),
                _claim("lane-b", "h1"),
                _claim("lane-n", "none"),
            ),
            next_cursor="c2",
        ),
        ModelPointAnswer(lines=(_claim("lane-a", "h2"), _claim("lane-c", "h2"))),
    )
    counts = LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0)
    # lane-a counts once (its first claim line wins), lane-n names no host, the header line is no claim
    assert counts == {"h1": 2, "h2": 1}
    assert [q.query for q in read.queries] == ["open-claims", "open-claims"]
    assert [q.cursor for q in read.queries] == [None, "c2"]
    assert all(q.claims_since == T0 - timedelta(hours=6) for q in read.queries)


def test_error_an_answer_error_is_a_source_error_naming_the_cause() -> None:
    read = ScriptedPointRead(
        ModelPointAnswer(error="read-command-failed:TimeoutExpired")
    )
    with pytest.raises(
        PoolSnapshotSourceError,
        match="ledger open claims unread: read-command-failed:TimeoutExpired",
    ):
        LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0)


def test_error_a_read_the_command_ended_on_its_bus_limit_is_a_timed_out_read() -> None:
    """OMN-27528: the read command exits 1 with ``Work-ledger read refused (TimeoutError)`` when the bus did not answer in time.

    That is a slow read like the subprocess limit's TimeoutExpired, so the last good open claims cover it and the pass is not failed."""
    read = ScriptedPointRead(
        ModelPointAnswer(
            error="read-command-exit-1:Error: Work-ledger read refused (TimeoutError): no answer"
        )
    )
    with pytest.raises(PoolSnapshotReadTimedOutError):
        LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0)


def test_error_a_refusal_that_is_not_a_timeout_stays_a_source_error() -> None:
    read = ScriptedPointRead(
        ModelPointAnswer(
            error="read-command-exit-1:Error: Work-ledger read refused (WorkLedgerQueryError): bad request"
        )
    )
    with pytest.raises(PoolSnapshotSourceError) as raised:
        LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0)
    assert not isinstance(raised.value, PoolSnapshotReadTimedOutError)


def test_error_a_cursor_that_does_not_advance_is_refused_not_followed_forever() -> None:
    read = ScriptedPointRead(
        ModelPointAnswer(lines=(_claim("lane-a", "h1"),), next_cursor="c2"),
        ModelPointAnswer(lines=(_claim("lane-b", "h1"),), next_cursor="c2"),
    )
    with pytest.raises(PoolSnapshotSourceError, match="did not advance"):
        LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0)
    assert len(read.queries) == 2


_STUB = """
import json, sys
request = json.loads(sys.stdin.read())
with open({log!r}, "a") as handle:
    handle.write(json.dumps(request) + "\\n")
if request["query"] != "open-claims":
    sys.stderr.write("Error: Work-ledger read refused (WorkLedgerQueryError): the rows answer would be over the bound\\n")
    sys.exit(1)
lines = {lines!r}
print(json.dumps({{"correlation_id": request["correlation_id"], "query": "open-claims", "status": "ok", "matched": len(lines), "lines": lines, "next_cursor": None}}))
"""


def _command(tmp_path: Path) -> tuple[str, Path]:
    log = tmp_path / "requests.jsonl"
    lines = [
        _HEADER,
        _claim("lane-a", "h1"),
        _claim("lane-b", "h1"),
        _claim("lane-c", "h2"),
    ]
    script = _STUB.format(log=str(log), lines=lines)
    return shlex.join([sys.executable, "-c", script]), log


def _open_claims_profile() -> ModelPoolSnapshotOverlay:
    return ModelPoolSnapshotOverlay.model_validate(
        yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    )


def test_golden_the_shipped_profile_wires_the_open_claims_read_through_the_bus_read_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    command, log = _command(tmp_path)
    ports = build_pool_snapshot_ports(
        _open_claims_profile(),
        environ={
            "EXAMPLE_LEDGER_READ_COMMAND": command,
            "ONEX_REGISTRY_ROOT": "/declared/registry",
        },
        publisher=InMemoryPoolSnapshotPublisher(),
    )
    assert isinstance(ports.lanes, LedgerOpenClaimsLanesSource)
    assert ports.lanes.running_lanes(T0) == {"h1": 2, "h2": 1}
    request = json.loads(log.read_text().splitlines()[0])
    assert request["query"] == "open-claims"
    assert request["claims_since"] == (T0 - timedelta(hours=6)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    assert request["correlation_id"]


def test_error_wiring_refuses_an_unset_read_command_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    with pytest.raises(ValueError, match="open_claims_read route refused"):
        build_pool_snapshot_ports(
            _open_claims_profile(),
            environ={"ONEX_REGISTRY_ROOT": "/declared/registry"},
            publisher=InMemoryPoolSnapshotPublisher(),
        )


def _chain(
    lanes_source: object,
    store: InMemoryPoolSnapshotStore,
    publisher: InMemoryPoolSnapshotPublisher,
):
    h = handler(
        ads=(advertisement("h1"), advertisement("h2")),
        rows=(host_row("h1"), host_row("h2")),
        accs=(accounts("h1"), accounts("h2")),
        store=store,
        publisher=publisher,
        at=T0,
    )
    h._lanes_source = lanes_source
    return h


def test_golden_chain_open_claims_become_used_slots_on_the_recorded_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OMNIBASE_PATH", str(tmp_path))
    command, _ = _command(tmp_path)
    ports = build_pool_snapshot_ports(
        _open_claims_profile(),
        environ={
            "EXAMPLE_LEDGER_READ_COMMAND": command,
            "ONEX_REGISTRY_ROOT": "/declared/registry",
        },
        publisher=InMemoryPoolSnapshotPublisher(),
    )
    store, publisher = InMemoryPoolSnapshotStore(), InMemoryPoolSnapshotPublisher()
    result = _chain(ports.lanes, store, publisher).handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    by_host = {row.host: row for row in result.record.hosts}
    assert by_host["h1"].running_lanes == 2
    assert by_host["h2"].running_lanes == 1
    assert [topic for topic, _ in publisher.published] == [overlay().snapshot_topic]


def test_error_chain_an_unreadable_open_claims_answer_ends_failed_with_lanes_unread() -> (
    None
):
    read = ScriptedPointRead(ModelPointAnswer(error="read-command-exit-1"))
    store, publisher = InMemoryPoolSnapshotStore(), InMemoryPoolSnapshotPublisher()
    result = _chain(LedgerOpenClaimsLanesSource(read, 6), store, publisher).handle(
        pool_request()
    )
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.LANES_UNREAD
    assert store.snapshot is None
    assert store.record is None
    assert len(publisher.published) == 1
    topic, event = publisher.published[0]
    assert topic == overlay().failed_topic
    assert isinstance(event, ModelPoolSnapshotFailedEvent)
    assert "ledger open claims unread: read-command-exit-1" in event.detail


def test_failing_control_the_rows_read_of_the_same_command_is_refused_where_open_claims_answer(
    tmp_path: Path,
) -> None:
    command, _ = _command(tmp_path)
    rows = LedgerRunningLanesSource(
        CommandLedgerRowSource(shlex.split(command), 30, 20000), 6
    )
    with pytest.raises(
        PoolSnapshotSourceError, match="read-command-exit-1:WorkLedgerQueryError"
    ):
        rows.running_lanes(T0)


def test_failing_control_an_overlay_naming_both_reads_or_neither_is_refused() -> None:
    document = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    neither = {k: v for k, v in document.items() if k != "open_claims_read"}
    with pytest.raises(
        ValueError, match="names one of ledger_read or open_claims_read"
    ):
        ModelPoolSnapshotOverlay.model_validate(neither)
    both = {
        **document,
        "ledger_read": {
            "route": "command",
            "command_env": "X",
            "timeout_seconds": 30,
            "row_limit": 20000,
        },
    }
    with pytest.raises(
        ValueError, match="names one of ledger_read or open_claims_read"
    ):
        ModelPoolSnapshotOverlay.model_validate(both)
    only_rows = {k: v for k, v in both.items() if k != "open_claims_read"}
    assert ModelPoolSnapshotOverlay.model_validate(only_rows).open_claims_read is None


# One timed-out open-claims read keeps the last good open claims (OMN-27381).
# Measured 2026-12-11: 120 of the last 400 snapshot runs took one TimeoutExpired on the open-claims read; each voided the whole record and
# the lab-fill tick refused 214 passes (exit 69) against the snapshot's freshness bound.


def _previous_record(store: InMemoryPoolSnapshotStore, at: object) -> None:
    good = ScriptedPointRead(
        ModelPointAnswer(
            lines=(
                _HEADER,
                _claim("lane-a", "h1"),
                _claim("lane-b", "h1"),
                _claim("lane-c", "h2"),
            )
        )
    )
    first = _chain(
        LedgerOpenClaimsLanesSource(good, 6), store, InMemoryPoolSnapshotPublisher()
    )
    assert first.handle(pool_request()).status is EnumPoolSnapshotStatus.WRITTEN


def test_golden_one_timeout_on_the_open_claims_read_still_writes_the_record_from_the_last_good_claims() -> (
    None
):
    store, publisher = InMemoryPoolSnapshotStore(), InMemoryPoolSnapshotPublisher()
    _previous_record(store, T0)
    timed_out = ScriptedPointRead(
        ModelPointAnswer(error="read-command-failed:TimeoutExpired")
    )
    result = _chain(LedgerOpenClaimsLanesSource(timed_out, 6), store, publisher).handle(
        pool_request()
    )
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    by_host = {row.host: row for row in result.record.hosts}
    assert by_host["h1"].running_lanes == 2
    assert by_host["h2"].running_lanes == 1
    assert "last-good-open-claims" in result.record.provenance
    assert store.record is result.record
    # The record is published, then one failure record names the slow step (OMN-23664).
    assert [t for t, _ in publisher.published] == [
        overlay().snapshot_topic,
        overlay().failed_topic,
    ]


def test_error_a_timeout_with_no_last_good_record_writes_the_snapshot_with_the_open_claims_unread() -> (
    None
):
    # OMN-23664: a pass that wrote nothing left the readers a stale record for as long as the read stayed slow.
    store, publisher = InMemoryPoolSnapshotStore(), InMemoryPoolSnapshotPublisher()
    timed_out = ScriptedPointRead(
        ModelPointAnswer(error="read-command-failed:TimeoutExpired")
    )
    result = _chain(LedgerOpenClaimsLanesSource(timed_out, 6), store, publisher).handle(
        pool_request()
    )
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    assert "ledger-open-claims(unread)" in result.record.provenance
    assert all(
        (row.refusal or "").startswith("open-claims-unread")
        for row in result.record.hosts
    )
    assert store.record is result.record


def _timed_out_pass(
    store: InMemoryPoolSnapshotStore, at: datetime
) -> ModelPoolSnapshotResult:
    h = handler(
        ads=(
            advertisement("h1", advertised_at=at),
            advertisement("h2", advertised_at=at),
        ),
        rows=(host_row("h1"), host_row("h2")),
        accs=(accounts("h1"), accounts("h2")),
        store=store,
        at=at,
    )
    h._lanes_source = LedgerOpenClaimsLanesSource(
        ScriptedPointRead(ModelPointAnswer(error="read-command-failed:TimeoutExpired")),
        6,
    )
    return h.handle(pool_request())


def test_golden_a_hung_open_claims_read_past_the_snapshot_bound_still_writes_from_the_last_good_claims() -> (
    None
):
    # The record is older than snapshot_max_age_seconds (three ticks) after one failed pass, yet the claims it carries are still inside
    # the open-claims bound: the pass writes instead of failing every tick after the first lapse (OMN-27381, measured 2026-12-11).
    store = InMemoryPoolSnapshotStore()
    _previous_record(store, T0)
    late = T0 + timedelta(seconds=overlay().snapshot_max_age_seconds + 1)
    result = _timed_out_pass(store, late)
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    by_host = {row.host: row for row in result.record.hosts}
    assert by_host["h1"].running_lanes == 2
    assert "last-good-open-claims" in result.record.provenance


def test_error_the_last_good_claims_are_carried_only_for_the_open_claims_bound_across_fallback_writes() -> (
    None
):
    store = InMemoryPoolSnapshotStore()
    _previous_record(store, T0)
    bound = overlay().open_claims_last_good_max_age_seconds
    step = overlay().snapshot_max_age_seconds - 10
    at = T0
    # Each fallback write refreshes read_at, never the claims' own read time.
    while (at - T0).total_seconds() + step <= bound:
        at += timedelta(seconds=step)
        assert _timed_out_pass(store, at).status is EnumPoolSnapshotStatus.WRITTEN
    at += timedelta(seconds=step)
    result = _timed_out_pass(store, at)
    # Past the bound the claims no longer stand in: the snapshot is still written, its open-claims part marked unread (OMN-23664).
    assert result.status is EnumPoolSnapshotStatus.WRITTEN
    assert result.record is not None
    assert "ledger-open-claims(unread)" in result.record.provenance
    assert result.record.open_claims_read_at == T0


def test_failing_control_a_non_timeout_answer_error_is_not_masked_by_the_last_good_claims() -> (
    None
):
    store = InMemoryPoolSnapshotStore()
    _previous_record(store, T0)
    result = _chain(
        LedgerOpenClaimsLanesSource(
            ScriptedPointRead(ModelPointAnswer(error="read-command-exit-1")), 6
        ),
        store,
        InMemoryPoolSnapshotPublisher(),
    ).handle(pool_request())
    assert result.status is EnumPoolSnapshotStatus.FAILED
    assert result.failure_reason is EnumPoolSnapshotFailureReason.LANES_UNREAD


# The 2026-12-16T04:45Z reading from the ledger copy: 48 open CLAIMs named a host, 26 of them had a ledger row inside 45 minutes,
# 22 had none (the lanes died when the Mac login lapsed about 02:40Z). The fill counted all 48 as running and read its room as 4.
_RECORDED_NOW = datetime.fromisoformat("2026-12-16T04:45:00+00:00")
_RECORDED_LIVE = {"host-a": 11, "host-b": 8, "host-c": 5, "host-d": 2}
_RECORDED_DEAD = {"host-a": 13, "host-b": 5, "host-c": 2, "host-d": 2}


def _claim_at(lane: str, host: str, newest_minutes_ago: int) -> str:
    newest = (_RECORDED_NOW - timedelta(minutes=newest_minutes_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return (
        f"OPEN-CLAIM lane={lane} claim=2026-12-16T01:00:00Z db:1 ticket=OMN-1 newest-row={newest} "
        f"kind=STATUS age={newest_minutes_ago}m rows=3 host={host} run=none leases=none liveness=unknown"
    )


def _recorded_lines() -> tuple[str, ...]:
    lines = [_HEADER]
    for host, n in _RECORDED_LIVE.items():
        lines += [_claim_at(f"live-{host}-{i}", host, 10 + i) for i in range(n)]
    for host, n in _RECORDED_DEAD.items():
        lines += [_claim_at(f"dead-{host}-{i}", host, 60 + 20 * i) for i in range(n)]
    return tuple(lines)


def test_golden_a_claim_with_no_row_in_45_minutes_is_not_a_running_lane() -> None:
    read = ScriptedPointRead(ModelPointAnswer(lines=_recorded_lines()))
    counts = LedgerOpenClaimsLanesSource(read, 6).running_lanes(_RECORDED_NOW)
    assert counts == _RECORDED_LIVE
    assert sum(counts.values()) == 26


def test_control_the_recorded_open_claims_without_a_liveness_bound_count_all_48() -> (
    None
):
    read = ScriptedPointRead(ModelPointAnswer(lines=_recorded_lines()))
    counts = LedgerOpenClaimsLanesSource(
        read, 6, liveness_max_age_seconds=None
    ).running_lanes(_RECORDED_NOW)
    assert sum(counts.values()) == 48


def test_boundary_a_row_exactly_45_minutes_old_still_counts_and_46_does_not() -> None:
    read = ScriptedPointRead(
        ModelPointAnswer(
            lines=(
                _HEADER,
                _claim_at("edge-in", "h1", 45),
                _claim_at("edge-out", "h1", 46),
            )
        )
    )
    assert LedgerOpenClaimsLanesSource(read, 6).running_lanes(_RECORDED_NOW) == {
        "h1": 1
    }


def test_error_a_claim_line_with_no_newest_row_is_not_counted_as_live() -> None:
    line = _claim("lane-x", "h1").replace("newest-row=2026-11-14T08:30:00Z ", "")
    read = ScriptedPointRead(ModelPointAnswer(lines=(_HEADER, line)))
    assert LedgerOpenClaimsLanesSource(read, 6).running_lanes(T0) == {}
