# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's strict read of the stored live write approval, as the node's handler (OMN-28562)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.declared_source import lane_bus_overlay
from omnimarket.handlers.overlay_store.lane_log_strict_read import (
    StrictReadUnreadError,
    assign_partitions,
    open_lane_consumers,
)
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
from omnimarket.models.overlay_store import (
    ModelOverlayStoreLoadOverlay,
    ModelOverlayStoreWrite,
    ModelOverlayWriteReply,
)
from omnimarket.nodes.node_overlay_setting_set_effect import publish_overlay_write
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
    CloseClaimRefusedError,
    CloseClaimUnknownError,
    ProtocolClaimStore,
    settle_claim,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BUS_LANE_ENV,
    LIMITS_RECORD,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    SETTING_ID,
    read_lane_record,
    settings_contract,
    strict_read,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelClaimDecision,
    ModelClaimDecisionRequest,
    ModelLiveApprovalReading,
    ModelSprintCloserLiveApproval,
    ModelStrictApprovalReadRequest,
)

if TYPE_CHECKING:
    from aiokafka.structs import TopicPartition

    from omnimarket.handlers.bus_record_reader_kafka import ProtocolOffsetConsumer


class HandlerStrictApprovalRead:
    """One read per request; it keeps nothing between two."""

    def handle(
        self, request: ModelStrictApprovalReadRequest
    ) -> ModelLiveApprovalReading:
        return strict_read(request.floor_revision, request.bus_lane)


async def _reply_window(
    consumer: ProtocolOffsetConsumer,
    partitions: list[TopicPartition],
    starts: Mapping[TopicPartition, int],
    window_s: float,
    read_budget_s: float,
) -> tuple[tuple[bytes | None, bytes], ...]:
    """Collect through the deadline, then drain exactly the tail visible at that instant."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window_s
    at = dict(starts)
    records: list[tuple[bytes | None, bytes]] = []

    async def poll(
        wanted: list[TopicPartition],
        remaining: float,
        ends: Mapping[TopicPartition, int] | None = None,
    ) -> None:
        fetched = await consumer.getmany(
            *wanted, timeout_ms=max(0, int(remaining * 1000)), max_records=None
        )
        for partition, items in fetched.items():
            if partition not in wanted:
                raise StrictReadUnreadError("unexpected reply partition")
            for item in items:
                if item.offset != at[partition]:
                    raise StrictReadUnreadError("a reply offset was skipped")
                at[partition] += 1
                if ends is None or item.offset < ends[partition]:
                    records.append((item.key, item.value or b""))
        for partition in partitions:
            if await consumer.position(partition) != at[partition]:
                raise StrictReadUnreadError("the reply reader's position moved")

    while (remaining := deadline - loop.time()) > 0:
        await poll(partitions, remaining)
    ends = await consumer.end_offsets(partitions)
    numbers = consumer.partitions_for_topic(partitions[0].topic)
    if numbers != {p.partition for p in partitions} or any(
        p not in ends or ends[p] < at[p] for p in partitions
    ):
        raise StrictReadUnreadError("the reply partitions changed")
    while behind := [p for p in partitions if at[p] < ends[p]]:
        previous = at.copy()
        await poll(behind, read_budget_s, ends)
        if at == previous:
            raise StrictReadUnreadError("the reply reader did not reach the end")
    return tuple(records)


class BusClaimStore:
    """Use the settings command's wire format, with one publication and a complete reply window."""

    def __init__(
        self,
        overlay: ModelOverlayStoreLoadOverlay,
        decide: Callable[[ModelClaimDecisionRequest], ModelClaimDecision],
    ) -> None:
        self._decide = decide
        self._overlay = overlay
        # The wire contract is constant for this invocation. Each record is read anew.
        self._contract = settings_contract()

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        models: dict[
            str, type[ModelSprintCloserLiveApproval] | type[ModelSprintCloserRunLimits]
        ] = {
            SETTING_ID: ModelSprintCloserLiveApproval,
            LIMITS_RECORD: ModelSprintCloserRunLimits,
        }
        return await read_lane_record(
            self._overlay, overlay_id, models[overlay_id], self._contract
        )

    async def apply_write(
        self, write: ModelOverlayStoreWrite
    ) -> ModelOverlayWriteReply:
        if write.write_id is None or write.based_on_revision is None:
            raise ValueError("a claim needs a write id and revision")
        contract = self._contract
        topic = contract["event_bus"]["publish_topics"][0]
        reply_topic = contract["reply_read"]["topic"]
        config = contract["config"]
        window_s = float(config["reply_timeout_s"])
        budget_s = float(config["read_max_window_s"])
        async with asyncio.timeout(budget_s + window_s):
            async with open_lane_consumers(self._overlay) as consumers:
                consumer = consumers()
                try:
                    await consumer.start()
                    partitions = await assign_partitions(consumer, reply_topic)
                    starts = await consumer.end_offsets(partitions)
                    for partition in partitions:
                        offset = starts[partition]
                        consumer.seek(partition, offset)
                        if await consumer.position(partition) != offset:
                            raise StrictReadUnreadError(
                                "the reply reader did not start at the end"
                            )
                    await publish_overlay_write(consumers.bus, topic, write)
                    records = await _reply_window(
                        consumer, partitions, starts, window_s, budget_s
                    )
                finally:
                    await consumer.stop()
        decision = self._decide(
            ModelClaimDecisionRequest(
                operation="collect",
                write_id=write.write_id,
                overlay_id=write.overlay_id,
                revision=write.based_on_revision,
                records=records,
            )
        )
        if decision.reply is None:
            raise StrictReadUnreadError(
                f"no unambiguous reply for the claim write ({decision.unrelated} unrelated records)"
            )
        return decision.reply


