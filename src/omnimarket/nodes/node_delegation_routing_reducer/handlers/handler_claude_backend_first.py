# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which work is sent to a Claude backend first, by the ``claude_api_credits`` setting (OMN-27099)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.delegation.wire import EnumDelegationTrafficClass

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.handlers.routing.routing_tiers_path import (
    load_claude_api_credits,
    load_delegation_routing_overlay,
)
from omnimarket.handlers.routing.spread_load_snapshot import read_spread_load_snapshot
from omnimarket.models.delegation.model_claude_backend_first_request import (
    ModelClaudeBackendFirstRequest,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.models.model_house_tenant import is_house_tenant
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    OVERLAY_ID,
    ModelClaudeApiCreditsOverlay,
)

logger = logging.getLogger(__name__)

CreditsReader = Callable[[], ModelClaudeApiCreditsOverlay]

# The dispatch arguments a Claude backend call either uses or does not need. A request that
# sets any other one (a system prompt, a reply shape, named tests, a model) keeps its
# ordinary route, which honours it.
_CARRIED = frozenset(
    {
        "prompt",
        "task_type",
        "correlation_id",
        "wait",
        "execution_timeout_seconds",
        "terminal_delivery_margin_seconds",
        "tenant_id",
        "attribution",
        "provenance",
        "source_file_path",
        "source_session_id",
        "quality_contract_mode",
        "trace_id",
        "queue_wait_ms",
    }
)


def no_local_place_free(snapshot: ModelEndpointLoadSnapshot | None) -> bool:
    """True only when a readable load exists and no readable load may have a free place.

    A server whose place count is unknown may have one until a request waits on it.
    """
    if snapshot is None:
        return False
    readable = [load for load in snapshot.loads if load.readable]
    if not readable:
        return False
    for load in readable:
        if load.house_places is not None:
            if not load.full:
                return False
        elif not load.waiting:
            return False
    return True


def claude_backend_first(
    dispatch: Mapping[str, Any],
    overlay: ModelDelegationRoutingOverlay,
    credits: CreditsReader = load_claude_api_credits,
    *,
    load: Callable[[], ModelEndpointLoadSnapshot | None] = read_spread_load_snapshot,
) -> str | None:
    """The Claude backend this request is sent to before its ordinary route, or None.

    Only a request that names the house tenant, waits for its answer, is not a synthetic
    check of the ordinary route, and holds none of the setting's withheld words.
    """
    tenant_id = dispatch.get("tenant_id")
    if not isinstance(tenant_id, str) or not is_house_tenant(tenant_id):
        return None
    if not dispatch.get("wait") or any(
        value for name, value in dispatch.items() if name not in _CARRIED
    ):
        return None
    traffic = getattr(dispatch.get("provenance"), "traffic_class", None)
    if traffic is EnumDelegationTrafficClass.SYNTHETIC or overlay.claude_api is None:
        return None
    try:
        setting = credits()
    except NodeOverlayNotFoundError:
        return None
    except Exception as exc:  # the ordinary route does not depend on this setting
        logger.warning("%s could not be read: %s", OVERLAY_ID, type(exc).__name__)
        return None
    backend_id = setting.routes.get(str(dispatch.get("task_type")))
    if backend_id is None:
        backend_id = setting.routes_when_local_full.get(str(dispatch.get("task_type")))
        if backend_id is None:
            return None
        try:
            snapshot = load()
        except Exception as exc:
            logger.warning("load snapshot could not be read: %s", type(exc).__name__)
            return None
        if not no_local_place_free(snapshot):
            return None
    if overlay.claude_api.backend(backend_id) is None:
        return None
    return None if setting.withheld(str(dispatch.get("prompt", ""))) else backend_id


class HandlerClaudeBackendFirst:
    """The handler_routing entry of this module's one decision (OMN-27099).

    The harness pin port of node_delegate_skill_orchestrator calls the module's
    functions directly. This class is the same decision for a caller that
    dispatches: it answers the Claude backend the request is sent to before its
    ordinary route, or None when the ordinary route runs. The contract's
    ``claude_backend_first`` operation names it with its own typed event_model,
    ModelClaudeBackendFirstRequest, so the runtime never offers it a
    ModelRoutingIntent.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        # Required, so the runtime injects its own container; an optional parameter would be left out.
        super().__init__()
        self._container = container

    def handle(self, request: ModelClaudeBackendFirstRequest) -> str | None:
        return claude_backend_first(
            request.dispatch,
            load_delegation_routing_overlay(),
            load_claude_api_credits,
            load=read_spread_load_snapshot,
        )


__all__ = [
    "CreditsReader",
    "HandlerClaudeBackendFirst",
    "claude_backend_first",
    "no_local_place_free",
]
