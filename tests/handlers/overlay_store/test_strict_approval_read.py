# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's strict read of the stored live write approval (OMN-28562).

The expected answers are written by hand from the ticket's criteria. The broker is a stand-in that serves the calls a
consumer with no group makes, so every case runs the real read.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from aiokafka.structs import ConsumerRecord, TopicPartition
from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.models.overlay_store import document_digest
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LiveWriteRefusedError,
)

pytestmark = pytest.mark.unit

# Taken at import, before the suite's own stand-in for a declared store replaces it.
REAL_RESOLVE = declared_source.resolve_declared_overlay_store

RECORD = "sprint_closer_live_approval"
TICKET = "OMN-123"
NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"
TOPIC = yaml.safe_load(
    (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text("utf-8")
)["snapshot_read"]["topic"]
DECISION_POINT = (
    "permission is decided at the partition ends taken when the last approval read "
    "before a write starts, and a withdrawal after that point may still allow that "
    "one write"
)

Held = tuple[bytes | None, bytes]


def record(
    tickets: list[str], revision: object, *, loaded_at: str = "2026-01-01T00:00:00Z"
) -> Held:
    document = {"approved_ticket_ids": tickets}
    value: dict[str, object] = {
        "overlay_id": RECORD,
        "digest": document_digest(document),
        "document": document,
        "source_ref": "operator-set",
        "loaded_by": "test",
        "loaded_at": loaded_at,
    }
    if revision is not None:
        value["revision"] = revision
    return RECORD.encode(), json.dumps(value).encode()


def grant(revision: object, **more: Any) -> Held:
    return record([TICKET], revision, **more)


def withdrawal(revision: object, **more: Any) -> Held:
    return record([], revision, **more)


class Topic:
    """A partitioned topic on a broker, and how often a read of it was opened."""

    def __init__(self, *partitions: list[Held]) -> None:
        self.partitions: list[list[Held]] = list(partitions) or [[]]
        self.first_offset = 0
        self.visible = True
        self.partition_data = True
        self.stops_after: int | None = None
        self.retention_moves = False
        self.arrives_during_read: list[Held] = []
        self.opened = 0

    def consumer(self) -> Consumer:
        self.opened += 1
        return Consumer(self)


class Consumer:
    def __init__(self, topic: Topic) -> None:
        self.topic = topic
        self.at: dict[TopicPartition, int] = {}
        self.begin_calls = 0

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def topics(self) -> set[str]:
        return {apply_topic_namespace(TOPIC)} if self.topic.visible else set()

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        if not self.topic.partition_data:
            return None
        return set(range(len(self.topic.partitions)))

    def assign(self, partitions: list[TopicPartition]) -> None:
        return None

    def seek(self, partition: TopicPartition, offset: int) -> None:
        self.at[partition] = offset

    async def position(self, partition: TopicPartition) -> int:
        return self.at[partition]

    async def beginning_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        self.begin_calls += 1
        moved = 1 if self.topic.retention_moves and self.begin_calls > 1 else 0
        return dict.fromkeys(partitions, self.topic.first_offset + moved)

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        return {
            p: self.topic.first_offset + len(self.topic.partitions[p.partition])
            for p in partitions
        }

    async def getmany(
        self, *partitions: TopicPartition, timeout_ms: int, max_records: int | None
    ) -> dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]]:
        for late in self.topic.arrives_during_read:
            self.topic.partitions[0].append(late)
        self.topic.arrives_during_read = []
        found: dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]] = {}
        for partition in partitions:
            held = self.topic.partitions[partition.partition]
            index = self.at[partition] - self.topic.first_offset
            last = len(held)
            if self.topic.stops_after is not None:
                last = min(last, self.topic.stops_after)
            if index >= last:
                continue
            key, value = held[index]
            found[partition] = [
                ConsumerRecord(
                    topic=partition.topic,
                    partition=partition.partition,
                    offset=self.at[partition],
                    timestamp=0,
                    timestamp_type=0,
                    key=key,
                    value=value,
                    checksum=None,
                    serialized_key_size=0,
                    serialized_value_size=0,
                    headers=(),
                )
            ]
            self.at[partition] += 1
        return found


