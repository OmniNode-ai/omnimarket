# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Storing one event beside many others (OMN-26620 AC215).

Without a message server, the normal case for a customer, every event of every task stays
in the folder. Each new one opened all of them, so each task took longer than the last.

Failure modes, listed before the code:

S1  every stored event is opened to store one more
S2  the limits no longer hold: old progress events stay for ever, or a result event is dropped
S3  events of an older onex are counted wrongly, or opened again for every new one
S4  an event of an older onex, sent by another onex at that moment, is sent a second time
S5  an event that no message server took is not found again under its new name
S6  the events are sent in another order than they were stored
S7  the folder is listed, or each stored event measured, to store one more
S8  what another program adds or takes is not counted, so a limit is missed or an event refused
S9  a count that is damaged, or that nobody can keep, stops the storing
S10 two programs that store at the same time count one event for two
S11 a full folder of progress events is listed for each new one
S13 the disk is full: the event is stored and its count is not, and the task hears an error
S12 a file that others can read stays open because nobody looks at the folder again
"""

from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_count import (
    FolderCount,
    held_count,
    keep_count,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import (
    SpoolFullError,
    SpoolOutbox,
    SpoolRecord,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

pytestmark = pytest.mark.unit

RESULT, PROGRESS = EnumDurabilityTier.DUTY_CRITICAL, EnumDurabilityTier.TELEMETRY

#: Stores one more event in the folder it is given, and prints which records it opened.
#: In a process of its own, because Python cannot take back an audit hook.
STORE_ONE = """
import json, os, sys
from datetime import UTC, datetime
from pathlib import Path
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox, SpoolRecord
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import EnumDurabilityTier

folder, tier = Path(sys.argv[1]), EnumDurabilityTier(sys.argv[2])
there = {path.name for path in folder.glob("*.json")}
opened = []

def heard(event, args):
    if event == "open" and os.path.basename(str(args[0])) in there:
        opened.append(os.path.basename(str(args[0])))
    if event in ("os.listdir", "os.scandir") and str(args[0]) == str(folder):
        opened.append(event)

sys.addaudithook(heard)
for number in range(int(sys.argv[3])):
    SpoolOutbox(folder, owner_only=sys.argv[4] == "own").append(SpoolRecord(
        event_id=f"new-{number}", event_type="t", topic="onex.evt.x.v1", tier=tier,
        payload={"n": number}, partition_key=None, correlation_id=None, queued_at=datetime.now(UTC),
    ))
