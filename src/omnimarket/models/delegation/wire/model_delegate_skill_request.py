# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Consumer-facing delegation request model (shared delegation wire contract).

Distinct from the runtime-internal ``ModelDelegationRequest``: consumers supply
``source``, ``cwd``, ``wait``, and ``metadata`` and never set the runtime-internal
``emitted_at`` / ``output_schema_key`` / ``compliance_budget``. The ``task_type``
Literal is the MVP taxonomy and must match the delegate node contract.yaml
``allowed_task_types`` field.

This lives in the shared delegation wire package (alongside
``ModelDelegateSkillResponse``) so any node composing the delegation route can
reference it without reaching into a sibling node's private models package
(OMN-12704). ``node_delegate_skill_orchestrator`` re-exports it for compatibility.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from omnibase_core.models.delegation.wire import ModelDelegationProvenance
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.events.delegation import (
    EnumQualityContractMode,
    validate_acceptance_criteria,
)
from omnimarket.models.delegation.wire.model_delegation_output_files import (
    ModelDeclaredOutputs,
)
from omnimarket.models.delegation.wire.model_probe_faults import ModelProbeFaults
from omnimarket.models.delegation.wire.model_probe_ladder import ModelProbeLadder
from omnimarket.models.delegation.wire.model_probe_ladder_credentialed import (
    ModelProbeLadderCredentialed,
)

# OMN-15482: the closed set of ``response_format`` directives this delegation
# path genuinely threads end-to-end (onto the outbound chat-completions
# payload). Deliberately narrow: OpenAI's ``json_schema`` structured-output
# mode is NOT accepted, because the local dispatch path does not translate it
# and a silently-ignored directive is the exact fidelity defect this ticket
# closes. Schema-level response constraints belong on ``response_contract``.
_SUPPORTED_RESPONSE_FORMAT_TYPES: frozenset[str] = frozenset({"json_object"})

# OMN-18931: the dogfood fault-route policy key omnibase_infra's delegation
# dispatch port publishes beside a pinned ``backend_id`` and an exact
# ``requested_timeout_seconds``.
NO_ESCALATION_WIRE_KEY = "no_escalation"

# OMN-20844 (step 1 of 2), declared by step 2: the request key that names the
# model the customer's own provider key runs for one call. Declared on the
# request below; the released step-1 decoder
# ``_tolerate_model_before_it_is_declared`` is now a no-op for this class.
MODEL_WIRE_KEY = "model"

# OMN-21098 (step 1 of 2): the request key that carries the client-call identity
# (client, session id, tool-use id, client host, client max mode) the delegation
# adapter stamps on an Agent call. Decoded, not declared, by
# ``_tolerate_client_call_before_it_is_declared``.
CLIENT_CALL_WIRE_KEY = "client_call"

# OMN-23161 (step 1 of 2), declared by OMN-23162 (step 2): the request key that
# carries a probe ladder. The local dispatch port takes it as a dispatch
# argument (OMN-21212) and admits it only from synthetic traffic. The released
# step-1 decoder ``_tolerate_probe_ladder_before_it_is_declared`` is now a
# no-op for this class.
PROBE_LADDER_WIRE_KEY = "probe_ladder"

# OMN-19437 AC1: the keys the CLI and RuntimeLocal stamp on a command so its
# terminal can carry the same ids. Declared on the request below; the released
# step-1 decoder ``_tolerate_trace_context_before_it_is_declared`` is now a no-op
# for this class.
TRACE_CONTEXT_WIRE_KEYS: frozenset[str] = frozenset({"trace_id", "span_id"})


