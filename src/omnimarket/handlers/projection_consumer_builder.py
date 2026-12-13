"""Build the projection runner's Kafka consumer, by topic list or by pattern.

OMN-17427. A runner whose topic set is open-ended (one tenant-prefixed wire
topic per tenant, tenants arriving at any time) exposes ``topic_pattern``: an
anchored regex of CANONICAL topics. The consumer then subscribes by pattern
(``aiokafka`` ``subscribe(pattern=...)``) and a new tenant's topic is picked up
at the next metadata refresh with no contract change or redeploy. A runner
without ``topic_pattern`` keeps the explicit topic list. ``topics`` stays the
CANONICAL list in both cases: every log line, handler lookup and watermark is
expressed in it (OMN-18891), so only the consumer sees physical names.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

from omnimarket.topic_namespace import (
    apply_topic_namespace_all,
    resolve_topic_namespace,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


class ProtocolPatternSubscriber(Protocol):
    """The one consumer method this builder calls (aiokafka's ``subscribe``)."""

    def subscribe(self, *, pattern: str) -> None: ...


def physical_topic_pattern(pattern: str) -> str:
    """Prefix an anchored canonical ``pattern`` with the deployment namespace."""
    prefix = resolve_topic_namespace()
    if not prefix:
        return pattern
    return f"^{re.escape(prefix)}{pattern.removeprefix('^')}"


def build_projection_consumer[C: ProtocolPatternSubscriber](
    consumer_class: Callable[..., C],
    topics: Sequence[str],
    pattern: str | None,
    *,
    bootstrap_servers: str,
    group_id: str,
    client_id: str,
) -> C:
    """Return the not-yet-started consumer for ``topics`` or for ``pattern``."""
    # Lazy import (OMN-15800 AC6): kafka_auth pulls in the infra client stack.
    from omnibase_infra.event_bus.kafka_auth import (
        build_aiokafka_auth_kwargs_from_env,
    )

    kwargs: dict[str, Any] = {
        "bootstrap_servers": bootstrap_servers,
        "group_id": group_id,
        "client_id": client_id,
        "auto_offset_reset": "earliest",
        # OMN-13350 (fail-loud): the offset is committed explicitly ONLY after a
        # row is projected (or the message is a genuine non-event); a projection
        # error leaves it uncommitted so the message is re-read, never skipped.
        "enable_auto_commit": False,
        "value_deserializer": None,
        # OMN-15816: the managed Kafka listener is SASL_SSL/AWS_MSK_IAM-only; a
        # client built without these kwargs defaults to PLAINTEXT and is closed.
        **build_aiokafka_auth_kwargs_from_env(),
    }
    if pattern is None:
        return consumer_class(*apply_topic_namespace_all(topics), **kwargs)
    consumer = consumer_class(**kwargs)
    consumer.subscribe(pattern=physical_topic_pattern(pattern))
    return consumer
