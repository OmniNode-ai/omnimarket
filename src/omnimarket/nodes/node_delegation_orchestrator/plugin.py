# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation domain plugin for kernel-level initialization.

PluginDelegation implements ProtocolDomainPlugin for the Delegation
domain, encapsulating all delegation-specific initialization that
wires the delegation orchestrator, routing reducer, and quality gate
reducer into the runtime kernel.

The plugin handles:
    - Handler instantiation (HandlerDelegationWorkflow,
      HandlerDelegationRouting, HandlerQualityGate)
    - Dispatcher wiring into MessageDispatchEngine
    - Event consumer startup via EventBusSubcontractWiring

Design:
    Unlike ServiceRegistration, this plugin has no PostgreSQL dependency.
    The delegation pipeline is stateless (in-memory FSM per correlation_id)
    and activates unconditionally.

Related:
    - OMN-7040: Node-based delegation pipeline
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml
from omnibase_infra.event_bus.models import ModelEventHeaders
from omnibase_infra.runtime.contract_topic_router import (
    build_topic_router_from_contract,
)
from omnibase_infra.runtime.models.model_handshake_result import (
    ModelHandshakeResult,
)
from omnibase_infra.runtime.protocol_domain_plugin import (
    ModelDomainPluginConfig,
    ModelDomainPluginResult,
)
from omnibase_infra.utils.util_error_sanitization import sanitize_error_message

from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
)

if TYPE_CHECKING:
    from omnibase_infra.runtime.event_bus_subcontract_wiring import (
        EventBusSubcontractWiring,
    )

    from omnimarket.protocols.protocol_user_runtime_models import (
        ProtocolUserRuntimeModels,
    )

logger = logging.getLogger(__name__)

# Build topic router from contract published_events at module import time.
_CONTRACT_PATH = Path(__file__).parent / "contract.yaml"
try:
    _contract_raw = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
except (OSError, yaml.YAMLError) as _contract_exc:
    logging.getLogger(__name__).warning(
        "Failed to load delegation contract at %s: %s. Using empty topic router.",
        _CONTRACT_PATH,
        _contract_exc,
    )
    _contract_raw = {}
_CONTRACT_DATA: dict[str, object] = (
    _contract_raw if isinstance(_contract_raw, dict) else {}
)
_TOPIC_ROUTER: dict[str, str] = build_topic_router_from_contract(_CONTRACT_DATA)
_DELEGATION_CONSUMER_RUNTIME_PROFILES = frozenset({"main", "default"})


def _configured_runtime_profile(config: ModelDomainPluginConfig) -> str:
    runtime_profile = config.runtime_profile
    return runtime_profile.strip().lower()


def _owns_delegation_orchestration_consumers(profile: str) -> bool:
    return profile.strip().lower() in _DELEGATION_CONSUMER_RUNTIME_PROFILES


class _TenantAddressingBus:
    """Publishes an inference request addressed to the tenant machine that serves its model.

    The result applier publishes every output event through ``publish_envelope`` with no destination. This
    wrapper asks the injected tenant model list for the machine and, when one answers, publishes the same
    envelope addressed to it; when none answers, or the event is not an inference request, it publishes
    exactly as the wrapped bus does.
    """

    def __init__(
        self, event_bus: Any, user_runtimes: ProtocolUserRuntimeModels
    ) -> None:
        self._event_bus = event_bus
        self._user_runtimes = user_runtimes

    def __getattr__(self, name: str) -> Any:
        return getattr(self._event_bus, name)

    async def publish_envelope(
        self, *, envelope: Any, topic: str, key: bytes | None = None
    ) -> None:
        payload = getattr(envelope, "payload", None)
        tenant_id = getattr(envelope, "tenant_id", None)
        model = getattr(payload, "model", None)
        destination = None
        if (
            topic == TOPIC_ID_INFERENCE_REQUEST
            and tenant_id is not None
            and isinstance(model, str)
        ):
            destination = await self._user_runtimes.runtime_for(tenant_id, model)
        if destination is None:
            await self._event_bus.publish_envelope(
                envelope=envelope, topic=topic, key=key
            )
            return
        # A model on the tenant's own machine: the same envelope, addressed to that machine.
        await self._event_bus.publish(
            topic,
            key,
            json.dumps(envelope.model_dump(mode="json")).encode("utf-8"),
            ModelEventHeaders(
                source="delegation-orchestrator",
                event_type=topic,
                content_type="application/json",
                timestamp=datetime.now(UTC),
                correlation_id=envelope.correlation_id,
                destination=destination,
            ),
        )


