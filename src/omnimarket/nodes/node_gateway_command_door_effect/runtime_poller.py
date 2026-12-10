# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-side poller: connects OUT to the door, admits a pulled delegation step, hands it to the runtime's own
delegation call (the path ``onex delegate`` uses; see delegation_step.py) and posts the answer and receipt back. It
makes no model call itself and opens no listening socket.

Admission is the second tenant layer (the door is the first): an envelope whose tenant or target runtime is not this
runtime's own is refused and posted back as `refused`, and nothing reaches the inference node. The envelope carries no
inference endpoint or key; those are this runtime's own configuration, as is the user's model list.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import ValidationError

from omnimarket.nodes.node_gateway_command_door_effect.delegation_step import (
    DelegationStepFailedError,
    ModelDelegationStep,
    ModelNotInUserListError,
    ProtocolDelegationStepCall,
)

ALLOWED_KIND = "delegation-request"


class ProtocolDoorTransport(Protocol):
    def request(
        self, method: str, path: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any] | None]: ...


class HttpDoorTransport:
    """HTTPS (or plain HTTP in the lab) to the door with one bearer token; an outbound connection per call."""

    def __init__(self, base_url: str, token: str) -> None:
        self._base = base_url.rstrip("/")
        self._token = token

    def request(
        self, method: str, path: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any] | None]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self._base + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, (json.loads(raw) if raw else None)


@dataclass(frozen=True)
class PollOutcome:
    """What one poll did: nothing, one command answered, or one refused at admission."""

    state: str  # "idle" | "answered" | "refused" | "error"
    command_id: str | None = None
    reason: str | None = None


