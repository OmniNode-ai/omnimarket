# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Probe-ladder legs the delegation readiness scenario nodes share (OMN-23173).

A *leg* is one synthetic delegation run through ``HandlerDelegateSkill`` with a rungs-mode probe ladder: each rung is a
loopback stub with a scripted behaviour (answers, answers a status, is stopped, is killed mid-call, is slow). The leg
returns the typed facts a scenario asserts on: the run status, cause and reason, the run's duration, and for every
attempt the backend, the failure class and whether it was accepted.

Two backends, one seam (``ProtocolLegTransport``):

* the in-memory default, ``ScriptedLegTransport``: each rung answers its scripted typed reply, no socket is opened;
* the real backend, ``LoopbackStubServers``: one stub HTTP server per rung on a loopback port, called by the real
  delegation effect, so a stopped, killed or slow rung is classified by production's own code.

Nothing here reads a clock for a verdict, an environment variable or a file outside the work directory it is given.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Literal, Protocol
from uuid import uuid4

from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)
from omnibase_core.models.delegation.wire import ModelDelegationProvenance
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_probe_rung_credential import EnumProbeRungCredential
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.handlers.delegation_readiness_loopback import (
    STUB_TOKEN_HEADER,
    free_refusing_port,
    start_verified_server,
)
from omnimarket.handlers.execution_budget_overlay import EXECUTION_BUDGET_OVERLAY_ID
from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV
from omnimarket.handlers.overlay_store.declared_source import overlay_store_scope
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.routing.delegation_limits import (
    stored_delegate_skill_time_budget,
)
from omnimarket.handlers.tenant_mirror_requirement import require_tenant_mirrored
from omnimarket.inference.provider_response_error import failure_class_for_status
from omnimarket.models.delegation.model_execution_budget_overlay import (
    ModelExecutionBudgetOverlay,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_probe_ladder import (
    READINESS_PROBE_SOURCE_SURFACE,
)
from omnimarket.models.delegation.wire.model_probe_ladder_credentialed import (
    ModelProbeLadderCredentialed,
    ModelProbeRungCredentialed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
    forget_endpoint_health,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID

Behaviour = Literal["answer", "status", "stopped", "killed", "slow"]
CostClass = Literal["free", "paid"]


class ModelRungScript(BaseModel):
    """One rung of a leg: who it is and how the stub behind it behaves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    behaviour: Behaviour
    #: The status a ``status`` rung answers on every call (503, 429, ...).
    status_code: int | None = Field(default=None, ge=400, le=599)
    #: How long a ``slow`` rung waits before it would answer.
    delay_ms: int = Field(default=0, ge=0)
    #: The rung's own deadline as the ladder file declares it.
    timeout_ms: int = Field(default=30000, ge=1)
    cost_class: CostClass = "free"
    tier: str = Field(default="local", min_length=1)
    #: The rung's output-token cap; ``None`` leaves the probe rung's own default.
    max_tokens: int | None = Field(default=None, ge=1)
    #: What the in-memory backend books for an answered call on this rung (a paid rung's scripted, measured cost).
    scripted_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
    #: The state the rung declares for its provider credential; absent rungs are never attempted (OMN-23511).
    credential: EnumProbeRungCredential = EnumProbeRungCredential.NOT_REQUIRED


class ModelLegSpec(BaseModel):
    """One leg: a name, the prompt, the rungs in order, and the answer the healthy rung gives."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    task_type: str = Field(default="research", min_length=1)
    prompt: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    rungs: tuple[ModelRungScript, ...] = Field(min_length=1)
    #: The request's own timeout in seconds, as ``onex delegate --timeout`` sets it; ``None`` leaves the class ceiling.
    requested_timeout_seconds: int | None = Field(default=None, ge=1)
    #: ``True`` runs the leg under a declared settings store and an overlay root of its own: the store holds the overlay
    #: below when it is set and nothing when it is not. The host's own store and overlay roots are then not read, so the
    #: leg says the same on every host.
    isolate_overlay_root: bool = False
    budget_overlay: ModelExecutionBudgetOverlay | None = None


class ModelAttemptFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str
    failure_class: str | None
    accepted: bool
    #: Facts of the attempt record a scenario may assert on; all default so an existing reader is unaffected.
    tier: str | None = None
    cost_usd: float = 0.0
    usage_source: str | None = None
    #: The accept/climb/retry stamp the dispatch port appends (``transition=<kind>:<cause>[:<move_kind>]``).
    acceptance_detail: str = ""
    http_status: int | None = None
    size_band: str | None = None
    #: The host that served the attempt, from the attempt record's lineage; None when the record names none.
    host: str | None = None
    #: The model the attempt's record names as the one that answered; None when the record names none.
    model_id: str | None = None


class ModelLegOutcome(BaseModel):
    """What one leg observed, all of it typed fields of the terminal; nothing is judged here."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    leg: str
    status: str
    terminal_failure_cause: str | None
    terminal_failure_reason: str | None
    execution_duration_ms: int
    cost_savings_usd: float | None
    final_answer: str
    attempts: tuple[ModelAttemptFact, ...]
    #: The run's total spend as the terminal's metrics report it.
    cost_usd: float = 0.0
    #: The model the terminal names as the one that answered; None when it names none.
    model_name: str | None = None
    #: Budget evidence of the terminal: where the ceiling came from, the ceiling the run was held to, what was asked and, on a
    #: refusal before dispatch, the refusal's reason.
    budget_source: str | None = None
    budget_ceiling_seconds: int | None = None
    budget_requested_seconds: int | None = None
    budget_refusal_reason: str | None = None

    @property
    def walked(self) -> tuple[str, ...]:
        return tuple(attempt.backend_id for attempt in self.attempts)


class ProtocolLegTransport(Protocol):
    """Gives each rung of a leg an endpoint and, for the in-memory backend, the effect that answers it."""

    def endpoints(self, leg: ModelLegSpec) -> dict[str, str]:
        """backend id -> endpoint url on a loopback host."""
        ...

    def effect(
        self,
    ) -> Callable[[ModelLlmDelegationCallRequest], ModelLlmDelegationCallResult] | None:
        """The effect handler to inject, or ``None`` for the real delegation effect."""
        ...

    def virtual_elapsed_ms(self) -> int:
        """Milliseconds a rung is scripted to have taken without a clock running (0 for a real backend)."""
        ...

    def close(self) -> None: ...


def _class_for_scripted_status(status_code: int) -> EnumDelegationFailureClass:
    """The class the real delegation effect gives this status: the one shared classifier, else the outage fallback.

    A scripted rung used to carry its own status table (429 and the 5xx only), so a rung scripted as a 401 or 403 raised a
    KeyError where the real effect refuses on a rejected credential, and a scenario could not express a rejected key.
    """
    return (
        failure_class_for_status(status_code)
        or EnumDelegationFailureClass.MODEL_UNAVAILABLE
    )


_FAILURE_FOR_BEHAVIOUR: dict[str, EnumDelegationFailureClass] = {
    "stopped": EnumDelegationFailureClass.MODEL_UNAVAILABLE,
    "killed": EnumDelegationFailureClass.MODEL_UNAVAILABLE,
    "slow": EnumDelegationFailureClass.TIMEOUT,
}


class ScriptedLegTransport:
    """The in-memory default: every rung answers its scripted typed reply; the effect is a pure function."""

    def __init__(self, host: str = "localhost") -> None:
        self._host = host
        self._scripts: dict[str, ModelRungScript] = {}
        self._answers: dict[str, str] = {}
        self._virtual_elapsed_ms = 0
        self.calls: list[str] = []

    def endpoints(self, leg: ModelLegSpec) -> dict[str, str]:
        urls: dict[str, str] = {}
        for index, rung in enumerate(leg.rungs):
            url = f"http://{self._host}:{41000 + index}/{leg.name}/{rung.backend_id}"
            urls[rung.backend_id] = url
            self._scripts[url] = rung
            self._answers[url] = leg.answer
        return urls

    def effect(
        self,
    ) -> Callable[[ModelLlmDelegationCallRequest], ModelLlmDelegationCallResult]:
        def call(
            request: ModelLlmDelegationCallRequest,
        ) -> ModelLlmDelegationCallResult:
            self.calls.append(request.endpoint_ref)
            rung = self._scripts[request.endpoint_ref]
            answers_late = rung.behaviour == "slow" and rung.delay_ms < rung.timeout_ms
            if rung.behaviour == "answer" or answers_late:
                self._virtual_elapsed_ms += rung.delay_ms if answers_late else 0
                return _result(
                    request,
                    content=self._answers[request.endpoint_ref],
                    cost_usd=rung.scripted_cost_usd,
                    # A real endpoint names the model that served the answer; the scripted one names the rung's model.
                    served_model_id=rung.model_id,
                )
            failure = (
                _class_for_scripted_status(rung.status_code or 503)
                if rung.behaviour == "status"
                else _FAILURE_FOR_BEHAVIOUR[rung.behaviour]
            )
            return _result(request, failure=failure, status=rung.status_code)

        return call

    def virtual_elapsed_ms(self) -> int:
        return self._virtual_elapsed_ms

    def close(self) -> None:
        return None


def _result(
    request: ModelLlmDelegationCallRequest,
    *,
    content: str = "",
    failure: EnumDelegationFailureClass | None = None,
    status: int | None = None,
    cost_usd: Decimal = Decimal("0"),
    served_model_id: str | None = None,
) -> ModelLlmDelegationCallResult:
    failed = failure is not None
    return ModelLlmDelegationCallResult(
        request_id=request.request_id,
        success=not failed,
        content=content,
        tokens_in=0 if failed else 11,
        tokens_out=0 if failed else 22,
        latency_ms=1,
        actual_cost_usd=cost_usd,
        savings_usd=Decimal("0"),
        usage_source=EnumUsageSource.MEASURED
        if cost_usd > 0
        else EnumUsageSource.UNKNOWN,
        # A scripted paid answer is booked at a known price, as a real one is.
        cost_basis=EnumCostBasis.CLOUD_API_COST
        if cost_usd > 0
        else EnumCostBasis.UNKNOWN,
        http_status=status,
        served_model_id=served_model_id,
        failure_class=failure,
        error_message=f"scripted {failure.value}" if failure is not None else None,
    )


class LoopbackStubServers:
    """The real backend: one stub HTTP server per rung, on a loopback port, called by the real delegation effect."""

    def __init__(self, host: str = "localhost") -> None:
        self._host = host
        self._servers: list[ThreadingHTTPServer] = []
        self._threads: list[threading.Thread] = []

    def endpoints(self, leg: ModelLegSpec) -> dict[str, str]:
        urls: dict[str, str] = {}
        for rung in leg.rungs:
            if rung.behaviour == "stopped":
                port = free_refusing_port(self._host)
            else:
                server, thread, port = start_verified_server(
                    self._host,
                    partial(_stub_handler, rung, leg.answer),
                )
                self._servers.append(server)
                self._threads.append(thread)
            urls[rung.backend_id] = f"http://{self._host}:{port}/v1/chat/completions"
        return urls

    def effect(self) -> None:
        return None

    def virtual_elapsed_ms(self) -> int:
        return 0

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()
        for thread in self._threads:
            thread.join(timeout=5)
        self._servers.clear()
        self._threads.clear()


def _stub_handler(
    rung: ModelRungScript, answer: str, token: str
) -> type[BaseHTTPRequestHandler]:
    class Stub(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def _send_json(self, status: int, body: dict[str, object]) -> None:
            raw = json.dumps(body).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header(STUB_TOKEN_HEADER, token)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                # The caller gave up on a slow rung before it answered; that is the leg under test.
                return

        def do_GET(self) -> None:
            # The delegation effect probes <base>/health before it calls a rung.
            self._send_json(200, {"status": "ok"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            if rung.behaviour == "killed":
                # Promise a body, send half of it, and drop the connection: a process killed mid-call.
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "4096")
                self.end_headers()
                self.wfile.write(b'{"choices": [{"mess')
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            if rung.behaviour == "slow":
                time.sleep(rung.delay_ms / 1000)
            if rung.behaviour == "status":
                self._send_json(rung.status_code or 503, {"error": "scripted"})
                return
            self._send_json(
                200,
                {
                    "id": "readiness-stub",
                    "model": rung.model_id,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 11,
                        "completion_tokens": 22,
                        "total_tokens": 33,
                    },
                },
            )

    return Stub


def seed_probe_tenant(db_path: Path, slug: str) -> None:
    """Mirror the probe tenant into the evidence store the run writes to, as the registry projection does."""
    from omnimarket.handlers.local_identity_mirror import write_mirror_row
    from omnimarket.local_deployment.tenant_identity import _ensure_tables_on
    from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

    adapter = SqliteDatabaseAdapter(db_path)
    _ensure_tables_on(adapter)
    write_mirror_row(
        adapter,
        tenant_uuid=HOUSE_TENANT_UUID,
        tenant_slug=slug,
        now=datetime.now(tz=UTC),
    )


def probe_wire_tenant_id() -> str:
    """The tenant a readiness run is stamped with on the shared bus: the house tenant's UUID (OMN-23371).

    The probe slug stays in the local mirror only; the registry on the shared bus knows the house tenant, not the slug.
    """
    return str(HOUSE_TENANT_UUID)


def run_leg(
    leg: ModelLegSpec,
    transport: ProtocolLegTransport,
    *,
    work_dir: Path,
    tenant_slug: str,
    source_surface: str = READINESS_PROBE_SOURCE_SURFACE,
    execution_timeout_seconds: int | None = None,
) -> ModelLegOutcome:
    """Run one leg through the skill handler and return the typed facts of its terminal."""
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / f"{leg.name}.sqlite"
    seed_probe_tenant(db_path, tenant_slug)
    # OMN-23371: refuse at the sender a tenant the registry mirror cannot resolve.
    require_tenant_mirrored(SqliteDatabaseAdapter(db_path), probe_wire_tenant_id())
    urls = transport.endpoints(leg)
    # OMN-27706: the endpoints are fresh; a verdict cached for a reused loopback port belongs to an earlier leg's rung.
    forget_endpoint_health(urls.values())
    ladder = ModelProbeLadderCredentialed(
        rungs=tuple(
            ModelProbeRungCredentialed(
                backend_id=rung.backend_id,
                model_id=rung.model_id,
                endpoint_ref=urls[rung.backend_id],
                tier=rung.tier,
                timeout_ms=rung.timeout_ms,
                credential=rung.credential,
                **({"max_tokens": rung.max_tokens} if rung.max_tokens else {}),
            )
            for rung in leg.rungs
        )
    )
    port = LocalDelegationDispatchPort(
        effect_handler=transport.effect(),
        evidence_db_path=db_path,
        effect_process_boundary=False,
    )
    request = ModelDelegateSkillRequest(
        prompt=leg.prompt,
        task_type=leg.task_type,
        source="claude-code",
        correlation_id=uuid4(),
        tenant_id=probe_wire_tenant_id(),
        provenance=ModelDelegationProvenance(
            source="claude-code",
            traffic_class=EnumDelegationTrafficClass.SYNTHETIC,
            source_surface=source_surface,
        ),
        probe_ladder=ladder,
        requested_timeout_seconds=leg.requested_timeout_seconds,
    )
    handler = HandlerDelegateSkill(dispatch_port=port)
    with _overlay_scope(leg, work_dir):
        response = asyncio.run(handler.handle(request))
    if response is None:
        raise RuntimeError(f"leg {leg.name} produced no terminal")
    evidence = response.budget_evidence
    refusal = response.budget_refusal
    return ModelLegOutcome(
        leg=leg.name,
        status=response.status,
        terminal_failure_cause=(
            response.terminal_failure_cause.value
            if response.terminal_failure_cause is not None
            else None
        ),
        terminal_failure_reason=response.terminal_failure_reason,
        execution_duration_ms=(response.execution_duration_ms or 0)
        + transport.virtual_elapsed_ms(),
        cost_savings_usd=response.metrics.cost_savings_usd,
        final_answer=response.response,
        attempts=tuple(
            ModelAttemptFact(
                backend_id=attempt.backend_id,
                failure_class=attempt.failure_class,
                accepted=attempt.quality_gate_passed,
                tier=attempt.tier,
                cost_usd=attempt.cost_usd,
                usage_source=(
                    attempt.usage_source.value
                    if attempt.usage_source is not None
                    else None
                ),
                acceptance_detail=attempt.acceptance_detail,
                http_status=attempt.http_status,
                size_band=(
                    str(getattr(attempt.size_band, "value", attempt.size_band))
                    if attempt.size_band is not None
                    else None
                ),
                host=attempt.host,
                model_id=attempt.model_id or None,
            )
            for attempt in response.attempts
        ),
        cost_usd=response.metrics.cost_usd,
        model_name=response.model_name or None,
        budget_source=response.budget_source,
        budget_ceiling_seconds=(
            evidence.task_class_timeout_ceiling_seconds
            if evidence is not None
            else refusal.task_class_timeout_ceiling_seconds
            if refusal is not None
            else None
        ),
        budget_requested_seconds=(
            evidence.requested_timeout_seconds
            if evidence is not None
            else refusal.requested_timeout_seconds
            if refusal is not None
            else None
        ),
        budget_refusal_reason=(refusal.reason.value if refusal is not None else None),
    )


def _leg_store(leg: ModelLegSpec) -> InMemoryOverlayStore:
    """The store one leg declares: its budget overlay's record, or no record at all."""
    store = InMemoryOverlayStore()
    if leg.budget_overlay is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": EXECUTION_BUDGET_OVERLAY_ID,
                    "loaded_at": datetime.now(tz=UTC).isoformat(),
                    "document": leg.budget_overlay.model_dump(
                        mode="json", exclude_none=True
                    ),
                }
            )
        )
    return store


