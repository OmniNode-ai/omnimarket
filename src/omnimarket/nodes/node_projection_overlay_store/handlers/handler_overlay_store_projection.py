# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store each loaded overlay or set, then publish what the store holds.

The snapshot is the store read back after the commit, so a reader on the bus sees what the database
holds and nothing else, and one whole record per overlay. A malformed load raises, which the runtime
dead-letters, and the stored overlay stays as it was.

A set (a write that names a write id, the revision it was built on and its audit row) is applied by the store
only on that revision, in one transaction with its provenance and its audit row. The audit topic then carries the
row read from the table, and the reply topic carries the committed or conflict answer under the write id. A
delivery of a write id that was applied before is answered again and applies nothing; it publishes the audit row
only if an earlier delivery did not.

A load the store has no use for is dropped: one older than the record it holds, or one that repeats that record within the
period the contract names (``writer.repeat_within_s``). While a load is delivered, the sets queued behind it are applied first
(``SetsAhead``), so nobody waits for loads to be told that a setting was written (OMN-24028).

The broker may keep the snapshot topic by time, and a record nobody writes again is then dropped. So the writer publishes
every record its table holds at its first delivery and then at ``writer.assert_held_every_s`` (OMN-28954), at the table's
own revision; a record the readers' store holds at a newer one is taken into the table first. Before it does, it counts the
settings the topic holds against the table's and hands the reading to the lab alarm delivery.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.container.container_bus_record_reader import (
    log_reader_from_environment,
)
from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.handlers.overlay_store.store_backend_registry import (
    ProtocolStoreBackend,
)
from omnimarket.handlers.overlay_store.store_postgres import (
    STORE_TABLE,
    PostgresOverlayStore,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlayStoreRecord,
    ModelOverlayStoreWrite,
)
from omnimarket.nodes.node_projection_overlay_store.handlers.sets_ahead import (
    SetsAhead,
)
from omnimarket.projection.envelope import strip_runner_injected_keys
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta, PublishFn
from omnimarket.protocols.protocol_bus_record_reader import ProtocolBusRecordReader

PublishKeyedFn = Callable[[str, bytes | None, bytes], Coroutine[Any, Any, None]]
StoreFactory = Callable[[Any], Any]
MirrorStoreFactory = Callable[[], ProtocolOverlayStore | None]

AheadReaderFactory = Callable[[], ProtocolBusRecordReader]
#: The overlay ids the snapshot topic holds now.
TopicIdsFn = Callable[[], Awaitable[Sequence[str]]]

_ALARM_CONDITION = "overlay_store_topic_short"
_LIST_HELD = f"SELECT DISTINCT overlay_id FROM {STORE_TABLE} ORDER BY overlay_id"

logger = logging.getLogger(__name__)

_STORE_TABLE = "overlay_store"
_SNAPSHOT_MARK = "onex.snapshot."


def mirror_store_from_environment(
    environ: Mapping[str, str],
    *,
    backends: Mapping[str, ProtocolStoreBackend] | None = None,
) -> ProtocolOverlayStore | None:
    """The settings store the process's bootstrap inputs name, or None when they name none (no kind set)."""
    if not environ.get(KIND_INPUT, "").strip():
        return None
    return build_overlay_store(
        environ,
        backends=backends,
        fetch_secrets=lambda names: {name: environ.get(name, "") for name in names},
    )


def brings_nothing(
    held: Mapping[str, Any] | None, load: ModelOverlayStoreWrite, repeat_within_s: float
) -> bool:
    """True for a load older than the held record, or one that repeats it before readers need its age renewed.

    A load of the held record's own time is a redelivery, not a repeat: an earlier delivery may have stored it and failed to
    publish it. Where an operator set a value the held digest differs from the loader's, so there the same source revision,
    written by a commit, is what says the overlay home has not changed."""
    if held is None:
        return False
    age_s = (
        load.loaded_at - datetime.fromisoformat(str(held["loaded_at"]))
    ).total_seconds()
    if age_s <= 0:
        return age_s < 0
    same = held["digest"] == load.digest or (
        bool(held.get("operator_paths"))
        and held["source_ref"] == load.source_ref
        and not load.source_ref.endswith("@uncommitted")
    )
    return same and age_s < repeat_within_s


