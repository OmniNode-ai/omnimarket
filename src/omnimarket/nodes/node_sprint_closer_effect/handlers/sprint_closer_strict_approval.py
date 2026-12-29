# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict read of the stored live write approval (OMN-28562).

A permission is answered only from a complete reading. A declared settings store is asked alone, and its failure is
final. Only when none is declared is the lane's snapshot topic read, every partition from its earliest kept record to
the end offsets taken at the start, with no kept copy and no group. The highest revision decides, whatever the load
times say. Anything else is unread, with its reason, and unread writes nothing.

The general readers of the topic stay as they are: they pass over a malformed record and keep what they folded, which
is right for a setting and wrong for a permission.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.handlers.overlay_store import (
    customer_path_settings,
    lane_log_strict_read,
)
from omnimarket.handlers.overlay_store.declared_source import lane_bus_overlay
from omnimarket.handlers.overlay_store.lane_log_strict_read import StrictReadUnreadError
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
from omnimarket.models.overlay_store import ModelOverlayStoreRecord
from omnimarket.nodes.node_sprint_closer_effect.handlers import unique_json_members
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelLiveApprovalReading,
    ModelSprintCloserLiveApproval,
    ModelStrictApprovalReadRequest,
)

if TYPE_CHECKING:
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay

SETTING_ID = "sprint_closer_live_approval"

DECISION_POINT = (
    "permission is decided at the partition ends taken when the last approval read before a write starts, "
    "and a withdrawal after that point may still allow that one write"
)

CLAIM_POINT = "before the claim a withdrawal always wins, after it only as best effort"


def _held_record(document_bytes: bytes) -> tuple[int, ModelOverlayStoreRecord]:
    """One record stored under the requested key, with its revision; anything short of that raises."""
    raw = json.loads(
        document_bytes.decode("utf-8"), object_pairs_hook=unique_json_members
    )
    if not isinstance(raw, dict):
        raise StrictReadUnreadError("a malformed record stands under the requested key")
    revision = raw.get("revision")
    # bool is an int to isinstance, and the record's model would take the text "8" for 8.
    if type(revision) is not int or revision < 1:
        raise StrictReadUnreadError(
            "a record's revision is no whole number the store gives"
        )
    return revision, ModelOverlayStoreRecord.model_validate(raw)


# The runtime's own name for the publisher of a projection's terminal notice.
_NOTICE_SOURCE = "projection-reducer"


def _is_projection_notice(value: bytes, topic: str) -> bool:
    """True only for the projection's own terminal notice, which shares the settings topic and has no key.

    The runtime publishes it after each record: its own envelope, from its own source, of the topic's event type, whose
    payload is ``projected`` exactly true. It carries no field the envelope does not declare, so no setting field, and
    no member twice. Any other record with no key stays one whose key cannot be told.
    """
    try:
        raw = json.loads(value.decode("utf-8"), object_pairs_hook=unique_json_members)
        if not isinstance(raw, dict) or not set(raw) <= set(
            ModelEventEnvelope.model_fields
        ):
            return False
        ModelEventEnvelope[dict[str, object]].model_validate(raw)
    except ValueError:
        return False
    payload = raw.get("payload")
    return (
        raw.get("event_type") == topic
        and raw.get("source_tool") == _NOTICE_SOURCE
        and isinstance(payload, dict)
        and set(payload) == {"projected"}
        and payload["projected"] is True
    )


def _strict_record(
    records: Sequence[tuple[bytes | None, bytes]],
    topic: str,
    overlay_id: str,
    document_model: type[ModelSprintCloserLiveApproval]
    | type[ModelSprintCloserRunLimits],
) -> Mapping[str, object] | None:
    """Validate every revision under one key, including superseded documents."""
    by_revision: dict[int, ModelOverlayStoreRecord] = {}
    for key, value in records:
        if key is None:
            if _is_projection_notice(value, topic):
                continue
            raise StrictReadUnreadError("a record whose key cannot be told")
        try:
            if key.decode("utf-8") != overlay_id:
                continue
        except UnicodeDecodeError as exc:
            raise StrictReadUnreadError("a record whose key cannot be told") from exc
        try:
            revision, record = _held_record(value)
            if record.overlay_id != overlay_id:
                raise StrictReadUnreadError(
                    "a malformed record stands under the requested key"
                )
            document_model.model_validate(record.document)
        except StrictReadUnreadError:
            raise
        except Exception as exc:
            raise StrictReadUnreadError(
                "a malformed record stands under the requested key"
            ) from exc
        existing = by_revision.get(revision)
        if existing is not None and existing.digest != record.digest:
            raise StrictReadUnreadError("two documents under one revision")
        by_revision[revision] = record
    if not by_revision:
        return None
    return by_revision[max(by_revision)].model_dump(mode="json")


def decide_strict_approval(
    records: Sequence[tuple[bytes | None, bytes]], topic: str
) -> ModelLiveApprovalReading:
    """The approval a complete reading holds, from the key and value of every record read."""
    return _declared_reading(
        _strict_record(records, topic, SETTING_ID, ModelSprintCloserLiveApproval)
    )


