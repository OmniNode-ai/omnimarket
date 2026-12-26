# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Event-bus backed delegation dispatch port."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import yaml
from omnibase_core.models.delegation.wire import (
    EnumDelegationOperationalOutcome,
    ModelDelegationFailed,
    ModelDelegationProvenance,
)
from omnibase_core.models.delegation.wire.model_delegation_terminal_v2 import (
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
    ModelDelegationTerminalFailedUnroutedV2,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import TypeAdapter, ValidationError

from omnimarket.adapters.codex.runtime_client import (
    ModelDispatchBusTerminalResult,
)
from omnimarket.events.delegation import ModelDelegationRequest
from omnimarket.handlers import task_context
from omnimarket.handlers.execution_budget_overlay import largest_execution_budget
from omnimarket.handlers.routing import routing_tiers_path as rtp
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.wire.model_given_facts_delegation_request import (
    ModelGivenFactsDelegationRequest,
)
from omnimarket.models.delegation.wire.model_named_test_run_request import (
    ModelNamedTestSpec,
)
from omnimarket.models.delegation.wire.model_probe_faults import ModelProbeFaults
from omnimarket.models.delegation.wire.model_probe_ladder import ModelProbeLadder
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    current_dispatch_progress,
    dispatch_stage,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models import (
    ModelRuntimeDelegationDispatchConfig,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_dispatch_progress import (
    ModelDelegationDispatchProgress,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    HarnessDelegationDispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_routing_evidence import (
    routed_model_read,
    with_routed_model,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.protocol_delegation_event_bus import (
    ProtocolDelegationEventBus,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_step_recorder import (
    RunStepRecorder,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    BufferedRunStepPublisher as _BufferedRunStepPublisher,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    flatten_terminal_payload as _flatten_terminal_payload,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    record_bus_run as _record_bus_run,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.run_steps_from_terminal import (
    text_or_none as _text,
)
from omnimarket.protocols.protocol_local_harness import ProtocolLocalHarness
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

logger = logging.getLogger(__name__)

_DEFAULT_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"
_CONFIG_KEY = "delegation_runtime_dispatch"
_V2_TERMINAL_ADAPTER: TypeAdapter[
    ModelDelegationTerminalCompletedV2
    | ModelDelegationTerminalFailedRoutedV2
    | ModelDelegationTerminalFailedUnroutedV2
] = TypeAdapter(
    ModelDelegationTerminalCompletedV2
    | ModelDelegationTerminalFailedRoutedV2
    | ModelDelegationTerminalFailedUnroutedV2
)


class RuntimeDelegationDispatchPort:
    """Dispatch consumer-facing delegation requests into the runtime bus."""

    def __init__(
        self,
        *,
        event_bus: ProtocolDelegationEventBus,
        config: ModelRuntimeDelegationDispatchConfig | None = None,
        command_topic: str | None = None,
        completed_topic: str | None = None,
        failed_topic: str | None = None,
        response_topic: str | None = None,
        harness_overlay: ModelDelegationRoutingOverlay | None = None,
        local_harness: ProtocolLocalHarness | None = None,
    ) -> None:
        self._event_bus = event_bus
        self._harness_overlay = harness_overlay
        self._local_harness = local_harness
        runtime_config = config or load_runtime_delegation_dispatch_config()
        completed_override = completed_topic or response_topic
        if command_topic or completed_override or failed_topic:
            runtime_config = runtime_config.model_copy(
                update={
                    "topics": runtime_config.topics.model_copy(
                        update={
                            "command": command_topic or runtime_config.topics.command,
                            "completed": completed_override
                            or runtime_config.topics.completed,
                            "failed": failed_topic or runtime_config.topics.failed,
                        }
                    )
                }
            )
        self._config = runtime_config

    async def dispatch(
        self,
        *,
        prompt: str,
        task_type: str,
        correlation_id: UUID,
        max_tokens: int | None,
        source_file_path: str | None,
        source_session_id: str | None,
        wait: bool,
        execution_timeout_seconds: int,
        terminal_delivery_margin_seconds: int,
        quality_contract_mode: str,
        acceptance_criteria: tuple[str, ...],
        tenant_id: str | None,
        provenance: ModelDelegationProvenance | None = None,
        backend_id: str | None = None,
        response_contract: dict[str, object] | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        response_format: dict[str, object] | None = None,
        no_escalation: bool = False,
        attribution: Mapping[str, str] | None = None,
        model: str | None = None,
        named_tests: ModelNamedTestSpec | None = None,
        trace_id: UUID | None = None,
        queue_wait_ms: int | None = None,
        probe_ladder: ModelProbeLadder | ModelProbeFaults | None = None,
    ) -> dict[str, object]:
        # OMN-23162: a probe ladder is admitted and run only by the in-process
        # port, whose provider calls it can name or fault. Refused rather than
        # dropped, so a probe is never run as an ordinary delegation.
        if probe_ladder is not None:
            raise ValueError(
                "a probe ladder is not carried by this dispatch port's delegation "
                "request; a synthetic probe runs it through the in-process path "
                "(onex delegate --bus inmemory)"
            )
        # OMN-21077: tests run where the workspace is, and a deployed lane has no
        # access to the caller's workspace. Refused rather than dropped, so a
        # caller who named tests is told where they run instead of reading an
        # INSUFFICIENT refusal for tests that never ran.
        if named_tests is not None:
            raise ValueError(
                "named tests are not run by this dispatch port; a code answer is "
                "tested against its named tests only on the in-process path, "
                "by the named-test runner that port is given"
            )
        # OMN-20844: the canonical delegation request this port publishes has
        # no model field at the Core floor this package locks, so a model the
        # caller named cannot reach the consumer. Refused rather than dropped,
        # so the call cannot run on a model the caller did not choose.
        if model is not None:
            raise ValueError(
                "model is not carried by this dispatch port's delegation request; "
                "a per-call model runs on your own key through the in-process "
                "path (onex delegate --bus inmemory --model <id>)"
            )
        # OMN-20606: unused on the generic path. This port publishes the request to a
        # deployed lane, whose handler stamps the caller onto its own terminal;
        # only the in-process port writes an evidence terminal of its own. The
        # harness request below carries the caller lane itself (OMN-26220).
        # OMN-19448: accepted and unused, for the same reason. The deployed
        # lane's handler copies the command's trace_id and measures the queue
        # wait itself; only the in-process port's evidence terminal needs them.
        del trace_id, queue_wait_ms
        # OMN-18931: the canonical delegation request this port publishes does
        # not carry the no-escalation policy at the Core floor this package
        # locks, so a true value cannot reach the consumer. Refused rather than
        # dropped, so the request cannot escalate unseen.
        if no_escalation:
            raise ValueError(
                "no_escalation is not carried by this dispatch port's delegation "
                "request; route the dogfood fault control through the trusted "
                "runtime consumer's port"
            )
        if execution_timeout_seconds < 1:
            raise ValueError("execution_timeout_seconds must be positive")
        if terminal_delivery_margin_seconds < 1:
            raise ValueError("terminal_delivery_margin_seconds must be positive")
        # OMN-26620 AC202: the runtime gets the files chosen for the task. It chooses the
        # model itself, so it is not given earlier answers, which may go only to the
        # developer's own models or back to the provider that gave them (AC201).
        along = task_context.given()
        if along.earlier:
            raise ValueError(
                f"{task_context.STAYS}: the runtime behind this dispatch port chooses "
                "the model, so the answers before this task are not sent to it"
            )
        prompt = task_context.with_context(prompt, along)
        # OMN-21367: the request also names the facts, so the claim check in the
        # runtime reads them alone and not the task's words.
        given_facts = task_context.state_claim_source(along)
        facts_fields: dict[str, str] = (
            {} if given_facts is None else {"given_facts": given_facts}
        )
        request_class = (
            ModelDelegationRequest
            if given_facts is None
            else ModelGivenFactsDelegationRequest
        )
        # OMN-26220: a pin the routing overlay declares as a kind: harness backend goes
        # to the harness handler on its own topic, never down the generic inference path.
        harness = self._harness_dispatch()
        if (
            backend_id is not None
            and harness is not None
            and harness.admits(backend_id)
        ):
            return await harness.dispatch(
                prompt=prompt,
                task_type=task_type,
                correlation_id=correlation_id,
                wait=wait,
                execution_timeout_seconds=execution_timeout_seconds,
                tenant_id=tenant_id,
                backend_id=backend_id,
                attribution=attribution,
            )
        # OMN-13161: the bus runtime path carries its own routing-tier budgets in
        # the downstream delegation chain. When the request omits max_tokens, fall
        # back to the runtime model's contract default rather than forcing a value;
        # the per-backend ceiling is applied on the in-process local path.
        max_tokens_fields: dict[str, int] = (
            {} if max_tokens is None else {"max_tokens": max_tokens}
        )
        # OMN-14349: ModelDelegationRequest.tenant_id already exists (OMN-14058) --
        # this is the missing plumbing that actually populates it on the bus path.
        # A None here is not a silent default; the field stays None and the
        # downstream projection writer's existing OMN-14058 NULL/omitted-key
        # handling applies (never a masked 'omninode' default).
        request = request_class(
            **facts_fields,
            prompt=prompt,
            task_type=cast("Any", task_type),
            source_session_id=source_session_id,
            source_file_path=source_file_path,
            correlation_id=correlation_id,
            **max_tokens_fields,
            requested_timeout_seconds=execution_timeout_seconds,
            emitted_at=datetime.now(UTC),
            quality_contract_mode=cast("Any", quality_contract_mode),
            acceptance_criteria=acceptance_criteria,
            tenant_id=tenant_id,
            provenance=provenance,
            backend_id=backend_id,
            response_contract=response_contract,
            system_prompt=system_prompt,
            temperature=temperature,
            response_format=response_format,
        )

        # OMN-19972: the run began here. Its steps are numbered once the chain
        # answers, from this moment, and published over this port's own bus.
        run_started_at = datetime.now(UTC)
        run_started = time.monotonic()

        if not wait:
            with dispatch_stage("publish"):
                await self._publish_request(request)
            return {
                "status": "completed",
                "content": "",
                "delegated_to": "runtime",
                "model_name": "",
                "quality_gate_passed": False,
            }

        # OMN-18925: a terminal that never arrives names no model, so the run's
        # routing decision is read into the dispatch progress while it waits.
        progress = current_dispatch_progress.get() or ModelDelegationDispatchProgress()
        async with routed_model_read(
            self._event_bus,
            topic=self._config.topics.routing_decision,
            correlation_id=correlation_id,
            progress=progress,
        ):
            try:
                with dispatch_stage("subscribe"):
                    unsubscribe, queue = await self._subscribe_for_result(
                        correlation_id
                    )
            except TimeoutError as exc:
                return {
                    "status": "timeout",
                    "error_message": f"delegation timed out at stage=subscribe: {exc}",
                }
            timeout_stage = "publish"
            try:
                with dispatch_stage("publish"):
                    await self._publish_request(request)
                timeout_seconds = float(self._config.wait_timeout_seconds)
                timeout_stage = "terminal_wait"
                with dispatch_stage("terminal_wait"):
                    terminal = await asyncio.wait_for(
                        queue.get(), timeout=timeout_seconds
                    )
            except TimeoutError as exc:
                await self._publish_run_steps(
                    correlation_id=correlation_id,
                    task_type=task_type,
                    tenant_id=tenant_id,
                    started_at=run_started_at,
                    started=run_started,
                    status="timeout",
                    payload=None,
                )
                ending: dict[str, object] = {
                    "status": "timeout",
                    "correlation_id": str(correlation_id),
                    "error_message": (
                        f"timed out after {self._config.wait_timeout_seconds}s "
                        "at stage=terminal_wait waiting for delegation result"
                        if timeout_stage == "terminal_wait"
                        else f"delegation timed out at stage=publish: {exc}"
                    ),
                }
                # OMN-18925: a run routed before the wait ended names that model.
                return with_routed_model(ending, progress)
            finally:
                with dispatch_stage("terminal_cleanup"):
                    await _unsubscribe(unsubscribe)

            await self._publish_run_steps(
                correlation_id=correlation_id,
                task_type=task_type,
                tenant_id=tenant_id,
                started_at=run_started_at,
                started=run_started,
                status=terminal.status,
                payload=terminal.payload,
            )
            result: dict[str, object] = {
                "status": terminal.status,
                "correlation_id": str(correlation_id),
            }
            if terminal.error_message:
                result["error_message"] = terminal.error_message
            if terminal.payload:
                result.update(_flatten_terminal_payload(terminal.payload))
            if not result.get("secret_ref"):
                # OMN-19996: the bus terminal has no secret_ref field; the key a
                # customer-key rung ran on is stamped on its escalation_history row.
                ref = _last_attempt_secret_ref(result.get("escalation_history"))
                if ref is not None:
                    result["secret_ref"] = ref
            return result

    def _harness_dispatch(self) -> HarnessDelegationDispatch | None:
        topics = self._config.topics
        if topics.harness_command is None or topics.harness_completed is None:
            return None
        overlay = (
            self._harness_overlay
            if self._harness_overlay is not None
            else rtp.load_delegation_routing_overlay()
        )
        return HarnessDelegationDispatch(
            event_bus=self._event_bus,
            config=self._config,
            overlay=overlay,
            local_harness=self._local_harness,
        )

    async def _publish_run_steps(
        self,
        *,
        correlation_id: UUID,
        task_type: str,
        tenant_id: str | None,
        started_at: datetime,
        started: float,
        status: str,
        payload: dict[str, object] | None,
    ) -> None:
        """Number the run's steps from its terminal and publish them in order.

        OMN-19972: the downstream chain takes the steps; this node numbers them,
        as its contract declares for ``run_step_event``, so a deployed run
        reaches the run-trace writer the way a local one does. Best-effort, like
        the recorder: a step that cannot be delivered is a gap on the page,
        never a failed delegation.
        """
        flat = {} if payload is None else _flatten_terminal_payload(payload)
        tenant = _text(flat.get("tenant_id")) or _text(tenant_id)
        if tenant is None:
            logger.warning(
                "run steps of correlation_id=%s not published: no tenant on the "
                "request or the terminal",
                correlation_id,
            )
            return
        buffer = _BufferedRunStepPublisher()
        try:
            recorder = RunStepRecorder(
                tenant_id=tenant,
                correlation_id=correlation_id,
                publisher=buffer,
                store=None,
                started_at=started_at,
                started_monotonic=started,
            )
            _record_bus_run(
                recorder,
                task_type=task_type,
                status=status,
                flat=flat if payload is not None else None,
                started_at=started_at,
            )
        except Exception:
            logger.warning(
                "run steps of correlation_id=%s could not be derived",
                correlation_id,
                exc_info=True,
            )
        for step in buffer.pending:
            try:
                envelope = ModelEventEnvelope[dict[str, object]](
                    payload=step.payload,
                    correlation_id=correlation_id,
                    envelope_timestamp=datetime.now(UTC),
                    event_type=step.event_type,
                    source_tool=self._config.source_tool,
                )
                await self._event_bus.publish(
                    step.topic,
                    step.partition_key.encode("utf-8") if step.partition_key else None,
                    envelope.model_dump_json(exclude_none=True).encode("utf-8"),
                    None,
                )
            except Exception:
                logger.warning(
                    "run step %s of correlation_id=%s was not published",
                    step.event_id,
                    correlation_id,
                    exc_info=True,
                )

    async def _publish_request(self, request: ModelDelegationRequest) -> None:
        # ``Any``, so the payload is serialized by its own class: a field a
        # subclass of the request adds is not dropped.
        envelope = ModelEventEnvelope[Any](
            payload=request,
            correlation_id=request.correlation_id,
            envelope_timestamp=datetime.now(UTC),
            event_type=self._config.request_message_type,
            source_tool=self._config.source_tool,
        )
        await self._event_bus.publish(
            self._config.topics.command,
            None,
            envelope.model_dump_json(exclude_none=True).encode("utf-8"),
            None,
        )

    async def _subscribe_for_result(
        self, dispatch_correlation_id: UUID
    ) -> tuple[
        Callable[[], Awaitable[None]], asyncio.Queue[ModelDispatchBusTerminalResult]
    ]:
        queue: asyncio.Queue[ModelDispatchBusTerminalResult] = asyncio.Queue()

        async def on_message(message: object) -> None:
            value = _message_value(message)
            if value is None:
                return
            terminal = _parse_delegation_terminal(
                value,
                expected_correlation_id=dispatch_correlation_id,
                failed_topic=self._config.topics.failed,
            )
            if terminal is None:
                return
            await queue.put(terminal)

        async def on_pre_dispatch_failure(message: object) -> None:
            value = _message_value(message)
            if value is None or not _is_pre_dispatch_failure(value):
                return
            # Ordinary routed V1 failures are co-published with V2. They must
            # not race the richer V2 terminal into this request's receipt.
            await on_message(message)

        unsubscribers = []
        try:
            for topic, callback in (
                (self._config.topics.completed, on_message),
                (self._config.topics.failed, on_message),
                (self._config.topics.failed_unrouted, on_message),
                (self._config.topics.pre_dispatch_failed, on_pre_dispatch_failure),
            ):
                if topic is not None:
                    unsubscribers.append(
                        await self._event_bus.subscribe(
                            topic,
                            None,
                            callback,
                            group_id=(
                                f"{self._config.consumer_group_prefix}-{dispatch_correlation_id.hex}"
                            ),
                        )
                    )
        except BaseException:
            # Setup can fail or be cancelled after earlier topics subscribed.
            # Release those consumers before propagating the original failure.
            for unsubscribe_topic in unsubscribers:
                try:
                    await unsubscribe_topic()
                except Exception:
                    logger.warning(
                        "partial delegation subscription cleanup failed", exc_info=True
                    )
            raise

        async def unsubscribe() -> None:
            for unsubscribe_topic in unsubscribers:
                await unsubscribe_topic()

        return unsubscribe, queue


def _is_pre_dispatch_failure(value: bytes | str) -> bool:
    """Validate a canonical zero-attempt boundary failure before accepting V1."""
    try:
        raw = json.loads(value)
        if not isinstance(raw, dict):
            return False
        terminal = ModelDelegationFailed.model_validate(raw.get("payload", raw))
    except (TypeError, ValueError, ValidationError):
        return False
    return (
        terminal.attempts_count == 0
        and terminal.operational_outcome
        is EnumDelegationOperationalOutcome.BOUNDARY_FAILURE
        and bool(terminal.failure_reason)
    )


def _last_attempt_secret_ref(history: object) -> str | None:
    """The key the last customer-key rung of a bus terminal ran on (OMN-19996).

    The delegation workflow stamps ``secret_ref`` on a rung's escalation_history
    row only when the effect reported that exact attempt as answered on the
    customer's own key. Only a minted tenant-key reference is returned; a run
    with no such row names none.
    """
    if not isinstance(history, list | tuple):
        return None
    found: str | None = None
    for row in history:
        if not isinstance(row, Mapping):
            continue
        ref = row.get("secret_ref")
        if isinstance(ref, str) and is_tenant_credential_ref(ref):
            found = ref
    return found


def _message_value(message: object) -> bytes | str | None:
    raw = getattr(message, "value", None)
    if isinstance(raw, bytearray):
        return bytes(raw)
    if isinstance(raw, bytes | str):
        return raw
    return None


def _short_topic_alias(topic: str) -> str | None:
    """Derive the '{producer}.{event-name}' alias DispatchResultApplier stamps
    onto ``ModelEventEnvelope.event_type`` (see
    ``service_dispatch_result_applier.py::_derive_event_type_from_topic``,
    OMN-12116). The wire envelope's ``event_type`` carries this derived alias,
    not the full topic string, so a failed/completed comparison against the
    full topic must also check the derived form.
    """
    parts = topic.split(".")
    if len(parts) >= 5 and parts[0] == "onex":
        return f"{parts[2]}.{parts[3]}"
    return None


def _parse_delegation_terminal(
    value: bytes | str,
    *,
    expected_correlation_id: UUID,
    failed_topic: str,
) -> ModelDispatchBusTerminalResult | None:
    try:
        raw = json.loads(value.decode("utf-8") if isinstance(value, bytes) else value)
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    envelope_payload = raw.get("payload", raw)
    if not isinstance(envelope_payload, dict):
        return None

    topic = str(envelope_payload.get("topic") or raw.get("event_type") or "")
    wire_payload = envelope_payload.get("payload", envelope_payload)
    if isinstance(wire_payload, dict) and (
        topic.endswith(".v2")
        or any(
            field in wire_payload
            for field in ("routing_disposition", "terminal_outcome", "backend_ref")
        )
    ):
        # Validate before flattening: correlation alone cannot make a URL-shaped
        # backend, absent pricing version or contradictory gate result evidence.
        # The released wire contracts own these invariants (OMN-17013).
        try:
            _V2_TERMINAL_ADAPTER.validate_python(wire_payload)
        except ValidationError:
            return None

    terminal_payload = _flatten_terminal_payload(
        cast(dict[str, object], envelope_payload)
    )
    raw_correlation_id = terminal_payload.get("correlation_id")
    try:
        correlation_id = UUID(str(raw_correlation_id))
    except (TypeError, ValueError):
        return None
    if correlation_id != expected_correlation_id:
        return None

    # OMN-14600: the single canonical envelope has no "topic" key on its
    # (unwrapped) payload, so the primary signal is ``raw["event_type"]`` —
    # which DispatchResultApplier stamps with the DERIVED short alias
    # ("{producer}.{event-name}"), not the full topic string. Compare against
    # both the full topic (legacy / test-simulated shape) and its derived
    # alias so either form classifies correctly; ``failure_reason`` remains
    # the final fallback for shapes that carry neither.
    failed_alias = _short_topic_alias(failed_topic)
    is_failed = (
        terminal_payload.get("terminal_outcome") == "failed"
        or topic == failed_topic
        or (failed_alias is not None and topic == failed_alias)
        or bool(terminal_payload.get("failure_reason"))
    )
    # Preserve the terminal_topic surface for callers even though the flat
    # (single-envelope) shape no longer routes it through
    # _flatten_terminal_payload's nested branch.
    if topic and "terminal_topic" not in terminal_payload:
        terminal_payload["terminal_topic"] = topic
    error_message = str(terminal_payload.get("failure_reason") or "") or None
    return ModelDispatchBusTerminalResult(
        correlation_id=correlation_id,
        status="failed" if is_failed else "completed",
        payload=cast(dict[str, object], envelope_payload),
        error_message=error_message,
    )


async def _unsubscribe(unsubscribe: Callable[[], Awaitable[None]]) -> None:
    await unsubscribe()


def load_runtime_delegation_dispatch_config(
    contract_path: Path = _DEFAULT_CONTRACT_PATH,
) -> ModelRuntimeDelegationDispatchConfig:
    """Load downstream delegation runtime dispatch settings from contract.yaml.

    OMN-21344: the declared ``wait_timeout_seconds`` is a floor. The wait is
    raised to the largest task class's ceiling plus its delivery margin, so a
    class the site overlay raises is not cut off by a wait sized for the
    contract's classes.
    """
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")

    config = raw.get(_CONFIG_KEY)
    if not isinstance(config, dict):
        raise ValueError(f"{contract_path} missing {_CONFIG_KEY} mapping")

    loaded = ModelRuntimeDelegationDispatchConfig.model_validate(config)
    largest = largest_execution_budget()
    if largest is None:
        return loaded
    needed = (
        largest.budget.task_class_timeout_ceiling_seconds
        + largest.budget.terminal_delivery_margin_seconds
    )
    if needed <= loaded.wait_timeout_seconds:
        return loaded
    return loaded.model_copy(update={"wait_timeout_seconds": needed})


__all__ = [
    "ProtocolDelegationEventBus",
    "RuntimeDelegationDispatchPort",
    "load_runtime_delegation_dispatch_config",
]