class HandlerOverlayStoreProjectionRunner(BaseProjectionRunner):
    """One delivery: validate, store, read back, publish."""

    def __init__(
        self,
        contract_path: Path | None = None,
        *,
        publish_fn: PublishFn | None = None,
        publish_keyed_fn: PublishKeyedFn | None = None,
        store_factory: StoreFactory | None = None,
        mirror_store_factory: MirrorStoreFactory | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ahead_reader_factory: AheadReaderFactory | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        topic_ids_fn: TopicIdsFn | None = None,
    ) -> None:
        super().__init__(publish_fn=publish_fn)
        self._publish_keyed_fn = publish_keyed_fn
        self._store_factory = store_factory
        self._clock = clock
        self._mirror_store_factory = mirror_store_factory or self._environment_store
        self._environment_built: tuple[ProtocolOverlayStore | None] | None = None
        path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        with open(path) as handle:
            self._contract: dict[str, Any] = yaml.safe_load(handle)
        published = self._contract["event_bus"]["publish_topics"]
        self._snapshot_topic = next(
            t for t in published if t.startswith(_SNAPSHOT_MARK)
        )
        write_topics = self._contract["write_topics"]
        self._audit_topic: str = write_topics["audit"]
        self._reply_topic: str = write_topics["write_reply"]
        self._ahead_reader_factory = ahead_reader_factory
        self._monotonic = monotonic
        self._ahead: SetsAhead | None = None
        self._alarm_topic: str = write_topics["alarm"]
        self._topic_ids_fn = topic_ids_fn
        self._asserted_at: float | None = None
        self._turn: asyncio.Lock | None = None

    @property
    def _one_at_a_time(self) -> asyncio.Lock:
        """One record at a time: a renewal that read revision N must not be published after a set committed N + 1."""
        if self._turn is None:
            self._turn = asyncio.Lock()
        return self._turn

    @property
    def _assert_every_s(self) -> float:
        return float(self._contract["writer"]["assert_held_every_s"])

    def _sets_ahead(self) -> SetsAhead:
        """Built once: it remembers how far it has read. A runner whose publisher is injected reads ahead only with the
        reader it is given, because its broker is not the environment's."""
        if self._ahead is None:
            factory = self._ahead_reader_factory
            if (
                factory is None
                and self._publish_keyed_fn is None
                and self.kafka_bootstrap_servers
            ):
                factory = log_reader_from_environment
            self._ahead = SetsAhead(
                factory,
                self.subscribe_topics[0],
                float(self._contract["writer"]["look_ahead_every_s"]),
                self._monotonic,
            )
        return self._ahead

    def _environment_store(self) -> ProtocolOverlayStore | None:
        """Built once from the bootstrap inputs: a delivery reuses the one client."""
        if self._environment_built is None:
            self._environment_built = (mirror_store_from_environment(os.environ),)
        return self._environment_built[0]

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["subscribe_topics"])

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def poison_dlq_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["dlq_topics"])

    async def publish_dlq(self, topic: str, value: bytes) -> None:
        publish = await self.get_publish_fn()
        if publish is None:
            raise RuntimeError(f"no DLQ publisher configured for {topic}")
        await publish(topic, value)

    async def get_keyed_publish_fn(self) -> PublishKeyedFn | None:
        """Return the keyed publish callable: the injected one, else one over the shared producer.

        Returns ``None`` when no brokers are configured. As in ``get_publish_fn``, the callable
        resolves the live producer on every call, because the runtime host stops the producer
        after each delivery.
        """
        if self._publish_keyed_fn is not None:
            return self._publish_keyed_fn
        if await self._ensure_producer() is None:
            return None

        async def _publish_keyed(topic: str, key: bytes | None, value: bytes) -> None:
            if (live := await self._ensure_producer()) is None:
                raise RuntimeError("no Kafka producer available to publish")
            await live.send_and_wait(topic, value, key=key)

        return _publish_keyed

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        payload = strip_runner_injected_keys(data)
        payload.pop("_db", None)
        write = ModelOverlayStoreWrite.model_validate(payload)
        # Looked up at the call, so a test that replaces the module's store class reaches it.
        make_store = self._store_factory or PostgresOverlayStore
        store = make_store(self.db_for(_STORE_TABLE, operation="write").pool)
        await self._renew_when_due(store)
        await self._deliver(store, write)
        if write.write_id is None:
            try:
                for behind in await self._sets_ahead().behind(meta):
                    await self._deliver(store, behind)
            except Exception as exc:
                # The delivered load is applied. What stands behind it is applied in its own turn, as before.
                logger.warning(
                    "overlay-store: sets behind %s not applied ahead: %s: %s",
                    meta,
                    type(exc).__name__,
                    exc,
                )
        return True

    async def _renew_when_due(self, table: Any) -> None:
        """Run ``assert_held`` on the first delivery and once per interval; a failure never fails the delivery."""
        now = self._monotonic()
        if (
            self._asserted_at is not None
            and now - self._asserted_at < self._assert_every_s
        ):
            return
        self._asserted_at = now
        try:
            await self.assert_held(table)
        except Exception as exc:
            # Tried again after the repeat period, not at every delivery and not a whole interval later.
            self._asserted_at = (
                now
                - self._assert_every_s
                + float(self._contract["writer"]["repeat_within_s"])
            )
            logger.warning("overlay-store: renewal failed: %s", type(exc).__name__)

    async def assert_held(self, table: Any) -> int:
        """Publish the current record of every overlay the table holds, each at its own revision; the count published."""
        publish = await self.get_keyed_publish_fn()
        if publish is None:
            raise RuntimeError("no Kafka producer available to publish")
        overlay_ids = await self._held_ids(table)
        await self._count_topic(publish, table, overlay_ids)
        published, failed = 0, 0
        for overlay_id in overlay_ids:
            try:
                async with self._one_at_a_time:
                    await self._adopt(table, overlay_id)
                    current = await table.read_current(overlay_id)
                    if current is not None:
                        await self._publish_snapshot(publish, current)
                        published += 1
            except (
                Exception
            ) as exc:  # one record that cannot go out does not stop the rest
                failed += 1
                logger.error(
                    "overlay-store: %s not published: %s",
                    overlay_id,
                    type(exc).__name__,
                )
        logger.info(
            "overlay-store: published %d held records, %d failed", published, failed
        )
        return published

    async def _held_ids(self, table: Any) -> tuple[str, ...]:
        """Every overlay the table holds; none where the delivery has no pool to ask."""
        pool = self.db_for(_STORE_TABLE, operation="read").pool
        if pool is None:
            return ()
        async with pool.acquire() as conn:
            rows = await conn.fetch(_LIST_HELD)
        return tuple(str(row["overlay_id"]) for row in rows)

    async def _adopt(self, table: Any, overlay_id: str) -> None:
        """Take a record the readers' store holds at a higher revision, so no older one is published over it."""
        readers = self._mirror_store_factory()
        if readers is None:
            return
        held = await readers.read_current(overlay_id)
        if held is None:
            return
        try:
            record = ModelOverlayStoreRecord.model_validate(
                {
                    k: v
                    for k, v in held.items()
                    if k in ModelOverlayStoreRecord.model_fields
                }
            )
        except ValidationError as exc:
            # The fields and the kinds of fault only: a record's values are not for a log.
            faults = sorted(
                f"{'.'.join(str(p) for p in e['loc']) or 'record'}:{e['type']}"
                for e in exc.errors(include_input=False, include_context=False)
            )
            logger.error("overlay-store: %s not adopted: %s", overlay_id, faults)
            return
        if await table.adopt_version(record):
            logger.info(
                "overlay-store: adopted %s revision=%d digest=%s",
                overlay_id,
                record.revision,
                record.digest[:12],
            )

    def _topic_counter(self) -> TopicIdsFn | None:
        """The injected one, else a read by position of the environment's broker; a runner whose publisher is injected
        has no broker of the environment's to read."""
        if self._topic_ids_fn is not None:
            return self._topic_ids_fn
        factory = self._ahead_reader_factory
        if factory is None:
            if self._publish_keyed_fn is not None or not self.kafka_bootstrap_servers:
                return None
            factory = log_reader_from_environment
        return lambda: self._read_topic_ids(factory())

    async def _read_topic_ids(self, reader: ProtocolBusRecordReader) -> tuple[str, ...]:
        held: set[str] = set()
        async with asyncio.timeout(
            float(self._contract["writer"]["topic_read_budget_s"])
        ):
            async with reader.open((self._snapshot_topic,), ()) as session:
                while records := await session.poll(
                    max_records=int(self._contract["writer"]["topic_poll_records"]),
                    wait_s=0,
                ):
                    for item in records:
                        # The key is the overlay id; a record with no value takes it off the topic.
                        if item.key is not None and item.value:
                            held.add(item.key.decode("utf-8"))
        return tuple(held)

    async def _count_topic(
        self, publish: PublishKeyedFn, table: Any, overlay_ids: Sequence[str]
    ) -> None:
        """Tell the lab alarm whether the topic holds fewer settings than the table. A topic that cannot be read
        raises no alarm and clears none."""
        count = self._topic_counter()
        if count is None or not overlay_ids:
            return
        try:
            missing = sorted(set(overlay_ids) - set(await count()))
            named = int(self._contract["writer"]["alarm_names_listed"])
            detail = (
                f"{len(missing)} of {len(overlay_ids)} held settings are not on "
                f"{self._snapshot_topic}: {', '.join(missing[:named])}"
            )
            request = ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid.uuid4()),
                condition=_ALARM_CONDITION,
                outcome=EnumDeliveryCondition.ALARM
                if missing
                else EnumDeliveryCondition.OK,
                alarms=(
                    ModelLabAlarm(
                        condition=_ALARM_CONDITION,
                        subject=self._snapshot_topic,
                        detail=detail,
                    ),
                )
                if missing
                else (),
                evidence=detail,
            )
            if missing:
                logger.error("overlay-store: ALARM %s", detail)
            await publish(
                self._alarm_topic,
                _ALARM_CONDITION.encode("utf-8"),
                request.model_dump_json().encode("utf-8"),
            )
        except Exception as exc:
            logger.warning("overlay-store: topic not counted: %s", type(exc).__name__)

    async def _deliver(self, store: Any, write: ModelOverlayStoreWrite) -> None:
        """Store one record and publish what the store then holds; a load that brings nothing does neither."""
        if write.write_id is None and brings_nothing(
            await store.read_current(write.overlay_id),
            write,
            float(self._contract["writer"]["repeat_within_s"]),
        ):
            return
        reply = await store.apply_write(write)
        current = await store.read_current(write.overlay_id)
        # The settings store the readers query holds what the table holds: the record is put there before anything is
        # published, so a store that refuses fails the delivery and the redelivery applies the same write id again.
        settings_store = self._mirror_store_factory()
        if settings_store is not None and current is not None:
            # The readers' staleness bound reads the heartbeat: a record the store holds is as fresh as this write.
            await settings_store.write_version(
                {**current, "heartbeat_at": self._clock().isoformat()}
            )
        publish = await self.get_keyed_publish_fn()
        if publish is None:
            return
        committed = reply.outcome is EnumOverlayWriteOutcome.COMMITTED
        if write.write_id is not None and committed:
            # The audit topic carries the row the table holds, once: a delivery after a failed publish sends it.
            audit = await store.pending_audit(write.write_id)
            if audit is not None:
                await publish(
                    self._audit_topic,
                    f"{audit.overlay_id}:{audit.key}".encode(),
                    audit.model_dump_json().encode("utf-8"),
                )
                await store.mark_audit_published(write.write_id)
        if current is not None:
            await self._publish_snapshot(publish, current)
        if write.write_id is not None:
            await publish(
                self._reply_topic,
                write.write_id.encode("utf-8"),
                reply.model_dump_json().encode("utf-8"),
            )

    async def _publish_snapshot(
        self, publish: PublishKeyedFn, current: Mapping[str, Any]
    ) -> None:
        record = ModelOverlayStoreRecord.model_validate(current)
        await publish(
            self._snapshot_topic,
            record.overlay_id.encode("utf-8"),
            record.model_dump_json(exclude_defaults=True).encode("utf-8"),
        )


class OverlayStoreProjectionWriter(RuntimeProjectionWriter):
    """Runtime dispatch entrypoint: apply the runner once for each delivery."""

    runner_type = HandlerOverlayStoreProjectionRunner


__all__ = ["HandlerOverlayStoreProjectionRunner", "OverlayStoreProjectionWriter"]