def _declared_reading(record: Mapping[str, object] | None) -> ModelLiveApprovalReading:
    """The declared store's current record, held to the same revision and document rules."""
    if record is None:
        return ModelLiveApprovalReading()
    revision = record.get("revision")
    if type(revision) is not int or revision < 1:
        raise StrictReadUnreadError(
            "a record's revision is no whole number the store gives"
        )
    approval = ModelSprintCloserLiveApproval.model_validate(record.get("document"))
    return ModelLiveApprovalReading(
        approved_ticket_ids=approval.approved_ticket_ids,
        entries=approval.entries,
        revision=revision,
    )


def settings_contract() -> dict[str, Any]:
    """The settings command owns the topics and read budgets."""
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        _contract,
    )

    return _contract()


async def read_lane_record(
    overlay: ModelOverlayStoreLoadOverlay,
    overlay_id: str,
    document_model: type[ModelSprintCloserLiveApproval]
    | type[ModelSprintCloserRunLimits],
    contract: Mapping[str, Any],
) -> Mapping[str, object] | None:
    """Read the complete record for this key afresh, never a retained snapshot."""
    topic = contract["snapshot_read"]["topic"]
    budget_s = float(contract["config"]["read_max_window_s"])
    async with asyncio.timeout(budget_s):
        async with lane_log_strict_read.open_lane_consumers(overlay) as consumers:
            consumer = consumers()
            try:
                await consumer.start()
                records = await lane_log_strict_read.read_kept_records(
                    consumer, topic, budget_s
                )
            finally:
                await consumer.stop()
    return _strict_record(records, topic, overlay_id, document_model)


def _run[ResultT](work: Callable[[], ResultT]) -> ResultT:
    """Run ``work``, which starts its own event loop, from sync code in or out of a running one."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return work()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(work).result()


def strict_read(
    floor_revision: int | None, bus_lane: str | None = None
) -> ModelLiveApprovalReading:
    """One read made anew; the answer may not go below ``floor_revision``."""
    source = "the declared settings store"
    try:
        store = customer_path_settings.declared_store_from_inputs(SETTING_ID)
        if store is not None:
            record = customer_path_settings.read_store_record(store, SETTING_ID)
        else:
            source = "the lane's store"
            overlay = lane_bus_overlay()
            if overlay is None:
                raise StrictReadUnreadError(
                    "no settings store is declared and no declared root names the lane's store"
                )
            if bus_lane is not None:
                overlay = overlay.model_copy(update={"bus_lane": bus_lane})
            if not overlay.bus_lane:
                raise StrictReadUnreadError(
                    "no settings store is declared and the loader's overlay names no lane"
                )
            source = f"the settings topic on lane {overlay.bus_lane}"
            record = _run(
                lambda: asyncio.run(
                    read_lane_record(
                        overlay,
                        SETTING_ID,
                        ModelSprintCloserLiveApproval,
                        settings_contract(),
                    )
                )
            )
        reading = _declared_reading(record)
    except Exception as exc:  # anything else is one fact: the approval was not read
        reason = str(exc) if isinstance(exc, StrictReadUnreadError) else repr(exc)
        return ModelLiveApprovalReading(
            unread_reason=f"{source}: {reason}"[:300], source=source
        )
    floor = floor_revision
    if floor is not None and reading.revision is not None and reading.revision < floor:
        return ModelLiveApprovalReading(
            unread_reason=f"{source}: revision {reading.revision} is lower than {floor} seen before",
            source=source,
        )
    return reading.model_copy(update={"source": source})


class StrictApprovalReader:
    """Reads the approval anew on every call and keeps only the highest revision seen, which no later read may go below.

    The closer holds one for as long as its process lives, so the floor covers every run that process makes.
    """

    def __init__(
        self,
        read: Callable[[ModelStrictApprovalReadRequest], ModelLiveApprovalReading]
        | None = None,
        *,
        bus_lane: str | None = None,
    ) -> None:
        self._read = read
        self._bus_lane = bus_lane
        self._floor: int | None = None
        # A batch's tickets write at once and share the floor.
        self._lock = threading.Lock()

    def __call__(self) -> ModelLiveApprovalReading:
        request = ModelStrictApprovalReadRequest(
            floor_revision=self._floor, bus_lane=self._bus_lane
        )
        reading = (
            strict_read(request.floor_revision, request.bus_lane)
            if self._read is None
            else self._read(request)
        )
        if reading.revision is None:
            return reading
        with self._lock:
            # A read that began before another one raised the floor is held to the raised one.
            if self._floor is not None and reading.revision < self._floor:
                return ModelLiveApprovalReading(
                    unread_reason=f"revision {reading.revision} is lower than {self._floor} seen before",
                    source=reading.source,
                )
            self._floor = reading.revision
        return reading


__all__ = [
    "CLAIM_POINT",
    "DECISION_POINT",
    "SETTING_ID",
    "StrictApprovalReader",
    "decide_strict_approval",
    "read_lane_record",
    "settings_contract",
    "strict_read",
]