def claim_store(
    bus_lane: str | None,
    decide: Callable[[ModelClaimDecisionRequest], ModelClaimDecision],
) -> ProtocolClaimStore:
    """Use the declared store alone. Otherwise bind the loader to the starter's lane."""
    environ = process_environment()
    kind = environ.get(KIND_INPUT, "").strip()
    try:
        store = customer_path_settings.declared_store_from_inputs(SETTING_ID)
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"declared settings store {kind} did not open ({type(exc).__name__})"
        ) from None
    if store is not None or kind:
        if isinstance(store, ProtocolClaimStore) and callable(store.apply_write):
            return store
        raise CloseClaimRefusedError(
            f"declared settings store {kind} cannot compare and write"
        )
    try:
        overlay = lane_bus_overlay()
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"the settings bus could not be named ({type(exc).__name__})"
        ) from None
    if overlay is None or not bus_lane:
        raise CloseClaimRefusedError(
            "no declared settings store and no settings bus on the command's lane"
        )
    if (
        overlay.kafka_bootstrap
        or environ.get("ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP", "").strip()
    ):
        raise CloseClaimRefusedError(
            "close-once requires one lane without a separate bootstrap"
        )
    try:
        return BusClaimStore(overlay.model_copy(update={"bus_lane": bus_lane}), decide)
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"the settings bus contract could not be read ({type(exc).__name__})"
        ) from None


async def read_claim_limits(
    store: ProtocolClaimStore,
) -> tuple[ModelSprintCloserRunLimits, int]:
    """The stored limits and the revision of the record they are, from one read; unread raises before a claim."""
    unread = f"LIMITS_UNREAD: record={LIMITS_RECORD}"
    try:
        record = await store.read_current(LIMITS_RECORD)
        if record is None:
            raise CloseClaimRefusedError(f"{unread}: the store holds no record of it")
        revision = record.get("revision")
        if type(revision) is not int or revision < 1:
            raise CloseClaimRefusedError(f"{unread}: its revision is no whole number")
        return ModelSprintCloserRunLimits.model_validate(
            record.get("document")
        ), revision
    except CloseClaimRefusedError:
        raise
    except ValidationError as exc:
        keys = sorted(
            {str(e["loc"][0]) if e["loc"] else "<document>" for e in exc.errors()}
        )
        raise CloseClaimRefusedError(
            f"{unread}: missing or invalid: {','.join(keys)}"
        ) from None
    except Exception as exc:
        raise CloseClaimRefusedError(
            f"{unread}: the settings store did not answer ({type(exc).__name__})"
        ) from None


def settle_command(
    ap: argparse.ArgumentParser,
    args: argparse.Namespace,
    store_for: Callable[[str | None], ProtocolClaimStore],
) -> int:
    """``close-once --settle``: end one claim whose run sent nothing. Nothing is sent and no setting is read but it."""
    if args.settle is None:
        ap.error("--expect-revision goes with --settle")
    if args.verb != "close-once":
        ap.error(f"--settle is close-once's, not {args.verb}'s")
    if args.live or args.ticket:
        ap.error("--settle sends nothing and takes no --live and no --ticket")
    if len(args.settle) > 1:
        ap.error(f"--settle takes one ticket; named: {', '.join(args.settle)}")
    if args.expect_revision is None:
        ap.error(
            "--settle needs --expect-revision, the revision the record was read at"
        )
    try:
        store = store_for(process_environment().get(BUS_LANE_ENV, "").strip())
    except CloseClaimRefusedError as exc:
        ap.error(str(exc))
    if (
        isinstance(store, BusClaimStore)
        and ModelKafkaEventBusConfig.default().max_retry_attempts
    ):
        ap.error("--settle needs publish resends off (KAFKA_MAX_RETRY_ATTEMPTS)")
    ticket_id = args.settle[0]
    try:
        revision = asyncio.run(
            settle_claim(
                store,
                ticket_id=ticket_id,
                expected_revision=args.expect_revision,
                write_id=str(uuid4()),
                now=datetime.now(UTC),
            )
        )
    except CloseClaimUnknownError as exc:
        sys.stdout.write(json.dumps({"unknown_outcome": str(exc)}) + "\n")
        return 1
    except CloseClaimRefusedError as exc:
        sys.stderr.write(f"not settled: {exc}\n")
        return 1
    sys.stdout.write(json.dumps({"settled": ticket_id, "revision": revision}) + "\n")
    return 0


__all__ = [
    "BusClaimStore",
    "HandlerStrictApprovalRead",
    "claim_store",
    "read_claim_limits",
    "settle_command",
]
