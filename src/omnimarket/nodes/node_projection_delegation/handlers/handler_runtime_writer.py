# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the delegation projection."""

import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.models.boundary_failure_terminal import (
    acknowledge_boundary_failure_terminal,
)
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.models.model_projection_request_noop import (
    EnumRequestNoopStage,
    ModelProjectionRequestNoopComputeRequest,
    ModelRequestNoopAnswer,
    ModelRequestNoopCapture,
    ModelRequestNoopFacts,
    ModelRequestNoopFailure,
    ModelRequestNoopFields,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    capture_request_prompt,
    discard_held_prompt,
    held_prompt_for_terminal,
    request_tenant,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.envelope import envelope_tenant_identity
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.snapshot_publisher import SnapshotPayloadTooLargeError
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

logger = logging.getLogger(__name__)
_LOG = logging.getLogger(__name__)
# The container's look-up key: typed as a plain class, since a protocol is abstract.
_DECISION: type = ProtocolProjectionRequestNoop

# True only while the base writer handles a terminal this runner filled in.
_FILLED: ContextVar[bool] = ContextVar("cloud_run_prompt_filled", default=False)

# The slot one delivery's writer opens; the runner leaves a request's capture in it.
_CAPTURED: ContextVar[list[ModelRequestNoopCapture] | None] = ContextVar(
    "request_noop_facts", default=None
)


class _FilledTerminalRefusedError(Exception):
    """The base writer refused a terminal this runner filled; it is replayed as it came."""


class HandlerCloudRunPrompt(DelegationProjectionRunner):
    """The delegation writer, keeping a cloud run's prompt on its row (OMN-27474 AC5).

    A cloud run's canonical terminal carries no prompt and must not (MD-42); the
    prompt is only on the run's ``delegation-request.v1`` command. The request is
    held per (tenant, run) in ``cloud_run_prompt_store`` and writes no row; the
    same tenant's terminal, arriving without a prompt, reaches the unchanged base
    writer with it filled in. The base writer is a baselined file (OMN-20304).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        topics = self._contract.get("event_bus", {}).get("subscribe_topics", [])
        self._topic_delegation_request: str = next(
            (t for t in topics if "delegation-request" in t), ""
        )

    async def _hold_tenant(self, tenant: object) -> str | None:
        """The tenant as the writer stamps it, or its own spelling.

        Any resolver failure (an unknown tenant, the registry mirror not caught
        up, a database error) keeps the tenant's own spelling: holding a prompt
        must never fail or quarantine the command it came on.
        """
        raw = tenant.strip() if isinstance(tenant, str) else ""
        if not raw:
            return None
        try:
            resolved = await self._resolve_write_tenant_uuid(raw)
        except Exception:
            return raw
        return (resolved or "").strip() or raw

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        if self._topic_delegation_request and topic == self._topic_delegation_request:
            # Acknowledged, never projected: a request-only row would read as a
            # phantom run, and False also skips the applied emit.
            raw = request_tenant(data, envelope_tenant_identity(data))
            capture = capture_request_prompt(data, await self._hold_tenant(raw))
            slot = _CAPTURED.get()
            if slot is not None:
                slot.append(capture)
            return False
        if topic not in {
            self._topic_delegation_completed,
            self._topic_delegation_failed,
        }:
            return await super().project_event(topic, data, meta)
        own = data.get("prompt_text")
        if isinstance(own, str) and own.strip():
            return await super().project_event(topic, data, meta)
        raw_tenant = data.get("tenant_id")
        tenant = await self._hold_tenant(raw_tenant)
        held = held_prompt_for_terminal(data, tenant, raw_tenant)
        if held is None:
            return await super().project_event(topic, data, meta)
        token = _FILLED.set(True)
        try:
            projected = await super().project_event(
                topic, {**data, "prompt_text": held}, meta
            )
        except _FilledTerminalRefusedError:
            projected = None
        finally:
            _FILLED.reset(token)
        if projected is None:
            # Refused before any write: the base handles the terminal exactly as
            # it came, so its dead-letter copy and reason never carry the prompt.
            return await super().project_event(topic, data, meta)
        if projected:
            # Dropped only after an applied write, so a redelivery still finds it.
            discard_held_prompt(data, tenant, raw_tenant)
        return projected

    async def publish_snapshot_delta(
        self, exposure: ProjectionTableConfig, **delta: Any
    ) -> bool:
        """An aggregate view too big for one record is logged and left out (OMN-23369).

        The same row encodes to the same size every time. Raising left the tenant
        dirty, so every view was read again once per interval, with no write. The
        other views publish, and the next write reads this one again. A per-row
        delta still raises: it is that row's only carrier.
        """
        try:
            return await super().publish_snapshot_delta(exposure, **delta)
        except SnapshotPayloadTooLargeError as err:
            if exposure not in self._aggregate_exposures:
                raise
            logger.error(
                "OMN-23369: aggregate view not published for tenant %s: %s",
                delta.get("tenant_id"),
                err,
            )
            return False

    async def _route_malformed_to_dlq(
        self, data: dict[str, Any], reason: str, meta: MessageMeta | None = None
    ) -> bool:
        # MD-42: a terminal carrying a held prompt never reaches the bus; the
        # base refuses a terminal before writing it, so it is replayed unfilled.
        if _FILLED.get():
            raise _FilledTerminalRefusedError
        return await super()._route_malformed_to_dlq(data, reason, meta)


def unavailable_request_noop(
    failure: ModelRequestNoopFailure,
) -> ModelRequestNoopAnswer:
    """Say what is published when the no-op decision gave no answer.

    The failure names the stage that failed and the class of the error.
    Answer the fields to publish and whether the class of the error may be
    logged: whichever stage failed, nothing is attested, and only the class
    of the error may be logged, because its text can carry the request.
    """
    return ModelRequestNoopAnswer(
        fields=ModelRequestNoopFields(reason=None),
        log_error_type=True,
    )


def ask_request_noop(
    ask: Callable[[], ModelRequestNoopFields],
    reached: Callable[[], EnumRequestNoopStage],
) -> tuple[ModelRequestNoopFields, str | None]:
    """Ask once and return the fields to publish and any exception type name."""
    try:
        return ask(), None
    except Exception as exc:
        answer = unavailable_request_noop(
            ModelRequestNoopFailure(stage=reached(), error_type=type(exc).__name__)
        )
        return answer.fields, type(exc).__name__ if answer.log_error_type else None


class DelegationProjectionWriter(RuntimeProjectionWriter):
    """Apply the existing delegation writer once for each runtime delivery."""

    runner_type = HandlerCloudRunPrompt

    def __init__(self, container: ModelONEXContainer) -> None:
        super().__init__()
        self._container = container

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """Apply one delivery; say why when a held request wrote no row."""
        ModelProjectionRequest.from_injected(
            {k: v for k, v in request.items() if k != "_db"}
        ).require_delivery_context()
        slot: list[ModelRequestNoopCapture] = []
        opened = _CAPTURED.set(slot)
        try:
            result = super().handle(request)
        finally:
            _CAPTURED.reset(opened)
        if not slot:
            return result
        (capture,) = slot
        facts = ModelRequestNoopFacts(
            projected=result["projected"], **capture.model_dump()
        )
        return self._with_noop_reason(result, facts)

    def _with_noop_reason(
        self, result: dict[str, Any], facts: ModelRequestNoopFacts
    ) -> dict[str, Any]:
        """Publish what the decision service answers, or the fallback without one."""
        stage = EnumRequestNoopStage.LOOK_UP
        published: dict[str, Any] | None = None

        def ask() -> ModelRequestNoopFields:
            nonlocal stage, published
            service: ProtocolProjectionRequestNoop = self._container.get_service(
                _DECISION
            )
            stage = EnumRequestNoopStage.CALL
            answered = service.handle(
                ModelProjectionRequestNoopComputeRequest(facts=facts)
            )
            stage = EnumRequestNoopStage.RESULT
            fields = answered.request_noop
            published = fields.model_dump(exclude_none=True, mode="json", by_alias=True)
            return fields

        fields, error_name = ask_request_noop(ask, lambda: stage)
        if error_name is not None:
            _LOG.warning(
                "no reason added to a zero-row delivery: no answer from "
                "ProtocolProjectionRequestNoop (%s)",
                error_name,
            )
        if published is None:
            published = fields.model_dump(exclude_none=True, mode="json", by_alias=True)
        result.update(published)
        return result

    def acknowledge_before_delivery(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """OMN-27557: a boundary failure terminal is counted and acknowledged before any pool opens."""
        return acknowledge_boundary_failure_terminal(
            data, node="node_projection_delegation", fallback_id=meta.fallback_id
        )
