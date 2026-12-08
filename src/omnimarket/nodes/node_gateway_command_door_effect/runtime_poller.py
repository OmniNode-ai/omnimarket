# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-side poller: connects OUT to the door, admits a pulled delegation step, hands it to the local inference
node and posts the answer and receipt back. It opens no listening socket.

Admission is the second tenant layer (the door is the first): an envelope whose tenant or target runtime is not this
runtime's own is refused and posted back as `refused`, and nothing reaches the inference node. The envelope carries no
inference endpoint or key; those are this runtime's own configuration.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

ALLOWED_KIND = "delegation-request"


class ProtocolLocalInference(Protocol):
    """This runtime's own inference node: one chat completion in, an answer and its facts out."""

    def complete(
        self, messages: list[dict[str, Any]], max_tokens: int
    ) -> dict[str, Any]: ...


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
        inference: ProtocolLocalInference,
        runtime_id: str,
        tenant_id: str,
        wait_s: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._t = transport
        self._inference = inference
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
        if not isinstance(payload.get("messages"), list) or not payload["messages"]:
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
        payload = command["payload"]
        started = self._clock()
        try:
            out = self._inference.complete(
                list(payload["messages"]), int(payload.get("max_tokens", 512))
            )
        except Exception as exc:
            self._post(
                {
                    "command_id": command_id,
                    "runtime_id": self._runtime_id,
                    "status": "error",
                    "error": f"inference-failed: {type(exc).__name__}",
                }
            )
            return PollOutcome("error", command_id, "inference-failed")
        receipt = {
            "answering_backend": "customer_local",
            "answering_model": out["model"],
            "finish_reason": out.get("finish_reason"),
            "prompt_tokens": out.get("prompt_tokens"),
            "completion_tokens": out.get("completion_tokens"),
            "latency_s": round(self._clock() - started, 3),
            "cost": 0,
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
                "answer": out["answer"],
                "receipt": receipt,
            }
        )
        return PollOutcome("answered", command_id)