print(json.dumps(opened))
"""


#: A count as it is kept, with a place for the time and one for the number of results.
COUNT = (
    '{"changed": %s, "results": %s, "result_bytes": 0, "progress": [], "folders": []}'
)


def _record(event_id: str, tier: EnumDurabilityTier) -> SpoolRecord:
    return SpoolRecord(
        event_id=event_id,
        event_type="t",
        topic="onex.evt.x.v1",
        tier=tier,
        payload={"text": "x" * 40},
        partition_key=None,
        correlation_id=None,
        queued_at=datetime.now(UTC),
    )


def _older(folder: Path, number: int, tier: EnumDurabilityTier) -> Path:
    """A record as onex 0.0.8 names it."""
    record = _record(f"old-{number}", tier)
    path = folder / f"{number:020d}_{record.event_id}.json"
    path.write_text(record.to_json(), encoding="utf-8")
    return path


def _opened(
    folder: Path, tier: EnumDurabilityTier, times: int = 1, whose: str = "named"
) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-c", STORE_ONE, str(folder), str(tier), str(times), whose],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    names: list[str] = json.loads(done.stdout.splitlines()[-1])
    return names


def _ids(box: SpoolOutbox) -> list[str]:
    return [one.record.event_id for one in box.list_pending()]


@pytest.mark.parametrize("tier", [RESULT, PROGRESS])
def test_ac215_storing_one_event_opens_none_of_the_others(
    tmp_path: Path, tier: EnumDurabilityTier
) -> None:
    """S1."""
    box = SpoolOutbox(tmp_path)
    for number in range(500):
        box.append(_record(f"a-{number}", RESULT))
        box.append(_record(f"b-{number}", PROGRESS))

    assert _opened(tmp_path, tier) == []
    assert box.pending_count() == 1_001


def test_ac215_the_limits_still_hold(tmp_path: Path) -> None:
    """S2: the oldest progress events go, a result event never does."""
    box = SpoolOutbox(tmp_path, max_telemetry_messages=3, max_duty_critical_messages=2)
    for number in range(2):
        box.append(_record(f"result-{number}", RESULT))
    dropped = [
        box.append(_record(f"progress-{number}", PROGRESS)).dropped_count
        for number in range(5)
    ]

    assert dropped == [0, 0, 0, 1, 1]
    assert _ids(box) == [
        "result-0",
        "result-1",
        "progress-2",
        "progress-3",
        "progress-4",
    ]
    with pytest.raises(SpoolFullError):
        box.append(_record("result-2", RESULT))


def test_ac215_the_limits_in_bytes_still_hold(tmp_path: Path) -> None:
    """S2."""
    size = len(_record("result-0", RESULT).to_json())
    box = SpoolOutbox(tmp_path, max_duty_critical_bytes=2 * size + 10)
    box.append(_record("result-0", RESULT))
    box.append(_record("result-1", RESULT))

    with pytest.raises(SpoolFullError):
        box.append(_record("result-2", RESULT))


def test_ac215_events_of_an_older_onex_are_opened_once_and_count(
    tmp_path: Path,
) -> None:
    """S3, S6."""
    for number in range(1, 4):
        _older(tmp_path, number, PROGRESS)
    _older(tmp_path, 4, RESULT)

    first = _opened(tmp_path, PROGRESS)
    second = _opened(tmp_path, PROGRESS)

    assert len([name for name in first if name.endswith(".json")]) == 4
    assert [name for name in second if name.endswith(".json")] == []
    box = SpoolOutbox(tmp_path, max_telemetry_messages=3)
    appended = box.append(_record("last", PROGRESS))
    assert appended.dropped_count == 3
    assert _ids(box) == ["old-4", "new-0", "new-0", "last"]


def test_ac215_an_older_event_that_was_sent_meanwhile_is_gone(tmp_path: Path) -> None:
    """S4: another onex listed it under its old name, and tells that it was sent."""
    path = _older(tmp_path, 1, RESULT)
    sender = SpoolOutbox(tmp_path)
    (listed,) = sender.list_pending()
    assert listed.path == path

    SpoolOutbox(tmp_path).append(_record("new", RESULT))
    sender.ack(listed.path)

    assert _ids(sender) == ["new"]


@pytest.mark.parametrize("older", [False, True])
def test_ac215_an_event_nobody_took_is_found_again(tmp_path: Path, older: bool) -> None:
    """S5."""
    box = SpoolOutbox(tmp_path)
    if older:
        _older(tmp_path, 1, RESULT)
    else:
        box.append(_record("old-1", RESULT))
    (kept,) = box.list_pending()
    box.quarantine(
        kept.path,
        ModelQuarantineReason(
            event_id=kept.record.event_id,
            event_type=kept.record.event_type,
            topic=kept.record.topic,
            reason_code="payload_too_large",
            detail="too large",
            queued_at=kept.record.queued_at,
            quarantined_at=datetime.now(UTC),
        ),
    )

    assert box.quarantined_count_for("payload_too_large") == 1
    assert box.requeue_quarantined("payload_too_large", fits_within_bytes=10_000) == 1
    assert _ids(box) == ["old-1"]


@pytest.mark.parametrize("whose", ["named", "own"])
@pytest.mark.parametrize("tier", [RESULT, PROGRESS])
def test_ac215_the_folder_is_not_listed_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tier: EnumDurabilityTier,
    whose: str,
) -> None:
    """S7, S11: beside 300 events or 100,000 it is the same work."""
    folder = tmp_path / "events"
    box = SpoolOutbox(folder, owner_only=whose == "own", max_telemetry_messages=50)
    for number in range(300):
        box.append(_record(f"a-{number}", RESULT))
        box.append(_record(f"b-{number}", PROGRESS))

    assert box.pending_count() == 350
    assert _opened(folder, tier, 3, whose) == []
    listed = _record("last", PROGRESS)
    seen: list[str] = []
    paths = SpoolOutbox._pending_paths

    def listing(self: SpoolOutbox) -> list[Path]:
        seen.append("listed")
        return paths(self)

    monkeypatch.setattr(SpoolOutbox, "_pending_paths", listing)
    assert box.append(listed).dropped_count >= 1
    assert seen == []


def test_ac215_what_an_older_onex_adds_and_takes_is_counted(tmp_path: Path) -> None:
    """S8."""
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=3)
    for number in range(3):
        box.append(_record(f"result-{number}", RESULT))
    with pytest.raises(SpoolFullError):
        box.append(_record("one-more", RESULT))

    gone, *_ = box.list_pending()
    time.sleep(0.02)  # a file system may tell the time in steps of a few milliseconds
    gone.path.unlink()  # sent by an older onex, which keeps no count
    box.append(_record("one-more", RESULT))
    with pytest.raises(SpoolFullError):
        box.append(_record("too-many", RESULT))

    box.ack(box.list_pending()[0].path)
    time.sleep(0.02)
    _older(tmp_path, 1, RESULT)
    with pytest.raises(SpoolFullError):
        box.append(_record("too-many", RESULT))
    assert _ids(box) == ["old-1", "result-2", "one-more"]


def test_ac215_an_event_that_was_sent_makes_room(tmp_path: Path) -> None:
    """S8: also in bytes, and for progress events nothing more is dropped than needed."""
    size = len(_record("result-0", RESULT).to_json())
    box = SpoolOutbox(
        tmp_path, max_duty_critical_bytes=2 * size + 10, max_telemetry_messages=2
    )
    for turn in range(4):
        sent = [box.append(_record(f"result-{n}", RESULT)).spool_file for n in (0, 1)]
        with pytest.raises(SpoolFullError):
            box.append(_record("result-2", RESULT))
        for one in sent:
            assert one is not None
            box.ack(one.path)
            box.ack(one.path)  # a second time is nothing
        dropped = [
            box.append(_record(f"{turn}-{n}", PROGRESS)).dropped_count for n in (0, 1)
        ]
        assert dropped == ([0, 0] if turn == 0 else [1, 1])


@pytest.mark.parametrize(
    "kept",
    [
        "",
        "{",
        "[]",
        '{"changed": "x"}',
        "\x00\xff",
        pytest.param("[" * 3_000_000, id="endless"),
        pytest.param(COUNT % ("Infinity", 0), id="changed-without-end"),
        pytest.param(COUNT % (0, "1e999"), id="results-without-end"),
    ],
)
def test_ac215_a_damaged_count_is_made_again(tmp_path: Path, kept: str) -> None:
    """S9."""
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=3)
    for number in range(2):
        box.append(_record(f"result-{number}", RESULT))
    (tmp_path / "counted").write_text(kept, encoding="latin-1")
    box.append(_record("result-2", RESULT))
    with pytest.raises(SpoolFullError):
        box.append(_record("result-3", RESULT))
    assert _ids(box) == ["result-0", "result-1", "result-2"]


def test_ac215_an_event_is_stored_where_no_count_can_be_kept(tmp_path: Path) -> None:
    """S9: a folder lies in the place of the count."""
    (tmp_path / "counted").mkdir()
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=2)
    stored = [box.append(_record(f"result-{n}", RESULT)).spool_file for n in range(2)]
    with pytest.raises(SpoolFullError):
        box.append(_record("result-2", RESULT))
    assert stored[0] is not None
    box.ack(stored[0].path)
    assert _ids(box) == ["result-1"]


def test_ac215_programs_that_store_at_the_same_time_all_count(tmp_path: Path) -> None:
    """S10."""
    SpoolOutbox(tmp_path)
    runs = [
        subprocess.Popen(
            [sys.executable, "-c", STORE_ONE, str(tmp_path), str(RESULT), "25", "own"],
            stdout=subprocess.DEVNULL,
        )
        for _ in range(4)
    ]
    assert [run.wait(120) for run in runs] == [0] * 4
    assert SpoolOutbox(tmp_path).pending_count() == 100
    with pytest.raises(SpoolFullError):
        SpoolOutbox(tmp_path, max_duty_critical_messages=100).append(
            _record("too-many", RESULT)
        )
    SpoolOutbox(tmp_path, max_duty_critical_messages=101).append(
        _record("the-last", RESULT)
    )


def test_ac215_what_others_can_read_is_still_closed(tmp_path: Path) -> None:
    """S12: a file an older onex adds, and what lies in the folders inside."""
    folder = tmp_path / "events"

    def store(number: int) -> None:
        SpoolOutbox(folder, owner_only=True).append(_record(f"r-{number}", RESULT))

    store(0)
    store(1)
    time.sleep(0.02)
    assert (folder / "counted").stat().st_mode & 0o077 == 0
    left = _older(folder, 1, RESULT)
    left.chmod(0o644)
    marker = folder / "publish-backoff" / "a.json"
    marker.parent.mkdir()
    marker.write_text("{}")
    store(2)
    assert left.stat().st_mode & 0o077 == 0
    assert marker.parent.stat().st_mode & 0o077 == 0
    store(3)
    os.chmod(marker, 0o644)  # written again, as after each failed publish
    store(4)
    assert marker.stat().st_mode & 0o077 == 0


def test_ac215_an_event_is_stored_though_its_count_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S13: the count's file takes nothing, as on a disk without room."""
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=2)
    real = os.open

    def opened(path: str | Path, flags: int, *mode: int, **named: int) -> int:
        if Path(path).name == "counted":
            flags &= ~os.O_RDWR  # it is opened, and every write to it fails
        return real(path, flags, *mode, **named)

    monkeypatch.setattr(os, "open", opened)
    stored = [box.append(_record(f"result-{n}", RESULT)).spool_file for n in range(2)]
    with pytest.raises(SpoolFullError):
        box.append(_record("result-2", RESULT))
    assert stored[0] is not None
    box.ack(stored[0].path)
    assert _ids(box) == ["result-1"]