class RuntimePoller:
    def __init__(
        self,
        *,
        transport: ProtocolDoorTransport,
        delegation: ProtocolDelegationStepCall,
        runtime_id: str,
        tenant_id: str,
        wait_s: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._t = transport
        self._delegation = delegation
        self._runtime_id = runtime_id
        self._tenant_id = tenant_id
        self._wait = wait_s
        self._clock = clock

    def _admission_refusal(self, command: dict[str, Any]) -> str | None:
        if command.get("kind") != ALLOWED_KIND:
            return "kind-not-allowed"
        if command.get("tenant_id") != self._tenant_id:
            return "tenant-mismatch"
        if command.get("target_runtime_id") != self._runtime_id:
            return "runtime-mismatch"
        payload = command.get("payload")
        if not isinstance(payload, dict):
            return "payload-invalid"
        if payload.get("tenant_id", self._tenant_id) != self._tenant_id:
            return "tenant-mismatch"
        try:
            ModelDelegationStep.model_validate(payload)
        except ValidationError:
            return "payload-invalid"
        return None

    def _post(self, body: dict[str, Any]) -> None:
        status, _ = self._t.request("POST", "/result", body, 30.0)
        if status != 202:
            raise RuntimeError(f"door refused the result: {status}")

    def poll_once(self) -> PollOutcome:
        query = urllib.parse.urlencode(
            {"runtime_id": self._runtime_id, "wait": self._wait}
        )
        status, command = self._t.request(
            "GET", f"/pull?{query}", None, self._wait + 15.0
        )
        if status == 204 or command is None:
            return PollOutcome("idle")
        if status != 200:
            return PollOutcome("error", reason=f"pull-{status}")
        command_id = str(command["command_id"])
        refusal = self._admission_refusal(command)
        if refusal is not None:
            self._post(
                {
                    "command_id": command_id,
                    "runtime_id": self._runtime_id,
                    "status": "refused",
                    "error": refusal,
                }
            )
            return PollOutcome("refused", command_id, refusal)
        step = ModelDelegationStep.model_validate(command["payload"])
        started = self._clock()
        try:
            out = self._delegation.call(
                step,
                tenant_id=self._tenant_id,
                correlation_id=command.get("correlation_id"),
            )
        except ModelNotInUserListError as exc:
            self._post(
                {
                    "command_id": command_id,
                    "runtime_id": self._runtime_id,
                    "status": "refused",
                    "error": exc.code,
                    "receipt": {
                        "requested_model": exc.requested_model,
                        "user_models": list(exc.user_models),
                        "correlation_id": command.get("correlation_id"),
                        "tenant_id": self._tenant_id,
                        "target_runtime_id": self._runtime_id,
                        "gateway_direction": "cloud-to-local",
                    },
                }
            )
            return PollOutcome("refused", command_id, exc.code)
        except Exception as exc:
            detail = exc.reason if isinstance(exc, DelegationStepFailedError) else ""
            self._post(
                {
                    "command_id": command_id,
                    "runtime_id": self._runtime_id,
                    "status": "error",
                    "error": f"delegation-failed: {detail or type(exc).__name__}",
                }
            )
            return PollOutcome("error", command_id, "delegation-failed")
        receipt = {
            "answering_backend": "customer_local",
            "answering_model": out.model,
            "backend_id": out.backend_id,
            "finish_reason": out.finish_reason,
            "prompt_tokens": out.prompt_tokens,
            "completion_tokens": out.completion_tokens,
            "latency_s": round(self._clock() - started, 3),
            "cost": out.cost_usd,
            "correlation_id": command.get("correlation_id"),
            "tenant_id": self._tenant_id,
            "origin_subject": command.get("origin_subject"),
            "target_runtime_id": self._runtime_id,
            "delivery_count": command.get("delivery_count"),
            "gateway_direction": "cloud-to-local",
        }
        self._post(
            {
                "command_id": command_id,
                "runtime_id": self._runtime_id,
                "status": "ok",
                "answer": out.answer,
                "receipt": receipt,
            }
        )
        return PollOutcome("answered", command_id)


def main(
    argv: list[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    """Run the poller on a user's runtime: ``python -m omnimarket.nodes.node_gateway_command_door_effect.runtime_poller``.

    Every value is the runtime's own configuration and is read from the environment: the door's base URL, the file the
    bearer token is read from (never an argument, which ``ps`` shows), the runtime id and the tenant. The model call is
    ``HandlerDelegationStepCall``, so the runtime's own model list and routing answer each step. ``--once`` polls until
    one command has been handled (or the wait lapses once with none) and exits; without it the poller runs until stopped.
    """
    import argparse
    from pathlib import Path

    from omnimarket.nodes.node_gateway_command_door_effect.delegation_step import (
        HandlerDelegationStepCall,
    )

    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="runtime_poller")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    missing = [
        k
        for k in (
            "GATEWAY_DOOR_URL",
            "GATEWAY_DOOR_TOKEN_FILE",
            "GATEWAY_RUNTIME_ID",
            "GATEWAY_TENANT_ID",
        )
        if not env.get(k)
    ]
    if missing:
        sys.stderr.write(f"runtime_poller: missing environment: {', '.join(missing)}\n")
        return 2
    token = Path(env["GATEWAY_DOOR_TOKEN_FILE"]).read_text(encoding="utf-8").strip()
    poller = RuntimePoller(
        transport=HttpDoorTransport(env["GATEWAY_DOOR_URL"], token),
        delegation=HandlerDelegationStepCall(),
        runtime_id=env["GATEWAY_RUNTIME_ID"],
        tenant_id=env["GATEWAY_TENANT_ID"],
        wait_s=float(env.get("GATEWAY_POLL_WAIT_S", "20")),
    )
    while True:
        outcome = poller.poll_once()
        sys.stdout.write(
            json.dumps(
                {
                    "state": outcome.state,
                    "command_id": outcome.command_id,
                    "reason": outcome.reason,
                }
            )
            + "\n"
        )
        sys.stdout.flush()
        if args.once and outcome.state != "idle":
            return 0 if outcome.state == "answered" else 1
        if args.once:
            return 3
        if outcome.state == "error":
            time.sleep(2.0)


if __name__ == "__main__":
    raise SystemExit(main())
