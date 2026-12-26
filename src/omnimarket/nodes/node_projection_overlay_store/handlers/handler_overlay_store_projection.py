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
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Coroutine, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.container.container_bus_record_reader import (
    log_reader_from_environment,
)
from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.handlers.overlay_store.store_backend_registry import (
    ProtocolStoreBackend,
)
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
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
