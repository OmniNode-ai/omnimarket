# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pass publishes its changed and removed rows, with a full copy in parts on a declared interval (OMN-26167).

The expected rows always come from the full copy of the same pass, built by the projection compute, never from the
fold under test. Every reader of the two integration topics is run over the published records.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.floor_projection import (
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
from tests.nodes.node_integration_reading_publish_effect.large_batch import (
    batch,
    records,
)

pytestmark = pytest.mark.unit

SNAPSHOT = "onex.snapshot.projection.floor-integration.v1"
COUNT = 200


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
    interval_h = runtime._contract()["runtime"]["full_copy_interval_s"] // 3600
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
