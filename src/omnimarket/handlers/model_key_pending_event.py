# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a pending Credentials-page record is a whole event (moved out of handler_model_keys)."""

from __future__ import annotations

from pydantic import ValidationError

from omnimarket.projection.credential_publisher import (
    ModelCredentialRegisteredEvent,
    ModelCredentialRevokedEvent,
)

REGISTERED = "registered"
REVOKED = "revoked"
_REGISTERED_IDS = ("tenant_id", "provider", "name", "api_key_ref")
_REVOKED_IDS = ("tenant_id", "api_key_ref")


def whole_event(record: object) -> bool:
    """True for a ``{"kind", "payload"}`` record whose payload is a whole event.

    Every record is checked before any is applied, so a damaged line refuses the
    file instead of being folded as a no-op (the folds return quietly on a
    missing id) and then dropped with the rest.
    """
    if not isinstance(record, dict) or set(record) != {"kind", "payload"}:
        return False
    model: type[ModelCredentialRegisteredEvent | ModelCredentialRevokedEvent]
    required: tuple[str, ...]
    if record["kind"] == REGISTERED:
        model, required = ModelCredentialRegisteredEvent, _REGISTERED_IDS
    elif record["kind"] == REVOKED:
        model, required = ModelCredentialRevokedEvent, _REVOKED_IDS
    else:
        return False
    try:
        event = model.model_validate(record["payload"])
    except ValidationError:
        return False
    return all(str(getattr(event, field)).strip() for field in required)


__all__ = ["REGISTERED", "REVOKED", "whole_event"]
