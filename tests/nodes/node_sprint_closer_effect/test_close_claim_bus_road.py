# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The close command uses up its approval over the bus when its host declares no settings store (OMN-28706).

The expected answers are written by hand from the ticket's criteria. ``close_claim_over_the_bus`` is AC1 and
``close_claim_unknown_outcome`` is AC2.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from tests.handlers.overlay_store.test_strict_approval_read import (
    LANE,
    RECORD,
)
from tests.nodes.node_sprint_closer_effect.bus_claim_seam import (
    REPLY_TOPIC,
    SNAPSHOT_TOPIC,
    Fault,
    Rec,
    marker,
    reply_rec,
)
from tests.nodes.node_sprint_closer_effect.bus_claim_starter import (
    LIMITS,
    Starter,
    now_utc,
    operator_write,
)

pytestmark = pytest.mark.unit

Make = Callable[..., Starter]


@pytest.fixture
def make(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Make:
    def build(**more: Any) -> Starter:
        return Starter(monkeypatch, tmp_path, capsys, **more)

    return build


def words(report: dict[str, Any]) -> list[str]:
    """The report's own words: its text values, the run's result and id apart."""
    return [
        value
        for key, value in report.items()
        if isinstance(value, str) and key not in ("result", "workflow_id")
    ]


def assert_unknown(
    start: Starter, code: int, report: dict[str, Any], at: int, sends: int
) -> None:
    """The write at publication ``at`` has no known end: it is the last one, and the report says so."""
    assert start.publications() == at, "one publication for each write, never a second"
    assert start.after_last_publication() == [], "a write followed an unknown outcome"
    assert report.get("unknown_outcome"), (
        f"the report does not call it unknown: {report}"
    )
    assert code != 0
    assert start.system.sent == ["transition"] * sends


def assert_refused(start: Starter, code: int) -> None:
    """One write was published and no claim came of it: no run, no send, no second publication."""
    assert start.publications() == 1
    assert code != 0
    assert (start.plans, start.system.sent) == ([], [])


# --- AC1: the road -----------------------------------------------------------


def test_close_claim_over_the_bus_closes_once_with_one_publication_a_step(
    make: Make,
) -> None:
    start = make()
    code, report, err = start()
    assert (code, report.get("unknown_outcome")) == (0, None), err
    assert start.system.sent == ["transition"]
    assert start.publications() == 3
    assert start.stored() == (10, "used")
    assert [sent.key for sent in start.broker.sent] == [RECORD.encode()] * 3
    # The write goes on the topic as the claim code built it.
    assert [sent.write for sent in start.broker.sent] == start.declared_writes
    assert [sent.write.based_on_revision for sent in start.broker.sent] == [7, 8, 9]
    assert any("bus" in word for word in words(report)), (
        "which store was used is not said"
    )
    again = start()
    assert again[0] != 0
    assert "used" in again[2]
    assert (start.publications(), start.system.sent) == (3, ["transition"])


def test_close_claim_over_the_bus_records_a_run_that_sends_nothing(make: Make) -> None:
    start = make()
    start.ready = False
    code, report, err = start()
    assert (code, report.get("marked_used")) == (0, True), err
    assert (start.publications(), start.stored()) == (2, (9, "used"))


def test_close_claim_over_the_bus_releases_a_claim_proved_unsent(make: Make) -> None:
    start = make()
    start.system.on_read = lambda: start.system.open_raises.append(
        ConnectionError("down")
    )
    code, report, err = start()
    assert (code, report.get("unknown_outcome")) == (0, None), err
    assert (start.publications(), start.stored()) == (3, (10, "approved"))
    assert start.system.sent == []


def test_close_claim_over_the_bus_reads_and_writes_on_the_command_lane(
    make: Make,
) -> None:
    start = make(loader_lane="another-lane")
    code, _, err = start()
    assert code == 0, err
    broker = start.broker
    assert broker.consumer_lanes, "the approval was not read by offset"
    assert set(broker.consumer_lanes) == {LANE}
    assert set(broker.opened_lanes) == {LANE}
    assert {sent.lane for sent in broker.sent} == {LANE}
    assert set(start.system.lanes) == {LANE}


def test_close_claim_over_the_bus_refuses_a_bootstrap_of_its_own(make: Make) -> None:
    start = make(loader_bootstrap="127.0.0.1:1")
    code, _, err = start()
    assert code != 0
    assert "bootstrap" in err
    broker = start.broker
    assert (broker.consumer_lanes, broker.sent, start.system.lanes, start.plans) == (
        [],
        [],
        [],
        [],
    )


@pytest.mark.parametrize("lost", ["limits", "approval"])
@pytest.mark.parametrize("how", ["absent", "malformed"])
def test_close_claim_over_the_bus_reads_each_record_strictly(
    make: Make, lost: str, how: str
) -> None:
    named = LIMITS if lost == "limits" else RECORD
    start = make(
        limits=not (how == "absent" and lost == "limits"),
        grant=not (how == "absent" and lost == "approval"),
    )
    if how == "malformed":
        # A good record stands before it: a reader that passes over what it cannot read would go on.
        start.broker.add(SNAPSHOT_TOPIC, Rec(named.encode(), b'{"revision": 9'))
    code, _, err = start()
    assert code != 0
    assert start.broker.consumer_lanes, "nothing was read over the bus"
    assert named in err
    assert (start.publications(), start.plans, start.system.sent) == (0, [], [])


def test_close_claim_over_the_bus_loses_to_a_withdrawal_stored_first(
    make: Make,
) -> None:
    start = make()
    start.broker.faults[1] = Fault(before=lambda: operator_write(start, withdraw=True))
    code, report, _ = start()
    assert_refused(start, code)
    assert report.get("unknown_outcome") is None, (
        "the store answered that it did not write"
    )
    assert start.stored() == (8, "approved")


def test_close_claim_over_the_bus_reads_again_before_the_send(make: Make) -> None:
    start = make()

    async def withdraw() -> None:
        await asyncio.to_thread(operator_write, start, withdraw=True)

    start.before_answer = withdraw
    start()
    assert start.publications() >= 1
    assert start.system.sent == []


def test_close_claim_over_the_bus_keeps_a_definite_refusal_of_the_final_record(
    make: Make,
) -> None:
    start = make()
    start.ready = False
    start.broker.faults[2] = Fault(before=lambda: operator_write(start))
    code, report, _ = start()
    assert (start.publications(), code) == (2, 0)
    assert (report.get("marked_used"), report.get("unknown_outcome")) == (False, None)
    assert start.stored() == (9, "claimed")


def _twice(reply: Any) -> list[Rec]:
    return [reply_rec(reply), reply_rec(reply, delay=0.2)]


def _among_others(reply: Any) -> list[Rec]:
    other = "a-write-of-another"
    return [
        Rec(b"another", b"{"),
        Rec(None, b"not json"),
        reply_rec(reply, key=other, write_id=other, outcome="conflict"),
        reply_rec(reply),
    ]


@pytest.mark.parametrize(
    "replies", [_twice, _among_others], ids=["equal-twice", "unrelated"]
)
def test_close_claim_over_the_bus_takes_the_claim_among_other_records(
    make: Make, replies: Callable[[Any], list[Rec]]
) -> None:
    start = make()
    start.broker.faults[1] = Fault(replies=replies)
    code, _, err = start()
    assert (code, start.system.sent) == (0, ["transition"]), err


def test_close_claim_over_the_bus_reads_only_from_where_it_stood(make: Make) -> None:
    start = make()
    # Records kept before the publication are not this write's answer, whatever they are.
    start.broker.add(REPLY_TOPIC, marker("raise"), partition=0)
    code, _, err = start()
    assert (code, start.system.sent) == (0, ["transition"]), err


def declare(monkeypatch: pytest.MonkeyPatch, store: Callable[[], Any]) -> None:
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "valkey")
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: store()
    )