class Lane:
    """The lane's store: which lane was asked, and the topic it holds."""

    def __init__(self, topic: Topic) -> None:
        self.topic = topic
        self.asked: list[str | None] = []


def use_lane(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    topic: Topic,
    *,
    bus_lane: str | None = "testlane",
) -> Lane:
    from omnimarket.handlers.overlay_store import lane_log_strict_read as strict

    lane = Lane(topic)
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", REAL_RESOLVE)

    @contextlib.asynccontextmanager
    async def consumers(overlay: Any) -> AsyncIterator[Any]:
        lane.asked.append(overlay.bus_lane)
        yield topic.consumer

    monkeypatch.setattr(strict, "open_lane_consumers", consumers)
    loader = tmp_path / "roots" / "node_overlay_store_load_effect"
    loader.mkdir(parents=True, exist_ok=True)
    declared: dict[str, object] = {"bus": "kafka", "loaded_by": "test"}
    if bus_lane:
        declared["bus_lane"] = bus_lane
    else:
        declared["kafka_bootstrap"] = "127.0.0.1:1"
    (loader / "overlay.yaml").write_text(yaml.safe_dump(declared), "utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    return lane


def read() -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_strict_approval_read import (
        HandlerStrictApprovalRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelStrictApprovalReadRequest,
    )

    return HandlerStrictApprovalRead().handle(ModelStrictApprovalReadRequest())


def assert_granted(reading: Any) -> None:
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids == (TICKET,)


def assert_withdrawn(reading: Any) -> None:
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids == ()


def assert_unread(reading: Any, why: str) -> None:
    assert reading.approved_ticket_ids is None
    assert reading.unread_reason is not None
    assert why in reading.unread_reason


# --- AC1 --------------------------------------------------------------------


def test_complete_read_or_unread_reads_every_partition_from_the_first_kept_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = (b"another_setting", b"{}")
    topic = Topic([other, other], [grant(7), other, other], [other])
    topic.first_offset = 5
    use_lane(monkeypatch, tmp_path, topic)
    reading = read()
    assert_granted(reading)
    assert reading.revision == 7


def test_complete_read_or_unread_with_no_record_of_the_key_is_no_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([], []))
    reading = read()
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids is None


def test_complete_read_or_unread_stops_at_the_ends_taken_at_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    topic.arrives_during_read = [withdrawal(8)]
    use_lane(monkeypatch, tmp_path, topic)
    assert_granted(read())


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"visible": False}, "may not see it"),
        ({"partition_data": False}, "no partition data"),
        ({"stops_after": 1}, "end was not reached"),
        ({"retention_moves": True}, "moved during the read"),
    ],
    ids=["topic-not-visible", "empty-partition-data", "end-not-reached", "moved"],
)
def test_complete_read_or_unread_names_why(
    change: dict[str, object],
    why: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    topic = Topic([grant(7), withdrawal(8)])
    for name, value in change.items():
        setattr(topic, name, value)
    use_lane(monkeypatch, tmp_path, topic)
    assert_unread(read(), why)


def test_complete_read_or_unread_keeps_nothing_from_a_kept_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    assert_granted(read())
    topic.visible = False
    assert_unread(read(), "may not see it")


# --- AC2 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "held",
    [
        [grant(7), withdrawal(8), grant(7, loaded_at="2026-02-01T00:00:00Z")],
        [withdrawal(8, loaded_at="2025-01-01T00:00:00Z"), grant(7)],
        [grant(7), withdrawal(8)],
        [withdrawal(8)],
        [withdrawal(8), withdrawal(8, loaded_at="2026-02-01T00:00:00Z")],
    ],
    ids=["late-old-grant", "old-load-time", "in-order", "plain", "said-twice"],
)
def test_highest_revision_decides_withdrawn(
    held: list[Held], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_withdrawn(read())


def test_highest_revision_decides_across_partitions_and_a_plain_grant_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(9)], [withdrawal(8)]))
    assert_granted(read())


