# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The optional ``smoke_request`` cell of a node contract (OMN-22478).

A node that no schedule drives can declare the one request an exerciser unit sends to show it running: the command
topic, the tenant role it sends as, the shape of the payload, and the service principal as a reference into the
settings store. The cell never carries a secret value; a ``service_principal_ref`` that is not a ``settings:``
reference is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

SETTINGS_REF_PREFIX = "settings:"


class SmokeRequestError(ValueError):
    """A ``smoke_request`` cell that is not what its model reads."""

    def __init__(self, fields: tuple[str, ...], detail: str) -> None:
        self.fields = fields
        super().__init__(f"smoke_request: {detail}")


class ModelSmokeRequest(BaseModel):
    """One request an exerciser unit may send, with its principal by reference."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(pattern=r"^onex\.(cmd|evt)\.[a-z0-9_-]+\.[a-z0-9-]+\.v[0-9]+$")
    tenant_role: str = Field(min_length=1)
    payload_shape: dict[str, str] = Field(min_length=1)
    service_principal_ref: str

    @field_validator("service_principal_ref")
    @classmethod
    def _a_reference_not_a_value(cls, value: str) -> str:
        path = value.removeprefix(SETTINGS_REF_PREFIX).strip()
        if not value.startswith(SETTINGS_REF_PREFIX) or not path:
            raise ValueError(
                f"service_principal_ref is a reference into the settings store "
                f"('{SETTINGS_REF_PREFIX}<path>'), never a value"
            )
        return value


def parse_contract_smoke_request(
    contract: Mapping[str, Any],
) -> ModelSmokeRequest | None:
    """None when the contract declares no cell; raise SmokeRequestError naming the field otherwise."""
    if "smoke_request" not in contract:
        return None
    cell = contract["smoke_request"]
    if not isinstance(cell, Mapping):
        raise SmokeRequestError(("smoke_request",), "not a mapping")
    try:
        return ModelSmokeRequest.model_validate(dict(cell))
    except ValidationError as exc:
        fields = tuple(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise SmokeRequestError(fields, detail) from exc


__all__ = [
    "SETTINGS_REF_PREFIX",
    "ModelSmokeRequest",
    "SmokeRequestError",
    "parse_contract_smoke_request",
]
