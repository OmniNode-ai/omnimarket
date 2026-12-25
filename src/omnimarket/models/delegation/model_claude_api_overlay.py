# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Claude API backends carried by the delegation routing overlay (OMN-27099).

A Claude API backend is a hosted model the operator's own delegation calls with
the funded Anthropic keys, pinned by backend id (``onex delegate --backend-id
claude-api-fable``). Which models, which endpoint and which keys are deployment
facts, so the package declares only the shape; the values come from the routing
overlay document the settings store holds.

Each backend names its ordered key slots: the store key NAME of the key and,
when declared, the Anthropic workspace id it belongs to (slot 1 first). A key
belongs to one workspace and the Messages API serves it with no workspace header,
so a slot whose workspace is not recorded declares none and its calls carry no
``anthropic-workspace-id`` header. A name is never a value; a
string shaped like a key is refused. Every backend is ``explicit_pin_only``,
``surface: internal`` and ``tenant_scope: house``, so neither the tier ladder
nor the capability fallback selects one and a customer route can never reach a
house key through it.
"""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field, model_validator

# The declared provider reference shape (``llm.<provider>.<name>``). The secret store node, and
# nothing else, answers a reference of this shape, so a slot can never be filled from the process
# environment or a local file: a store miss is a refusal.
_KEY_NAME = r"^llm\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]+$"


class ModelClaudeApiKeySlot(BaseModel):
    """One ordered key slot: the store key name and, when declared, its workspace id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key_ref: str = Field(..., pattern=_KEY_NAME)
    workspace_id: str | None = Field(default=None, min_length=1)


class ModelClaudeApiBackend(BaseModel):
    """One Claude API backend and its ordered key slots."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str = Field(..., min_length=1)
    model_name: str = Field(..., min_length=1)
    endpoint_url: str = Field(..., pattern=r"^https://\S+$")
    tier: str = Field(..., min_length=1)
    timeout_ms: int = Field(..., ge=1)
    max_tokens: int = Field(..., ge=1)
    capabilities: tuple[str, ...] = Field(..., min_length=1)
    keys: tuple[ModelClaudeApiKeySlot, ...] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _unique_key_names(self) -> ModelClaudeApiBackend:
        repeated = sorted(
            name
            for name, count in Counter(k.key_ref for k in self.keys).items()
            if count > 1
        )
        if repeated:
            msg = f"backend {self.backend_id!r} repeats key name(s) {repeated}"
            raise ValueError(msg)
        return self

    def row(self) -> dict[str, object]:
        """This backend as a routing-contract row."""
        return {
            "backend_id": self.backend_id,
            "provider": "anthropic",
            "kind": "endpoint",
            "endpoint_url": self.endpoint_url,
            "model_name": self.model_name,
            "tier": self.tier,
            "timeout_ms": self.timeout_ms,
            "max_tokens": self.max_tokens,
            "capabilities": list(self.capabilities),
            "explicit_pin_only": True,
            "surface": "internal",
            "tenant_scope": "house",
            "inference_protocol": "anthropic_messages",
            "secret_ref": None,
            "credential_refs": [k.key_ref for k in self.keys],
            "credential_workspace_ids": {
                k.key_ref: k.workspace_id
                for k in self.keys
                if k.workspace_id is not None
            },
        }


class ModelClaudeApiHardIssueRoute(BaseModel):
    """One stuck-class question kind routed to a declared Claude API backend."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_kind: str = Field(..., min_length=1)
    backend_id: str = Field(..., min_length=1)


class ModelClaudeApiOverlay(BaseModel):
    """The Claude API backends a deployment declares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backends: tuple[ModelClaudeApiBackend, ...] = Field(..., min_length=1)
    hard_issue_routes: tuple[ModelClaudeApiHardIssueRoute, ...] = ()

    @model_validator(mode="after")
    def _valid_hard_issue_routes(self) -> ModelClaudeApiOverlay:
        declared = {b.backend_id for b in self.backends}
        problems = [
            f"hard_issue route {r.task_kind!r} names undeclared backend {r.backend_id!r}"
            for r in self.hard_issue_routes
            if r.backend_id not in declared
        ]
        problems += [
            f"duplicate hard_issue route for task_kind {kind!r}"
            for kind, count in Counter(
                r.task_kind for r in self.hard_issue_routes
            ).items()
            if count > 1
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def route_for(self, task_kind: str) -> str | None:
        """The backend id a stuck-class task kind is routed to, if declared."""
        return next(
            (r.backend_id for r in self.hard_issue_routes if r.task_kind == task_kind),
            None,
        )

    def backend(self, backend_id: str) -> ModelClaudeApiBackend | None:
        """The declared backend with this id, if any."""
        return next((b for b in self.backends if b.backend_id == backend_id), None)

    @model_validator(mode="after")
    def _unique_backend_ids(self) -> ModelClaudeApiOverlay:
        repeated = sorted(
            name
            for name, count in Counter(b.backend_id for b in self.backends).items()
            if count > 1
        )
        if repeated:
            msg = f"duplicate claude_api backend_id(s) {repeated}"
            raise ValueError(msg)
        return self

    def backend_rows(self) -> list[dict[str, object]]:
        """Every backend as a routing-contract row, in declared order."""
        return [backend.row() for backend in self.backends]