class ModelDelegateSkillRequest(BaseModel):
    """Typed delegation request from a registered adapter source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str = Field(..., min_length=1, description="User prompt to delegate.")
    task_type: Literal[
        "test",
        "document",
        "research",
        "code_generation",
        "code_review",
        "refactor",
        "reasoning",
        "complex_reasoning",
        "planning",
        "review",
        "summarization",
        "agent_delegation",
        "escalation",
        "evidence_comment",
        "documentation",
        "validator_generation",
        "brief_drafting",
        "extraction_proposer",
        "tail_summary",
        "context_selection",
        "context_compaction",
        "record_summary_structured",
        "record_summary_workflow",
        "record_summary_report",
    ] = Field(
        ...,
        description=(
            "Task classification for routing. Must match contract allowed_task_types."
        ),
    )
    source: Literal["claude-code", "codex", "external-client"] = Field(
        ...,
        description="Registered adapter source.",
    )
    provenance: ModelDelegationProvenance | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Typed ingress provenance carried unchanged through delegation state "
            "and terminal evidence. None is legacy/unclassified, never synthetic."
        ),
    )
    cwd: str | None = Field(default=None, description="Caller current directory.")
    source_file_path: str | None = Field(
        default=None,
        description="File context for the delegation, if any.",
    )
    working_directory: str | None = Field(
        default=None,
        description="Worker working directory requested by the caller.",
    )
    session_id: str | None = Field(
        default=None,
        description="Session that originated the delegation request.",
    )
    recipient: str | None = Field(
        default=None,
        description="Requested delegation recipient surface.",
    )
    codex_sandbox_mode: str | None = Field(
        default=None,
        description="Codex sandbox mode requested by the caller.",
    )
    wait: bool = Field(default=True, description="Wait for synchronous result.")
    max_tokens: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Optional explicit output-token budget. When omitted (None) the "
            "orchestrator resolves the effective value from the selected backend's "
            "per-backend ceiling in the routing contract; when supplied it is "
            "capped at that backend ceiling (OMN-13161)."
        ),
    )
    correlation_id: UUID = Field(default_factory=uuid4)
    metadata: dict[str, str] = Field(default_factory=dict)
    quality_contract_mode: EnumQualityContractMode = Field(
        default="extend_task_class",
        description=(
            "How request-level acceptance criteria interact with task-class DoD."
        ),
    )
    acceptance_criteria: tuple[str, ...] = Field(
        default=(),
        description=(
            "Request-level quality criteria validated before dispatch and enforced "
            "by the delegation quality gate."
        ),
    )
    # string-id-ok: tenant_id is a named tenant identifier (slug), not a UUID.
    # Mirrors the field already shipped on omnibase_core's ModelDelegationRequest
    # (OMN-14058). None on construction means no verified identity was stamped
    # upstream -- OMN-14208 Path A's tenant-ingress node stamps a real value into
    # the raw payload (topic-prefix-derived) before this model validates, on the
    # bus path; the bus-less local CLI path leaves this None and falls back to
    # the ONEX_TENANT_ID interim (OMN-14058) further downstream.
    tenant_id: str | None = Field(
        default=None,
        description=(
            "Multi-tenant isolation identifier, verified upstream when present. "
            "Never a self-reported/client-writable value."
        ),
    )
    # OMN-19437: the trace context the issuing CLI or RuntimeLocal stamps at
    # publish. The handler copies both onto every terminal it builds so the
    # delegation_events row joins to the trace. ``exclude_if`` keeps a command
    # that carries no ids byte-identical on the wire to today's.
    probe_ladder: (
        ModelProbeLadder | ModelProbeLadderCredentialed | ModelProbeFaults | None
    ) = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "OMN-23162: a synthetic probe's per-run ladder. In rungs mode "
            "(ModelProbeLadder) it names the rungs the run walks instead of the "
            "routing contract's; in faults mode (ModelProbeFaults) the production "
            "ladder is resolved as usual and it only names transport faults keyed "
            "by model id. The local dispatch port refuses it, before any provider "
            "call, unless the provenance is synthetic with a probe source surface. "
            "None is an ordinary request."
        ),
    )
    trace_id: UUID | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Trace this command belongs to. None is explicit legacy/unset; the "
            "terminal then carries none."
        ),
    )
    span_id: UUID | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Span of this command within trace_id. None is explicit legacy/unset; "
            "the terminal then carries none."
        ),
    )
    # OMN-15180: optional caller-supplied backend PIN. None (the default)
    # preserves the exact pre-existing cheapest-first task_type + tier_order
    # resolution. A non-None value is threaded verbatim to
    # HandlerDelegateSkill.handle() -> dispatch_port.dispatch(backend_id=...),
    # reusing the OMN-15156 pin LocalDelegationDispatchPort already implements
    # (resolve_delegation_backend(task_type, backend_id=...), bypassing tier
    # selection for the INITIAL attempt only). This is what makes a wire-level
    # caller (e.g. steel's LlmBusDelegationClient, OMN-15159) able to reach a
    # specific backend such as local-coder-mlx deterministically.
    backend_id: str | None = Field(
        default=None,
        description=(
            "Optional explicit backend pin (e.g. 'local-coder-mlx'). None resolves "
            "the backend via the normal cheapest-first tier_order selection."
        ),
    )
    # OMN-20844, step 2 of 2: the declared field. Step 1 released a consumer
    # that decodes this key without declaring it (a null dropped, a named
    # model refused by name), which is what lets the Wire Compatibility Gate
    # pass this declaration: the last released model no longer forbids the key.
    #
    # ``exclude_if`` keeps the ordinary request byte-identical to today's: the
    # key reaches the wire only when a model is named. The handler passes it to
    # the dispatch port under the same rule, so a port that predates the
    # keyword keeps serving every request that names no model.
    model: str | None = Field(
        default=None,
        min_length=1,
        exclude_if=lambda value: value is None,
        description=(
            "The per-call model name the customer's own provider key runs for "
            "this one call (OMN-20844). None is the ordinary request and runs "
            "the stored model; it is omitted from serialisation, so a consumer "
            "predating this field is not handed an extra key it forbids."
        ),
    )
    # OMN-18931, step 2 of 2: the declared field. Step 1 released a consumer
    # that decodes this key without declaring it (false/null dropped, true
    # refused by name), which is what lets the Wire Compatibility Gate pass
    # this declaration: the last released model no longer forbids the key.
    #
    # ``exclude_if`` keeps the ordinary request byte-identical to today's: the
    # key reaches the wire only when true, i.e. only on a pinned dogfood fault
    # control. The handler passes it to the dispatch port under the same rule,
    # so a port that predates the keyword keeps serving every other request.
    no_escalation: bool = Field(
        default=False,
        exclude_if=lambda value: not value,
        description=(
            "Dogfood fault-route policy marker: one provider call, no retry, no "
            "tier escalation. True requires a backend_id pin and is admitted "
            "only by the trusted runtime consumer for a declared dogfood fault "
            "backend. False (the default) is omitted from serialisation."
        ),
    )
    # OMN-15193: optional caller-declared JSON-Schema response contract. None
    # (the default) is threaded to dispatch_port.dispatch(response_contract=None),
    # which then resolves the TASK-CLASS-DECLARED default schema, if any
    # (`response_contract_ref` in task_class_contracts.v1.yaml, OMN-15196) --
    # for `agent_delegation` this is the per-role dispatch report contract
    # (OMN-15161), which REPLACES the now-retired `sub_tasks_verified`/
    # `no_refusal` keyword heuristics. A non-None value here is threaded
    # verbatim to HandlerDelegateSkill.handle() -> dispatch_port.dispatch(
    # response_contract=...) -> the quality-gate reducer (`delta`), and always
    # takes precedence over the task-class default -- structural JSON-Schema
    # validation against THIS schema applies for THIS request only, without
    # touching the task-class contract any other caller of the same task_type
    # still sees. This is what makes a caller that knows its own response shape
    # (e.g. steel's LlmBusDelegationClient, OMN-15170) immune to a
    # false-positive refusal match on a legitimate rationale substring like
    # "i cannot", even for a task class with no declared default (or one whose
    # default does not match this caller's own response shape).
    response_contract: dict[str, object] | None = Field(
        default=None,
        description=(
            "Optional JSON-Schema-shaped contract describing the expected "
            "response structure. When set, the quality gate validates the "
            "response structurally against this schema instead of the "
            "task-class keyword heuristics. None falls back to the task-class "
            "declared default schema (if any), then to the legacy heuristics."
        ),
    )
    # OMN-19131: `exclude_if` here is the same load-bearing rollout guard the
    # `published_at` block below spells out, applied to the second field that
    # needed it. Without it this serialises as `"requested_timeout_seconds":
    # null` on EVERY delegation -- including the overwhelming majority that
    # never passed `--timeout` -- and `RuntimeLocal` publishes the record as
    # `model_dump_json()`, so the null reaches every consumer. A consumer
    # baked before this field declares no such field and `extra="forbid"`, so
    # it refuses the record as publisher-malformed.
    #
    # Measured on the lab 2026-09-22, by importing each container's OWN copy of
    # this model rather than comparing version strings (both sides report the
    # same version, which is why OMN-18852 went undetected): the `.201`
    # `omnibase-infra` dev lane's runtime pair carries the field, while the
    # `omnibase-infra-stability-test` lane's pair does not and forbids extras.
    # One producer, one record, accepted on one lane and refused on the other.
    requested_timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda value: value is None,
        description=(
            "Requested handler execution timeout. None means the task-class "
            "execution ceiling is the effective timeout, and is omitted from "
            "serialisation entirely so a consumer predating this field is not "
            "handed an extra key it forbids."
        ),
    )
    # OMN-15482: the three completion-shaping parameters below close the
    # measured fidelity gap between this delegation wire model and a direct
    # OpenAI-compatible chat-completions call. Before this ticket a consumer
    # that had a system prompt, a temperature, or a JSON-mode requirement could
    # not express any of them here, so a client migrating from a direct HTTP
    # provider binding onto the delegation path silently changed behaviour --
    # temperature was dropped, the system/user role split collapsed into one
    # concatenated ``prompt`` string, and JSON mode degraded into an appended
    # prompt sentence. Every field defaults to ``None``, and ``None`` preserves
    # the exact pre-existing behaviour on every path, so no existing caller
    # changes shape.
    system_prompt: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Optional caller-supplied system message, sent as a distinct "
            "``role: system`` chat message alongside ``prompt`` (``role: "
            "user``). None resolves the task-type default system prompt the "
            "routing layer already applies -- the pre-existing behaviour."
        ),
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description=(
            "Optional sampling temperature forwarded verbatim to the provider. "
            "None resolves the effect-layer default, preserving pre-existing "
            "behaviour for every caller that does not set it."
        ),
    )
    response_format: dict[str, object] | None = Field(
        default=None,
        description=(
            "Optional OpenAI-shaped response-format directive, forwarded "
            "verbatim as a wire parameter on the outbound chat-completions "
            "payload. Only ``{'type': 'json_object'}`` is supported; anything "
            "else is rejected rather than silently dropped. None omits the "
            "parameter entirely (pre-existing behaviour). Distinct from "
            "``response_contract``, which drives ONEX-side structural "
            "validation of the response and is never sent to the provider."
        ),
    )

    # OMN-18852: the instant the command record was PUBLISHED, stamped by the
    # producer. It is the only thing that makes queue wait -- publish to
    # handler pickup -- measurable at the handler, because a definition-B
    # handler receives the typed request and never the Kafka record. Measured
    # on the .201 dev lane 2026-09-19: queue wait grew from 3 s to 445 s across
    # nine delegations in 26 minutes, and a control run spent 179 s of its
    # 181 s wall clock queued. None means the producer did not stamp it, so the
    # terminal reports queue wait as NOT MEASURED rather than as zero -- an
    # unstamped request and an empty queue must not read the same.
    # OMN-18852 ROLLOUT FIX: `exclude_if` is load-bearing, not tidiness.
    #
    # Without it this field serialises as `"published_at": null` on every
    # request, and a consumer that has not yet been rebuilt with this model
    # declares `extra="forbid"` and no such field -- so it refuses the record
    # as publisher-malformed. That is not hypothetical: it is what happened
    # between 2026-09-19T22:10:50Z and this fix. The dispatch venv reconciled
    # to the producing commit 16 s after merge, while the lane's consumer was
    # baked into a 21:06Z image, so EVERY wrapper `onex delegate` dead-lettered
    # 6 s in with "published_at: Extra inputs are not permitted" (offset 725).
    # Both sides reported version 0.4.134, so a version comparison could not
    # detect it and did not.
    #
    # THE RULE THIS ENCODES: a new optional field on a wire contract whose
    # consumers forbid extras must either land consumer-first, or be excluded
    # when unset. Adding a field to a shared model is a rollout event, not a
    # local edit -- producer and consumer advance independently and the
    # producer here advances FASTER, because a venv reconcile is seconds and an
    # image rebuild is minutes to hours.
    #
    # Once a producer actually stamps a value the field serialises normally,
    # and by then every consumer carrying this model knows the field.
    published_at: datetime | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Timezone-aware instant the command record was published. None "
            "means the producer did not stamp it and queue wait is not "
            "measurable for this request. Omitted from serialisation entirely "
            "when None, so a consumer predating this field is not handed an "
            "extra key it forbids."
        ),
    )

    # OMN-19599 (OMN-19602 step 2 of 2): the files this delegation should
    # produce. Step 1 (OMN-19600, released in v0.4.225) taught this model to
    # decode the key, so the wire compatibility gate accepts declaring it. Set,
    # the orchestrator asks the model for exactly these files through the
    # request's own ``response_contract`` seam and stamps ``output_manifest``
    # and ``output_files`` on the completed terminal. ``exclude_if`` keeps the
    # ordinary request byte-identical to today's.
    declared_outputs: ModelDeclaredOutputs | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Files the delegation should produce: relative path, kind and "
            "size cap each. Mutually exclusive with response_contract, which "
            "the orchestrator derives from this declaration."
        ),
    )

    # OMN-20844, step 2 is done: ``model`` is now declared (above), so this
    # released step-1 decoder is a no-op for this class. Keep it in place for a
    # subclass that does not declare the field.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_model_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping) or MODEL_WIRE_KEY not in data:
            return data
        if MODEL_WIRE_KEY in cls.model_fields:
            return data
        if data[MODEL_WIRE_KEY] is not None:
            raise ValueError(
                f"{MODEL_WIRE_KEY} is not honoured by this release: a per-call "
                "model for the customer's own provider key is applied only once "
                "the field is declared (OMN-20844). Refused rather than dropped, "
                "so the call does not run a model the caller did not name."
            )
        return {key: item for key, item in data.items() if key != MODEL_WIRE_KEY}

    # OMN-21098, step 1 of 2: decode ``client_call`` before it is declared, the
    # same tolerate-before-declare order as ``model`` above. Declaring it
    # outright is refused by the Wire Compatibility Gate: the last release
    # forbids the key and the gate grades the maximal key set. A null is the
    # ordinary request and is dropped. A set value is refused by name rather
    # than dropped, so a client call is never run as an ordinary delegation
    # with no claim, admission or echo. Step 2 declares the field once a release
    # carrying this is out.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_client_call_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping) or CLIENT_CALL_WIRE_KEY not in data:
            return data
        if CLIENT_CALL_WIRE_KEY in cls.model_fields:
            return data
        if data[CLIENT_CALL_WIRE_KEY] is not None:
            raise ValueError(
                f"{CLIENT_CALL_WIRE_KEY} is not honoured by this release: a "
                "client-call identity is applied only once the field is "
                "declared (OMN-21098). Refused rather than dropped, so the call "
                "is not run as an ordinary delegation with no claim or admission."
            )
        return {key: item for key, item in data.items() if key != CLIENT_CALL_WIRE_KEY}

    # OMN-23161, step 1 of 2: accept and ignore ``probe_ladder`` before it is
    # declared, the same tolerate-before-declare order as ``client_call`` above.
    # OMN-23162, step 2 is done: ``probe_ladder`` is now declared (above), so
    # this released step-1 decoder is a no-op for this class. Keep it in place
    # for a subclass that does not declare the field.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_probe_ladder_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping) or PROBE_LADDER_WIRE_KEY not in data:
            return data
        if PROBE_LADDER_WIRE_KEY in cls.model_fields:
            return data
        return {key: item for key, item in data.items() if key != PROBE_LADDER_WIRE_KEY}

    # OMN-19437, step 2 is done: ``trace_id`` and ``span_id`` are now declared
    # (below), so this released step-1 decoder is a no-op for this class. Keep it
    # in place for a subclass or an older payload that still routes through it:
    # only an undeclared key is dropped; every other unknown key is still refused.
    @model_validator(mode="before")
    @classmethod
    def _tolerate_trace_context_before_it_is_declared(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        undeclared = {
            key
            for key in TRACE_CONTEXT_WIRE_KEYS
            if key in data and key not in cls.model_fields
        }
        if not undeclared:
            return data
        return {key: item for key, item in data.items() if key not in undeclared}

    @field_validator("published_at")
    @classmethod
    def _require_timezone_aware_published_at(
        cls, published_at: datetime | None
    ) -> datetime | None:
        """Refuse a naive timestamp rather than guessing a zone for it.

        Producer and consumer are separate processes and need not share a
        local zone. Assuming one would silently produce a queue wait wrong by
        hours, and a wrong measurement is worse than an absent one.
        """
        if published_at is not None and published_at.tzinfo is None:
            raise ValueError("published_at must be timezone-aware")
        return published_at

    @field_validator("acceptance_criteria")
    @classmethod
    def _validate_supported_acceptance_criteria(
        cls, criteria: tuple[str, ...]
    ) -> tuple[str, ...]:
        return validate_acceptance_criteria(criteria)

    @model_validator(mode="after")
    def _no_escalation_requires_a_backend_pin(self) -> ModelDelegateSkillRequest:
        """A no-escalation policy names exactly one backend, so it needs the pin."""
        if self.no_escalation and self.backend_id is None:
            raise ValueError(f"{NO_ESCALATION_WIRE_KEY}=True requires backend_id")
        return self

    @model_validator(mode="after")
    def _declared_outputs_own_the_response_contract(self) -> ModelDelegateSkillRequest:
        """Declared outputs derive the response contract, so a caller's would be lost."""
        if self.declared_outputs is not None and self.response_contract is not None:
            raise ValueError(
                "declared_outputs and response_contract are mutually exclusive: "
                "the orchestrator derives the response contract from the "
                "declared output files"
            )
        return self

    @model_validator(mode="after")
    def _provenance_source_matches_adapter(self) -> ModelDelegateSkillRequest:
        """Keep the two registered-source fields from contradicting each other."""
        if self.provenance is not None and self.provenance.source != self.source:
            raise ValueError("provenance.source must match source")
        return self

    @field_validator("response_format")
    @classmethod
    def _validate_supported_response_format(
        cls, response_format: dict[str, object] | None
    ) -> dict[str, object] | None:
        """Reject any response-format directive this path does not really thread.

        Fail-loud, not permissive: accepting an unsupported directive (e.g.
        OpenAI's ``json_schema`` structured-output mode) and forwarding it to a
        provider that ignores it would reintroduce exactly the silent-fidelity
        class OMN-15482 exists to close -- the caller would believe it had
        constrained the response when it had not. ``response_contract`` is the
        ONEX-native surface for schema-level response constraints.
        """
        if response_format is None:
            return None
        if set(response_format) != {"type"}:
            raise ValueError(
                "response_format must contain exactly the key 'type'; got "
                f"{sorted(response_format)!r}"
            )
        if response_format["type"] not in _SUPPORTED_RESPONSE_FORMAT_TYPES:
            raise ValueError(
                "unsupported response_format type "
                f"{response_format['type']!r}; supported: "
                f"{sorted(_SUPPORTED_RESPONSE_FORMAT_TYPES)!r}. Use "
                "response_contract for schema-level response validation."
            )
        return response_format


__all__: list[str] = [
    "CLIENT_CALL_WIRE_KEY",
    "MODEL_WIRE_KEY",
    "NO_ESCALATION_WIRE_KEY",
    "PROBE_LADDER_WIRE_KEY",
    "TRACE_CONTEXT_WIRE_KEYS",
    "EnumQualityContractMode",
    "ModelDelegateSkillRequest",
]