@contextmanager
def _overlay_scope(leg: ModelLegSpec, work_dir: Path) -> Iterator[None]:
    """Give the leg a settings store and overlay root of its own for the run, and put the host's back after.

    The host's stored settings are neither read nor changed. The process holds one reading of the stored time budget,
    so it is dropped on the way in and on the way out: a leg reads its own store, and the host's readers read theirs.
    """
    if not leg.isolate_overlay_root:
        yield
        return
    root = work_dir / f"{leg.name}-overlay-root"
    root.mkdir(parents=True, exist_ok=True)
    before = os.environ.get(OVERLAY_ROOTS_ENV)
    os.environ[OVERLAY_ROOTS_ENV] = str(root)
    stored_delegate_skill_time_budget.cache_clear()
    try:
        with overlay_store_scope(_leg_store(leg)):
            yield
    finally:
        stored_delegate_skill_time_budget.cache_clear()
        if before is None:
            os.environ.pop(OVERLAY_ROOTS_ENV, None)
        else:
            os.environ[OVERLAY_ROOTS_ENV] = before


class LegTransportScope:
    """Context manager so a transport is always closed, whatever the leg did."""

    def __init__(self, transport: ProtocolLegTransport) -> None:
        self.transport = transport

    def __enter__(self) -> ProtocolLegTransport:
        return self.transport

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.transport.close()
