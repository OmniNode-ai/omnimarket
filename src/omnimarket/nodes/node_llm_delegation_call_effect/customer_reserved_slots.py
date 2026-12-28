# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep factory work off the slots of a shared model server that are reserved for customers (OMN-28167).

A llama.cpp server honours ``id_slot`` in a chat completions body, so naming a slot outside the reserve keeps the reserved
ones free with no race. The reserve is slots ``0 .. customer_reserved_slots - 1``. It is applied to a request of the house
tenant or of no tenant, to a self-hosted endpoint whose server states its slot count. Anything that cannot be read leaves
the body as it was.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.network_bindings import network_host
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.routing.responder_json_read import read_responder_json
from omnimarket.models.model_house_tenant import is_house_tenant
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    NODE_NAME,
    load_own_machine_settings,
)

logger = logging.getLogger(__name__)

_PACKAGE = "omnimarket.nodes.node_llm_delegation_call_effect"

_setting_cache: dict[str, tuple[float, int]] = {}
_slot_count_cache: dict[str, tuple[float, int | None]] = {}


def _limit(name: str) -> float:
    """A read limit or cache life, in seconds, that the node's contract declares."""
    return float(packaged_contract_value(_PACKAGE, "customer_slot_reserve", name))


class CustomerReserveRefusedError(ValueError):
    """The stored reserve would leave factory work with no slot on this server."""


def reset_caches() -> None:
    """Forget the cached reserve and slot counts."""
    _setting_cache.clear()
    _slot_count_cache.clear()


def is_self_hosted_endpoint(endpoint_url: str) -> bool:
    """Whether ``endpoint_url`` is a lab or local model server (OMN-20299)."""
    host = (urlsplit(endpoint_url).hostname or "").lower()
    if host == network_host("loopback.name"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback


def check_reserve(reserved: int, slot_count: int, endpoint_url: str) -> int:
    """``reserved`` for a server of ``slot_count`` slots; refused when no slot would be left."""
    if reserved >= slot_count:
        raise CustomerReserveRefusedError(
            f"customer_reserved_slots={reserved} leaves no slot of {slot_count} for "
            f"factory work on {urlsplit(endpoint_url).netloc}"
        )
    return reserved


def _reserved_slots() -> int:
    """The stored reserve; a reserve that cannot be read keeps the contract's number of places, never none."""
    cached = _setting_cache.get("reserved")
    now = time.monotonic()
    if cached is not None and now - cached[0] < _limit("setting_cache_seconds"):
        return cached[1]
    contract = Path(str(resources.files(_PACKAGE).joinpath("contract.yaml")))
    try:
        # Imported here: the module pulls in the overlay readers, which this module's importers need not load.
        from omnimarket.handlers.overlay_store import declared_source

        # A ``onex delegate`` that runs in its caller's process declares no store: it reads the lane's, as it reads its
        # other settings (OMN-23631). Without that it reserved nothing and took the customer's slot.
        store, from_lane = declared_source.resolve_declared_or_lane_store(NODE_NAME)
        value = load_own_machine_settings(contract, store=store).customer_reserved_slots
        if from_lane and value == 0:
            logger.warning(
                "customer slot reserve: the lane's settings store names no reserved slot, so none is kept"
            )
    except NodeOverlayError as exc:
        value = int(_limit("reserved_slots_when_unread"))
        logger.warning(
            "customer slot reserve could not be read, reserved=%d: %s", value, exc
        )
    _setting_cache["reserved"] = (now, value)
    return value


def _server_url(endpoint_url: str, path: str) -> str:
    parts = urlsplit(endpoint_url)
    return f"{parts.scheme}://{parts.netloc}{path}"


def _slot_count(endpoint_url: str) -> int | None:
    """The slot count the server's ``/props`` states, cached; ``None`` when it states none."""
    url = _server_url(endpoint_url, "/props")
    now = time.monotonic()
    cached = _slot_count_cache.get(url)
    if cached is not None:
        life = "no_slot_count" if cached[1] is None else "slot_count"
        if now - cached[0] < _limit(f"{life}_cache_seconds"):
            return cached[1]
    body = read_responder_json(url, _limit("slot_read_timeout_seconds"))
    stated = body.get("total_slots") if isinstance(body, dict) else None
    count = stated if isinstance(stated, int) and stated > 0 else None
    _slot_count_cache[url] = (now, count)
    return count


def _idle_slots(endpoint_url: str) -> set[int] | None:
    """The ids ``/slots`` reports as not processing now; ``None`` when the read fails."""
    body = read_responder_json(
        _server_url(endpoint_url, "/slots"), _limit("slot_read_timeout_seconds")
    )
    if not isinstance(body, list):
        return None
    return {
        slot["id"]
        for slot in body
        if isinstance(slot, dict)
        and isinstance(slot.get("id"), int)
        and slot.get("is_processing") is False
    }


def house_places(endpoint_url: str) -> int | None:
    """The slots of this server a house request can use: its slot count less the reserve.

    ``None`` when no reserve takes a slot off: the server is not self-hosted, nothing is reserved, it states no slot
    count, or the reserve cannot be applied to it (the request body is then left as it was too).
    """
    if not is_self_hosted_endpoint(endpoint_url):
        return None
    try:
        reserved = _reserved_slots()
        if reserved == 0:
            return None
        slot_count = _slot_count(endpoint_url)
        if slot_count is None:
            return None
        check_reserve(reserved, slot_count, endpoint_url)
    except (NodeOverlayError, CustomerReserveRefusedError) as exc:
        logger.warning("customer slot reserve not counted in the load read: %s", exc)
        return None
    return slot_count - reserved


def with_reserved_slot(
    payload: dict[str, Any],
    *,
    endpoint_url: str,
    tenant_id: str | None,
    correlation_id: str,
) -> dict[str, Any]:
    """``payload`` naming a slot outside the customer reserve, or ``payload`` unchanged."""
    if tenant_id and not is_house_tenant(tenant_id):
        return payload
    if not is_self_hosted_endpoint(endpoint_url):
        return payload
    try:
        reserved = _reserved_slots()
        if reserved == 0:
            return payload
        slot_count = _slot_count(endpoint_url)
        if slot_count is None:
            return payload
        check_reserve(reserved, slot_count, endpoint_url)
    except (NodeOverlayError, CustomerReserveRefusedError) as exc:
        logger.error(
            "customer slot reserve not applied, body unchanged: %s correlation_id=%s",
            exc,
            correlation_id,
        )
        return payload
    idle = _idle_slots(endpoint_url)
    if idle is None:
        logger.warning(
            "customer slot reserve not applied, body unchanged: slot read failed correlation_id=%s",
            correlation_id,
        )
        return payload
    slot = min((i for i in idle if reserved <= i < slot_count), default=reserved)
    logger.info(
        "customer slot reserve: correlation_id=%s id_slot=%d reserved=%d slots=%d",
        correlation_id,
        slot,
        reserved,
        slot_count,
    )
    return {**payload, "id_slot": slot}


__all__ = [
    "CustomerReserveRefusedError",
    "check_reserve",
    "house_places",
    "is_self_hosted_endpoint",
    "reset_caches",
    "with_reserved_slot",
]
