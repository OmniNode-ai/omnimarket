# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_integration_reading_publish_effect --home <registry home> < batch.json``.

The hourly integration pass pipes one ``ModelIntegrationReadingBatch`` (JSON) on stdin. This module composes: it
validates the batch, has ``node_integration_projection_compute`` build the projection, and hands the effect handler
one typed publish command. Exit 0 when the projection was published; 1 when the bus refused; 65 when the batch or the
overlay cannot be read (nothing is published, and the chain ends in a typed failure). The interval between full copies
is the settings store's record the contract names; while it is unread the pass publishes a full copy and says so.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import os
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.emission_sink import (
    ChainEmitter,
    JsonlEmissionSink,
    ProtocolEmissionSink,
)
from omnimarket.handlers.floor_projection import (
    FoldedPublication,
    InMemorySnapshotSource,
    ProtocolSnapshotSource,
    fold_publications,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.floor_projection import (
    ModelFloorProjectionPublishOverlay,
    ModelFloorProjectionPublishResult,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.integration_reading import (
    ModelIntegrationProjection,
    ModelIntegrationPublishCommand,
    ModelIntegrationReadingBatch,
)
from omnimarket.models.model_operating_limits import ModelIntegrationPublishLimits
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    ProtocolEnvelopePublisher,
)
from omnimarket.nodes.node_floor_owner_map_publish_effect.runtime_floor_owner_map_publish import (
    build_publisher,
)
from omnimarket.nodes.node_floor_projection_read_effect.runtime_floor_projection_read import (
    build_source,
)
from omnimarket.nodes.node_integration_projection_compute.handlers import (
    HandlerIntegrationProjection,
)
from omnimarket.nodes.node_integration_reading_publish_effect.handlers import (
    IntegrationReadingPublishPass,
)
from omnimarket.nodes.node_integration_reading_publish_effect.handlers.owner_check import (
    check_owners,
    load_open_claim_lanes,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

NODE = "node_integration_reading_publish_effect"
EXIT_NOT_PUBLISHED = 1
EXIT_UNREADABLE = 65


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


def _chain(
    sink: ProtocolEmissionSink, clock: Callable[[], datetime] | None
) -> ChainEmitter:
    runtime = _contract()["runtime"]
    return ChainEmitter(
        sink,
        node=runtime["chain"],
        piece=int(runtime["piece"]),
        origin="real",
        clock=clock,
    )


def refuse(
    reason: str,
    detail: str,
    sink: ProtocolEmissionSink,
    clock: Callable[[], datetime] | None = None,
) -> None:
    """A batch or overlay that cannot be read: a start and a typed failure, nothing published."""
    chain = _chain(sink, clock)
    chain.start()
    chain.failure(reason, detail[:500])


async def run(
    batch: ModelIntegrationReadingBatch,
    overlay: ModelFloorProjectionPublishOverlay,
    publisher: ProtocolEnvelopePublisher,
    sink: ProtocolEmissionSink,
    *,
    producer: str,
    clock: Callable[[], datetime] | None = None,
    event_publisher: ProtocolEnvelopePublisher | None = None,
    held: FoldedPublication | None = None,
    limits: ModelIntegrationPublishLimits | None = None,
) -> ModelFloorProjectionPublishResult:
    """One pass with its chain: a start, then a success with the rows published, or a typed failure."""
    chain = _chain(sink, clock)
    chain.start()
    projection = HandlerIntegrationProjection().handle(batch)
    handler = IntegrationReadingPublishPass(
        publisher=publisher,
        producer=producer,
        event_publisher=event_publisher,
        held=held,
        limits=limits,
    )
    try:
        result = await handler.handle(
            ModelIntegrationPublishCommand(
                projection_id=overlay.projection_id, projection=projection
            )
        )
    except Exception as exc:
        chain.failure("integration_publish_failed", type(exc).__name__)
        raise
    chain.success(
        {
            "rows_published": result.entries,
            "unintegrated": projection.counts.unintegrated,
        }
    )
    return result


async def retain_previous_readings(
    batch: ModelIntegrationReadingBatch,
    source: ProtocolSnapshotSource,
    *,
    topic: str,
    projection_id: str,
) -> ModelIntegrationReadingBatch:
    """Merge the new readings with the latest bus snapshot before replacing it."""
    folded = fold_publications(await source.publications(topic), projection_id)
    latest = folded.envelope
    if folded.unparsable:
        raise ValueError(
            f"{folded.unparsable} integration publications are not projection envelopes"
        )
    if folded.incomplete:
        raise ValueError(folded.incomplete)
    if latest is None:
        raise ValueError(
            "no existing integration snapshot was readable for incremental publication"
        )
    previous = ModelIntegrationProjection.model_validate(latest.payload)
    return ModelIntegrationReadingBatch(
        as_of=max(previous.as_of, batch.as_of),
        origin=batch.origin,
        readings=(*previous.rows.values(), *batch.readings),
    )


def _held_source(
    overlay: ModelFloorProjectionPublishOverlay, env: Mapping[str, str]
) -> ProtocolSnapshotSource:
    """The source of what the snapshot topic holds, on the bus the pass publishes to."""
    config = _contract()["runtime"]["incremental"]
    read_overlay = load_structured_overlay(
        config["overlay_id"],
        ModelFloorProjectionReadOverlay,
        env,
        file_env=config["file_env"],
    )
    if (read_overlay.bus, read_overlay.kafka_bootstrap, read_overlay.bus_lane) != (
        overlay.bus,
        overlay.kafka_bootstrap,
        overlay.bus_lane,
    ):
        raise ValueError(
            "integration projection reader and publisher are on different buses"
        )
    return build_source(read_overlay, env, config["group_prefix"])


def _publish_limits() -> ModelIntegrationPublishLimits | None:
    """The stored limits; None, said on stderr, when they are not read: the pass then publishes a full copy."""
    try:
        return read_limits(
            _contract()["runtime"]["limits_record"], ModelIntegrationPublishLimits
        )
    except LimitsUnreadError as exc:
        sys.stderr.write(f"{NODE}: a full copy goes out: {exc}\n")
        return None


def _publish_over_held(
    *,
    home: Path,
    env: Mapping[str, str],
    batch: ModelIntegrationReadingBatch,
    incremental: bool,
    overlay: ModelFloorProjectionPublishOverlay,
    publisher: ProtocolEnvelopePublisher,
    sink: ProtocolEmissionSink,
    producer: str,
    event_publisher: ProtocolEnvelopePublisher | None = None,
) -> ModelFloorProjectionPublishResult:
    """Read what the topic holds, then publish over it: the changes, or a full copy when one is due.

    An incremental pass needs that read and fails without it. A whole pass that cannot make it sends a full copy.
    A pass without the stored limits sends a full copy too, of every row it retains.
    """
    runtime = _contract()["runtime"]
    source: ProtocolSnapshotSource | None = None
    try:
        source = _held_source(overlay, env)
    except Exception as exc:
        if incremental:
            raise
        sys.stderr.write(f"{NODE}: a full copy goes out: {type(exc).__name__}: {exc}\n")

    # Read outside the event loop: the store read runs its own.
    limits = None if source is None else _publish_limits()

    async def publish() -> ModelFloorProjectionPublishResult:
        merged = batch
        held: FoldedPublication | None = None
        if source is not None:
            try:
                topic = runtime["topic"]
                publications = await source.publications(topic)
                if incremental:
                    merged = await retain_previous_readings(
                        batch,
                        InMemorySnapshotSource({topic: publications}),
                        topic=topic,
                        projection_id=overlay.projection_id,
                    )
                held = fold_publications(publications, overlay.projection_id)
            except Exception as exc:
                if incremental:
                    refuse(
                        "integration_previous_snapshot_unread",
                        type(exc).__name__,
                        sink,
                    )
                    raise
                sys.stderr.write(
                    f"{NODE}: a full copy goes out: {type(exc).__name__}: {exc}\n"
                )
        return await run(
            merged,
            overlay,
            publisher,
            sink,
            producer=producer,
            event_publisher=event_publisher,
            held=held,
            limits=limits,
        )

    # Every publisher on this worker shares one read-and-publish lock, so two passes cannot both follow one state.
    # A process exit also releases it, so a timed-out attempt cannot strand the next read.
    lock = home / runtime["incremental"]["lock_relpath"]
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a", encoding="utf-8") as held_lock:
        fcntl.flock(held_lock.fileno(), fcntl.LOCK_EX)
        return asyncio.run(publish())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE, description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Retain existing readings on the integration projection while applying this batch.",
    )
    args = parser.parse_args(argv)
    env = os.environ
    runtime = _contract()["runtime"]
    sink = JsonlEmissionSink(args.home / runtime["journal_relpath"])
    try:
        overlay = load_structured_overlay(
            runtime["overlay"]["overlay_id"],
            ModelFloorProjectionPublishOverlay,
            env,
            file_env=runtime["overlay"]["file_env"],
        )
    except NodeOverlayError as exc:
        refuse("integration_overlay_unreadable", str(exc), sink)
        sys.stderr.write(f"{NODE}: {exc}\n")
        return EXIT_UNREADABLE
    try:
        batch = ModelIntegrationReadingBatch.model_validate_json(sys.stdin.read())
    except (ValidationError, ValueError) as exc:
        refuse("integration_batch_invalid", str(exc), sink)
        sys.stderr.write(
            f"{NODE}: the batch is not a ModelIntegrationReadingBatch: {exc}\n"
        )
        return EXIT_UNREADABLE
    # OMN-27837: only the new batch is judged, before the incremental merge retains older rows.
    try:
        refusals = check_owners(batch, lambda: load_open_claim_lanes(env))
    except LedgerReadError as exc:
        refuse("integration_owner_claims_unread", str(exc), sink)
        sys.stderr.write(f"{NODE}: the open claims could not be read: {exc}\n")
        return EXIT_NOT_PUBLISHED
    if refusals:
        refuse("integration_batch_invalid", "; ".join(refusals), sink)
        sys.stderr.write("\n".join(refusals) + "\n")
        return EXIT_UNREADABLE
    host = env.get("HOSTNAME", "") or os.uname().nodename
    try:
        publisher = build_publisher(overlay, env, runtime["topic"])
        # OMN-25103: the same pass on the event topic node_projection_floor_integration reads.
        event_publisher = build_publisher(
            overlay.for_event(), env, runtime["event_topic"]
        )
        producer = f"{NODE}:{host}"
        result = _publish_over_held(
            home=args.home,
            env=env,
            batch=batch,
            incremental=args.incremental,
            overlay=overlay,
            publisher=publisher,
            sink=sink,
            producer=producer,
            event_publisher=event_publisher,
        )
    except Exception as exc:
        sys.stderr.write(f"{NODE}: {type(exc).__name__}: {exc}\n")
        return EXIT_NOT_PUBLISHED
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["main", "refuse", "run"]
