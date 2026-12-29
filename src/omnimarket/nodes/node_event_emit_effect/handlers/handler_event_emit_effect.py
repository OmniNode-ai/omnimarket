# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Effect handler for ``node_event_emit_effect`` (OMN-15965 R1).

Thin-publish to Kafka with a file-based spool outbox as durability. The
handler constructor performs no I/O -- only ``handle()`` touches disk or
network (asserted by ``tests/unit/nodes/node_event_emit_effect/
test_contract_compliance.py``).

Envelope enrichment (OMN-16048 / OMN-16018 / OMN-16020). Before spooling,
``handle()`` reproduces the legacy daemon's publish-time enrichment exactly:
inject the standard metadata fields, apply the registry's per-fan-out-rule
payload transform, and derive the Kafka partition key from the registry's
declared ``partition_key_field`` against the POST-transform payload. See
``../enrichment.py`` for the field-by-field port and the determinism seam.
The enriched, per-topic payload is frozen into the spool record, so a
restart-replayed event goes out with the bytes it was enriched with, not
re-enriched under a later clock.

Drain semantics on each ``handle()`` invocation:
    1. Enrich, then append ONE spool record per fan-out topic (mirroring the
       daemon's one-queued-event-per-fan-out-rule shape).
    2. Attempt to publish each of the current event's records (skipped
       entirely in spool-only mode -- the explicit, contract-declared
       ``ONEX_EMIT_EFFECT_SPOOL_ONLY`` opt-out; see ``_build_default_adapter``
       for why an absent ``KAFKA_BOOTSTRAP_SERVERS`` alone no longer selects
       this mode, OMN-16167).
    3. On success, ack (delete that record's spool file).
    4. Drain remaining spool files oldest-first up to a bounded
       per-invocation budget (``timeout_ms`` on the contract bounds this).
    5. Stop on first publish failure mid-drain, leaving the remainder
       un-acked on disk for the next invocation -- no data loss, no
       double-ack.
    6. Return counts.

This node must never import ``omnimarket.nodes.node_emit_daemon.*`` -- see
``spool/topic_resolver.py`` for why. The Kafka publish path below is written
locally rather than reused from ``node_emit_daemon.kafka_publish`` for the
same reason.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID, uuid4

from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)
from omnibase_core.models.bootstrap.model_environment_bootstrap import (
    ModelEnvironmentBootstrap,
)
from omnibase_core.models.delegation.wire.model_delegation_provenance import (
    ModelDelegationProvenance,
)
from omnibase_infra.enums.enum_kafka_permanent_failure import EnumKafkaPermanentFailure
from omnibase_infra.handlers.kafka_permanent_failure import (
    classify_permanent_kafka_failure,
)

from omnimarket.models.delegation.delegation_caller_lane import (
    DELEGATION_CALLER_LANE_METADATA_KEY,
)
from omnimarket.nodes.contract_topics import (
    codex_topic,
    lab_alarm_delivery_requested_topic,
)
from omnimarket.nodes.node_event_emit_effect.enrichment import (
    apply_transform,
    content_event_id,
    default_clock,
    default_correlation_id_factory,
    derive_partition_key,
    inject_metadata,
)
from omnimarket.nodes.node_event_emit_effect.errors import NonMappingPayloadError
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_result import (
    ModelEmitResult,
)
from omnimarket.nodes.node_event_emit_effect.spool.enum_publish_outcome import (
    EnumPublishOutcome,
)
from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.quarantine_report import (
    report_quarantine,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import (
    SpoolFile,
    SpoolOutbox,
    SpoolRecord,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
    ResolvedTopic,
    UnknownEventTypeError,
    resolve_event_type,
    resolve_override_transform,
    resolve_partition_key_field,
    resolve_tier,
)

logger = logging.getLogger(__name__)

# Total per-invocation publish budget, shared across the current event's own
# publish AND the opportunistic backlog drain that follows it -- margin
# under contract.descriptor.timeout_ms=10000 (OMN-15987 finding 2: the prior
# split of "5s current + 8s drain, deadline checked only between records"
# could overrun the declared timeout by ~2x because the current event's
# publish wasn't counted against any budget and the deadline was never
# checked mid-topic-loop). A single shared deadline, checked before every
# topic publish (not just between spool records), bounds the true wall-clock
# total to this constant plus negligible scheduling overhead.
_DEFAULT_TOTAL_BUDGET_SECONDS = 9.0
_DEFAULT_MAX_DRAIN_COUNT = 500
# OMN-17427: h201 has bootstrap servers but no SASL settings: bus startup
# fails after 7.0s, beyond the 5.0s publish cap, costing each delegate/GLM
# invocation ~5.2s while a credentialed process later drains the spool. So a
# publish identity that keeps failing opens an on-disk circuit and later
# invocations spool without paying the cap.
#
# FRICTION 2026-10-22T00:41:14Z: the first version opened on ONE failure for
# 120s, so one 5s timeout on a cold SASL producer spooled every healthy
# publish for two minutes. The circuit now opens only after
# _DEFAULT_UNREACHABLE_FAILURE_THRESHOLD consecutive failed invocations, for a
# shorter window, and a clean circuit retries the slow publish once in the
# same invocation before counting it as failed.
_DEFAULT_UNREACHABLE_BACKOFF_SECONDS = 30.0  # 0 disables the circuit.
_DEFAULT_UNREACHABLE_FAILURE_THRESHOLD = 3
_RETRY_MIN_REMAINING_SECONDS = 1.0  # a retry needs at least this much budget.
_DEFAULT_PUBLISH_TIMEOUT_SECONDS = 5.0  # per-adapter fallback when no explicit
# per-call timeout_seconds is supplied (only relevant to callers that build a
# KafkaEventPublisher directly, outside HandlerEventEmitEffect).
_SINGLE_PUBLISH_CAP_SECONDS = 5.0  # a single publish is never granted more
# than this from the remaining shared budget, so one hung topic in a
# multi-topic fan-out cannot consume the whole remaining budget itself.
_LOOP_HANDOFF_MARGIN_SECONDS = 1.0  # extra slack given to the background-loop
# future.result() wait beyond the coroutine's own internal timeout, to
# absorb thread-handoff scheduling jitter without masking a real timeout.

# OMN-16167: the ONE sanctioned, contract-declared opt-out for a lane that is
# intentionally running with no Kafka publish target yet (local unit tests, a
# lane mid-bring-up). Declared in contract.yaml's env_dependencies block.
# This must never be conflated with "KAFKA_BOOTSTRAP_SERVERS happens to be
# unset" -- see _build_default_adapter().
_SPOOL_ONLY_ENV_VAR = "ONEX_EMIT_EFFECT_SPOOL_ONLY"
_SPOOL_ONLY_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

# OMN-18925: declared in contract.yaml's test_run_provenance block.
_TEST_RUN_SIGNALS = ("PYTEST_CURRENT_TEST", "ONEX_TEST_CONTEXT")
_TEST_RUN_TERMINALS = ("delegate_skill_completed", "delegate_skill_failed")
_TEST_RUN_SURFACE = "test_run"

# OMN-18925: declared in contract.yaml's lane_run_provenance block.
_LANE_SIGNAL = "ONEX_LANE"
_LANE_RUN_SOURCE = "lane_run"
# OMN-28158: what the handler calls its refusal of a test run, and what it reads
# to make it. pytest sets the first two, and a child process inherits them.
_TEST_SPOOL_REFUSAL = "emit-test-spool-refused"
_PYTEST_SIGNALS = ("PYTEST_VERSION", "PYTEST_CURRENT_TEST")
_SPOOL_DIR_ENV_VAR = "ONEX_EMIT_EFFECT_SPOOL_DIR"


def _is_payload_too_large_refusal(exc: BaseException) -> bool:
    """Is this failure the producer's size refusal, anywhere in its cause chain?

    OMN-19513: a record over the producer's request limit is refused on every
    attempt, so it is a verdict exactly like the ACL refusal and takes the
    same quarantine. Keyed on the aiokafka error types, walked the same way.
    """
    from aiokafka.errors import MessageSizeTooLargeError, RecordTooLargeError

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, (MessageSizeTooLargeError, RecordTooLargeError)):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