@pytest.mark.parametrize(
    ("held", "why"),
    [
        ([grant(8), withdrawal(8)], "two documents"),
        ([grant(8), withdrawal(8), grant(9)], "two documents"),
        ([grant("8")], "whole number"),
        ([grant(8.0)], "whole number"),
        ([grant(True)], "whole number"),
        ([grant(None)], "whole number"),
        ([grant(0)], "whole number"),
        ([grant(7), (RECORD.encode(), b"not json"), grant(9)], "malformed"),
        ([grant(7), (RECORD.encode(), b"")], "malformed"),
        ([grant(7), (RECORD.encode(), b'{"revision": 8}')], "malformed"),
        ([grant(7), (None, b"{}")], "key"),
        ([grant(7), (b"\xff\xfe", b"{}")], "key"),
    ],
    ids=[
        "two-documents",
        "two-documents-below-the-highest",
        "text",
        "fraction",
        "boolean",
        "no-revision",
        "not-yet-stored",
        "malformed-between",
        "empty-value",
        "wrong-shape",
        "no-key",
        "undecodable-key",
    ],
)
def test_highest_revision_decides_or_the_record_is_unread(
    held: list[Held], why: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_unread(read(), why)


def test_highest_revision_decides_and_another_settings_bad_record_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([(b"another", b"not json"), grant(7)]))
    assert_granted(read())


def notice(event_type: str = TOPIC, **payload: object) -> Held:
    """The keyless terminal event the projection publishes on the settings topic after each record."""
    envelope = {"event_type": event_type, "payload": payload or {"projected": True}}
    return None, json.dumps(envelope).encode()


def test_highest_revision_decides_past_the_projections_keyless_notices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held = [notice(), grant(7), notice(), withdrawal(8), notice()]
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_withdrawn(read())


@pytest.mark.parametrize(
    "keyless",
    [
        notice(projected=True, document={}),
        notice(overlay_id=RECORD),
        notice("onex.evt.omnimarket.another.v1"),
    ],
    ids=["payload-holds-more", "payload-names-a-setting", "another-event"],
)
def test_highest_revision_decides_and_no_other_keyless_record_is_passed_over(
    keyless: Held, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(7), keyless]))
    assert_unread(read(), "key")


# --- AC3 --------------------------------------------------------------------


def write(call: BusTicketCall, operation: str = "comment") -> None:
    call(
        {
            "operation": operation,
            "ticket_id": TICKET,
            "body": "b",
            "idempotency_key": "k",
        }
    )


class Sent:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def __call__(self, request: Any) -> Any:
        from omnimarket.models.scm import ModelScmTerminal

        self.requests.append(request.operation.value)
        return ModelScmTerminal.model_construct(
            failed=False, payload={"outcome": "completed", "result": {}}
        )


def test_read_anew_in_a_warm_worker_before_every_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    sent = Sent()
    call = BusTicketCall(call=sent)
    write(call)
    write(call)
    assert topic.opened == 2
    topic.partitions[0].append(withdrawal(8))
    with pytest.raises(LiveWriteRefusedError):
        write(call)
    assert topic.opened == 3
    assert sent.requests == ["comment", "comment"]


def test_read_anew_in_a_warm_worker_and_a_lower_revision_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(9)])
    use_lane(monkeypatch, tmp_path, topic)
    sent = Sent()
    call = BusTicketCall(call=sent)
    write(call)
    topic.partitions = [[grant(8)]]
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(call)
    assert refused.value.decision.refusal == "approval_unread"
    assert "lower than" in refused.value.decision.detail
    assert sent.requests == ["comment"]


