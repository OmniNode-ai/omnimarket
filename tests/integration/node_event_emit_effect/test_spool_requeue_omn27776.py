# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The spool requeue selects only a record whose full identity matches (OMN-27776).

A quarantined record is requeued for a size refusal only when its sidecar
reason names exactly that record: same event id, event type, topic and queue
time, a strict sidecar shape, and a filename whose terminal ``.reason.json``
suffix is the only part removed to find the record. A late writer whose source
is already gone must leave the existing denial reason untouched.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import (
    SpoolOutbox,
    SpoolRecord,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

pytestmark = pytest.mark.integration

_TOPIC = "onex.evt.omniclaude.tool-executed.v1"
_SIZE = "payload_too_large"
_DENIED = "topic_authorization_denied"
_BIG = 10**9


def _record(event_id: str) -> SpoolRecord:
    return SpoolRecord(
        event_id=event_id,
        event_type="tool.executed",
        topic=_TOPIC,
        tier=EnumDurabilityTier.TELEMETRY,
        payload={"session_id": "s"},
        partition_key="s",
        correlation_id=None,
        queued_at=datetime.now(UTC),
    )


def _reason(record: SpoolRecord, code: str) -> ModelQuarantineReason:
    return ModelQuarantineReason(
        quarantined_at=datetime.now(UTC),
        reason_code=code,
        detail="refused",
        event_id=record.event_id,
        event_type=record.event_type,
        topic=record.topic,
        queued_at=record.queued_at,
    )


def _quarantined(
    outbox: SpoolOutbox, event_id: str, code: str = _SIZE
) -> tuple[SpoolRecord, Path, Path, Path]:
    """Spool and quarantine one record; return record, pending, record, reason paths."""
    record = _record(event_id)
    outcome = outbox.append(record)
    assert outcome.spool_file is not None
    pending = outcome.spool_file.path
    outbox.quarantine(pending, _reason(record, code))
    quarantined = outbox.quarantine_dir / pending.name
    sidecar = outbox.quarantine_dir / f"{pending.stem}.reason.json"
    assert quarantined.is_file()
    assert sidecar.is_file()
    return record, pending, quarantined, sidecar


def _rewrite_sidecar(
    sidecar: Path, change: Callable[[dict[str, object]], None]
) -> None:
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    change(data)
    sidecar.write_text(json.dumps(data), encoding="utf-8")


def _pending_names(outbox: SpoolOutbox) -> list[str]:
    return sorted(p.name for p in outbox.spool_dir.glob("*.json"))


def test_late_writer_keeps_denial_reason(tmp_path: Path) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    record, pending, quarantined, sidecar = _quarantined(outbox, "e1", _DENIED)
    before = sidecar.read_bytes()

    # A late writer still holds the original pending path; its source is gone.
    outbox.quarantine(pending, _reason(record, _SIZE))

    assert sidecar.read_bytes() == before
    assert json.loads(before)["reason_code"] == _DENIED
    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 0
    assert quarantined.is_file()
    assert _pending_names(outbox) == []
    assert outbox.quarantined_count_for(_SIZE) == 0


def test_late_writer_with_no_prior_reason_writes_none(tmp_path: Path) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    record = _record("e1")
    gone = outbox.spool_dir / "00000000000000000001_e1.json"

    outbox.quarantine(gone, _reason(record, _SIZE))

    assert list(outbox.quarantine_dir.glob("*")) == []


def _mismatch(field: str) -> Callable[[dict[str, object]], None]:
    def change(data: dict[str, object]) -> None:
        data[field] = "other" if field != "queued_at" else "2001-01-01T00:00:00+00:00"

    return change


def _extra_field(data: dict[str, object]) -> None:
    data["unexpected"] = True


def _other_class(data: dict[str, object]) -> None:
    data["reason_code"] = _DENIED


@pytest.mark.parametrize(
    "case",
    [
        "reason_not_json",
        "reason_not_object",
        "extra_field",
        "event_id_mismatch",
        "event_type_mismatch",
        "topic_mismatch",
        "queued_at_mismatch",
        "other_reason_class",
        "record_not_spool_json",
    ],
)
def test_requeue_strict_sidecar_rejects_malformed_controls(
    tmp_path: Path, case: str
) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    _, _, quarantined, sidecar = _quarantined(outbox, "e1")
    if case == "reason_not_json":
        sidecar.write_text("{not json", encoding="utf-8")
    elif case == "reason_not_object":
        sidecar.write_text("[1, 2]", encoding="utf-8")
    elif case == "extra_field":
        _rewrite_sidecar(sidecar, _extra_field)
    elif case == "other_reason_class":
        _rewrite_sidecar(sidecar, _other_class)
    elif case == "record_not_spool_json":
        quarantined.write_text("{}", encoding="utf-8")
    else:
        _rewrite_sidecar(sidecar, _mismatch(case.removesuffix("_mismatch")))

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 0
    assert _pending_names(outbox) == []
    assert quarantined.is_file()


def test_requeue_strict_sidecar_rejects_record_named_for_another_event(
    tmp_path: Path,
) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    _, _, quarantined, sidecar = _quarantined(outbox, "e1")
    renamed = quarantined.with_name("00000000000000000001_other.json")
    quarantined.rename(renamed)
    sidecar.rename(renamed.with_name(f"{renamed.stem}.reason.json"))

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 0
    assert _pending_names(outbox) == []


def test_requeue_strict_sidecar_requeues_a_well_formed_record(tmp_path: Path) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    _, pending, quarantined, sidecar = _quarantined(outbox, "e1")

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 1

    assert _pending_names(outbox) == [pending.name]
    assert not quarantined.exists()
    assert not sidecar.exists()
    assert outbox.read(pending).event_id == "e1"


def test_requeue_strict_sidecar_leaves_a_too_large_record(tmp_path: Path) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    _, _, quarantined, sidecar = _quarantined(outbox, "e1")

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=1) == 0

    assert quarantined.is_file()
    assert sidecar.is_file()


def test_requeue_terminal_suffix_only_requeues_a_dotted_event_id(
    tmp_path: Path,
) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    _, pending, quarantined, sidecar = _quarantined(outbox, "ev.reason.x")

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 1

    assert _pending_names(outbox) == [pending.name]
    assert not quarantined.exists()
    assert not sidecar.exists()


def test_requeue_terminal_suffix_only_never_reaches_a_neighbour(
    tmp_path: Path,
) -> None:
    outbox = SpoolOutbox(tmp_path / "spool")
    neighbour, _, neighbour_path, neighbour_sidecar = _quarantined(
        outbox, "ev.x", _DENIED
    )
    # A sidecar whose name, with every ".reason" removed, spells the neighbour.
    stray = outbox.quarantine_dir / f"{neighbour_path.stem}.reason.reason.json"
    stray.write_text(
        _reason(neighbour, _SIZE).model_dump_json(indent=2), encoding="utf-8"
    )

    assert outbox.requeue_quarantined(_SIZE, fits_within_bytes=_BIG) == 0

    assert neighbour_path.is_file()
    assert neighbour_sidecar.is_file()
    assert _pending_names(outbox) == []
