# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fixtures: overlay, lab key and tokens, an ASGI harness for the command door."""

from __future__ import annotations

import json
import time
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from omnimarket.nodes.node_gateway_command_door_effect.asgi import (
    CommandDoorApp,
    create_app,
)
from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
    ModelCommandDoorOverlay,
)

PREFIX = "/v1/gateway/commands"
T1 = "11111111-1111-4111-8111-111111111111"
T2 = "22222222-2222-4222-8222-222222222222"
ISSUER = "https://keycloak.example.invalid/realms/lab"
KID = "lab-test-key"
PRIVATE = ec.generate_private_key(ec.SECP256R1())


def overlay_document(**limits: object) -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(PRIVATE.public_key()))
    base_limits: dict[str, object] = {
        "max_body_bytes": 65536,
        "max_wait_s": 2,
        "lease_s": 30,
        "result_ttl_s": 600,
        "max_pending_per_runtime": 4,
        "max_stored_commands": 64,
        "allowed_kinds": ["delegation-request"],
    }
    base_limits.update(limits)
    return {
        "claims": {
            "verifier": "lab-jwks",
            "issuer": ISSUER,
            "audience": "gateway-attach",
            "algorithms": ["ES256"],
            "max_lifetime_seconds": 900,
            "jwks_keys": [{**jwk, "kid": KID}],
        },
        "tenants": [
            {"tenant_id": T1, "tenant_slug": "a", "status": "active"},
            {"tenant_id": T2, "tenant_slug": "b", "status": "active"},
        ],
        "limits": base_limits,
    }


def make_app(**limits: object) -> CommandDoorApp:
    overlay = ModelCommandDoorOverlay.model_validate(overlay_document(**limits))
    app = create_app(overlay=overlay)
    assert isinstance(app, CommandDoorApp)
    return app


def mint(tenant_id: str = T1, slug: str = "a", exp_in: int = 600) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": "gateway-attach",
            "sub": "client-1",
            "iat": now,
            "exp": now + exp_in,
            "tenant_id": tenant_id,
            "tenant_slug": slug,
        },
        PRIVATE,
        algorithm="ES256",
        headers={"kid": KID},
    )


@dataclass
class Result:
    status: int
    body: dict[str, Any] | None


async def call(
    app: CommandDoorApp,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    query: str = "",
) -> Result:
    raw = json.dumps(body).encode() if body is not None else b""
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    headers: list[tuple[bytes, bytes]] = [(b"host", b"door")]
    if token is not None:
        headers.append((b"authorization", b"Bearer " + token.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": PREFIX + path,
        "query_string": query.encode(),
        "headers": headers,
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return Result(start["status"], json.loads(payload) if payload else None)


def step(target: str = "rt-1", **extra: Any) -> dict[str, Any]:
    return {
        "target_runtime_id": target,
        "kind": "delegation-request",
        "payload": {"messages": [{"role": "user", "content": "hi"}], **extra},
    }
