# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""RoutingIntentDecider: the decision behind the routing reducer's handlers (OMN-28105).

It resolves the per-request inputs (tenant overlay, DoD outcomes, capability map, provider quota) and runs the pure
routing reducer ``delta()`` with them.
"""

from __future__ import annotations

import logging

from omnibase_core.models.delegation.wire import ModelRoutingIntent

from omnimarket.config.settings import get_settings
from omnimarket.handlers.handler_capability_start import (
    ModelCapabilityMapRead,
    ProtocolCapabilityCellReader,
    read_capability_cells,
    resolve_capability_cell_reader,
)
from omnimarket.handlers.routing.customer_key_terminus import (
    routing_surface_for_runtime,
)
from omnimarket.handlers.routing.spread_load_snapshot import read_spread_load_snapshot
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_quota_state import (
    ProtocolProviderQuotaReader,
    read_provider_quota_snapshot,
)
from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.models.model_tenant_machine_model import ModelTenantMachineModel
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
    SecretStoreRefusedError,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    delta as routing_delta,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    named_rung_has_peer,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_delegation_routing_reducer.own_machine_decision import (
    own_machine_decision,
)
from omnimarket.routing.dod_overlay import (
    ProtocolDodOutcomeReader,
    ProtocolEvalLineReader,
    resolve_dod_outcome_reader,
    resolve_dod_overlay,
    resolve_eval_line_reader,
)
from omnimarket.routing.tenant_overlay_resolver import (
    ProtocolTenantOverlayReader,
    resolve_tenant_overlay,
    resolve_tenant_overlay_db,
)

logger = logging.getLogger(__name__)

_NOT_FOUND_CODE = "ONEX_CORE_085_RESOURCE_NOT_FOUND"


def _is_secret_not_found(exc: Exception) -> bool:
    """Whether ``exc`` is the store's own refusal that no secret exists."""
    return type(exc).__name__ == "SecretResolutionError" and _NOT_FOUND_CODE in str(exc)


def _tenant_key_secret_resolves(api_key_ref: str) -> bool:
    """Whether a pool key's secret resolves in the lane's store (OMN-26043).

    Only a completed read that finds no usable value reads ``False``. An
    unreadable store leaves the key chosen as before, so an outage never
    empties a tenant's pool.
    """
    try:
        value = resolve_api_key_loop_safe(api_key_ref)
    except SecretStoreRefusedError:
        return True
    except SecretResolutionError:
        return False
    except Exception as exc:
        # The deployed store raises its own ``SecretResolutionError`` (the
        # infra runtime's class, not the market one) with the not-found code
        # when the lane store holds no secret for the reference. That is a
        # completed read that found nothing; any other failure is unknown.
        if _is_secret_not_found(exc):
            return False
        logger.warning(
            "pool key secret check could not read the store; keeping the key",
            exc_info=True,
        )
        return True
    return value is not None and bool(value.get_secret_value().strip())