class ReadsOnly:
    async def read_current(self, overlay_id: str) -> None:
        return None


def _broken() -> Any:
    raise ConnectionError("no address")


@pytest.mark.parametrize("store", [ReadsOnly, _broken], ids=["cannot-write", "raises"])
def test_close_claim_over_the_bus_is_never_the_fallback_of_a_declared_store(
    make: Make, monkeypatch: pytest.MonkeyPatch, store: Callable[[], Any]
) -> None:
    start = make()
    declare(monkeypatch, store)
    code, _, err = start()
    assert code != 0
    assert "valkey" in err, "the declared store is not named by its kind"
    broker = start.broker
    assert (broker.consumer_lanes, broker.sent, start.plans) == ([], [], [])


def test_close_claim_over_the_bus_asks_a_declared_store_alone(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = make()
    declare(monkeypatch, lambda: start.broker.table)
    code, report, err = start()
    assert code == 0, err
    assert any("declared" in word for word in words(report)), (
        "which store was used is not said"
    )
    assert (start.publications(), start.broker.consumer_lanes) == (0, [])
    assert start.stored() == (10, "used")


# --- AC2: every write phase, every place the projection can stop -------------

# phase: the publication it is, sends by then, (revision, state) with the write not applied and applied
PHASES = {
    "claim": (1, 0, (7, "approved"), (8, "claimed")),
    "sending": (2, 0, (8, "claimed"), (9, "sending")),
    "final-after-send": (3, 1, (9, "sending"), (10, "used")),
    "final-without-send": (2, 0, (8, "claimed"), (9, "used")),
}
CUTS = {
    "before-commit": Fault(commit=False),
    "commit-without-snapshot": Fault(snapshot=False, reply=False),
    "snapshot-without-reply": Fault(reply=False),
    "after-the-reply-time": Fault(late=True),
}


@pytest.mark.parametrize("cut", CUTS)
@pytest.mark.parametrize("phase", PHASES)
def test_close_claim_unknown_outcome_at_each_write_phase(
    make: Make, phase: str, cut: str
) -> None:
    at, sends, unapplied, applied = PHASES[phase]
    start = make()
    start.ready = phase != "final-without-send"
    start.broker.faults[at] = CUTS[cut]
    code, report, _ = start()
    assert_unknown(start, code, report, at, sends)
    if cut == "after-the-reply-time":
        assert start.stored() == unapplied
        asyncio.run(start.broker.deliver_held())
        assert start.stored() == applied
    else:
        assert start.stored() == (unapplied if cut == "before-commit" else applied)
    revision, state = start.stored()
    stale = cut == "commit-without-snapshot"
    assert start.snapshot_revision() == (unapplied[0] if stale else revision)
    settled, _, err = start.settle(revision)
    if stale:
        # The settle command cannot tell yet; it never calls the approval free.
        assert settled != 0
        assert "approved" not in err
        assert start.publications() == at
    elif state == "claimed":
        assert (settled, start.stored()) == (0, (revision + 1, "used"))
    else:
        assert settled != 0
        assert state in err
        assert start.publications() == at
    assert start.system.sent == ["transition"] * sends


def test_close_claim_unknown_outcome_of_the_release(make: Make) -> None:
    start = make()
    start.system.on_read = lambda: start.system.open_raises.append(
        ConnectionError("down")
    )
    start.broker.faults[3] = Fault(reply=False)
    code, report, _ = start()
    assert_unknown(start, code, report, 3, 0)


def test_close_claim_unknown_outcome_of_the_record_of_an_expiry(make: Make) -> None:
    # The grant expires after the sending write is committed and before its reply window closes.
    valid_until = now_utc() + timedelta(seconds=5)
    start = make(valid_until=valid_until, reply_s=3.0)
    start.broker.faults[3] = Fault(reply=False)
    code, report, _ = start()
    assert start.publications() >= 2
    assert start.broker.sent[1].at < valid_until, (
        "the case needs the commit before the expiry"
    )
    assert_unknown(start, code, report, 3, 0)


# --- AC2: the reply ----------------------------------------------------------


def _alone(**changed: object) -> Callable[[Any], list[Rec]]:
    return lambda reply: [reply_rec(reply, **changed)]


def _raw(value: Callable[[Any], bytes]) -> Callable[[Any], list[Rec]]:
    return lambda reply: [Rec(str(reply.write_id).encode(), value(reply))]


def _duplicate(reply: Any) -> bytes:
    return (
        reply.model_dump_json()[:-1] + ',"revision":' + str(reply.revision) + "}"
    ).encode()


ONLY_REPLY: dict[str, Callable[[Any], list[Rec]]] = {
    "no-replayed": _alone(replayed=...),
    "no-outcome": _alone(outcome=...),
    "no-write-id": _alone(write_id=...),
    "no-record": _alone(overlay_id=...),
    "no-revision": _alone(revision=...),
    "revision-as-text": _alone(revision="8"),
    "revision-as-fraction": _alone(revision=8.0),
    "replayed-as-text": _alone(replayed="false"),
    "a-member-twice": _raw(_duplicate),
    "empty": _raw(lambda _reply: b""),
    "unreadable": _raw(lambda _reply: b"{"),
    "not-an-object": _raw(lambda _reply: b"[]"),
    "key-and-payload-disagree": _alone(write_id="another-write"),
    "after-the-reply-time": _alone(delay=2.5),
}


@pytest.mark.parametrize("case", ONLY_REPLY)
def test_close_claim_unknown_outcome_of_a_reply_that_cannot_be_taken(
    make: Make, case: str
) -> None:
    start = make()
    start.broker.faults[1] = Fault(replies=ONLY_REPLY[case])
    code, report, _ = start()
    assert_unknown(start, code, report, 1, 0)
    assert start.plans == []


def _then(*more: Callable[[Any], Rec]) -> Callable[[Any], list[Rec]]:
    return lambda reply: [reply_rec(reply), *(build(reply) for build in more)]


def _ours(value: bytes) -> Callable[[Any], Rec]:
    return lambda reply: Rec(str(reply.write_id).encode(), value, _soon())


def _soon() -> float:
    import time

    return time.monotonic() + 0.3


def _later(**changed: object) -> Callable[[Any], Rec]:
    return lambda reply: reply_rec(reply, delay=0.3, **changed)


AFTER_A_GOOD_REPLY: dict[str, Callable[[Any], list[Rec]]] = {
    "reader-fails": _then(lambda _r: marker("raise", 0.3)),
    "partition-gives-no-answer": _then(lambda _r: marker("stall", 0.3)),
    "position-jumps": _then(
        lambda _r: marker("jump", 0.3),
        lambda _r: Rec(b"another", b"{}", _soon()),
        lambda _r: Rec(b"another", b"{}", _soon()),
    ),
    "empty-under-our-key": _then(_ours(b"")),
    "unreadable-under-our-key": _then(_ours(b"{")),
    "another-outcome": _then(_later(outcome="conflict")),
    "another-record": _then(_later(overlay_id="another_record")),
    "another-revision": _then(_later(revision=12)),
    "replayed": _then(_later(replayed=True)),
    "our-write-under-another-key": _then(_later(key="another-key")),
    "our-write-with-no-key": _then(_later(key=None)),
}


@pytest.mark.parametrize("case", AFTER_A_GOOD_REPLY)
def test_close_claim_unknown_outcome_after_a_good_reply(make: Make, case: str) -> None:
    start = make()
    start.broker.faults[1] = Fault(replies=AFTER_A_GOOD_REPLY[case])
    code, report, _ = start()
    assert_unknown(start, code, report, 1, 0)
    assert start.plans == []


@pytest.mark.parametrize(
    "changed",
    [{"replayed": True}, {"overlay_id": "another_record"}, {"revision": 10}],
    ids=["replayed", "another-record", "two-on"],
)
def test_close_claim_over_the_bus_refuses_a_reply_that_is_no_fresh_claim(
    make: Make, changed: dict[str, object]
) -> None:
    start = make()
    start.broker.faults[1] = Fault(replies=lambda reply: [reply_rec(reply, **changed)])
    code, _, _ = start()
    assert_refused(start, code)


def test_close_claim_over_the_bus_refuses_a_reply_for_another_write(make: Make) -> None:
    start = make()
    other = "another-write"
    start.broker.faults[1] = Fault(
        replies=lambda reply: [reply_rec(reply, key=other, write_id=other)]
    )
    code, _, _ = start()
    assert_refused(start, code)
    assert json.loads(start.broker.sent[0].raw)["write_id"] != other
