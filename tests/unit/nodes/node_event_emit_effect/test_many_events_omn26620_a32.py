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
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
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

sys.addaudithook(heard)
for number in range(int(sys.argv[3])):
    SpoolOutbox(folder).append(SpoolRecord(
        event_id=f"new-{number}", event_type="t", topic="onex.evt.x.v1", tier=tier,
        payload={"n": number}, partition_key=None, correlation_id=None, queued_at=datetime.now(UTC),
    ))
print(json.dumps(opened))
"""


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


def _opened(folder: Path, tier: EnumDurabilityTier, times: int = 1) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-c", STORE_ONE, str(folder), str(tier), str(times)],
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

    assert len(first) == 4
    assert second == []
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
