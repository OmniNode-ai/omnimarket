# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger-projection-stale condition: the newest stored row read from the live source is not older than the bound
(OMN-24400, OMN-28167). A source that cannot be read is a breach, never silence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.models.lab_alarm_delivery import ModelLabAlarm
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerLateWriter,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusProjectionNewest,
    work_ledger_query_topics,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
    InMemoryProjectionNewest,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_work_ledger_projection_stale import (
    CONDITION,
    HandlerWorkLedgerProjectionStale,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_work_ledger_projection_stale import (
    EnumWorkLedgerProjectionStaleFault,
    EnumWorkLedgerProjectionStaleOutcome,
    ModelWorkLedgerProjectionStaleCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelLabAlarmOverlay,
    ModelWorkLedgerProjectionStaleSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import ProjectionUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm import (
    build_work_ledger_projection_stale_handler,
    run_work_ledger_projection_stale,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_CLOCK = datetime(2026, 11, 12, 4, 0, tzinfo=UTC)
_NAME = "example.work_ledger_rows"
_SUBJECT = f"work-ledger-projection:{_NAME}"
_BOUND = 1800


def _settings(
    persist_runs: int = 1, store_delay: float | None = None
) -> ModelWorkLedgerProjectionStaleSettings:
    return ModelWorkLedgerProjectionStaleSettings(
        max_store_delay_seconds=store_delay,
        projection_name=_NAME,
        max_lag_seconds=_BOUND,
        projection_window_seconds=86400,
        timeout_seconds=30,
        persistence=ModelConditionPersistence(
            persist_runs=persist_runs,
            streak_path=".onex_state/lab-alarm/work-ledger-projection-streaks.json",
        ),
    )


def _command(
    *,
    write: bool = True,
    fault: EnumWorkLedgerProjectionStaleFault = EnumWorkLedgerProjectionStaleFault.NONE,
) -> ModelWorkLedgerProjectionStaleCommand:
    return ModelWorkLedgerProjectionStaleCommand(
        correlation_id="projection-1", write=write, fault=fault
    )


class _NoLoginSource(InMemoryProjectionNewest):
    def newest(self, since: datetime) -> datetime | None:
        raise RuntimeError("no broker login on this host")


class _Rig:
    def __init__(
        self,
        row_age_seconds: float | None = 60,
        *,
        persist_runs: int = 1,
        deliver: bool = True,
        projection: InMemoryProjectionNewest | None = None,
        store_delay: float | None = None,
    ) -> None:
        self.projection = projection or InMemoryProjectionNewest(
            newest=None
            if row_age_seconds is None
            else _CLOCK - timedelta(seconds=row_age_seconds)
        )
        self.streaks = InMemoryGrowthStreaks()
        self.channel = InMemoryAlarmChannel()
        self.alarm_ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.alarm_ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: _CLOCK,
        )
        self.handler = HandlerWorkLedgerProjectionStale(
            settings=_settings(persist_runs, store_delay),
            projection=self.projection,
            streaks=self.streaks,
            delivery=delivery if deliver else None,
            clock=lambda: _CLOCK,
        )


def test_work_ledger_projection_stale_golden_chain() -> None:
    """A newest stored row inside its bound reads OK with the chain started then completed; an old one alarms,
    delivers once through the delivery double, and the next OK ends the episode."""
    topics = load_topics()
    rig = _Rig(row_age_seconds=60)
    golden = rig.handler.handle(_command())
    assert golden.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert golden.alarms == ()
    assert golden.failure == ""
    assert "not a liveness statement" in golden.evidence
    assert [t for t, _ in events_for(golden, topics)] == [
        topics["work_ledger_projection_stale_run_started"],
        topics["work_ledger_projection_stale_run_completed"],
    ]
    rig.projection.newest_row = _CLOCK - timedelta(seconds=_BOUND + 1)
    breach = rig.handler.handle(_command())
    assert breach.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    [alarm] = breach.alarms
    assert alarm.startswith(f"{_SUBJECT}: ")
    assert f"is {_BOUND + 1}s old" in alarm
    assert breach.delivery == (
        f"{CONDITION}:{_SUBJECT} channel=delivered ledger=delivered",
    )
    [(_, text)] = rig.channel.posts
    assert _NAME in text
    rig.projection.newest_row = _CLOCK
    ok = rig.handler.handle(_command())
    assert ok.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert rig.streaks.streaks == {}, "the OK run cleared the streak"


def test_an_unreadable_live_source_is_itself_an_alarm() -> None:
    """A source that cannot be read alarms and is delivered, never INDETERMINATE and never OK."""
    topics = load_topics()
    rig = _Rig()
    rig.projection.error = "the query node gave no answer"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    [alarm] = result.alarms
    assert "could not be read" in alarm
    assert "the query node gave no answer" in alarm
    assert result.reasons == ("projection-unreadable",)
    assert len(rig.channel.posts) == 1
    assert [t for t, _ in events_for(result, topics)][-1] == topics[
        "work_ledger_projection_stale_run_failed"
    ]


def test_a_source_that_raises_any_error_is_unreadable() -> None:
    rig = _Rig(projection=_NoLoginSource())
    result = rig.handler.handle(_command())
    assert result.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    assert "RuntimeError" in result.alarms[0]


def test_work_ledger_projection_stale_a_failed_delivery_is_named() -> None:
    rig = _Rig(row_age_seconds=_BOUND + 600)
    rig.alarm_ledger.refuse = "ledger host unreachable"
    failed = rig.handler.handle(_command())
    assert "delivery-failed" in failed.failure
    assert "ledger host unreachable" in failed.failure


def test_work_ledger_projection_stale_failing_control() -> None:
    """The bound in the overlay is what alarms: an age of exactly the bound reads OK and one second over
    alarms; an empty window alarms; persist_runs 3 gives OK on runs 1 and 2 and ALARM on run 3,
    and a good read in between resets the streak."""
    at_bound = _Rig(row_age_seconds=_BOUND).handler.handle(_command())
    assert at_bound.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    over = _Rig(row_age_seconds=_BOUND + 1).handler.handle(_command())
    assert over.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    empty = _Rig(row_age_seconds=None).handler.handle(_command())
    assert empty.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    assert "holds no row since" in empty.alarms[0]
    rig = _Rig(row_age_seconds=_BOUND + 1, persist_runs=3)
    first = rig.handler.handle(_command())
    assert first.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert first.reasons == (f"waiting:{_SUBJECT}: run 1 of 3",)
    second = rig.handler.handle(_command())
    assert second.reasons == (f"waiting:{_SUBJECT}: run 2 of 3",)
    rig.projection.newest_row = _CLOCK
    reset = rig.handler.handle(_command())
    assert reset.reasons == ()
    assert rig.streaks.streaks == {}
    rig.projection.newest_row = _CLOCK - timedelta(seconds=_BOUND + 1)
    rig.handler.handle(_command())
    rig.handler.handle(_command())
    third = rig.handler.handle(_command())
    assert third.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    assert third.reasons == ()


def test_work_ledger_projection_stale_seam() -> None:
    """The alarm line splits into a valid ModelLabAlarm the real delivery accepts, and every topic the
    handler emits is declared in the contract's topics and externally_consumed_topics."""
    rig = _Rig(row_age_seconds=_BOUND + 1)
    result = rig.handler.handle(_command())
    [alarm] = result.alarms
    subject, separator, detail = alarm.partition(": ")
    assert separator == ": "
    assert subject == _SUBJECT
    assert ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail).detail
    assert rig.channel.posts, "the real delivery handler took the alarm"
    topics = load_topics()
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    emitted = {t for t, _ in events_for(result, topics)}
    assert emitted <= set(contract["topics"].values())
    assert emitted <= set(contract["externally_consumed_topics"])


def test_work_ledger_projection_stale_asks_the_source_from_the_window_start() -> None:
    rig = _Rig()
    rig.handler.handle(_command())
    assert rig.projection.since_calls == [_CLOCK - timedelta(seconds=86400)]


def test_work_ledger_projection_stale_a_probe_keeps_no_streak_and_a_write_does() -> (
    None
):
    rig = _Rig(row_age_seconds=_BOUND + 1, persist_runs=3)
    rig.handler.handle(_command(write=False))
    assert rig.streaks.streaks == {}
    assert rig.channel.posts == []
    rig.handler.handle(_command())
    assert rig.streaks.streaks == {_SUBJECT: 1}
    rig.projection.error = "no answer"
    rig.handler.handle(_command())
    assert rig.streaks.streaks == {_SUBJECT: 2}, "an unreadable run counts as a breach"


def test_work_ledger_projection_stale_a_drill_alarms_without_reading_or_delivering() -> (
    None
):
    rig = _Rig()
    result = rig.handler.handle(
        _command(fault=EnumWorkLedgerProjectionStaleFault.PROJECTION_BEHIND)
    )
    assert result.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    assert rig.projection.since_calls == []
    assert rig.channel.posts == []
    assert rig.streaks.streaks == {}
    assert result.delivery == ()


def _example_raw() -> dict[str, object]:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_work_ledger_projection_stale_overlay_loads_without_the_block() -> None:
    raw = _example_raw()
    assert ModelLabAlarmOverlay.model_validate(raw).work_ledger_projection_stale
    del raw["work_ledger_projection_stale"]
    assert ModelLabAlarmOverlay.model_validate(raw).work_ledger_projection_stale is None


def test_work_ledger_projection_stale_verb_refuses_an_overlay_without_the_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = _example_raw()
    del raw["work_ledger_projection_stale"]
    code = run_work_ledger_projection_stale(
        "work-ledger-projection-stale",
        EnumWorkLedgerProjectionStaleFault.NONE,
        overlay=ModelLabAlarmOverlay.model_validate(raw),
    )
    assert code == 1
    assert "no work_ledger_projection_stale block" in capsys.readouterr().err


def test_work_ledger_projection_stale_cli_exit_codes_follow_the_outcome() -> None:
    overlay = ModelLabAlarmOverlay.model_validate(_example_raw())
    rig = _Rig(row_age_seconds=_BOUND + 1)
    lines: list[str] = []

    def run(verb: str) -> int:
        return run_work_ledger_projection_stale(
            verb,
            EnumWorkLedgerProjectionStaleFault.NONE,
            overlay=overlay,
            handler=rig.handler,
            out=lines.append,
        )

    assert run("work-ledger-projection-stale-probe") == 2
    assert any(
        line.startswith("WORK-LEDGER-PROJECTION-STALE outcome=ALARM") for line in lines
    )
    assert any(line.startswith(f"ALARM {_SUBJECT}") for line in lines)
    rig.projection.newest_row = _CLOCK
    assert run("work-ledger-projection-stale") == 0
    rig.projection.error = "no answer"
    assert run("work-ledger-projection-stale") == 2


def test_work_ledger_projection_stale_cli_exits_alarm_when_the_delivery_fails() -> None:
    rig = _Rig(row_age_seconds=_BOUND + 1)
    rig.alarm_ledger.refuse = "ledger host unreachable"
    code = run_work_ledger_projection_stale(
        "work-ledger-projection-stale",
        EnumWorkLedgerProjectionStaleFault.NONE,
        overlay=ModelLabAlarmOverlay.model_validate(_example_raw()),
        handler=rig.handler,
        out=lambda _: None,
    )
    assert code == 2


def test_work_ledger_projection_stale_inmemory_backend_builds_unread_fixtures() -> None:
    overlay = ModelLabAlarmOverlay.model_validate(_example_raw())
    assert overlay.work_ledger_projection_stale is not None
    handler = build_work_ledger_projection_stale_handler(
        overlay, overlay.work_ledger_projection_stale, lambda: _CLOCK
    )
    result = handler.handle(_command(write=False))
    assert result.reasons == (
        "projection-unreadable",
        f"waiting:work-ledger-projection:{overlay.work_ledger_projection_stale.projection_name}: run 1 of 3",
    )


def test_the_settings_load_without_the_keys_of_the_retired_file_comparison() -> None:
    raw = _example_raw()
    block = raw["work_ledger_projection_stale"]
    assert isinstance(block, dict)
    for key in ("ledger_path", "tail_bytes", "row_types", "ledger_source"):
        block.pop(key, None)
    loaded = ModelLabAlarmOverlay.model_validate(raw)
    assert loaded.work_ledger_projection_stale is not None


_LATE_SUBJECT = f"work-ledger-late-rows:{_NAME}"
_DELAY = 60


def _late_source(
    delay_seconds: float, writer: str = "example-writer"
) -> InMemoryProjectionNewest:
    """A fresh newest row and one row stored ``delay_seconds`` after its own time."""
    row_ts = _CLOCK - timedelta(hours=9)
    return InMemoryProjectionNewest(
        newest=_CLOCK - timedelta(seconds=5),
        rows=((writer, row_ts, row_ts + timedelta(seconds=delay_seconds)),),
    )


def test_work_ledger_projection_stale_failing_control_a_late_row_under_a_fresh_newest_row() -> (
    None
):
    """The newest row is fresh and another row was stored hours after its own time: without the store
    delay the run reads OK, with it the run alarms and names the writer and the count."""
    newest_only = _Rig(projection=_late_source(8 * 3600)).handler.handle(_command())
    assert newest_only.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert "late stored rows were not checked" in newest_only.evidence
    rig = _Rig(projection=_late_source(8 * 3600), store_delay=_DELAY)
    result = rig.handler.handle(_command())
    assert result.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith(f"{_LATE_SUBJECT}: ")
    assert "1 rows stored more than 60s" in alarm
    assert "example-writer 1 (worst 28800s)" in alarm
    [(_, text)] = rig.channel.posts
    assert "example-writer" in text


def test_work_ledger_projection_stale_failing_control_the_store_delay_is_the_bound() -> (
    None
):
    at = _Rig(projection=_late_source(_DELAY), store_delay=_DELAY)
    assert (
        at.handler.handle(_command()).outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    )
    over = _Rig(projection=_late_source(_DELAY + 1), store_delay=_DELAY)
    assert (
        over.handler.handle(_command()).outcome
        is EnumWorkLedgerProjectionStaleOutcome.ALARM
    )


def test_work_ledger_projection_stale_late_rows_keep_their_own_streak() -> None:
    rig = _Rig(projection=_late_source(3600), store_delay=_DELAY, persist_runs=2)
    first = rig.handler.handle(_command())
    assert first.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert first.reasons == (f"waiting:{_LATE_SUBJECT}: run 1 of 2",)
    assert rig.streaks.streaks == {_LATE_SUBJECT: 1}
    second = rig.handler.handle(_command())
    assert second.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    rig.projection.rows = ()
    third = rig.handler.handle(_command())
    assert third.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
    assert rig.streaks.streaks == {}


def test_work_ledger_projection_stale_error_chain_unreadable_late_rows() -> None:
    rig = _Rig(projection=_late_source(1), store_delay=_DELAY)
    rig.projection.late_error = "the query node refused"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
    assert result.reasons == ("late-rows-unreadable",)
    assert "the query node refused" in result.alarms[0]


class _LateReader(InMemoryWorkLedgerQueryReader):
    """The query node's reader seam: it records the read and answers one late writer."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[tuple[datetime, float]] = []

    def read_late_writers(
        self, *, since: datetime, until: datetime, over_seconds: float
    ) -> tuple[ModelWorkLedgerLateWriter, ...]:
        self.asked.append((since, over_seconds))
        return (
            ModelWorkLedgerLateWriter(
                writer="example-writer", rows=3, max_delay_seconds=7200
            ),
        )


def _bus_reader(query: HandlerWorkLedgerQuery) -> BusProjectionNewest:
    """The alarm's bus reader answered by the real query handler, both sides through JSON."""
    topics = work_ledger_query_topics()

    def call(request: BaseModel, correlation_id: uuid.UUID) -> ModelScmTerminal:
        parsed = ModelWorkLedgerQueryRequest.model_validate_json(
            request.model_dump_json()
        )
        return ModelScmTerminal(
            receipt=ModelScmBusReceipt(
                correlation_id=correlation_id,
                command_topic=topics.command,
                command_envelope_id=uuid.uuid4(),
                terminal_topic=topics.success,
                terminal_envelope_id=None,
                terminal_partition=0,
                terminal_offset="1",
            ),
            failed=False,
            payload=query.handle(parsed).model_dump(mode="json"),
        )

    return BusProjectionNewest("example-lane", 30, call=call)


def test_work_ledger_projection_stale_seam_late_rows_cross_the_query_node() -> None:
    reader = _LateReader()
    source = _bus_reader(HandlerWorkLedgerQuery(reader=reader, now=lambda: _CLOCK))
    since = _CLOCK - timedelta(days=1)
    [writer] = source.late_writers(since, _DELAY)
    assert (writer.writer, writer.rows) == ("example-writer", 3)
    assert reader.asked == [(since, _DELAY)]


def test_work_ledger_projection_stale_error_chain_a_reader_without_ingest_time() -> (
    None
):
    source = _bus_reader(
        HandlerWorkLedgerQuery(
            reader=InMemoryWorkLedgerQueryReader(), now=lambda: _CLOCK
        )
    )
    with pytest.raises(ProjectionUnreadableError, match="ingest time"):
        source.late_writers(_CLOCK - timedelta(days=1), _DELAY)


def test_work_ledger_projection_stale_seam_an_older_query_node_is_sent_no_new_key() -> (
    None
):
    """The deployed query node refuses an unknown key, so a read of another kind carries none."""
    rows = ModelWorkLedgerQueryRequest(correlation_id=uuid.uuid4(), query="rows")
    assert "stored_delay_over_seconds" not in rows.model_dump(mode="json")
    result = HandlerWorkLedgerQuery(
        reader=InMemoryWorkLedgerQueryReader(), now=lambda: _CLOCK
    ).handle(rows)
    assert "late_writers" not in result.model_dump(mode="json")


def test_work_ledger_projection_stale_a_second_stop_under_a_late_row_posts_again() -> (
    None
):
    """A late-row episode stays open while the newest row stops and recovers, so the second stop posts again."""
    rig = _Rig(projection=_late_source(3600), store_delay=_DELAY)
    rig.handler.handle(_command())
    rig.projection.newest_row = _CLOCK - timedelta(seconds=_BOUND + 1)
    rig.handler.handle(_command())
    rig.projection.newest_row = _CLOCK
    rig.handler.handle(_command())
    rig.projection.newest_row = _CLOCK - timedelta(seconds=_BOUND + 1)
    rig.handler.handle(_command())
    assert sum(1 for _, text in rig.channel.posts if _SUBJECT in text) == 2
    assert sum(1 for _, text in rig.channel.posts if _LATE_SUBJECT in text) == 1


def test_work_ledger_projection_stale_an_unreadable_newest_read_keeps_the_late_episode_open() -> (
    None
):
    """An unreadable newest read under the streak bound does not close the late-row episode."""
    rig = _Rig(projection=_late_source(3600), store_delay=_DELAY, persist_runs=2)
    rig.handler.handle(_command())
    rig.handler.handle(_command())
    original_error = rig.projection.error
    rig.projection.error = "no answer"
    rig.handler.handle(_command())
    rig.projection.error = original_error
    rig.handler.handle(_command())
    assert sum(1 for _, text in rig.channel.posts if _LATE_SUBJECT in text) == 1