def test_read_anew_in_a_warm_worker_before_the_resend_after_no_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
        TicketBusCallError,
    )

    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    sent: list[str] = []

    def silent(request: Any) -> Any:
        sent.append(request.operation.value)
        topic.partitions[0].append(withdrawal(8))
        raise TicketBusCallError("no terminal") from TimeoutError()

    with pytest.raises(RuntimeError, match="unknown outcome"):
        BusTicketCall(call=silent)(
            {
                "operation": "transition",
                "ticket_id": TICKET,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    assert sent == ["transition"]
    assert topic.opened == 2


def test_highest_revision_decides_at_the_send_past_a_late_older_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    late = grant(7, loaded_at="2026-02-01T00:00:00Z")
    use_lane(monkeypatch, tmp_path, Topic([grant(7), withdrawal(8), late]))
    sent = Sent()
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(BusTicketCall(call=sent))
    assert refused.value.decision.refusal == "approval_empty"
    assert sent.requests == []


def test_highest_revision_decides_at_the_resend_past_a_late_older_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
        TicketBusCallError,
    )

    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    sent: list[str] = []

    def silent(request: Any) -> Any:
        sent.append(request.operation.value)
        late = grant(7, loaded_at="2026-02-01T00:00:00Z")
        topic.partitions[0].extend([withdrawal(8), late])
        raise TicketBusCallError("no terminal") from TimeoutError()

    with pytest.raises(RuntimeError, match="unknown outcome"):
        BusTicketCall(call=silent)(
            {
                "operation": "transition",
                "ticket_id": TICKET,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    assert sent == ["transition"]
    assert topic.opened == 2


def test_read_anew_in_a_warm_worker_and_only_the_named_ticket_of_a_pair_is_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    sent = Sent()
    call = BusTicketCall(call=sent)
    write(call)
    with pytest.raises(LiveWriteRefusedError) as refused:
        call(
            {
                "operation": "comment",
                "ticket_id": "OMN-456",
                "body": "b",
                "idempotency_key": "k2",
            }
        )
    assert refused.value.decision.refusal == "approval_names_another_ticket"
    assert sent.requests == ["comment"]


# --- AC4 --------------------------------------------------------------------


class Declared:
    def __init__(self, held: dict[str, object] | None, answers: bool = True) -> None:
        self.held = held
        self.answers = answers

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if not self.answers:
            raise ConnectionError("no answer")
        return self.held


def declare(monkeypatch: pytest.MonkeyPatch, store: Declared) -> None:
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a, **_k: store
    )


@pytest.mark.parametrize(
    "store",
    [
        Declared(None, answers=False),
        Declared({"revision": 3}),
        Declared({"document": {"approved_ticket_ids": [TICKET]}}),
    ],
    ids=["silent", "no-document", "no-revision"],
)
def test_order_of_sources_a_failed_declared_store_never_reaches_the_lane(
    store: Declared, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    declare(monkeypatch, store)
    reading = read()
    assert reading.approved_ticket_ids is None
    assert reading.unread_reason is not None
    assert lane.asked == []


def test_order_of_sources_a_declared_store_that_cannot_be_built_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "no-such-kind")
    assert_unread(read(), "declared settings store")
    assert lane.asked == []


def test_order_of_sources_a_declared_store_answers_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    declare(
        monkeypatch,
        Declared({"document": {"approved_ticket_ids": []}, "revision": 3}),
    )
    assert_withdrawn(read())
    assert lane.asked == []


def test_order_of_sources_the_lane_is_asked_by_name_when_none_is_declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    reading = read()
    assert_granted(reading)
    assert lane.asked == ["testlane"]
    assert "testlane" in reading.source


def test_order_of_sources_a_loader_that_names_no_lane_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]), bus_lane=None)
    assert_unread(read(), "names no lane")
    assert lane.asked == []


def test_order_of_sources_searches_no_host_copy_and_no_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS")

    def refused(*_a: object, **_k: object) -> None:
        raise AssertionError("a host store root or a clone was searched")

    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader.find_node_overlay", refused
    )
    assert_unread(read(), "no settings store is declared")
    assert lane.asked == []


# --- AC5 --------------------------------------------------------------------


def test_decision_point_is_stated_in_the_contract() -> None:
    contract = yaml.safe_load(
        (NODES / "node_sprint_closer_effect" / "contract.yaml").read_text("utf-8")
    )
    text = contract["env_dependencies"]["ONEX_SETTINGS_STORE_KIND"]["description"]
    assert DECISION_POINT in " ".join(text.split())


def test_decision_point_is_stated_before_an_approval(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.runtime_sprint_closer import main

    with pytest.raises(SystemExit):
        main(["run-once", "--help"])
    assert DECISION_POINT in " ".join(capsys.readouterr().out.split())

    use_lane(monkeypatch, tmp_path, Topic([]))
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(BusTicketCall(call=Sent()))
    assert DECISION_POINT in refused.value.decision.detail
