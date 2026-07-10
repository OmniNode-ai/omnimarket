# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Handler for the user-correction observer EFFECT node (OMN-12846).

Observes a typed ``ModelUserCorrectionEvent`` and republishes it as a durable
fact on the bus. The publish topic is resolved from injected config (which
mirrors ``event_bus.publish_topics`` in ``contract.yaml``) — this handler never
hardcodes a topic literal. Topic resolution and event-bus publication for the
returned fact are owned by the runtime dispatch layer, which reads the
contract-declared ``event_bus.publish_topics`` generically.

The republished fact carries the full category + failure-axis dimensions and the
mandatory context linkage. It is consumed downstream as a context-selection
signal ONLY (only the MISUNDERSTANDING axis counts against context selection);
it is never wired into an agent-output reward (anti-sycophancy invariant).
"""

from __future__ import annotations

import logging

from omnimarket.intelligence.events import ModelUserCorrectionEvent
from omnimarket.nodes.node_user_correction_observer_effect.models import (
    ModelUserCorrectionObserverConfig,
)

logger = logging.getLogger(__name__)

HANDLER_ID_USER_CORRECTION_OBSERVER = "user-correction-observer"


class HandlerUserCorrectionObserver:
    """EFFECT handler that republishes typed user corrections as durable facts.

    The publish topic is taken from the injected config's ``publish_topics``
    (first entry), which mirrors the contract's ``event_bus.publish_topics``.
    """

    def __init__(
        self,
        config: ModelUserCorrectionObserverConfig | None = None,
    ) -> None:
        self._config = (
            config if config is not None else ModelUserCorrectionObserverConfig()
        )

    @property
    def publish_topic(self) -> str:
        """Resolve the publish topic from config (contract-sourced)."""
        if not self._config.publish_topics:
            raise ValueError(
                "user-correction observer config declares no publish_topics; "
                "the topic must be sourced from contract.yaml event_bus"
            )
        return self._config.publish_topics[0]

    async def handle(
        self, payload: ModelUserCorrectionEvent
    ) -> ModelUserCorrectionEvent:
        """Republish the observed correction as a durable EFFECT fact.

        The inbound ``payload`` is already validated into a typed
        ``ModelUserCorrectionEvent`` by the runtime dispatch layer (the model
        validator rejects an orphan correction with no context linkage). The
        handler republishes it unchanged; the runtime publishes the returned
        model on the contract-declared publish topic.
        """
        logger.info(
            "Republished user correction",
            extra={
                "handler": HANDLER_ID_USER_CORRECTION_OBSERVER,
                "category": payload.category.value,
                "failure_axis": payload.failure_axis.value,
                "counts_toward_context_failure": (
                    payload.counts_toward_context_failure
                ),
                "publish_topic": self.publish_topic,
            },
        )

        return payload


__all__ = [
    "HANDLER_ID_USER_CORRECTION_OBSERVER",
    "HandlerUserCorrectionObserver",
]
