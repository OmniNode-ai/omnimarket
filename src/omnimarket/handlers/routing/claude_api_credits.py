# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which work is sent to a Claude backend first, by the ``claude_api_credits`` setting (OMN-27099)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from omnibase_core.models.delegation.wire import EnumDelegationTrafficClass

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.handlers.routing.routing_tiers_path import load_claude_api_credits
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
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

# OMN-15482: the values that say an argument was not set. A temperature of 0.0 or an
# empty system prompt is a setting, so neither is one of them.
_UNSET = (None, ())


def claude_backend_first(
    dispatch: Mapping[str, Any],
    overlay: ModelDelegationRoutingOverlay,
    credits: CreditsReader = load_claude_api_credits,
) -> str | None:
    """The Claude backend this request is sent to before its ordinary route, or None.

    Only a request that names the house tenant, waits for its answer, is not a synthetic
    check of the ordinary route, and holds none of the setting's withheld words.
    """
    tenant_id = dispatch.get("tenant_id")
    if not isinstance(tenant_id, str) or not is_house_tenant(tenant_id):
        return None
    if not dispatch.get("wait") or any(
        value not in _UNSET for name, value in dispatch.items() if name not in _CARRIED
    ):
        return None
    if (
        getattr(dispatch.get("provenance"), "traffic_class", None)
        is EnumDelegationTrafficClass.SYNTHETIC
        or overlay.claude_api is None
    ):
        return None
    try:
        setting = credits()
    except NodeOverlayNotFoundError:
        return None
    except Exception as exc:  # the ordinary route does not depend on this setting
        logger.warning("%s could not be read: %s", OVERLAY_ID, type(exc).__name__)
        return None
    backend_id = setting.routes.get(str(dispatch.get("task_type")))
    if backend_id is None or overlay.claude_api.backend(backend_id) is None:
        return None
    return None if setting.withheld(str(dispatch.get("prompt", ""))) else backend_id


__all__ = ["CreditsReader", "claude_backend_first", "load_claude_api_credits"]
