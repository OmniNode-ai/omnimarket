# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract checks the market node runtime audit applies to a node's entry (OMN-26781).

Moved out of scripts/audit/market_node_runtime_dogfood.py, whose code lines only shrink,
so the audit can account for a node the runtime serves through its http_mount.
"""

from __future__ import annotations

import importlib
from typing import Any, get_type_hints

from pydantic import BaseModel


def topic_values(raw_topics: object) -> list[str]:
    if isinstance(raw_topics, list):
        values: list[str] = []
        for item in raw_topics:
            if isinstance(item, str):
                values.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                values.append(item["name"])
        return values
    return []


def local_invocation_check(contract: dict[str, Any]) -> tuple[bool, str]:
    """Validate the typed local invocation declared outside bus dispatch."""
    metadata = contract.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("transport_type") != "local":
        return False, ""
    try:
        trigger = contract["runtime_dispatch"]["external_trigger"]
        if not isinstance(trigger, str) or not trigger.strip():
            raise ValueError("local invocation lacks an external trigger")
        event_bus = contract["event_bus"]
        if event_bus != {"subscribe_topics": [], "publish_topics": []}:
            raise ValueError("local invocation must declare empty bus topics")
        if contract["descriptor"]["runtime_profiles"] != []:
            raise ValueError("local invocation cannot claim a deployed runtime profile")
        handler = contract["handler"]
        handler_type = getattr(
            importlib.import_module(handler["module"]), handler["class"]
        )
        models = []
        for key in ("input_model", "output_model"):
            module, _, name = handler[key].rpartition(".")
            model = getattr(importlib.import_module(module), name)
            if not isinstance(model, type) or not issubclass(model, BaseModel):
                raise ValueError(f"local {key} is not a typed model")
            models.append(model)
        method = handler_type.handle
        hints = get_type_hints(method)
        if (
            hints.get("request") is not models[0]
            or hints.get("return") is not models[1]
        ):
            raise ValueError(
                "local handler does not implement its declared request/result"
            )
    except Exception as exc:
        return True, str(exc)
    return True, ""


def http_mount_check(contract: dict[str, Any]) -> tuple[bool, str]:
    """Validate a node the runtime serves through its declared http_mount.

    A node that declares an http_mount, a handler_routing and no subscribed bus
    topic has no command topic to resolve: the mount is its entry. The claim holds
    only when the mount's factory resolves.
    """
    mount = contract.get("http_mount")
    if not isinstance(mount, dict) or "handler_routing" not in contract:
        return False, ""
    event_bus = contract.get("event_bus") or {}
    if isinstance(event_bus, dict) and topic_values(event_bus.get("subscribe_topics")):
        return False, ""
    try:
        module_name, _, attr = str(mount.get("factory") or "").partition(":")
        if not module_name or not attr:
            raise ValueError("http_mount factory is not module:callable")
        factory = getattr(importlib.import_module(module_name), attr)
        if not callable(factory):
            raise ValueError("http_mount factory is not callable")
    except Exception as exc:
        return True, str(exc)
    return True, ""