_QUARANTINE_DETAIL = {
    "topic_authorization_denied": (
        "The broker refused a publish to {topic!r} on the "
        "topic's ACLs. The publishing principal has no WRITE "
        "grant on it, or the topic is not provisioned on a broker "
        "that reports an absent topic as unauthorized. Provision "
        "the grant and replay this record; it is moved, not "
        "deleted."
    ),
    "payload_too_large": (
        "The producer refused the record for {topic!r} as larger than its "
        "request limit. A retry sends the same bytes and is refused again, so "
        "it is moved here, not deleted (OMN-19513)."
    ),
}


class ProtocolPublishAdapter(Protocol):
    """Effect boundary for publishing one payload to one topic."""

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        """Publish one message. Raise on failure.

        ``timeout_seconds``, when given, overrides the adapter's own default
        for this call only -- callers computing a shared per-invocation
        publish budget (see ``HandlerEventEmitEffect._try_publish``) pass the
        remaining budget here so no single publish can overrun it.
        """
        ...


class _KafkaPublishLoop:
    """Process-wide background thread running one dedicated asyncio loop.

    ``KafkaEventPublisher.publish()`` is a *synchronous* method that must
    work correctly whether the calling thread already has its own running
    event loop or not:

    * Canonical dispatch (``RuntimeDispatch._invoke`` in omnibase_core,
      ``NodeEffect._execute``) is ``async def`` and calls a sync-def-B
      handler's ``handle()`` directly from inside a running loop -- so
      ``publish()`` executes on a thread whose loop is already running.
    * Direct CLI / script invocation has no running loop at all.

    ``asyncio.run()`` only handles the second case; it raises
    ``RuntimeError: asyncio.run() cannot be called from a running event
    loop`` in the first (OMN-15987 finding 1 -- silently swallowed by
    ``_try_publish``'s broad ``except Exception``, indistinguishable from
    documented spool-only mode).

    Submitting the publish coroutine to a loop that lives on its own
    dedicated thread sidesteps the question entirely: the coroutine never
    runs on the calling thread, so the calling thread's loop state is
    irrelevant. This is a lazily-started, shared, daemon-threaded loop --
    not spun up per call -- so steady-state publish cost stays low.
    """

    _instance_lock = threading.Lock()
    _instance: _KafkaPublishLoop | None = None

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_forever,
            name="node-event-emit-effect-kafka-loop",
            daemon=True,
        )
        self._thread.start()

    def _run_forever(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @classmethod
    def shared(cls) -> _KafkaPublishLoop:
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def run(self, coro: Coroutine[Any, Any, None], *, timeout: float) -> None:
        """Run ``coro`` on the background loop; block the caller for the result.

        ``timeout`` bounds this call from the *calling* thread's side (belt
        and suspenders on top of the coroutine's own internal
        ``asyncio.wait_for``) -- if the background loop is wedged, this
        raises ``concurrent.futures.TimeoutError`` rather than hanging
        forever. That exception is an ``Exception`` subclass, so it is
        caught by ``HandlerEventEmitEffect._try_publish``'s existing
        failure handling like any other publish failure.
        """
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            future.result(timeout=timeout)
        except TimeoutError:
            # result(timeout=...) only stops the caller's wait. Cancel this
            # invocation too, or a stuck close/publish survives on the shared
            # loop after the terminal receipt has already reported timeout.
            future.cancel()
            raise


class KafkaEventPublisher:
    """Synchronous Kafka publish adapter built from ``KAFKA_BOOTSTRAP_SERVERS``.

    Constructed lazily inside ``HandlerEventEmitEffect.handle()`` -- never in
    ``__init__`` -- so the handler constructor stays I/O-free. By default each
    call opens a fresh event-bus connection and closes it after use:
    ``node_event_emit_effect`` is invoked opportunistically (CLI /
    plugin-runtime dispatch), not as a resident daemon, so per-call
    connect/close is the correct default for R1. An explicit ``session()``
    reuses one connection across an invocation's publishes and backlog drain.

    ``publish()`` itself is synchronous by contract (``ProtocolPublishAdapter``)
    but never blocks the calling thread's own event loop -- see
    ``_KafkaPublishLoop`` for why.
    """

    def __init__(
        self,
        bootstrap_servers: str,
        *,
        source: str = "node_event_emit_effect",
        publish_timeout_seconds: float = _DEFAULT_PUBLISH_TIMEOUT_SECONDS,
        bus_factory: Callable[[], Any] | None = None,
        publish_identity: str | None = None,
    ) -> None:
        self._bootstrap_servers = bootstrap_servers
        self._publish_identity = publish_identity
        self._source = source
        self._publish_timeout_seconds = publish_timeout_seconds
        # OMN-17427: resolve the transport imports here, not inside the
        # publish coroutine. Every relayed event is a fresh process, and on a
        # loaded dev host ``import omnibase_infra.event_bus.event_bus_kafka``
        # measured 3.4 to 3.7 s while the Kafka work itself took under 0.1 s;
        # inside the 5 s per-publish cap that import alone timed publishes out
        # (FRICTION 2026-10-22T00:41:14Z). ``handle()`` builds this adapter
        # before it starts its shared deadline, so the cost stays outside
        # every publish timeout. Kept off module level: tests and callers
        # import this module without ever publishing.
        from omnibase_infra.event_bus.models import ModelEventHeaders

        self._headers_cls: Any = ModelEventHeaders
        if bus_factory is None:
            from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
            from omnibase_infra.event_bus.models.config import (
                ModelKafkaEventBusConfig,
            )

            self._bus_cls: Any = EventBusKafka
            self._bus_config_cls: Any = ModelKafkaEventBusConfig
        # Test-injection seam: a fake bus (e.g. EventBusInmemory) can stand
        # in for the real Kafka connection so KafkaEventPublisher's actual
        # publish/timeout/loop-handoff logic gets real test coverage without
        # a live broker. Defaults to building the real EventBusKafka.
        self._bus_factory: Callable[[], Any] = (
            bus_factory if bus_factory is not None else self._build_default_bus
        )
        self._session_active = False
        self._session_bus: Any = None
        self._session_deadline: float | None = None

    @property
    def publish_identity(self) -> str | None:
        """Publish target and principal, excluding credentials."""
        return self._publish_identity

    @contextlib.contextmanager
    def session(self, *, deadline: float | None = None) -> Iterator[None]:
        """Reuse a bus; cleanup shares the invocation's monotonic deadline."""
        if self._session_active:
            previous = self._session_deadline
            if deadline is not None:
                self._session_deadline = (
                    deadline if previous is None else min(previous, deadline)
                )
            try:
                yield
            finally:
                self._session_deadline = previous
            return
        self._session_active = True
        self._session_deadline = deadline
        try:
            yield
        finally:
            self._close_session_bus()
            self._session_active = False
            self._session_deadline = None

    def _close_session_bus(self) -> None:
        bus = self._session_bus
        self._session_bus = None
        if bus is not None:
            remaining = self._publish_timeout_seconds
            if self._session_deadline is not None:
                remaining = min(
                    remaining, max(0.0, self._session_deadline - time.monotonic())
                )
            try:
                _KafkaPublishLoop.shared().run(bus.close(), timeout=remaining)
            except Exception:
                logger.warning("Failed to close Kafka publish session", exc_info=True)

    @property
    def max_request_size(self) -> int:
        """The producer's request limit as the bus config resolves it.

        Read from the same settings-driven config the publish uses
        (``KAFKA_MAX_REQUEST_SIZE``), never a number in this module (OMN-27212).
        """
        config = self._bus_config_cls(
            bootstrap_servers=self._bootstrap_servers,
        ).apply_environment_overrides()
        return int(config.max_request_size)

    def _build_default_bus(self) -> Any:
        # OMN-16049: do NOT seed ``environment`` from a bespoke, omniclaude-
        # namespaced variable. ``os.environ.get(..., "")`` returned "" on every
        # deployment that does not set it (onex-dev does not), and the config
        # model REJECTS empty ("environment cannot be empty") -- so this
        # override replaced the model's own valid ``default="local"`` with a
        # value guaranteed to raise. ``_try_publish``'s broad ``except
        # Exception`` then swallowed it into ``published=False``, making a
        # permanent total publish outage look like documented spool-only mode.
        # Leave the field unset: the model's default stands, and
        # ``apply_environment_overrides()`` applies the runtime's STANDARD
        # source (``KAFKA_ENVIRONMENT``) when it is set.
        config = self._bus_config_cls(
            bootstrap_servers=self._bootstrap_servers,
        ).apply_environment_overrides()
        return self._bus_cls(config)

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self._publish_timeout_seconds
        )
        wait_timeout = effective_timeout + _LOOP_HANDOFF_MARGIN_SECONDS
        if self._session_deadline is not None:
            wait_timeout = min(
                wait_timeout, max(0.0, self._session_deadline - time.monotonic())
            )
        try:
            _KafkaPublishLoop.shared().run(
                self._publish_async(
                    topic,
                    payload,
                    key=key,
                    correlation_id=correlation_id,
                    content_event_id=content_event_id,
                    timeout_seconds=effective_timeout,
                ),
                timeout=wait_timeout,
            )
        except Exception:
            if self._session_active:
                self._close_session_bus()
            raise

    async def _publish_async(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None,
        timeout_seconds: float,
    ) -> None:
        await asyncio.wait_for(
            self._publish_once(
                topic,
                payload,
                key=key,
                correlation_id=correlation_id,
                content_event_id=content_event_id,
            ),
            timeout=timeout_seconds,
        )

    async def _publish_once(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None,
    ) -> None:
        bus = self._session_bus if self._session_active else None
        if bus is None:
            bus = self._bus_factory()
            await bus.start()
            if self._session_active:
                self._session_bus = bus
        try:
            try:
                resolved_correlation_id = (
                    UUID(correlation_id) if correlation_id else uuid4()
                )
            except ValueError:
                resolved_correlation_id = uuid4()
            headers = self._headers_cls(
                source=self._source,
                event_type=topic,
                timestamp=datetime.now(UTC),
                correlation_id=resolved_correlation_id,
                idempotency_key=content_event_id,
            )
            await bus.publish(
                topic=topic,
                key=key.encode("utf-8") if key else None,
                value=json.dumps(payload).encode("utf-8"),
                headers=headers,
            )
        finally:
            # NOTE (OMN-15987): the prior code called `bus.stop()`, which does
            # not exist on EventBusKafka (its lifecycle methods are start /
            # initialize / shutdown / close) -- every real publish would have
            # raised AttributeError out of this finally block. Never caught
            # by CI because KafkaEventPublisher had zero test coverage.
            if not self._session_active:
                await bus.close()


