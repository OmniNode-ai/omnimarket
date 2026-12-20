# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delete the per-call consumer group a snapshot read joined, once the read has stopped (OMN-21996).

A snapshot read replays a topic from its earliest offset, which only a consumer group can do, so each call joins a
group named ``<prefix>.<hex32>``. The broker keeps an Empty group for 24 hours, so every call left one behind: 4,146
of them from the settings store's live-record read and 585 from the floor emissions read sat on the dev broker at
2026-12-14. The read deletes its own group after it stops. The delete is best effort: a bus that carries no broker
address (the in-memory bus) has nothing to delete, and a delete the broker refuses leaves the group to the consumer
group guard's reaper, which matches both shapes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

GroupDeleter = Callable[[Any, str], Awaitable[None]]


def _delete_blocking(
    client_config: dict[str, str | int | float | bool], group_id: str
) -> str:
    from confluent_kafka.admin import AdminClient

    admin = AdminClient(client_config)
    futures = admin.delete_consumer_groups([group_id], request_timeout=10.0)
    try:
        futures[group_id].result(timeout=10.0)
    except Exception as exc:
        return type(exc).__name__
    return ""


async def release_consumer_group(bus: Any, group_id: str) -> None:
    """Delete ``group_id`` on the broker ``bus`` is connected to; a no-op for a bus with no broker address."""
    servers = getattr(bus, "_bootstrap_servers", None)
    config = getattr(bus, "_config", None)
    if not servers or config is None:
        return
    from omnibase_infra.event_bus.kafka_auth import build_confluent_auth_config

    client_config: dict[str, str | int | float | bool] = {
        "bootstrap.servers": str(servers),
        **build_confluent_auth_config(config),
    }
    failure = await asyncio.to_thread(_delete_blocking, client_config, group_id)
    if failure:
        logger.warning("consumer group %s left for the reaper: %s", group_id, failure)


async def release_quietly(
    deleter: GroupDeleter | None, bus: Any, group_id: str
) -> None:
    """Run the deleter (the default one when None); a failure is logged and never reaches the read."""
    try:
        await (deleter or release_consumer_group)(bus, group_id)
    except Exception as exc:
        logger.warning(
            "consumer group %s left for the reaper: %s", group_id, type(exc).__name__
        )


__all__ = ["GroupDeleter", "release_consumer_group", "release_quietly"]