class RoutingIntentDecider:
    """Resolves the inputs of one routing intent and runs the routing reducer with them."""

    def __init__(
        self,
        *,
        tenant_overlay_db: ProtocolTenantOverlayReader | None = None,
        dod_outcome_reader: ProtocolDodOutcomeReader | None = None,
        eval_line_reader: ProtocolEvalLineReader | None = None,
        quota_reader: ProtocolProviderQuotaReader | None = None,
        capability_cell_reader: ProtocolCapabilityCellReader | None = None,
    ) -> None:
        # OMN-15631 v1(a): resolved lazily (once, at construction — not per
        # request) via resolve_tenant_overlay_db(), which is itself gated on
        # OMNIDASH_ANALYTICS_DB_URL and fails OPEN to None when unset/
        # unreachable — a request from a tenant with no overlay row, or from
        # a lane with no overlay DB wired at all, resolves the unchanged
        # platform default (see delta()'s tenant_overlay=None docstring).
        # Tests inject a fake reader here instead of setting the env var.
        self._tenant_overlay_db = (
            tenant_overlay_db
            if tenant_overlay_db is not None
            else resolve_tenant_overlay_db()
        )
        # OMN-19528: the deployed lane reads the per-(task type, model) DoD
        # pass rate through the OMN-14001 overlay seam. Resolved once, here,
        # gated on the same OMNIDASH_ANALYTICS_DB_URL DSN and fail-open to None
        # when it is unset, in which case every decision is the static one.
        self._dod_outcome_reader = (
            dod_outcome_reader
            if dod_outcome_reader is not None
            else resolve_dod_outcome_reader()
        )
        # OMN-19797 (EV.9): the per-class eval readout. A class learns from the
        # DoD rate only while its false-pass line is MET; with no readout wired
        # (the DSN unset) nothing is suppressed, so routing stays static.
        self._eval_line_reader = (
            eval_line_reader
            if eval_line_reader is not None
            else resolve_eval_line_reader()
        )
        # OMN-20170: the capability map, read once per request under the same
        # tenant as the DoD overlay. Without a reader routing keeps the static
        # tier order; an unreadable map does too.
        self._capability_cell_reader = (
            capability_cell_reader
            if capability_cell_reader is not None
            else resolve_capability_cell_reader()
        )
        # OMN-20154: provider quota state is read from the durable projection
        # once per request, through the lane's topology overlay and secret store.
        # Binding failures propagate at resolution; an unreadable table yields
        # UNKNOWN and withholds every metered provider until it can be read.
        self._quota_reader = (
            quota_reader
            if quota_reader is not None
            else provider_quota_state.resolve_provider_quota_reader()
        )

    def decide(
        self,
        intent: ModelRoutingIntent,
        *,
        tenant_machine: ModelTenantMachineModel | None = None,
    ) -> ModelRoutingDecision:
        """The decision, given the tenant's own machine that serves a model, if it holds one (OMN-28105)."""
        # OMN-28107: a tenant's own machine answers before any provider key is looked at, so no provider read can stop it.
        # A backend the caller pinned is the caller's choice and keeps the request.
        if tenant_machine is not None and not intent.payload.backend_id:
            return own_machine_decision(intent.payload, machine=tenant_machine)
        # OMN-14402: getattr-guarded so this consumer degrades gracefully
        # against a core pin that predates the excluded_backend_refs field
        # (mirrors the OMN-14280 tenant_id rollout-skew pattern) instead of
        # raising AttributeError on a mixed-deploy window.
        excluded_backend_refs = frozenset(
            getattr(intent, "excluded_backend_refs", ()) or ()
        )
        # OMN-15631 v1(a): resolve the tenant overlay ONCE per request, as a
        # pure input threaded into delta() — mirrors the roi_overlay pattern.
        # getattr-guarded the same way excluded_backend_refs is above, for a
        # payload built against a core pin that predates ModelDelegationRequest
        # carrying tenant_id (there is none known today, but the pattern is
        # cheap insurance against the identical rollout-skew failure mode).
        tenant_id = getattr(intent.payload, "tenant_id", None)
        tenant_overlay = resolve_tenant_overlay(
            self._tenant_overlay_db,
            tenant_id=tenant_id,
            task_type=intent.payload.task_type,
            # OMN-20992: a tenant with several live keys for the routed
            # provider has one chosen per request, stably for this request.
            selector_key=str(intent.payload.correlation_id),
            # OMN-26043: a pool key with no resolvable secret is skipped.
            secret_resolvable=_tenant_key_secret_resolves,
        )
        # OMN-19528: the DoD overlay, read once per request under the request's
        # tenant (the lane's tenant when the request names none), threaded into
        # delta() as the pure roi_overlay input. Fail-open to None on a read
        # outage; a missing tenant under enforcement raises (OMN-16092).
        dod_overlay = (
            resolve_dod_overlay(
                self._dod_outcome_reader,
                task_type=intent.payload.task_type,
                tenant_id=tenant_id,
                eval_line_reader=self._eval_line_reader,
            )
            if self._dod_outcome_reader is not None
            else None
        )
        if dod_overlay is not None:
            logger.info(
                "RoutingIntentDecider DoD routing read: correlation_id=%s "
                "task_type=%s tenant=%s %s",
                intent.payload.correlation_id,
                intent.payload.task_type,
                dod_overlay.tenant_id,
                dod_overlay.describe(),
            )
        capability_map = (
            ModelCapabilityMapRead(
                cells=read_capability_cells(
                    self._capability_cell_reader,
                    task_class=intent.payload.task_type,
                    tenant_id=dod_overlay.tenant_id,
                ),
                eval_line_verdict=dod_overlay.eval_line_verdict,
            )
            if dod_overlay is not None and self._capability_cell_reader is not None
            else None
        )
        quota_snapshot = read_provider_quota_snapshot(
            self._quota_reader, tenant_id=tenant_id
        )
        if not quota_snapshot.readable:
            logger.warning(
                "RoutingIntentDecider quota state unknown, metered providers "
                "withheld: correlation_id=%s reason=%s",
                intent.payload.correlation_id,
                quota_snapshot.unreadable_reason,
            )
        elif quota_snapshot.blocks:
            logger.info(
                "RoutingIntentDecider quota blocks: correlation_id=%s %s",
                intent.payload.correlation_id,
                ", ".join(
                    f"{b.provider_id}/{b.model_scope}/{b.credential_ref}"
                    f"->{b.blocked_until.isoformat() if b.blocked_until else 'indefinite'}"
                    for b in quota_snapshot.blocks
                ),
            )
        # OMN-28167: the least busy pick (OMN-26534) needs the servers' queues, and the deployed decision did not read
        # them, so a request could queue behind bulk work while another server of its rung was idle. A customer's own
        # provider, or a named backend with no peer (OMN-18925), leaves nothing to pick, so nothing is read for either.
        pinned = intent.payload.backend_id
        load_state = (
            read_spread_load_snapshot(tenant_id=tenant_id)
            if tenant_overlay is None and (not pinned or named_rung_has_peer(pinned))
            else None
        )
        if load_state is not None:
            logger.info(
                "RoutingIntentDecider load read: correlation_id=%s %s",
                intent.payload.correlation_id,
                load_state.describe(),
            )
        decision = routing_delta(
            intent.payload,
            min_tier_name=intent.min_tier_name,
            roi_overlay=dod_overlay.roi_overlay if dod_overlay is not None else None,
            excluded_backend_refs=excluded_backend_refs,
            tenant_overlay=tenant_overlay,
            # OMN-17082. On a multi-tenant runtime this consumer serves the
            # CLOUD surface, named explicitly rather than left to the
            # (identical, deliberately strict) default. OMN-20203: a runtime
            # whose own lane tenant is the request's tenant is that customer's
            # own deployment (the laptop profile), so the customer-local
            # terminus applies to that one tenant and to no other. A lane
            # tenant set wrong reaches only requests attributed to it, never
            # every customer's terminus, and the house-credential check holds
            # on both surfaces.
            surface=routing_surface_for_runtime(
                tenant_id=tenant_id,
                runtime_tenant_id=get_settings().onex_tenant_id,
            ),
            quota_state=quota_snapshot,
            capability_map=capability_map,
            load_state=load_state,
        )
        logger.info(
            "RoutingIntentDecider resolved: model=%s endpoint=%s tier=%s correlation_id=%s",
            decision.selected_model,
            decision.endpoint_url,
            decision.tier_name,
            decision.correlation_id,
        )
        return decision


__all__ = ["RoutingIntentDecider"]