#: Where the default folder stands when the computer names no run folder.
_SHARED_PLACE = Path("/tmp")  # local-path-ok: documented fallback

#: Windows has no rights of this kind.
_HAS_RIGHTS = os.name == "posix"


def _default_spool_dir() -> tuple[Path, bool]:
    """Default spool directory: env override, else XDG_RUNTIME_DIR, else /tmp.

    With it, whether onex chose it itself: then only its owner may read it
    (OMN-28240). A folder that somebody set is used as it is.

    Deliberately a *new* directory name (``event-emit-effect-spool``),
    distinct from ``node_emit_daemon``'s existing ``event-spool`` /
    ``event-outbox`` names -- the daemon is not deleted until R5, so during
    the coexistence window the two must not collide on disk.
    """
    override = os.environ.get("ONEX_EMIT_EFFECT_SPOOL_DIR")
    if override:
        return Path(override), False
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "onex" / "event-emit-effect-spool", _HAS_RIGHTS
    return _SHARED_PLACE / "onex-event-emit-effect-spool", _HAS_RIGHTS


def _runs_under_pytest_with_no_spool_folder() -> bool:
    """Whether pytest started this process, or one above it, and no folder is set.

    A loaded ``pytest`` module is no sign: the long-lived runtime imports it
    (OMN-17427).
    """
    env = ModelEnvironmentBootstrap.capture_process_environment(
        declared_keys=(*_PYTEST_SIGNALS, _SPOOL_DIR_ENV_VAR)
    ).environment
    return not env.optional(_SPOOL_DIR_ENV_VAR) and any(
        env.optional(name) for name in _PYTEST_SIGNALS
    )


