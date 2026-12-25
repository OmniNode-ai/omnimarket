# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-delivery handler duration log for the projection writers (OMN-27557)."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)


@contextmanager
def log_delivery_duration(node: str, topic: str, outcome: str = "") -> Iterator[None]:
    """Log how long one delivery took in the handler, whether it returned or raised.

    The dev runtime's delegation projection group moved 10 events a minute, 6 s
    for each, and the log held no figure that separated the handler from the
    pool open, the dispatch and the dead letter route. One line per delivery,
    ``handler_duration_ms`` first, makes that readable.
    """
    started = time.monotonic()
    status = "ok"
    try:
        yield
    except BaseException:
        status = "raised"
        raise
    finally:
        logger.info(
            "OMN-27557: handler_duration_ms=%.1f node=%s topic=%s status=%s%s",
            (time.monotonic() - started) * 1000.0,
            node,
            topic,
            status,
            f" outcome={outcome}" if outcome else "",
        )


class AcknowledgingDelivery:
    """Delivery steps shared by the runtime projection writers (OMN-27557)."""

    def acknowledge_before_delivery(
        self, topic: str, data: dict[str, Any], meta: Any
    ) -> bool:
        """Whether this delivery is answered here, so no pool opens for it.

        False by default. A writer overrides it for a delivery it would only
        skip, so that the skip costs no connection.
        """
        return False

    def deliver_acknowledging(
        self, host: Any, topic: str, data: dict[str, Any], meta: Any
    ) -> bool:
        """Answer the delivery here when acknowledged, else deliver it; both are timed."""
        with log_delivery_duration(type(self).__name__, topic):
            if self.acknowledge_before_delivery(topic, data, meta):
                return True
            return bool(host.deliver(topic, data, meta))