def _build_delegation_result_applier(
    *,
    event_bus: Any,
    output_topic: str,
    published_events_map: dict[str, str],
    publish_topics: list[str],
    user_runtimes: ProtocolUserRuntimeModels | None = None,
) -> Any:
    """Build the plugin-managed applier from the delegation contract.

    With a tenant model list injected, an inference request for a model one of the tenant's connected
    machines serves is published addressed to that machine; with none, nothing changes.
    """
    from omnibase_infra.runtime.service_dispatch_result_applier import (
        DispatchResultApplier,
    )

    bus: Any = (
        event_bus
        if user_runtimes is None
        else _TenantAddressingBus(event_bus, user_runtimes)
    )
    return DispatchResultApplier(
        event_bus=bus,
        output_topic=output_topic,
        topic_router=_TOPIC_ROUTER,
        output_topic_map=published_events_map,
        allowed_output_topics=publish_topics,
    )


class PluginDelegation:
    """Delegation domain plugin for kernel initialization.

    Wires the three delegation nodes (orchestrator, routing reducer,
    quality gate reducer) into the runtime kernel. Stateless — no
    external resources beyond the event bus.

    NOTE: consumed cross-repo by omnibase_infra/runtime/service_kernel.py
    (plugin_registry.register(PluginDelegation())). Static analysis tools
    that scan only omnimarket will show zero importers — this is a false
    positive. Do not delete without first removing the service_kernel wiring.
    """

    def __init__(self, user_runtimes: ProtocolUserRuntimeModels | None = None) -> None:
        self._user_runtimes = user_runtimes
        self._wiring: EventBusSubcontractWiring | None = None
        self._handler_wiring_succeeded: bool = False
        self._dispatcher_wiring_succeeded: bool = False

    async def tenant_runtime_models(
        self, config: ModelDomainPluginConfig
    ) -> ProtocolUserRuntimeModels | None:
        """The tenant machine model list the result applier addresses requests with (OMN-28105).

        An injected list wins. Otherwise the list is built from the gateway session events, read through the bus
        record reader the container holds, with the session topic and window of the batch pull node's settings. The
        kernel constructs this plugin before the reader is registered, so the list is built here, at consumer start,
        and not in the constructor. With no reader registered there is no list and requests are published unaddressed.
        """
        if self._user_runtimes is not None:
            return self._user_runtimes
        registry = config.container.service_registry
        if registry is None:
            return None
        from omnibase_core.errors.error_service_resolution import (
            ServiceResolutionError,
        )

        from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
            load_settings,
        )
        from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_models import (
            TenantRuntimeModels,
        )
        from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_sessions import (
            SessionRuntimeDirectory,
        )
        from omnimarket.protocols.protocol_bus_record_reader import (
            ProtocolBusRecordReader,
        )

        interface: type[object] = ProtocolBusRecordReader
        try:
            reader = cast(
                "ProtocolBusRecordReader", await registry.resolve_service(interface)
            )
        except ServiceResolutionError as exc:
            logger.info(
                "Delegation: no bus record reader in the container, so no tenant machine list (%s)",
                type(exc).__name__,
            )
            return None
        settings = load_settings()
        logger.info(
            "Delegation: tenant machine list built from %s (window %ss)",
            settings.session_topic,
            settings.attached_window_s,
        )
        return TenantRuntimeModels(
            SessionRuntimeDirectory(
                reader,
                topic=settings.session_topic,
                window_s=settings.attached_window_s,
            )
        )

    @property
    def plugin_id(self) -> str:
        return "delegation"

    @property
    def display_name(self) -> str:
        return "Delegation"

    def should_activate(self, _config: ModelDomainPluginConfig) -> bool:
        """Delegation plugin activates unconditionally.

        No external resource dependencies — the pipeline is purely
        event-driven with in-memory FSM state.
        """
        return True

    async def initialize(  # NOSONAR S7503: protocol-required async (ProtocolDomainPlugin); no await needed in no-op implementation
        self,
        _config: ModelDomainPluginConfig,
    ) -> ModelDomainPluginResult:
        """No-op initialization — delegation has no external resources."""
        return ModelDomainPluginResult(
            plugin_id=self.plugin_id,
            success=True,
            message="Delegation plugin initialized (no resources required)",
            resources_created=[],
            duration_seconds=0.0,
        )

    async def validate_handshake(  # NOSONAR S7503: protocol-required async (ProtocolDomainPlugin); no await needed in no-op implementation
        self,
        _config: ModelDomainPluginConfig,
    ) -> ModelHandshakeResult:
        """No handshake checks required for delegation."""
        return ModelHandshakeResult.default_pass(self.plugin_id)

    async def wire_handlers(
        self,
        config: ModelDomainPluginConfig,
    ) -> ModelDomainPluginResult:
        """Register delegation handlers with the container."""
        from omnimarket.nodes.node_delegation_orchestrator.wiring import (
            wire_delegation_handlers,
        )

        start_time = time.time()
        try:
            result = await wire_delegation_handlers(config.container)
            duration = time.time() - start_time

            logger.info(
                "Delegation handlers wired (correlation_id=%s)",
                config.correlation_id,
                extra={"services": result["services"]},
            )

            self._handler_wiring_succeeded = True

            return ModelDomainPluginResult(
                plugin_id=self.plugin_id,
                success=True,
                message="Delegation handlers wired",
                services_registered=result["services"],
                duration_seconds=duration,
            )

        except Exception as e:
            duration = time.time() - start_time
            logger.exception(
                "Failed to wire delegation handlers: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(config.correlation_id)},
            )
            return ModelDomainPluginResult.failed(
                plugin_id=self.plugin_id,
                error_message=sanitize_error_message(e),
                duration_seconds=duration,
            )

    async def wire_dispatchers(
        self,
        config: ModelDomainPluginConfig,
    ) -> ModelDomainPluginResult:
        """Defer dispatcher route registration to contract auto-wiring."""
        start_time = time.time()

        if config.container.service_registry is None:
            logger.warning(
                "DEGRADED_MODE: ServiceRegistry not available, skipping "
                "delegation dispatcher wiring (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason="ServiceRegistry not available",
            )

        if config.dispatch_engine is None:
            logger.warning(
                "DEGRADED_MODE: dispatch_engine not available, skipping "
                "delegation dispatcher wiring (correlation_id=%s)",
                config.correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason="dispatch_engine not available",
            )

        duration = time.time() - start_time
        self._dispatcher_wiring_succeeded = True
        logger.info(
            "Delegation dispatcher wiring deferred to contract auto-wiring "
            "(correlation_id=%s)",
            config.correlation_id,
        )
        return ModelDomainPluginResult(
            plugin_id=self.plugin_id,
            success=True,
            message="Delegation dispatcher routes are contract-managed",
            duration_seconds=duration,
        )

    async def start_consumers(
        self,
        config: ModelDomainPluginConfig,
    ) -> ModelDomainPluginResult:
        """Start event consumers via EventBusSubcontractWiring."""
        start_time = time.time()
        correlation_id = config.correlation_id
        runtime_profile = _configured_runtime_profile(config)

        if not _owns_delegation_orchestration_consumers(runtime_profile):
            logger.info(
                "Skipping delegation orchestration consumer startup for runtime "
                "profile '%s' (correlation_id=%s)",
                runtime_profile,
                correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason=(
                    "runtime profile does not own delegation orchestration "
                    f"consumers: {runtime_profile}"
                ),
            )

        if not (self._handler_wiring_succeeded and self._dispatcher_wiring_succeeded):
            logger.warning(
                "Skipping consumer startup: handler/dispatcher wiring did not succeed "
                "for plugin '%s' (correlation_id=%s)",
                self.plugin_id,
                correlation_id,
            )
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason="Handler/dispatcher wiring did not succeed — consumers not started",
            )

        if config.dispatch_engine is None:
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason="dispatch_engine not available",
            )

        # Resolve the subscribe-capable event bus from the container (OMN-9556).
        # The kernel registers the shared runtime bus as ProtocolEventBusSubscriber
        # during step 4.1 so domain plugins resolve it here rather than reading
        # config.event_bus directly. This makes DI boundaries explicit and keeps
        # publisher-only paths unaffected.
        from omnibase_core.protocols.event_bus.protocol_event_bus_subscriber import (
            ProtocolEventBusSubscriber,
        )

        subscriber_bus: ProtocolEventBusSubscriber | None = None
        if config.container.service_registry is not None:
            with contextlib.suppress(Exception):
                subscriber_bus = (
                    await config.container.service_registry.resolve_service(
                        ProtocolEventBusSubscriber
                    )
                )

        # Fallback: if container resolution failed (e.g. test environments that
        # skip kernel registration), check config.event_bus directly.
        if subscriber_bus is None:
            if not isinstance(config.event_bus, ProtocolEventBusSubscriber):
                return ModelDomainPluginResult.skipped(
                    plugin_id=self.plugin_id,
                    reason="Event bus does not support subscribe (not in container and config.event_bus lacks subscribe capability)",
                )
            subscriber_bus = config.event_bus

        if config.node_identity is None:
            return ModelDomainPluginResult.skipped(
                plugin_id=self.plugin_id,
                reason="node_identity not set (required for consumer subscription)",
            )

        wiring = None
        try:
            from omnibase_core.enums import EnumInjectionScope
            from omnibase_infra.runtime.event_bus_subcontract_wiring import (
                EventBusSubcontractWiring,
                load_event_bus_subcontract,
                load_published_events_map,
            )
            from omnibase_infra.runtime.service_dispatch_result_applier import (
                DispatchResultApplier,
            )

            contract_path = Path(__file__).parent / "contract.yaml"
            subcontract = load_event_bus_subcontract(contract_path, logger=logger)

            if subcontract is None:
                return ModelDomainPluginResult.skipped(
                    plugin_id=self.plugin_id,
                    reason=f"No event_bus subcontract in {contract_path}",
                )

            published_events_map = load_published_events_map(
                contract_path, logger=logger
            )

            logger.info(
                "Loaded published_events_map from %s: %d event-type->topic mappings",
                contract_path,
                len(published_events_map),
            )

            # DispatchResultApplier uses config.event_bus for publish_envelope
            # (publisher-only path, compatible with ProtocolEventBusPublisher).
            result_applier = _build_delegation_result_applier(
                event_bus=config.event_bus,
                output_topic=config.output_topic,
                published_events_map=published_events_map,
                publish_topics=subcontract.publish_topics,
                user_runtimes=await self.tenant_runtime_models(config),
            )

            if config.container.service_registry is not None:
                await config.container.service_registry.register_instance(
                    interface=DispatchResultApplier,
                    instance=result_applier,
                    scope=EnumInjectionScope.GLOBAL,
                    metadata={
                        "description": "Dispatch result applier for delegation domain",
                        "plugin_id": self.plugin_id,
                    },
                )

            # Use the container-resolved subscriber_bus for subscribe operations (OMN-9556).
            wiring = EventBusSubcontractWiring(
                event_bus=subscriber_bus,
                dispatch_engine=config.dispatch_engine,
                environment=config.node_identity.env,
                node_name=config.node_identity.node_name,
                service=config.node_identity.service,
                version=config.node_identity.version,
                result_applier=result_applier,
            )

            await wiring.wire_subscriptions(
                subcontract=subcontract,
                node_name="delegation-orchestrator",
            )

            # The three intermediate intent topics are consumed natively by the
            # routing reducer, LLM call effect, and quality gate reducer as their
            # own bus consumers (OMN-12294). The orchestrator only publishes
            # intents and consumes result events; no in-process bridge.
            self._wiring = wiring

            logger.info(
                "Delegation consumers started via EventBusSubcontractWiring "
                "(correlation_id=%s)",
                correlation_id,
                extra={
                    "subscribe_topics": subcontract.subscribe_topics,
                    "topic_count": len(subcontract.subscribe_topics)
                    if subcontract.subscribe_topics
                    else 0,
                },
            )

            duration = time.time() - start_time

            async def _cleanup_wiring() -> None:
                if self._wiring is not None:
                    await self._wiring.cleanup()
                    self._wiring = None

            return ModelDomainPluginResult(
                plugin_id=self.plugin_id,
                success=True,
                message="Delegation consumers started via EventBusSubcontractWiring",
                duration_seconds=duration,
                unsubscribe_callbacks=[_cleanup_wiring],
            )

        except Exception as e:
            duration = time.time() - start_time
            if wiring is not None:
                await wiring.cleanup()
            self._wiring = None
            logger.exception(
                "Failed to start delegation consumers: %s",
                sanitize_error_message(e),
                extra={"correlation_id": str(correlation_id)},
            )
            return ModelDomainPluginResult.failed(
                plugin_id=self.plugin_id,
                error_message=sanitize_error_message(e),
                duration_seconds=duration,
            )

    async def shutdown(
        self,
        _config: ModelDomainPluginConfig,
    ) -> ModelDomainPluginResult:
        """Clean up delegation resources."""
        if self._wiring is not None:
            await self._wiring.cleanup()
            self._wiring = None
        return ModelDomainPluginResult(
            plugin_id=self.plugin_id,
            success=True,
            message="Delegation plugin shut down",
            duration_seconds=0.0,
        )