def test_ac215_an_event_waits_while_another_program_counts(tmp_path: Path) -> None:
    """S10: it would count from the same number and write over the other's count."""
    box = SpoolOutbox(tmp_path)
    box.append(_record("first", RESULT))
    store = threading.Thread(target=box.append, args=(_record("second", RESULT),))
    with held_count(tmp_path, owner_only=False) as kept:
        assert kept is not None
        store.start()
        store.join(0.3)
        assert _ids(box) == ["first"]
    store.join(10)
    assert _ids(box) == ["first", "second"]


def test_ac215_what_is_added_while_the_folder_is_counted_is_not_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8: a large folder takes a while, and an older onex does not wait."""
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=3)
    box.append(_record("first", RESULT))
    (tmp_path / "counted").unlink()
    measure, added = SpoolOutbox._size_of, []

    def slowly(path: Path) -> int:
        if not added:
            time.sleep(0.02)
            added.append(_older(tmp_path, 1, RESULT))
        return measure(path)

    monkeypatch.setattr(SpoolOutbox, "_size_of", staticmethod(slowly))
    box.append(_record("second", RESULT))
    assert len(added) == 1
    with pytest.raises(SpoolFullError):
        box.append(_record("one-too-many", RESULT))


def test_ac215_a_full_disk_is_no_error_when_the_count_is_closed(tmp_path: Path) -> None:
    """S13: the event is stored already, and what is held back is written on closing."""
    with held_count(tmp_path, owner_only=True) as kept:
        keep_count(kept, FolderCount(results=7))
    assert (tmp_path / "counted").stat().st_size > 0
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    try:
        with held_count(tmp_path, owner_only=True) as kept:
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, before[1]))
            keep_count(kept, FolderCount(results=8))
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)
    assert (tmp_path / "counted").stat().st_size == 0  # the positive control


def test_ac215_an_event_that_was_sent_does_not_bring_the_listing_back(
    tmp_path: Path,
) -> None:
    """S7: with a message server, one is sent after each one that is stored."""
    box = SpoolOutbox(tmp_path)
    stored = [box.append(_record(f"a-{n}", RESULT)).spool_file for n in range(5)]
    assert stored[0] is not None
    box.ack(stored[0].path)
    assert _opened(tmp_path, RESULT, 2, "named") == []
    assert box.pending_count() == 6


def test_ac215_what_is_added_while_an_event_is_written_is_not_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8: writing to the disk takes a while, and an older onex does not wait."""
    box = SpoolOutbox(tmp_path, max_duty_critical_messages=3)
    box.append(_record("first", RESULT))
    to_disk, added = os.fsync, []

    def slowly(number: int) -> None:
        if not added:
            time.sleep(0.02)
            added.append(_older(tmp_path, 1, RESULT))
            time.sleep(0.02)
        to_disk(number)

    monkeypatch.setattr(os, "fsync", slowly)
    box.append(_record("second", RESULT))
    assert len(added) == 1
    with pytest.raises(SpoolFullError):
        box.append(_record("one-too-many", RESULT))


@pytest.mark.parametrize("way", ["quarantine", "requeue"])
def test_ac215_an_event_is_not_moved_while_another_program_counts(
    tmp_path: Path, way: str
) -> None:
    """S10."""
    box = SpoolOutbox(tmp_path)
    stored = box.append(_record("first", RESULT)).spool_file
    assert stored is not None
    record = stored.record
    reason = ModelQuarantineReason(
        event_id=record.event_id,
        event_type=record.event_type,
        topic=record.topic,
        reason_code="payload_too_large",
        detail="too large",
        queued_at=record.queued_at,
        quarantined_at=datetime.now(UTC),
    )
    if way == "requeue":
        box.quarantine(stored.path, reason)
        move = threading.Thread(
            target=box.requeue_quarantined,
            args=("payload_too_large",),
            kwargs={"fits_within_bytes": 10_000},
        )
    else:
        move = threading.Thread(target=box.quarantine, args=(stored.path, reason))
    before = _ids(box)
    with held_count(tmp_path, owner_only=False) as kept:
        assert kept is not None
        move.start()
        move.join(0.3)
        assert _ids(box) == before
    move.join(10)
    assert _ids(box) != before
