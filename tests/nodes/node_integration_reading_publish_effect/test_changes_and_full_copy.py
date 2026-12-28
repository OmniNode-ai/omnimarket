# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass publishes its changed and removed rows, with a full copy in parts on a declared interval (OMN-26167).

The expected rows always come from the full copy of the same pass, built by the projection compute, never from the
fold under test. Every reader of the two integration topics is run over the published records.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import io
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers import operating_limits
from omnimarket.handlers.floor_projection import (
    FoldedPublication,
    InMemorySnapshotSource,
    fold_publications,
    max_record_bytes,
    publish_envelope,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.integration_reading import ModelIntegrationReadingBatch
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    InMemoryEnvelopePublisher,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers.floor_projection_read_pass import (
    FloorProjectionReadPass,
)
from omnimarket.nodes.node_floor_projection_read_effect.handlers.handler_floor_projection_snapshot_read import (
    HandlerFloorProjectionSnapshotRead,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers import (
    handler_backlog_slice as backlog,
)
from omnimarket.nodes.node_projection_floor_integration.handlers.handler_floor_integration_writer import (
    EnvelopeAssembler,
    projection_from_payload,
)
from omnimarket.nodes.node_prove_running_workflow.handlers.integration_projection_reader import (
    read_integration_batch,
)
from tests.helpers.operating_limits import LimitsStore
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    batch,
    records,
)

pytestmark = pytest.mark.unit

SNAPSHOT = "onex.snapshot.projection.floor-integration.v1"
COUNT = 200
RECORD = "integration_publish_limits"
# The test's own interval, never a fallback for live code.
INTERVAL_S = 10800


def _example(node: str) -> str:
    return (
        resources.files(f"omnimarket.nodes.{node}")
        .joinpath("overlay.example.yaml")
        .read_text()
    )


def _rows(envelope: ModelFloorProjectionEnvelope) -> dict[str, Any]:
    return cast("dict[str, Any]", envelope.payload["rows"])


def _pass(
    hour: int, *, count: int = COUNT, changed: tuple[int, ...] = ()
) -> ModelIntegrationReadingBatch:
    """One pass at ``hour``; every reading keeps its first read time except the ``changed`` ones."""
    base = batch(count, as_of="2026-11-20T00:00:00Z")
    as_of = datetime.fromisoformat(f"2026-11-20T{hour:02d}:00:00+00:00")
    readings = tuple(
        r.model_copy(update={"step": f"step read at {hour}", "read_at": as_of})
        if r.number in changed
        else r
        for r in base.readings
    )
    return base.model_copy(update={"as_of": as_of, "readings": readings})


class _Topic:
    """The records the node's command line has sent to the snapshot topic, and what it reads back from it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.sent: list[ModelFloorProjectionEnvelope] = []
        self._monkeypatch = monkeypatch
        self._home = tmp_path / "home"
        for env, node in (
            ("ONEX_FLOOR_INTEGRATION_OVERLAY", runtime.NODE),
            ("ONEX_FLOOR_PROJECTION_OVERLAY", "node_floor_projection_read_effect"),
        ):
            path = tmp_path / f"{node}.yaml"
            path.write_text(_example(node), encoding="utf-8")
            monkeypatch.setenv(env, str(path))
        monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "no-roots"))
        monkeypatch.setattr(runtime, "load_open_claim_lanes", lambda *_a: frozenset())
        self.store = LimitsStore()
        self.store.records[RECORD] = {"full_copy_interval_s": INTERVAL_S}
        monkeypatch.setattr(operating_limits, "_process_store", lambda: self.store)
        monkeypatch.setattr(
            runtime,
            "build_source",
            lambda *_a: InMemorySnapshotSource({SNAPSHOT: records(self.sent)}),
        )

    def run(
        self, reading_batch: ModelIntegrationReadingBatch, *args: str
    ) -> list[ModelFloorProjectionEnvelope]:
        """One run of the node; the records it sent to the snapshot topic."""
        snapshot, event = InMemoryEnvelopePublisher(), InMemoryEnvelopePublisher()
        self._monkeypatch.setattr(
            runtime,
            "build_publisher",
            lambda _o, _e, topic: snapshot if topic == SNAPSHOT else event,
        )
        self._monkeypatch.setattr(
            "sys.stdin", io.StringIO(reading_batch.model_dump_json())
        )
        assert runtime.main(["--home", str(self._home), *args]) == 0
        assert event.published == snapshot.published
        self.sent.extend(snapshot.published)
        return snapshot.published


def _expected(reading_batch: ModelIntegrationReadingBatch) -> dict[str, Any]:
    return HandlerIntegrationProjection().handle(reading_batch).model_dump(mode="json")


def _rows_of_every_reader(
    published: Sequence[ModelFloorProjectionEnvelope],
) -> list[dict[str, Any]]:
    """The payload each reader of the integration topics ends with, after ``published`` in order."""
    source = InMemorySnapshotSource({SNAPSHOT: records(list(published))})
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "inmemory",
            "read_window_s": 1,
            "projections": {"integration": {"topic": SNAPSHOT, "max_age_s": 9999999}},
        }
    )
    folded = fold_publications(records(list(published)), "integration")
    assert folded.incomplete == ""
    assert folded.envelope is not None

    bundle = asyncio.run(
        FloorProjectionReadPass(source=source, overlay=overlay).handle()
    )
    proving = asyncio.run(
        read_integration_batch(
            source,
            topic=SNAPSHOT,
            projection_id="integration",
            max_age_s=10**9,
            now=folded.envelope.as_of,
        )
    )
    delivered = HandlerFloorProjectionSnapshotRead(overlay=overlay)
    entry = [delivered.handle(envelope) for envelope in published][-1]
    assembler = EnvelopeAssembler()
    written = [
        projection_from_payload(envelope.model_dump(mode="json"), assembler)
        for envelope in published
    ][-1]
    assert written is not None

    return [
        folded.envelope.payload,
        dict(bundle.entries["integration"].payload or {}),
        HandlerIntegrationProjection().handle(proving).model_dump(mode="json"),
        dict(entry.payload or {}),
        written.model_dump(mode="json"),
    ]


def _backlog_rows(published: Sequence[ModelFloorProjectionEnvelope]) -> Any:
    """What the merged-change backlog slice, a reader of the snapshot topic, ends with."""
    overlay = ModelFloorProjectionReadOverlay.model_validate(
        {
            "bus": "inmemory",
            "read_window_s": 1,
            "projections": {"integration": {"topic": SNAPSHOT, "max_age_s": 9999999}},
        }
    )
    cfg = {
        "backlog": {
            "topic": SNAPSHOT,
            "projection_id": "integration",
            "group_prefix": "test",
        }
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            backlog,
            "build_source",
            lambda *_a: InMemorySnapshotSource({SNAPSHOT: records(list(published))}),
        )
        return backlog.projection_rows(cfg, overlay, {})


def _assert_every_reader_holds(
    published: Sequence[ModelFloorProjectionEnvelope],
    reading_batch: ModelIntegrationReadingBatch,
) -> None:
    """``origin`` is left out: the prove-running reader names the publication it read there."""
    expected = _expected(reading_batch)
    for payload in _rows_of_every_reader(published):
        for name in ("as_of", "rows", "counts", "groups"):
            assert payload[name] == expected[name], name
    projection = HandlerIntegrationProjection().handle(reading_batch)
    assert _backlog_rows(published) == {
        key: (str(row.state), row.merged_at, row.title, row.read_at)
        for key, row in projection.rows.items()
    }


def test_a_later_pass_sends_only_the_changed_and_removed_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    (first,) = topic.run(_pass(0))
    assert len(_rows(first)) == COUNT

    second = _pass(1, count=COUNT - 2, changed=(7, 9))
    (change,) = topic.run(second)

    assert set(_rows(change)) == {"omnimarket#7", "omnimarket#9"}
    assert change.payload["removed"] == [
        "omnimarket#199",
        "omnimarket#200",
    ]
    assert len(change.model_dump_json()) < len(first.model_dump_json()) / 5
    _assert_every_reader_holds(topic.sent, second)


def test_changes_chain_over_several_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    topic.run(_pass(1, changed=(7,)))
    third = _pass(2, changed=(7, 11))
    (change,) = topic.run(third)

    assert "omnimarket#11" in _rows(change)
    _assert_every_reader_holds(topic.sent, third)


def test_an_incremental_pass_sends_only_its_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    later = _pass(1, changed=(3,))
    only = later.model_copy(
        update={"readings": tuple(r for r in later.readings if r.number == 3)}
    )

    (change,) = topic.run(only, "--incremental")

    assert set(_rows(change)) == {"omnimarket#3"}
    assert change.payload["removed"] == []


def test_a_full_copy_in_parts_goes_out_on_the_declared_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "100000")
    interval_h = INTERVAL_S // 3600
    topic = _Topic(monkeypatch, tmp_path)
    first = topic.run(_pass(0))
    assert len(first) > 1

    (change,) = topic.run(_pass(interval_h - 1, changed=(7,)))
    assert change.follows is not None

    due = _pass(interval_h, changed=(7, 9))
    full = topic.run(due)
    assert len(full) > 1
    assert all(part.follows is None and part.batch_id for part in full)
    folded = fold_publications(records(topic.sent), "integration")
    assert folded.envelope is not None
    assert folded.envelope.payload == _expected(due)


def test_a_lost_change_is_reported_and_the_next_pass_sends_a_full_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    (lost,) = topic.run(_pass(1, changed=(7,)))
    topic.run(_pass(2, changed=(7, 9)))
    topic.sent.remove(lost)

    folded = fold_publications(records(topic.sent), "integration")
    assert folded.envelope is None
    assert "incomplete" in folded.incomplete

    (full,) = topic.run(_pass(3, changed=(7, 9)))
    assert full.follows is None
    assert len(_rows(full)) == COUNT


def test_each_change_since_the_full_copy_keeps_its_own_key_on_the_compacted_topic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    for hour in range(3):
        topic.run(_pass(hour, changed=(hour + 1,)))
    held: dict[bytes, bytes] = {}

    class Compacted:
        async def publish(self, name: str, key: bytes, value: bytes) -> None:
            held[key] = value

    for envelope in topic.sent:
        asyncio.run(publish_envelope(Compacted(), SNAPSHOT, envelope))

    assert len(held) == 3
    folded = fold_publications(tuple(held.values()), "integration")
    assert folded.envelope is not None
    assert folded.envelope.payload == _expected(_pass(2, changed=(3,)))


def test_an_incremental_pass_retains_what_an_earlier_change_record_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    topic.run(_pass(1, changed=(7,)))
    later = _pass(2, changed=(3,))
    only = later.model_copy(
        update={"readings": tuple(r for r in later.readings if r.number == 3)}
    )

    (change,) = topic.run(only, "--incremental")

    assert set(_rows(change)) == {"omnimarket#3"}
    earlier = {r.number: r for r in _pass(1, changed=(7,)).readings}
    whole = later.model_copy(
        update={
            "readings": tuple(
                earlier[7] if r.number == 7 else r for r in later.readings
            )
        }
    )
    _assert_every_reader_holds(topic.sent, whole)


def test_a_change_over_the_request_limit_goes_out_as_a_full_copy_in_parts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "100000")
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    every = _pass(1, changed=tuple(range(1, COUNT + 1)))

    published = topic.run(every)

    limit = max_record_bytes(runtime._contract()["runtime"]["envelope_headroom_bytes"])
    assert len(published) > 1
    assert all(part.follows is None and part.batch_id for part in published)
    assert max(len(part.model_dump_json().encode()) for part in published) <= limit
    folded = fold_publications(records(topic.sent), "integration")
    assert folded.envelope is not None
    assert folded.envelope.payload == _expected(every)


def test_no_change_record_is_made_for_a_pass_older_than_the_held_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    (first,) = topic.run(_pass(0))
    topic.run(_pass(2, changed=(7,)))
    held = fold_publications(records(topic.sent), "integration")
    older = first.model_copy(update={"as_of": _pass(1).as_of})

    # Imported here so the other cases still run against source that has no change record.
    from omnimarket.handlers.floor_projection import change_publication

    record = change_publication(
        older, held, full_copy_interval_s=10800, max_bytes=10**6
    )

    assert record is None


def test_a_pass_older_than_what_the_topic_holds_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    newest = _pass(2, changed=(7,))
    topic.run(newest)
    snapshot = InMemoryEnvelopePublisher()
    monkeypatch.setattr(runtime, "build_publisher", lambda *_a: snapshot)
    monkeypatch.setattr(
        "sys.stdin", io.StringIO(_pass(1, changed=(9,)).model_dump_json())
    )

    code = runtime.main(["--home", str(tmp_path / "home")])

    assert code == runtime.EXIT_NOT_PUBLISHED
    assert snapshot.published == []
    assert "older than" in capsys.readouterr().err
    _assert_every_reader_holds(topic.sent, newest)
    third = _pass(3, changed=(7,))
    only = third.model_copy(
        update={"readings": tuple(r for r in third.readings if r.number == 7)}
    )
    topic.run(only, "--incremental")
    _assert_every_reader_holds(topic.sent, third)


def test_every_reader_applies_a_change_after_a_full_copy_in_parts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KAFKA_MAX_REQUEST_SIZE", "100000")
    topic = _Topic(monkeypatch, tmp_path)
    assert len(topic.run(_pass(0))) > 1

    second = _pass(1, changed=(7,))
    (change,) = topic.run(second)

    assert change.follows is not None
    _assert_every_reader_holds(topic.sent, second)


@pytest.mark.parametrize("failing", ["build", "read"])
def test_a_whole_pass_that_cannot_read_the_topic_still_sends_a_full_copy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failing: str,
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))

    class Unreadable:
        async def publications(self, name: str) -> tuple[bytes, ...]:
            raise OSError("the topic cannot be read")

    def build(*_a: object) -> Any:
        if failing == "build":
            raise OSError("the source cannot be built")
        return Unreadable()

    monkeypatch.setattr(runtime, "build_source", build)
    later = _pass(1, changed=(7,))

    (full,) = topic.run(later)

    assert full.follows is None
    assert full.payload == _expected(later)
    assert "a full copy goes out" in capsys.readouterr().err


def test_a_lost_change_with_the_time_of_the_next_one_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    topic.run(_pass(1, changed=(7,)))
    (lost,) = topic.run(_pass(1, changed=(7, 9)))
    topic.run(_pass(1, changed=(7, 9, 11)))
    topic.sent.remove(lost)

    folded = fold_publications(records(topic.sent), "integration")

    assert folded.envelope is None
    assert "incomplete" in folded.incomplete


def test_a_change_delivered_twice_or_older_than_the_full_copy_is_not_a_loss(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    newest = _pass(1, changed=(7,))
    (change,) = topic.run(newest)
    twice = [*topic.sent, change]

    folded = fold_publications(records(twice), "integration")

    assert folded.incomplete == ""
    assert folded.envelope is not None
    assert folded.envelope.payload == _expected(newest)

    # A full copy at the same time replaces what the earlier change led to; the earlier change is not missed.
    monkeypatch.setattr(runtime, "build_source", lambda *_a: InMemorySnapshotSource({}))
    again = _pass(1, changed=(9,))
    topic.run(again)

    folded = fold_publications(records(topic.sent), "integration")

    assert folded.incomplete == ""
    assert folded.envelope is not None
    assert folded.envelope.payload == _expected(again)


# The change record itself, on small payloads. Every digest is computed here from the JSON text written out.

NOON = datetime(2026, 11, 20, 12, tzinfo=UTC)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _canonical(payload: Any) -> str:
    return _sha(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _full(hour: int, payload: dict[str, Any], **fields: Any) -> Any:
    return ModelFloorProjectionEnvelope.model_validate(
        {
            "projection_id": "integration",
            "as_of": NOON + timedelta(hours=hour),
            "producer": "writer",
            "payload": payload,
            **fields,
        }
    )


def _state(**rows: int) -> dict[str, Any]:
    return {"note": "n", "rows": dict(rows)}


def _step(
    hour: int, before: dict[str, Any], after: dict[str, Any], seq: int = 1, **over: Any
) -> Any:
    """The change record from ``before`` to ``after``, made without the code under test."""
    old, new = before["rows"], after["rows"]
    payload = {
        "head": {k: v for k, v in after.items() if k != "rows"},
        "rows": {k: v for k, v in new.items() if old.get(k) != v},
        "removed": sorted(set(old) - set(new)),
        **over,
    }
    return _full(
        hour,
        payload,
        follows=_canonical(before),
        state=_canonical(after),
        change_seq=seq,
    )


def _fold(*published: Any) -> FoldedPublication:
    return fold_publications(records(list(published)), "integration")


def _whole(full: Any, hour: int, payload: dict[str, Any], applied: int) -> Any:
    """What a reader holds after ``applied`` changes, the last of them at ``hour``."""
    return FoldedPublication(_full(hour, payload), "", 0, 0, full.as_of, applied)


def _missing(full: Any, hour: int, applied: int = 0, **skipped: int) -> Any:
    held = (NOON + timedelta(hours=hour)).isoformat()
    reason = f"changes after {held} are incomplete: an earlier one is missing"
    return FoldedPublication(
        None, reason, full_as_of=full.as_of, changes=applied, **skipped
    )


def _change(envelope: Any, held: FoldedPublication, **limits: int) -> Any:
    from omnimarket.handlers.floor_projection import change_publication

    given = {"full_copy_interval_s": 10800, "max_bytes": 10**6, **limits}
    return change_publication(envelope, held, **given)


def test_the_change_record_is_this_record() -> None:
    held = FoldedPublication(
        _full(1, {"rows": {"b": 1, "a": 1, "d": 4, "c": 3}, "note": "\u00e9"}),
        full_as_of=NOON,
        changes=4,
    )
    after = _full(
        2, {"rows": {"a": 1, "b": 2, "new": None}, "note": "m"}, producer="second"
    )

    assert _change(after, held).model_dump(mode="json") == {
        "projection_id": "integration",
        "as_of": "2026-11-20T14:00:00Z",
        "producer": "second",
        "payload": {
            "head": {"note": "m"},
            "rows": {"b": 2, "new": None},
            "removed": ["c", "d"],
        },
        # The digest is the bus format: a writer and a reader of two versions have to agree on it.
        "follows": _sha('{"note":"\\u00e9","rows":{"a":1,"b":1,"c":3,"d":4}}'),
        "state": _sha('{"note":"m","rows":{"a":1,"b":2,"new":null}}'),
        "change_seq": 5,
    }


def test_a_full_copy_is_due_three_hours_after_the_last_one_and_not_before() -> None:
    held = FoldedPublication(_full(1, _state(a=1)), full_as_of=NOON)
    due = _full(3, _state(a=2))
    early = due.model_copy(update={"as_of": due.as_of - timedelta(seconds=1)})
    assert _change(due, held) is None
    assert _change(early, held) is not None


def test_a_pass_with_the_time_of_the_held_one_is_a_change() -> None:
    held = FoldedPublication(_full(1, _state(a=1)), full_as_of=NOON)
    assert _change(_full(1, _state(a=2)), held) == _step(1, _state(a=1), _state(a=2))


def test_a_change_goes_out_up_to_the_record_limit_and_not_over_it() -> None:
    held = FoldedPublication(_full(1, _state(a=1)), full_as_of=NOON)
    after = _full(2, _state(a=2, b="\u00e9" * 50))
    size = len(_change(after, held).model_dump_json().encode("utf-8"))
    assert _change(after, held, max_bytes=size) is not None
    assert _change(after, held, max_bytes=size - 1) is None


@pytest.mark.parametrize(
    ("held", "payload"),
    [
        (FoldedPublication(None, full_as_of=NOON), _state(a=2)),
        (FoldedPublication(_full(1, _state(a=1))), _state(a=2)),
        (FoldedPublication(_full(1, {"note": "n"}), full_as_of=NOON), _state(a=2)),
        (FoldedPublication(_full(1, {"rows": ["a"]}), full_as_of=NOON), _state(a=2)),
        (FoldedPublication(_full(1, _state(a=1)), full_as_of=NOON), {"note": "n"}),
        (FoldedPublication(_full(1, _state(a=1)), full_as_of=NOON), {"rows": ["a"]}),
    ],
    ids=["nothing-held", "no-full-copy", "held-no-rows", "held-list", "none", "list"],
)
def test_a_full_copy_goes_out_when_no_change_can_be_told(
    held: FoldedPublication, payload: dict[str, Any]
) -> None:
    assert _change(_full(2, payload), held) is None


def test_the_reader_takes_the_changes_in_whatever_order_they_arrive() -> None:
    a, b, c = _state(a=1, gone=1), _state(a=2), _state(a=2, new=3)
    full = _full(0, a)
    first, second = _step(1, a, b), _step(2, b, c, 2)
    for order in ([full, first, second], [second, first, full], [second, full, first]):
        assert _fold(*order) == _whole(full, 2, c, 2)
    # The record's own names are kept, and the change fields are not.
    other = second.model_copy(update={"producer": "second"})
    read = _fold(full, first, other).envelope
    assert read == _full(2, c, producer="second")


def test_a_pass_that_changed_nothing_is_taken_once() -> None:
    a = _state(a=1)
    full = _full(0, a)
    assert _fold(full, _step(1, a, a)) == _whole(full, 1, a, 1)


def test_two_changes_of_one_state_are_reported_in_either_order() -> None:
    a = _state(a=1)
    full = _full(0, a)
    early, late = _step(1, a, _state(a=2)), _step(2, a, _state(a=3))
    for order in ([full, early, late], [full, late, early]):
        assert _fold(*order) == _missing(full, 1, 1)


def test_a_change_older_than_the_full_copy_is_not_applied_to_it() -> None:
    """The rows may be back at what the old change followed; it must not run again."""
    a, b = _state(a=1), _state(a=2)
    again = _full(3, a)
    published = [_full(1, a), _step(2, a, b), again]
    assert _fold(*published) == _whole(again, 3, a, 0)
    # Nor is an old one that arrives after the full copy a loss.
    assert _fold(again, _step(2, b, _state(a=3), 2)) == _whole(again, 3, a, 0)


def test_a_change_at_the_full_copys_time_counts_by_when_it_arrived() -> None:
    a, b, c = _state(a=1), _state(a=2), _state(a=3)
    full, orphan = _full(0, a), _step(0, b, c, 2)
    assert _fold(orphan, full) == _whole(full, 0, a, 0)
    assert _fold(full, orphan) == _missing(full, 0)


@pytest.mark.parametrize(
    "wrong", ["held-rows", "head", "changed", "removed", "state", "follows"]
)
def test_a_change_that_does_not_fit_what_is_held_is_never_applied(wrong: str) -> None:
    """Only one thing is wrong in each, and the digests are right for all but the last two."""
    before: dict[str, Any] = _state(a=1, x=1)
    after = _state(a=2, x=1)
    over: dict[str, Any] = {}
    if wrong == "held-rows":
        before = {"note": "n", "rows": ["a"]}
    elif wrong == "head":
        over = {"head": ["note"]}
    elif wrong == "changed":
        over = {"rows": [["a", 2]]}
    elif wrong == "removed":
        # Read as a list of keys, this text would remove the row x.
        over, after = {"removed": "x"}, _state(a=2)
    payload = {"head": {"note": "n"}, "rows": {"a": 2}, "removed": [], **over}
    change = _full(
        1,
        payload,
        follows="0" * 64 if wrong == "follows" else _canonical(before),
        state="0" * 64 if wrong == "state" else _canonical(after),
        change_seq=1,
    )
    full = _full(0, before)
    assert _fold(full, change) == _missing(full, 0)

    assembler = EnvelopeAssembler()
    assert assembler.add(full) == (full, "")
    assert assembler.add(change)[0] is None
    # What was held stays held: the right change is still taken after it.
    if wrong != "held-rows":
        good, right = _step(1, before, _state(a=2)), _full(1, _state(a=2))
        assert assembler.add(good) == (right, "")


def test_what_could_not_be_read_is_counted_and_named_in_every_outcome() -> None:
    a = _state(a=1)
    foreign = [_full(0, a, projection_id=name) for name in ("one", "two")]
    change = _step(1, a, _state(a=2))

    def folded(*published: Any) -> FoldedPublication:
        return fold_publications(
            [b"no envelope", *records([*foreign, *published])], "integration"
        )

    count = {"unparsable": 1, "foreign": 2}
    assert folded() == FoldedPublication(None, "", **count)
    assert folded(change) == FoldedPublication(
        None, "the changes are incomplete: no full copy is held", **count
    )
    part = _full(0, {"fragment": "{"}, batch_id="b" * 64, chunk_index=0, chunk_total=2)
    assert folded(part, change) == FoldedPublication(
        None,
        "batch bbbbbbbbbbbb as of 2026-11-20T12:00:00+00:00 is incomplete: 1 of 2 parts",
        **count,
    )
    full = _full(0, a)
    assert folded(full, change) == FoldedPublication(
        _full(1, _state(a=2)), "", full_as_of=full.as_of, changes=1, **count
    )
    assert folded(full, _step(1, _state(a=9), a)) == _missing(full, 0, **count)


def test_a_reader_handed_one_record_at_a_time_holds_each_projection_apart(
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, b, c = _state(a=1), _state(a=2), _state(a=3)
    first, second = _step(1, a, b), _step(2, b, c, 2)
    late = (
        "change 2 as of 2026-11-20T14:00:00+00:00 is incomplete: "
        "the publication it follows is not held"
    )
    assembler = EnvelopeAssembler()
    with caplog.at_level(logging.WARNING):
        assert assembler.add(second) == (None, late)
    assert [(r.name, r.levelname, r.getMessage()) for r in caplog.records] == [
        ("omnimarket.handlers.floor_projection.envelope_parts", "WARNING", late)
    ]
    assert assembler.add(_full(0, a)) == (_full(0, a), "")
    other = _full(0, c, projection_id="other")
    assert assembler.add(other) == (other, "")
    assert assembler.add(second) == (None, late)
    assert assembler.add(first) == (_full(1, b), "")
    assert assembler.add(second) == (_full(2, c), "")


CHANGE = {"follows": "f", "state": "s", "change_seq": 1}


@pytest.mark.parametrize(
    "fields",
    [
        *({k: v for k, v in CHANGE.items() if k != left} for left in CHANGE),
        *({name: value} for name, value in CHANGE.items()),
        {**CHANGE, "batch_id": "b", "chunk_index": 0, "chunk_total": 1},
    ],
)
def test_a_record_that_is_half_a_change_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(
        ValueError,
        match="Value error, a change carries follows, state and change_seq, and is not",
    ):
        _full(0, {}, **fields)


@pytest.mark.parametrize("field", [{"follows": ""}, {"state": ""}, {"change_seq": 0}])
def test_an_empty_name_of_a_state_is_refused(field: dict[str, Any]) -> None:
    assert _full(0, {}, **CHANGE).change_seq == 1
    with pytest.raises(ValueError, match=r"at least 1|greater than or equal to 1"):
        _full(0, {}, **{**CHANGE, **field})


def test_a_full_copy_keeps_the_bytes_it_had_before_there_were_changes() -> None:
    assert set(_full(0, {}).model_dump(mode="json")) == {
        *("projection_id", "as_of", "producer", "payload")
    }
    assert set(_full(0, {}, **CHANGE).model_dump(mode="json")) == {
        *("projection_id", "as_of", "producer", "payload", *CHANGE)
    }


def test_the_key_names_the_change_on_the_compacted_topic_only() -> None:
    from omnimarket.handlers.floor_projection.envelope_publisher import envelope_key

    change = _full(0, {}, **{**CHANGE, "change_seq": 3})
    assert envelope_key(SNAPSHOT, change) == b"integration:change-3"
    event = runtime._contract()["runtime"]["event_topic"]
    assert envelope_key(event, change) == b"integration"
    assert envelope_key(SNAPSHOT, _full(0, {})) == b"integration"


# The command line around it.


def _refused(
    topic: _Topic,
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    reading_batch: ModelIntegrationReadingBatch,
    *args: str,
) -> list[Any]:
    """The journal rows of a run that is refused and publishes nothing."""
    sent = InMemoryEnvelopePublisher()
    monkeypatch.setattr(runtime, "build_publisher", lambda *_a: sent)
    monkeypatch.setattr("sys.stdin", io.StringIO(reading_batch.model_dump_json()))
    journal = home / runtime._contract()["runtime"]["journal_relpath"]
    before = journal.read_text().splitlines() if journal.exists() else []
    assert runtime.main(["--home", str(home), *args]) == runtime.EXIT_NOT_PUBLISHED
    assert sent.published == []
    return [json.loads(r) for r in journal.read_text().splitlines()[len(before) :]]


def test_the_refusal_of_an_older_pass_names_both_times(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(2))
    capsys.readouterr()
    rows = _refused(topic, monkeypatch, tmp_path / "home", _pass(1))
    assert capsys.readouterr().err == (
        "node_integration_reading_publish_effect: ValueError: the pass as of "
        "2026-11-20T01:00:00+00:00 is older than the publication the topic holds as of "
        "2026-11-20T02:00:00+00:00; nothing is published\n"
    )
    assert "integration_publish_failed" in json.dumps(rows[-1])


@pytest.mark.parametrize("failing", ["build", "read", "bus"])
@pytest.mark.parametrize("incremental", [True, False])
def test_an_unread_topic_ends_an_incremental_pass_and_makes_a_whole_one_a_full_copy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failing: str,
    incremental: bool,
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))

    class Unreadable:
        async def publications(self, name: str) -> tuple[bytes, ...]:
            raise OSError("not read")

    def build(*_a: object) -> Any:
        if failing == "build":
            raise OSError("not built")
        return Unreadable()

    reason = {
        "build": "OSError: not built",
        "read": "OSError: not read",
        "bus": "ValueError: integration projection reader and publisher are on different buses",
    }[failing]
    if failing == "bus":
        overlay = tmp_path / "node_floor_projection_read_effect.yaml"
        text = _example("node_floor_projection_read_effect")
        assert "bus_lane: null" in text
        overlay.write_text(text.replace("bus_lane: null", "bus_lane: another"))
    else:
        monkeypatch.setattr(runtime, "build_source", build)
    capsys.readouterr()
    later = _pass(1, changed=(7,))
    if not incremental:
        (full,) = topic.run(later)
        assert full.payload == _expected(later)
        assert capsys.readouterr().err == (
            f"{runtime.NODE}: a full copy goes out: {reason}\n"
        )
        return
    rows = _refused(topic, monkeypatch, tmp_path / "home", later, "--incremental")
    assert capsys.readouterr().err == f"{runtime.NODE}: {reason}\n"
    if failing == "read":
        text = json.dumps(rows[-1])
        assert "integration_previous_snapshot_unread" in text
        assert "OSError" in text


def test_the_topic_is_read_once_under_the_lock_and_on_the_nodes_own_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two passes that both read before either sent would follow one state."""
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    steps: list[Any] = []
    home = tmp_path / "home"

    class Source:
        async def publications(self, name: str) -> tuple[bytes, ...]:
            steps.append(("read", name))
            return tuple(records(topic.sent))

    def build(overlay: Any, env: Any, prefix: str) -> Any:
        steps.append((overlay.bus, env is runtime.os.environ, prefix))
        return Source()

    def flock(number: int, operation: int) -> None:
        steps.append(("lock", Path(f"/dev/fd/{number}").exists(), operation))

    monkeypatch.setattr(runtime, "build_source", build)
    monkeypatch.setattr(runtime.fcntl, "flock", flock)
    for args in ((), ("--incremental",)):
        steps.clear()
        (change,) = topic.run(_pass(1, changed=(7,)), *args)
        assert change.follows is not None
        assert change.producer.startswith(f"{runtime.NODE}:")
        assert steps == [
            (
                "inmemory",
                True,
                "node_floor_projection_read_effect.integration_incremental",
            ),
            ("lock", True, fcntl.LOCK_EX),
            ("read", SNAPSHOT),
        ]
    assert (home / ".onex_state/floor-projection/integration-publish.lock").is_file()


def test_full_copy_limit_is_the_one_the_stored_record_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.store.records[RECORD] = {"full_copy_interval_s": 7200}
    topic.run(_pass(0))

    (change,) = topic.run(_pass(1, changed=(7,)))
    assert change.follows is not None

    due = _pass(2, changed=(7, 9))
    (full,) = topic.run(due)
    assert full.follows is None
    assert full.payload == _expected(due)


@pytest.mark.parametrize(
    "stored",
    [None, {"full_copy_interval_s": 0}, OSError("the store did not answer")],
    ids=["unset", "invalid", "unanswered"],
)
def test_full_copy_limit_unread_sends_every_row_and_names_the_record(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    stored: object,
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(0))
    topic.store.records[RECORD] = stored
    later = _pass(1, changed=(3,))
    only = later.model_copy(
        update={"readings": tuple(r for r in later.readings if r.number == 3)}
    )

    (full,) = topic.run(only, "--incremental")

    assert full.follows is None
    assert set(_rows(full)) == set(_expected(_pass(0))["rows"])
    assert f"a full copy goes out: LIMITS_UNREAD: record={RECORD}" in (
        capsys.readouterr().err
    )
    _assert_every_reader_holds(topic.sent, later)


def test_full_copy_limit_unread_still_refuses_an_older_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = _Topic(monkeypatch, tmp_path)
    topic.run(_pass(2))
    topic.store.records[RECORD] = None
    snapshot = InMemoryEnvelopePublisher()
    monkeypatch.setattr(runtime, "build_publisher", lambda *_a: snapshot)
    monkeypatch.setattr("sys.stdin", io.StringIO(_pass(1).model_dump_json()))

    code = runtime.main(["--home", str(tmp_path / "home")])

    assert code == runtime.EXIT_NOT_PUBLISHED
    assert snapshot.published == []