def event_folder() -> tuple[Path, bool]:
    """The folder of this computer in which each event is kept, and whether onex lets
    only its owner read it (OMN-26620 AC220)."""
    return _default_spool_dir()


class HandlerEventEmitEffect:
    """Effect handler: resolve topic(s)+tier, spool, publish, opportunistically drain."""

    def __init__(
        self,
        *,
        spool: SpoolOutbox | None = None,
        publish_adapter: ProtocolPublishAdapter | None = None,
        spool_dir: Path | None = None,
        drain_budget_seconds: float = _DEFAULT_TOTAL_BUDGET_SECONDS,
        max_drain_count: int = _DEFAULT_MAX_DRAIN_COUNT,
        unreachable_backoff_seconds: float = _DEFAULT_UNREACHABLE_BACKOFF_SECONDS,
        unreachable_failure_threshold: int = _DEFAULT_UNREACHABLE_FAILURE_THRESHOLD,
        clock: Callable[[], datetime] = default_clock,
        correlation_id_factory: Callable[[], str] = default_correlation_id_factory,
    ) -> None:
        """No I/O here -- ``spool``/``publish_adapter`` are injected, not built.

        ``drain_budget_seconds`` is the TOTAL per-invocation publish budget --
        shared across the current event's own publish attempt and the
        backlog drain that follows it (OMN-15987 finding 2 fix; previously
        drain-only, letting the current-event publish overrun uncounted).

        ``clock`` / ``correlation_id_factory`` are the enrichment determinism
        seam (OMN-16048). Their defaults are exactly the daemon's inline
        expressions (``datetime.now(UTC)`` / ``str(uuid4())``), so runtime
        behavior is unchanged; the parity harness overrides both on BOTH
        paths so the two implementations' generated ``emitted_at`` /
        ``correlation_id`` are comparable instead of trivially unequal.
        """
        self._spool = spool
        self._publish_adapter = publish_adapter
        # OMN-19513: the refusal class of each record _try_publish judged
        # unpublishable, read once by _quarantine to name its reason.
        self._refusals: dict[Path, str] = {}
        self._spool_dir = spool_dir
        self._drain_budget_seconds = drain_budget_seconds
        self._max_drain_count = max_drain_count
        self._unreachable_backoff_seconds = unreachable_backoff_seconds
        self._unreachable_failure_threshold = max(1, unreachable_failure_threshold)
        self._clock = clock
        self._correlation_id_factory = correlation_id_factory

    def _resolve_targets(
        self, request: ModelEmitRequest
    ) -> tuple[tuple[ResolvedTopic, ...], str | None]:
        """Resolve the fan-out targets and the registry partition-key field."""
        if not request.topic:
            resolved_topics = resolve_event_type(request.event_type)
            return resolved_topics, resolve_partition_key_field(request.event_type)

        try:
            resolved_topics = resolve_event_type(request.event_type)
            tier = resolve_tier(resolved_topics)
            partition_key_field = resolve_partition_key_field(request.event_type)
        except UnknownEventTypeError:
            # Deliberate escape hatch (OMN-15987 finding 4): a topic
            # override may target an event_type that is legitimately
            # outside the registry's scope entirely -- resolve_event_type
            # must not veto that. Default to the conservative tier
            # (telemetry: bounded, drop-oldest) so an unregistered
            # override never inherits never-drop duty_critical semantics
            # it was never declared for. When event_type IS registered,
            # its registry-derived tier still applies even with an
            # override topic (secondary note in the finding) -- the
            # override changes where it publishes, not how durable it is.
            tier = EnumDurabilityTier.TELEMETRY
            partition_key_field = None
        # An override topic has no fan-out rule of its own, but it still has
        # a declared redaction posture -- resolved from the topic's own
        # registry declaration, else from the event's (OMN-17237, H2). This
        # previously hardcoded transform_name=None, which made the override
        # field a bypass of the entire registry: an override onto
        # agent.chat.broadcast's observability topic published the raw `body`
        # that topic's declared strip_body exists to remove. A posture that
        # cannot be resolved raises rather than defaulting to verbatim.
        #
        # The registry's partition_key_field still applies when event_type IS
        # registered, so an override does not silently lose key-based ordering.
        return (
            ResolvedTopic(
                topic=request.topic,
                tier=tier,
                transform_name=resolve_override_transform(
                    request.topic, request.event_type
                ),
            ),
        ), partition_key_field

    def _build_messages(
        self,
        request: ModelEmitRequest,
        targets: tuple[ResolvedTopic, ...],
        partition_key_field: str | None,
    ) -> list[tuple[str, JsonType, str | None, str | None]]:
        """Enrich once, then transform + key per fan-out topic.

        Mirrors ``EmitSocketServer._handle_emit``: metadata is injected ONCE
        into the raw payload, then each fan-out rule's transform is applied to
        that shared enriched payload, and the partition key is derived from
        each rule's own post-transform result.

        A non-dict ``payload`` (the model permits list/str/number/bool/None)
        has no field surface for a transform to act on, so it is REFUSED
        rather than published (OMN-17237, H3). It previously returned here
        verbatim, un-enriched and un-transformed -- and a bare string is
        exactly the shape captured command output arrives in, i.e. the
        content a redaction posture exists to hold. The legacy daemon already
        rejects these (``socket_server._handle_emit``: "'payload' must be a
        JSON object"), so refusing narrows this node back to daemon parity
        rather than imposing a new restriction.

        ``None`` is not refused: the daemon maps it to ``{}`` before its own
        object check, and an empty object has nothing to disclose. Mirroring
        that keeps the null case at parity instead of trading a disclosure
        hole for a parity regression.

        Raises:
            NonMappingPayloadError: ``payload`` is neither a JSON object nor
                null.
        """
        raw = request.payload
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise NonMappingPayloadError(
                event_type=request.event_type,
                payload_type=type(raw).__name__,
            )

        enriched = inject_metadata(
            raw,
            request.correlation_id,
            clock=self._clock,
            correlation_id_factory=self._correlation_id_factory,
        )
        messages: list[tuple[str, JsonType, str | None, str | None]] = []
        for target in targets:
            transformed = apply_transform(
                target.transform_name, enriched, topic=target.topic
            )
            key = (
                request.partition_key
                if request.partition_key is not None
                else derive_partition_key(partition_key_field, transformed)
            )
            messages.append(
                (
                    target.topic,
                    transformed,
                    key,
                    content_event_id(target.topic, transformed)
                    if target.transform_name == "redact_capture"
                    else None,
                )
            )
        return messages

    @staticmethod
    def _envelope_correlation_id(payload: JsonType, fallback: str | None) -> str | None:
        """Correlation ID carried on the message envelope for this payload.

        The daemon's publisher loop reads it back out of the payload
        (``publisher_loop._publish_event``), so post-enrichment the payload is
        the authority -- not the request field, which is only a seed.
        """
        if isinstance(payload, dict):
            value = payload.get("correlation_id")
            if isinstance(value, str):
                return value
        return fallback

    @staticmethod
    def _work_ledger_request(request: ModelEmitRequest) -> ModelEmitRequest:
        """Assign/validate work-ledger identity at the final producer boundary."""
        if not request.event_type.startswith("work.ledger."):
            return request
        from omnibase_core.models.events.work.model_work_ledger_render import (
            ROW_TYPE_BY_KIND,
        )

        from omnimarket.events.enum_ledger_row_type import EnumLedgerRowType
        from omnimarket.events.model_ledger_row_event import (
            work_ledger_event_id,
            work_ledger_row_id,
        )
        from omnimarket.models.model_work_ledger_projection_inbound import (
            ModelWorkLedgerProjectionInbound,
        )
        from omnimarket.nodes.node_work_ledger_emit_effect.handlers.row_parser import (
            parse_ledger_row,
        )

        if not isinstance(request.payload, dict):
            raise ValueError("work-ledger producer requires a typed mapping")
        payload = dict(request.payload)
        if request.event_type == "work.ledger.row_accepted":
            # OMN-25630: the accepted-row event carries the row of any ledger row type, so its type is not the row's own.
            # The row must still parse and its row_id must be the normalized row's; the producer owns the event id.
            event = parse_ledger_row(
                str(payload.get("raw_row", "")),
                ledger_id=str(payload.get("ledger_id", "")),
                source="ledger-emit",
            )
            if payload.get("row_id") != work_ledger_row_id(event.raw_row):
                raise ValueError("accepted row_id does not match normalized source row")
            return request
        if request.event_type.startswith("work.ledger.typed."):
            inbound = ModelWorkLedgerProjectionInbound.model_validate(payload)
            row_type = EnumLedgerRowType(ROW_TYPE_BY_KIND[inbound.event.kind])
            expected_type, expected_topic = (
                row_type.typed_event_type,
                row_type.typed_topic,
            )
            event_id = inbound.event_id
        else:
            event = parse_ledger_row(
                str(payload.get("raw_row", "")),
                ledger_id=str(payload.get("ledger_id", "")),
                source=str(payload.get("source", "")),
            )
            if payload.get("row_id") != work_ledger_row_id(event.raw_row):
                raise ValueError("legacy row_id does not match normalized source row")
            expected_type, expected_topic = (
                event.row_type.event_type,
                event.row_type.topic,
            )
            event_id = work_ledger_event_id(event.ledger_id, event.row_id)
        if request.event_type != expected_type or (
            request.topic is not None and request.topic != expected_topic
        ):
            raise ValueError("work-ledger topic/type mismatch")
        supplied = payload.get("event_id")
        if supplied is not None and str(supplied) != str(event_id):
            raise ValueError(
                "work-ledger event_id disagrees with canonical producer identity"
            )
        if "event_id" in request.model_fields_set and request.event_id != str(event_id):
            raise ValueError(
                "work-ledger request event_id disagrees with canonical producer identity"
            )
        payload["event_id"] = str(event_id)
        return request.model_copy(
            update={"event_id": str(event_id), "payload": payload}
        )

    def _refuse_default_spool_under_pytest(self, event_type: str) -> None:
        """A test run keeps and sends nothing unless it declares a folder (OMN-28158).

        What the default folder holds is sent by the next process that has a
        broker, so a test run without its own folder would reach the live record.
        """
        if self._spool is not None or self._spool_dir is not None:
            return
        if _runs_under_pytest_with_no_spool_folder():
            raise ValueError(
                f"{_TEST_SPOOL_REFUSAL}: event {event_type!r} was not stored or "
                "published: this process runs under pytest and declares no spool "
                f"folder. Set {_SPOOL_DIR_ENV_VAR} to a folder of the test's own, "
                "or pass spool_dir."
            )

    @staticmethod
    def _test_run_request(
        request: ModelEmitRequest, targets: tuple[ResolvedTopic, ...]
    ) -> ModelEmitRequest:
        """Declare a delegation terminal from a test run or a lane probe synthetic (OMN-18925).

        pytest sets its variable for every test, with or without the repository's
        conftest, and a subprocess inherits it. An imported pytest module is not a
        signal: the runtime imports pytest (OMN-17427). The mark is set before the
        event is spooled, so a later drain sends it marked. A declared organic,
        shadow or synthetic class is kept.

        ``onex delegate`` names the calling lane on each run it starts. A
        terminal from a lane process that names none is a run code started
        directly, such as a probe, and takes the lane's name as its surface.
        """
        payload = request.payload
        if not (
            isinstance(payload, dict)
            and {target.topic for target in targets}
            & {codex_topic(key) for key in _TEST_RUN_TERMINALS}
        ):
            return request
        signals = ModelEnvironmentBootstrap.capture_process_environment(
            declared_keys=(*_TEST_RUN_SIGNALS, _LANE_SIGNAL)
        ).environment
        lane = (signals.optional(_LANE_SIGNAL) or "").strip()
        if any((signals.optional(n) or "").strip() for n in _TEST_RUN_SIGNALS):
            source = surface = _TEST_RUN_SURFACE
        elif lane and not payload.get(DELEGATION_CALLER_LANE_METADATA_KEY):
            source, surface = _LANE_RUN_SOURCE, lane
        else:
            return request
        declared = payload.get("provenance")
        if not isinstance(declared, dict):
            declared = {"source": source}
        unclassified = EnumDelegationTrafficClass.UNCLASSIFIED.value
        if declared.get("traffic_class", unclassified) != unclassified:
            return request
        marked = ModelDelegationProvenance.model_validate(
            {
                **declared,
                "traffic_class": EnumDelegationTrafficClass.SYNTHETIC,
                "source_surface": declared.get("source_surface") or surface,
            }
        )
        return request.model_copy(
            update={
                "payload": {**payload, "provenance": marked.model_dump(mode="json")}
            }
        )

    def handle(self, request: ModelEmitRequest) -> ModelEmitResult:
        self._refuse_default_spool_under_pytest(request.event_type)
        request = self._work_ledger_request(request)
        spool = self._spool if self._spool is not None else self._build_default_spool()

        targets, partition_key_field = self._resolve_targets(request)
        request = self._test_run_request(request, targets)
        tier = resolve_tier(targets)
        messages = self._build_messages(request, targets, partition_key_field)
        queued_at = self._clock()

        appended: list[SpoolFile] = []
        dropped_count = 0
        for topic, payload, partition_key, record_content_event_id in messages:
            outcome = spool.append(
                SpoolRecord(
                    event_id=request.event_id,
                    event_type=request.event_type,
                    topic=topic,
                    tier=tier,
                    payload=payload,
                    partition_key=partition_key,
                    correlation_id=self._envelope_correlation_id(
                        payload, request.correlation_id
                    ),
                    queued_at=queued_at,
                    content_event_id=record_content_event_id,
                )
            )
            dropped_count += outcome.dropped_count
            if outcome.spool_file is not None:
                appended.append(outcome.spool_file)

        result_correlation_id = self._envelope_correlation_id(
            messages[0][1] if messages else None, request.correlation_id
        )

        # Adapter resolution happens AFTER the append loop above (OMN-16167):
        # a loud failure out of _build_default_adapter() (genuinely
        # unconfigured Kafka target, no spool_only opt-out declared) must not
        # cost the current event its durability -- it is already on disk by
        # this point, ready for the next invocation's drain once Kafka is
        # configured.
        adapter = (
            self._publish_adapter
            if self._publish_adapter is not None
            else self._build_default_adapter()
        )

        # Single shared deadline for this invocation: current-event publish
        # + backlog drain both draw from the same budget (OMN-15987 finding 2).
        deadline = time.monotonic() + self._drain_budget_seconds

        if adapter is None:
            return ModelEmitResult(
                event_id=request.event_id,
                topics_published=[],
                published=False,
                spool_only=True,
                drained_count=0,
                dropped_count=dropped_count,
                correlation_id=result_correlation_id,
            )

        identity = getattr(adapter, "publish_identity", None)
        marker: Path | None = None
        identity_sha256 = ""
        if (
            isinstance(identity, str)
            and identity
            and self._unreachable_backoff_seconds > 0
        ):
            identity_sha256 = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            # Like quarantine, keep metadata outside the nonrecursive pending
            # glob: pathlib's *.json also matches dotfiles.
            marker = (
                spool.spool_dir / "publish-backoff" / f"{identity_sha256[:16]}.json"
            )
            prior_failures, opened_at = self._read_circuit(marker, identity_sha256)
            age = None if opened_at is None else time.time() - opened_at.timestamp()
            # A future opened_at (clock skew) is read as expired: the next
            # invocation probes rather than trusting a timestamp from ahead.
            if age is not None and 0 <= age < self._unreachable_backoff_seconds:
                logger.info(
                    "Skipping publish: publish circuit %s is open (%d consecutive "
                    "failures, opened %.1fs ago); event %s stays spooled for the "
                    "next drain",
                    marker,
                    prior_failures,
                    age,
                    request.event_id,
                )
                return ModelEmitResult(
                    event_id=request.event_id,
                    published=False,
                    spool_only=False,
                    publish_skipped_unreachable=True,
                    publish_failure_count=prior_failures,
                    publish_circuit_open=True,
                    drained_count=0,
                    dropped_count=dropped_count,
                    correlation_id=result_correlation_id,
                )
        else:
            prior_failures = 0
        # Retry the slow one: only on a clean, enabled circuit, so a
        # deterministic outage (failures already recorded) keeps its cost.
        retry_available = marker is not None and prior_failures == 0

        # Records rejected at append time (oversized telemetry -- see
        # SpoolOutbox._append_telemetry) were never spooled, so they cannot be
        # published; the event only counts as published when every one of its
        # fan-out topics went out.
        published_topics: list[str] = []
        publish_failed = False
        quarantined_count = 0
        # OMN-17427: per-emit connect cycles measured on the delegation
        # receipt path; share one Kafka bus for current topics and backlog.
        with (
            adapter.session(deadline=deadline)
            if isinstance(adapter, KafkaEventPublisher)
            else contextlib.nullcontext()
        ):
            for spool_file in appended:
                publish_outcome = self._try_publish(
                    adapter, spool_file, spool, deadline=deadline
                )
                if (
                    publish_outcome is EnumPublishOutcome.RETRYABLE
                    and retry_available
                    and deadline - time.monotonic() >= _RETRY_MIN_REMAINING_SECONDS
                ):
                    retry_available = False
                    logger.info(
                        "Retrying publish of event %s on topic %s once: the "
                        "publish circuit has no recorded failures",
                        spool_file.record.event_id,
                        spool_file.record.topic,
                    )
                    publish_outcome = self._try_publish(
                        adapter, spool_file, spool, deadline=deadline
                    )
                if publish_outcome is EnumPublishOutcome.PUBLISHED:
                    published_topics.append(spool_file.record.topic)
                    continue
                if publish_outcome is EnumPublishOutcome.UNPUBLISHABLE:
                    # Quarantine and keep going through the REMAINING fan-out
                    # topics. One ungranted topic in a fan-out says nothing about
                    # the others, and leaving it spooled is how it becomes the head
                    # of the queue on the next invocation -- the exact defect.
                    # `publish_failed` stays False deliberately: it gates the
                    # backlog drain on evidence the BROKER is unreachable, and an
                    # authorization refusal is evidence of the opposite.
                    self._quarantine(spool, spool_file)
                    quarantined_count += 1
                    continue
                publish_failed = True
                break
            all_published = (
                not publish_failed
                and len(published_topics) == len(messages)
                and bool(messages)
            )

            # The backlog drain is gated on a real publish FAILURE only -- an
            # append-time drop of the current event says nothing about whether
            # the broker is reachable, so the pre-existing backlog still gets its
            # opportunistic drain.
            drained_count = 0
            requeued_count = 0
            if not publish_failed:
                requeued_count = self._requeue_size_refusals(adapter, spool)
                drained_count, backlog_quarantined, publish_failed = (
                    self._drain_backlog(
                        adapter,
                        spool,
                        exclude={f.path for f in appended},
                        deadline=deadline,
                    )
                )
                quarantined_count += backlog_quarantined
            if not publish_failed:
                report_quarantine(
                    spool.quarantine_dir,
                    spool.spool_dir / "alarms" / "quarantine.alarm.json",
                    host=socket.gethostname(),
                    topic=lab_alarm_delivery_requested_topic(),
                    publish=adapter.publish,
                    now=datetime.now(UTC),
                    # A refused request waits as long as an unreachable broker does.
                    retry_after=timedelta(seconds=self._unreachable_backoff_seconds),
                )
        self._write_size_alarm(spool)

        failure_count: int | None = None
        circuit_open = False
        if marker is not None:
            failure_count, circuit_open = self._update_circuit(
                marker,
                identity_sha256,
                prior_failures=prior_failures,
                succeeded=bool(published_topics or drained_count),
                failed=publish_failed,
            )

        return ModelEmitResult(
            event_id=request.event_id,
            topics_published=published_topics if all_published else [],
            published=all_published,
            spool_only=False,
            publish_failure_count=failure_count,
            publish_circuit_open=circuit_open,
            drained_count=drained_count,
            dropped_count=dropped_count,
            quarantined_count=quarantined_count,
            requeued_count=requeued_count,
            correlation_id=result_correlation_id,
        )

    def _requeue_size_refusals(
        self, adapter: ProtocolPublishAdapter, spool: SpoolOutbox
    ) -> int:
        """Return size-quarantined records to pending once the limit admits them."""
        limit = getattr(adapter, "max_request_size", None)
        if not isinstance(limit, int) or isinstance(limit, bool):
            return 0
        try:
            return spool.requeue_quarantined(
                "payload_too_large", fits_within_bytes=limit
            )
        except OSError:
            logger.warning("Requeue of size-refused records failed", exc_info=True)
            return 0

    def _write_size_alarm(self, spool: SpoolOutbox) -> None:
        """Keep one alarm row, with a count, while records wait for a bigger limit.

        One file, rewritten in place: the count is the number of records now
        quarantined for size, so the alarm clears itself (file removed) when the
        last one is resent (OMN-27212).
        """
        alarm = spool.spool_dir / "alarms" / "payload_too_large.alarm.json"
        count = spool.quarantined_count_for("payload_too_large")
        try:
            if count == 0:
                alarm.unlink(missing_ok=True)
                return
            alarm.parent.mkdir(parents=True, exist_ok=True)
            tmp = alarm.with_suffix(f".tmp-{os.getpid()}")
            tmp.write_text(
                json.dumps(
                    {
                        "alarm": "payload_too_large",
                        "count": count,
                        "updated_at": datetime.now(UTC).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            os.replace(tmp, alarm)
        except OSError:
            logger.warning("Could not write the size-refusal alarm", exc_info=True)
            return
        logger.error(
            "ALARM payload_too_large: %d record(s) refused for size are kept "
            "quarantined and resent when the producer limit admits them",
            count,
        )

    @staticmethod
    def _read_circuit(
        marker: Path, identity_sha256: str
    ) -> tuple[int, datetime | None]:
        """Read ``(consecutive_failures, opened_at)`` from the circuit marker.

        Anything that is not this identity's marker in the current shape --
        absent, malformed, another identity's, or the replaced single-failure
        ``failed_at`` shape -- reads as "no failures" and never blocks a
        publish.
        """
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or data.get("identity_sha256") != identity_sha256
            ):
                raise ValueError("Invalid unreachable marker identity")
            failures = data.get("consecutive_failures")
            if (
                not isinstance(failures, int)
                or isinstance(failures, bool)
                or failures < 1
            ):
                raise ValueError("Invalid unreachable marker failure count")
            opened_raw = data.get("opened_at")
            if opened_raw is None:
                return failures, None
            if not isinstance(opened_raw, str):
                raise ValueError("Invalid unreachable marker timestamp")
            opened_at = datetime.fromisoformat(opened_raw)
            if opened_at.tzinfo is None:
                raise ValueError("Unreachable marker timestamp must be timezone-aware")
            return failures, opened_at
        except FileNotFoundError:
            return 0, None
        except (OSError, ValueError):
            logger.debug("Cannot read unreachable marker %s", marker, exc_info=True)
            return 0, None

    def _update_circuit(
        self,
        marker: Path,
        identity_sha256: str,
        *,
        prior_failures: int,
        succeeded: bool,
        failed: bool,
    ) -> tuple[int, bool]:
        """Apply this invocation's outcome; return ``(count, opened_now)``.

        Any success closes the circuit. A retryable failure counts once per
        invocation and opens (or, on a failed probe, re-opens) the circuit at
        the threshold. Neither (e.g. only quarantines) leaves it unchanged.
        """
        if succeeded:
            try:
                marker.unlink(missing_ok=True)
            except (OSError, ValueError):
                logger.debug(
                    "Cannot update unreachable marker %s", marker, exc_info=True
                )
                return prior_failures, False
            if prior_failures:
                logger.info(
                    "Publish circuit %s closed: 0 consecutive failures (was %d)",
                    marker,
                    prior_failures,
                )
            return 0, False
        if not failed:
            return prior_failures, False

        failures = prior_failures + 1
        opened = failures >= self._unreachable_failure_threshold
        tmp = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(
                    {
                        "identity_sha256": identity_sha256,
                        "consecutive_failures": failures,
                        "opened_at": datetime.now(UTC).isoformat() if opened else None,
                    }
                ),
                encoding="utf-8",
            )
            os.replace(tmp, marker)
        except (OSError, ValueError):
            logger.debug("Cannot update unreachable marker %s", marker, exc_info=True)
            with contextlib.suppress(OSError, ValueError):
                tmp.unlink(missing_ok=True)
            return prior_failures, False
        logger.info(
            "Publish circuit %s %s: %d consecutive failures (threshold %d)",
            marker,
            "open" if opened else "closed",
            failures,
            self._unreachable_failure_threshold,
        )
        return failures, opened

    def _try_publish(
        self,
        adapter: ProtocolPublishAdapter,
        spool_file: SpoolFile,
        spool: SpoolOutbox,
        *,
        deadline: float,
    ) -> EnumPublishOutcome:
        """Attempt one publish and CLASSIFY the outcome (OMN-18627).

        This returned a bool until a record the broker refuses on the topic's
        ACLs sat at the head of the spool for 20 hours. A bool cannot express
        the one distinction the drain has to make -- whether retrying this
        exact record could ever succeed -- so the drain treated a permanent
        refusal as a transient one and stopped behind it, every cycle, holding
        126 records of four authorized classes.
        """
        record = spool_file.record
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Budget already exhausted before this topic even got a
                # chance -- fail fast rather than attempt a publish with
                # a zero/negative timeout (OMN-15987 finding 2).
                raise TimeoutError(
                    f"Publish budget exhausted before topic {record.topic!r} "
                    f"for event {record.event_id}"
                )
            adapter.publish(
                record.topic,
                record.payload,
                key=record.partition_key,
                correlation_id=record.correlation_id,
                content_event_id=record.content_event_id,
                timeout_seconds=min(remaining, _SINGLE_PUBLISH_CAP_SECONDS),
            )
        except Exception as exc:
            refusal = (
                "topic_authorization_denied"
                if classify_permanent_kafka_failure(exc)
                is EnumKafkaPermanentFailure.TOPIC_AUTHORIZATION_REFUSED
                else "payload_too_large"
                if _is_payload_too_large_refusal(exc)
                else None
            )
            if refusal is not None:
                logger.warning(
                    "Publish refused permanently (%s) for event %s on topic %s: "
                    "%s. Quarantining rather than retrying.",
                    refusal,
                    record.event_id,
                    record.topic,
                    exc,
                )
                self._refusals[spool_file.path] = refusal
                return EnumPublishOutcome.UNPUBLISHABLE
            logger.warning(
                "Publish failed for event %s; leaving spooled for retry",
                record.event_id,
                exc_info=True,
            )
            return EnumPublishOutcome.RETRYABLE
        spool.ack(spool_file.path)
        return EnumPublishOutcome.PUBLISHED

    def _quarantine(
        self,
        spool: SpoolOutbox,
        spool_file: SpoolFile,
    ) -> None:
        """Move an unpublishable record aside, with its reason beside it."""
        record = spool_file.record
        reason_code = self._refusals.pop(spool_file.path, "topic_authorization_denied")
        spool.quarantine(
            spool_file.path,
            ModelQuarantineReason(
                quarantined_at=datetime.now(UTC),
                reason_code=reason_code,
                detail=_QUARANTINE_DETAIL[reason_code].format(topic=record.topic),
                event_id=record.event_id,
                event_type=record.event_type,
                topic=record.topic,
                queued_at=record.queued_at,
            ),
        )

    def _drain_backlog(
        self,
        adapter: ProtocolPublishAdapter,
        spool: SpoolOutbox,
        *,
        exclude: set[Path],
        deadline: float,
    ) -> tuple[int, int, bool]:
        """Drain oldest-first. Returns ``(drained, quarantined, publish_failed)``.

        Stop-on-first-failure is retained for a RETRYABLE outcome and is not a
        conservatism: publishing the next record while this one is still owed
        would reorder the stream, and the record is still owed precisely
        because it can still go out.

        An UNPUBLISHABLE record is not owed. The broker has answered that it
        will never accept it, so it is not an ordering constraint on anything
        behind it -- it has left the stream. It is moved aside, with its reason,
        and the drain continues (OMN-18627).

        Quarantined records count against ``_max_drain_count`` alongside
        published ones. A spool that has just accumulated a large run of
        unpublishable records would otherwise let one invocation walk the whole
        backlog inside a loop whose only other bound is the shared deadline.
        """
        drained = 0
        quarantined = 0
        for spool_file in spool.list_pending():
            if spool_file.path in exclude:
                continue
            if (
                drained + quarantined >= self._max_drain_count
                or time.monotonic() >= deadline
            ):
                break
            outcome = self._try_publish(adapter, spool_file, spool, deadline=deadline)
            if outcome is EnumPublishOutcome.PUBLISHED:
                drained += 1
                continue
            if outcome is EnumPublishOutcome.UNPUBLISHABLE:
                self._quarantine(spool, spool_file)
                quarantined += 1
                continue
            return drained, quarantined, True
        return drained, quarantined, False

    def _build_default_spool(self) -> SpoolOutbox:
        if self._spool_dir is not None:
            return SpoolOutbox(self._spool_dir)
        spool_dir, owner_only = _default_spool_dir()
        return SpoolOutbox(spool_dir, owner_only=owner_only)

    def _build_default_adapter(self) -> ProtocolPublishAdapter | None:
        """Resolve the Kafka publish target via the shared config model (OMN-16167).

        This no longer reads ``KAFKA_BOOTSTRAP_SERVERS`` directly to decide
        behavior -- the operator ruled that pattern out org-wide (OMN-15938):
        a bare env-var read silently choosing "no publish target" hides a
        real misconfiguration behind an indistinguishable-looking spool-only
        mode.

        Spool-only mode is now an explicit, contract-declared opt-out
        (``ONEX_EMIT_EFFECT_SPOOL_ONLY`` -- see contract.yaml
        ``env_dependencies``), for a lane that is genuinely, intentionally
        running with no Kafka target yet (local unit tests, a lane
        mid-bring-up). Absent that opt-out, ``bootstrap_servers`` is
        resolved through ``ModelKafkaEventBusConfig`` -- the same shared,
        env-override-aware config model every other Kafka publisher in this
        codebase already builds its connection from (this class's own
        ``_build_default_bus``, ``node_emit_daemon.kafka_publish``). That
        model's ``bootstrap_servers`` field has no default: construction
        fails loudly (``KeyError``) if the var is genuinely missing, instead
        of this handler silently choosing spool-only on the operator's
        behalf. ``handle()`` resolves the adapter only after the current
        event has already been appended to the spool outbox, so a loud
        failure here never loses the event -- it stays durable on disk for
        the next invocation once Kafka is configured.
        """
        if self._spool_only_opt_out():
            return None

        from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

        config = ModelKafkaEventBusConfig().apply_environment_overrides()
        return KafkaEventPublisher(
            config.bootstrap_servers,
            publish_identity=(
                f"{config.bootstrap_servers}|{config.security_protocol}|"
                f"{config.sasl_plain_username or ''}"
            ),
        )

    @classmethod
    def message_server(cls) -> str:
        """The message server that gets each event as well, "" when none is named
        (OMN-26620 AC220): the one ``_build_default_adapter`` sends to."""
        if cls._spool_only_opt_out():
            return ""
        from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

        try:
            config = ModelKafkaEventBusConfig().apply_environment_overrides()
        except KeyError:  # none is named: the events stay in the folder
            return ""
        return config.bootstrap_servers

    @staticmethod
    def _spool_only_opt_out() -> bool:
        raw = os.environ.get(_SPOOL_ONLY_ENV_VAR, "")
        return raw.strip().lower() in _SPOOL_ONLY_TRUE_VALUES


__all__: list[str] = [
    "HandlerEventEmitEffect",
    "KafkaEventPublisher",
    "ProtocolPublishAdapter",
    "event_folder",
]
