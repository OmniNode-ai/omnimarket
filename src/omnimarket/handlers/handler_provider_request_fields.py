# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Leaves out of a chat request what the provider does not take (OMN-26688 AC8).

The cloud and the user's own computer call it as the last step before sending, so both
follow the same rules. The rules are data: ``request_field_rules`` in
the overlay ``byok_provider_models.v1.yaml``, each with the page it rests on.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from omnimarket.handlers.routing.byok_provider_backends import (
    model_overlay_section,
    resolve_byok_backend_by_endpoint,
)
from omnimarket.handlers.routing.customer_key_terminus import is_non_public_host
from omnimarket.models.delegation.model_provider_request_fields import (
    ModelProviderRequestFieldsRequest,
    ModelProviderRequestFieldsResult,
    ModelRequestFieldRules,
)

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _rules() -> ModelRequestFieldRules:
    return ModelRequestFieldRules.model_validate(
        model_overlay_section("request_field_rules")
    )


def _is_one_of(model_id: str, patterns: Iterable[str]) -> bool:
    return any(re.fullmatch(pattern, model_id.lower()) for pattern in patterns)


def _is_own_server(endpoint_url: str, own_names: tuple[str, ...]) -> bool:
    """A server on this computer or its network, as the address itself says.

    An address of a private overlay network is neither private nor global, so it is
    asked for by what it is not.
    """
    host = (urlparse(endpoint_url).hostname or "").lower()
    if not host:
        return False
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return is_non_public_host(host) or host.endswith(own_names)


def _without_prefix(messages: Any, prefix: str) -> Any:
    """``messages`` whose last one, the task, no longer begins with ``prefix``."""
    if not isinstance(messages, list) or not messages:
        return messages
    task = messages[-1]
    text = task.get("content") if isinstance(task, Mapping) else None
    if not isinstance(text, str) or not text.startswith(prefix):
        return messages
    return [*messages[:-1], {**task, "content": text.removeprefix(prefix)}]


class HandlerProviderRequestFields:
    """Gives back a request body with only the fields that may be sent."""

    def handle(
        self, request: ModelProviderRequestFieldsRequest
    ) -> ModelProviderRequestFieldsResult:
        """Every field that no rule names stays as it is."""
        rules = _rules()
        row = resolve_byok_backend_by_endpoint(request.endpoint_url)
        provider = request.provider if row is None else row.provider
        fields = dict(request.fields)

        for rule in rules.leave_out:
            if provider in rule.providers and _is_one_of(request.model_id, rule.models):
                fields = {k: v for k, v in fields.items() if k not in rule.fields}
        if "temperature" in request.fields and "temperature" not in fields:
            logger.info(
                "temperature is left out for %s: this model does not take one",
                request.model_id,
            )

        thinking = fields.get("thinking")
        if (
            isinstance(thinking, Mapping)
            and thinking.get("type") == "disabled"
            and any(
                _is_one_of(request.model_id, rule.models)
                for rule in rules.cannot_stop_thinking
            )
        ):
            del fields["thinking"]

        for only in rules.only_to:
            if provider in only.providers or (
                only.own_computer_or_network
                and _is_own_server(request.endpoint_url, only.own_names)
            ):
                continue
            switch = fields.get("chat_template_kwargs")
            fields = {k: v for k, v in fields.items() if k not in only.fields}
            # The words we put before the task go with the switch they came with.
            if (
                only.task_prefix
                and "messages" in fields
                and isinstance(switch, Mapping)
                and switch.get("enable_thinking") is False
            ):
                fields["messages"] = _without_prefix(
                    fields["messages"], only.task_prefix
                )
        return ModelProviderRequestFieldsResult(fields=fields)
