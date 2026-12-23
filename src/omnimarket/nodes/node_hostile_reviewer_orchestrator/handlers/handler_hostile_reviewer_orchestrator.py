# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_hostile_reviewer_orchestrator (OMN-13210 / B1).

ORCHESTRATOR node. Multi-model adversarial code review, rebuilt canonically from
the deleted node_hostile_reviewer ``workflow`` shell.

The orchestrator consumes ``ModelHostileReviewerStartCommand`` and coordinates
canonical nodes/handlers — there is NO in-process FSM ``advance()``, NO shelled
``gh``, and NO ``asyncio.run`` inside ``handle()``:

1. node_github_diff_effect (EFFECT)        — resolve the PR diff / file content
2. node_review_prompt_builder_compute       — build per-route adversarial prompts
3. AdapterInferenceBridge (A1-rehomed)      — canonical inference fan-out
4. node_review_response_parser_compute      — tolerant-parse responses to findings
5. node_finding_aggregator_compute          — weighted-union dedup + verdict

``handle()`` returns the typed ``ModelHostileReviewerCompletedEvent`` directly
(OMN-14242 thin canonical shape — no ``ModelHandlerOutput`` envelope, no
coercion in the handler; the runtime wraps it for publication on
``onex.evt.omnimarket.hostile-reviewer-completed.v1``).

The concrete inference adapter is resolved per-model from the contract
``model_routing`` policy + the contract-declared route-config env. It is
injectable via the constructor for deterministic tests (DI; no global state,
no ``set_adapter()`` mutation).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from omnimarket.inference.adapter_inference_bridge import (
    AdapterInferenceBridge,
    ModelInferenceAdapter,
    ModelInferenceBridgeConfig,
)
from omnimarket.models.model_aggregated_finding import ModelAggregatedFinding
from omnimarket.models.model_fable_review_gate import (
    EnumFableReviewRefusal,
    ModelFableReviewGateOverlay,
    ModelFableReviewGateRequest,
    ModelFableReviewGateVerdict,
)
from omnimarket.models.model_inference_provenance import (
    ModelInferenceProvenance,
    ModelServedInferenceResult,
)
from omnimarket.models.model_review_finding import (
    EnumReviewVerdict,
    ModelReviewFinding,
)
from omnimarket.models.model_review_target_snapshot import ModelReviewTargetSnapshot
from omnimarket.nodes.node_fable_review_gate_compute.handlers.handler_fable_review_gate import (
    HandlerFableReviewGate,
)
from omnimarket.nodes.node_fable_review_gate_compute.overlay import (
    load_overlay as load_fable_gate_overlay,
)
from omnimarket.nodes.node_fable_review_gate_compute.overlay import read_origin_host
from omnimarket.nodes.node_github_diff_effect.handlers.handler_github_diff import (
    HandlerGithubDiffEffect,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.container.container_hostile_reviewer import (
    build_delegation_review_inference,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.model_config_loader import (
    ModelFallbackRoute,
    build_model_configs,
    load_fallback_route,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.models.model_hostile_reviewer_completed_event import (
    ModelHostileReviewerCompletedEvent,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.models.model_hostile_reviewer_phase import (
    EnumHostileReviewerPhase,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.models.model_hostile_reviewer_start_command import (
    ModelHostileReviewerStartCommand,
)
from omnimarket.nodes.node_review_prompt_builder_compute.handlers.handler_prompt_builder_compute import (
    HandlerPromptBuilderCompute,
)
from omnimarket.nodes.node_review_response_parser_compute.handlers.handler_response_parser_compute import (
    HandlerResponseParserCompute,
)
from omnimarket.review.finding_aggregator import FindingAggregatorGateway
from omnimarket.review.node_io import (
    ModelGithubDiffCommand,
    ModelGithubDiffResolvedEvent,
    ModelParseResult,
    ModelPromptBuilderOutput,
    ModelReviewPromptBuilderRequest,
    ModelReviewResponseParserRequest,
)
from omnimarket.review.response_parser import EnumParseStatus

_log = logging.getLogger(__name__)

DEFAULT_MODEL_CONTEXT_WINDOW = 32_000
DEFAULT_TIMEOUT_SECONDS = 90.0
_PROMPT_TEMPLATE_ID = "adversarial_reviewer_pr"


@dataclass(frozen=True, slots=True)
class _FanOutResult:
    """Per-route outcome of the parallel review fan-out (OMN-15152).

    Distinguishes routes that actually produced review output from routes
    that errored, so the caller can fail closed when every route died instead
    of silently reporting a clean 0-findings result.
    """

    per_model_findings: dict[str, list[ModelReviewFinding]]
    models_succeeded: list[str]
    models_failed: list[str]
    route_errors: dict[str, str]
    route_provenance: dict[str, ModelInferenceProvenance]
    fallback_engine: str | None = None
    fallback_for: tuple[str, ...] = ()
    fallback_error: str | None = None


def _finding_to_aggregator_dict(finding: ModelReviewFinding) -> dict[str, object]:
    """Project a ModelReviewFinding onto the aggregator's required dict shape.

    node_finding_aggregator_compute consumes a dict at its wire boundary with
    {rule_id, file_path, line_start, severity, normalized_message}.
    """
    evidence = finding.evidence
    file_path = evidence.file_path if evidence and evidence.file_path else "<unknown>"
    # The aggregator output requires line_start > 0; review findings frequently
    # carry no line range (plan/diff-level), so default to line 1. line_start is
    # not a dedup key (dedup is file_path + rule_id + Jaccard), so this is safe.
    line_start = 1
    if evidence and evidence.line_range:
        line_start = max(1, int(evidence.line_range.get("start", 1)))
    return {
        "rule_id": finding.category.value,
        "file_path": file_path,
        "line_start": line_start,
        "severity": finding.severity.value,
        "normalized_message": f"{finding.title}: {finding.description}",
    }


# The caller's route field names the adapter; a route absent here is the bridge,
# which resolves its configs from the contract's route-config env.
_ROUTE_ADAPTERS: dict[str, Callable[[], ModelInferenceAdapter]] = {
    "delegation": build_delegation_review_inference,
}


async def _infer_served(
    adapter: ModelInferenceAdapter,
    *,
    model_key: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: float,
) -> ModelServedInferenceResult:
    """Call the adapter for text plus provenance.

    An injected adapter that only duck-types ``infer`` reports nothing about the
    served model, so its provenance reads unknown.
    """
    with_provenance = getattr(adapter, "infer_with_provenance", None)
    if with_provenance is not None:
        served: ModelServedInferenceResult = await with_provenance(
            model_key=model_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )
        return served
    text = await adapter.infer(
        model_key=model_key,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        timeout_seconds=timeout_seconds,
    )
    return ModelServedInferenceResult(text=text)


class HandlerHostileReviewerOrchestrator:
    """ORCHESTRATOR — multi-model adversarial code review over the bus.

    Args:
        inference_adapter: Optional concrete inference adapter. When omitted, a
            per-model adapter is resolved from the contract ``model_routing``
            policy + route-config env at ``handle()`` time. Injecting an adapter
            keeps tests deterministic (no network, no env, no global mutation).
        github_diff_effect: Optional EFFECT used to resolve the review target.
            Injectable for deterministic tests.
        fable_overlay: Optional Fable review gate overlay (OMN-24533). When
            omitted it is read from the node overlay of
            ``node_fable_review_gate_compute`` at ``handle()`` time, else the
            packaged contract default; with no overlay installed the gate is
            not armed and the completed event's ``fable_gate`` is None.
        host_environ: Optional environment the gate reads this host's identity
            from (the variable the overlay names); defaults to the process
            environment.
    """

    def __init__(
        self,
        inference_adapter: ModelInferenceAdapter | None = None,
        github_diff_effect: HandlerGithubDiffEffect | None = None,
        fable_overlay: ModelFableReviewGateOverlay | None = None,
        host_environ: Mapping[str, str] | None = None,
    ) -> None:
        self._inference_adapter = inference_adapter
        self._fable_overlay = fable_overlay
        self._host_environ = host_environ
        self._github_diff_effect = github_diff_effect or HandlerGithubDiffEffect()
        self._fallback_route: ModelFallbackRoute | None = load_fallback_route()
        self._prompt_builder = HandlerPromptBuilderCompute()
        self._response_parser = HandlerResponseParserCompute()
        self._aggregator = FindingAggregatorGateway()

    async def handle(
        self, command: ModelHostileReviewerStartCommand
    ) -> ModelHostileReviewerCompletedEvent:
        """Run the adversarial review and return the completed event.

        Thin canonical shape (OMN-14242): returns the typed completed event
        directly — no ``ModelHandlerOutput`` envelope, no coercion here; the
        runtime wraps this for bus publication. On any failure the
        orchestrator still returns a completed event with
        ``final_phase=FAILED`` and an error_message — silence on failure is
        worse than a typed failure.
        """
        started_at = datetime.now(tz=UTC)
        try:
            return await self._run_review(command, started_at)
        except Exception as exc:  # boundary-ok: returns typed failure event
            _log.error(
                "hostile reviewer orchestration failed (correlation_id=%s): %s",
                command.correlation_id,
                exc,
            )
            return ModelHostileReviewerCompletedEvent(
                correlation_id=command.correlation_id,
                final_phase=EnumHostileReviewerPhase.FAILED,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
                pass_count=0,
                total_findings=0,
                error_message=str(exc),
            )

    async def _run_review(
        self,
        command: ModelHostileReviewerStartCommand,
        started_at: datetime,
    ) -> ModelHostileReviewerCompletedEvent:
        gate = self._fable_gate_verdict(command, started_at)
        if gate is not None and not gate.admitted:
            # Operator ruling 2026-11-14T23:50:35Z: a Fable review runs only on the
            # orchestrating Mac. Refused before any diff read or model call.
            refusal = gate.refusal
            reason = (
                "the host identity could not be read"
                if refusal is EnumFableReviewRefusal.ORIGIN_UNREADABLE
                else f"origin host {gate.receipt.origin_host!r} is not an orchestrating host"
            )
            return ModelHostileReviewerCompletedEvent(
                correlation_id=command.correlation_id,
                final_phase=EnumHostileReviewerPhase.FAILED,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
                pass_count=0,
                total_findings=0,
                error_message=(
                    f"fable review refused: {refusal.value if refusal else ''}: {reason}"
                ),
                models_failed=list(command.models),
                fable_gate=gate,
            )
        diff_content, target_snapshot = await self._resolve_diff(command)
        adapter = self._resolve_adapter(command)

        fan_out = await self._fan_out_reviews(
            command=command,
            diff_content=diff_content,
            adapter=adapter,
        )
        if not fan_out.models_succeeded:
            fan_out = await self._fall_back_to_codex(
                command=command,
                diff_content=diff_content,
                adapter=adapter,
                failed=fan_out,
            )
        per_model_findings = fan_out.per_model_findings

        if not fan_out.models_succeeded:
            # OMN-15152 fail-closed: every requested reviewer route errored.
            # A clean SUCCESS/DONE/0-findings verdict here is indistinguishable
            # from an actually-clean review -- a caller (skill, plan gate, CI)
            # could not tell "reviewed clean" from "never reviewed". Return a
            # typed failure with route-level diagnostics instead.
            diagnostics = "; ".join(
                f"{model_key}: {fan_out.route_errors[model_key]}"
                for model_key in fan_out.models_failed
            )
            error_message = (
                f"all {len(command.models)} reviewer route(s) failed, no "
                f"review output produced: {diagnostics}"
            )
            if fan_out.fallback_error is not None:
                error_message += f"; {fan_out.fallback_error}"
            _log.error(
                "hostile reviewer fail-closed (correlation_id=%s): %s",
                command.correlation_id,
                error_message,
            )
            return ModelHostileReviewerCompletedEvent(
                correlation_id=command.correlation_id,
                final_phase=EnumHostileReviewerPhase.FAILED,
                started_at=started_at,
                completed_at=datetime.now(tz=UTC),
                pass_count=0,
                total_findings=0,
                error_message=error_message,
                models_succeeded=[],
                models_failed=fan_out.models_failed,
                target_snapshot=target_snapshot,
                route_provenance=fan_out.route_provenance,
                fable_gate=gate,
            )

        total_findings, verdict, findings = await self._aggregate(
            command.correlation_id, per_model_findings
        )

        return ModelHostileReviewerCompletedEvent(
            correlation_id=command.correlation_id,
            final_phase=EnumHostileReviewerPhase.DONE,
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
            pass_count=len(fan_out.models_succeeded),
            total_findings=total_findings,
            verdict=verdict.value,
            findings=list(findings),
            error_message=None,
            models_succeeded=fan_out.models_succeeded,
            models_failed=fan_out.models_failed,
            target_snapshot=target_snapshot,
            route_provenance=fan_out.route_provenance,
            fallback_engine=fan_out.fallback_engine,
            fallback_for=list(fan_out.fallback_for),
            fable_gate=gate,
        )

    def _fable_gate_verdict(
        self, command: ModelHostileReviewerStartCommand, decided_at: datetime
    ) -> ModelFableReviewGateVerdict | None:
        """The Fable review gate's verdict for this command, or None when no overlay arms it."""
        overlay = self._fable_overlay
        if overlay is None:
            overlay = load_fable_gate_overlay()
            if overlay is None:
                # The packaged contract config ships the gate unarmed (gate: null);
                # no overlay is installed, so the ruling does not apply here.
                _log.warning(
                    "fable review gate not armed: no node_fable_review_gate_compute overlay "
                    "installed (correlation_id=%s)",
                    command.correlation_id,
                )
                return None
        return HandlerFableReviewGate(overlay=overlay).handle(
            ModelFableReviewGateRequest(
                correlation_id=command.correlation_id,
                route_keys=tuple(command.models),
                origin_host=read_origin_host(overlay, self._host_environ),
                decided_at=decided_at,
            )
        )

    async def _fall_back_to_codex(
        self,
        command: ModelHostileReviewerStartCommand,
        diff_content: str,
        adapter: ModelInferenceAdapter,
        failed: _FanOutResult,
    ) -> _FanOutResult:
        """Review on the contract-declared fallback engine (OMN-17427).

        Called only when no requested route produced review output. The
        fallback engine is recorded on the result; if it produces nothing too,
        the original failure is returned with the fallback's diagnostic so the
        caller still fails closed.
        """
        route = self._fallback_route
        if route is None or route.key in command.models:
            return failed
        _log.warning(
            "hostile reviewer routes %s produced no review output "
            "(correlation_id=%s); falling back to %s",
            failed.models_failed,
            command.correlation_id,
            route.key,
        )
        _, findings, error_diagnostic, provenance = await self._review_one_model(
            command=command,
            model_key=route.key,
            diff_content=diff_content,
            adapter=adapter,
            timeout_seconds=route.timeout_seconds,
        )
        if error_diagnostic is not None:
            return _FanOutResult(
                per_model_findings=failed.per_model_findings,
                models_succeeded=[],
                models_failed=failed.models_failed,
                route_errors=failed.route_errors,
                route_provenance={**failed.route_provenance, route.key: provenance},
                fallback_error=f"fallback {route.key}: {error_diagnostic}",
            )
        return _FanOutResult(
            per_model_findings={route.key: findings} if findings else {},
            models_succeeded=[route.key],
            models_failed=failed.models_failed,
            route_errors=failed.route_errors,
            route_provenance={**failed.route_provenance, route.key: provenance},
            fallback_engine=route.key,
            fallback_for=tuple(failed.models_failed),
        )

    async def _resolve_diff(
        self, command: ModelHostileReviewerStartCommand
    ) -> tuple[str, ModelReviewTargetSnapshot]:
        """Resolve the review target and the snapshot it was read at.

        Inline content, else node_github_diff_effect. Inline content has no head
        or base, so its snapshot is unavailable; a diff effect that returns no
        snapshot reads unavailable too, never filled in by a later read.
        """
        if command.diff_content is not None:
            if command.pr_number is not None or command.file_path is not None:
                raise ValueError(
                    "supply exactly one review target: diff_content OR "
                    "(pr_number + repo) OR file_path"
                )
            if not command.diff_content.strip():
                raise ValueError("inline diff_content is empty")
            return command.diff_content, ModelReviewTargetSnapshot.unavailable(
                "inline diff_content carries no head or base sha"
            )

        diff_command = ModelGithubDiffCommand(
            correlation_id=command.correlation_id,
            repo=command.repo,
            pr_number=command.pr_number,
            file_path=command.file_path,
        )
        output = await self._github_diff_effect.handle(diff_command)
        resolved = output.events[0]
        if not isinstance(resolved, ModelGithubDiffResolvedEvent):
            raise TypeError(
                "node_github_diff_effect returned an unexpected event type: "
                f"{type(resolved).__name__}"
            )
        snapshot = resolved.snapshot or ModelReviewTargetSnapshot.unavailable(
            "node_github_diff_effect returned no snapshot"
        )
        return resolved.content, snapshot

    def _resolve_adapter(
        self, command: ModelHostileReviewerStartCommand
    ) -> ModelInferenceAdapter:
        if self._inference_adapter is not None:
            return self._inference_adapter
        factory = _ROUTE_ADAPTERS.get(command.route)
        if factory is not None:
            return factory()
        configs = build_model_configs(requested_keys=command.models)
        if self._fallback_route is not None:
            configs.setdefault(self._fallback_route.key, self._fallback_route.config)
        return AdapterInferenceBridge(ModelInferenceBridgeConfig(model_configs=configs))

    async def _fan_out_reviews(
        self,
        command: ModelHostileReviewerStartCommand,
        diff_content: str,
        adapter: ModelInferenceAdapter,
    ) -> _FanOutResult:
        """Fan out per-model: build prompt -> infer -> parse. Parallel."""
        tasks = [
            self._review_one_model(
                command=command,
                model_key=model_key,
                diff_content=diff_content,
                adapter=adapter,
            )
            for model_key in command.models
        ]
        results = await asyncio.gather(*tasks)
        per_model: dict[str, list[ModelReviewFinding]] = {}
        route_provenance: dict[str, ModelInferenceProvenance] = {}
        models_succeeded: list[str] = []
        models_failed: list[str] = []
        route_errors: dict[str, str] = {}
        for model_key, findings, error_diagnostic, provenance in results:
            route_provenance[model_key] = provenance
            if error_diagnostic is not None:
                models_failed.append(model_key)
                route_errors[model_key] = error_diagnostic
                continue
            models_succeeded.append(model_key)
            if findings:
                per_model[model_key] = findings
        return _FanOutResult(
            per_model_findings=per_model,
            models_succeeded=models_succeeded,
            models_failed=models_failed,
            route_errors=route_errors,
            route_provenance=route_provenance,
        )

    async def _review_one_model(
        self,
        command: ModelHostileReviewerStartCommand,
        model_key: str,
        diff_content: str,
        adapter: ModelInferenceAdapter,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> tuple[str, list[ModelReviewFinding], str | None, ModelInferenceProvenance]:
        """Return ``(model_key, findings, error_diagnostic, provenance)``.

        ``provenance`` is what the inference result reported about the served
        model, settings and usage; a failed route reads all unknown.

        ``error_diagnostic`` is ``None`` on success. On failure it is built
        from ``repr(exc)`` rather than ``str(exc)`` (OMN-15152 repro #3): some
        exceptions (e.g. a bare ``KeyError``) str() to an empty string, which
        previously produced an undiagnosable ``review model X failed: ``
        log line with no information about what actually broke.
        """
        prompt = await self._build_prompt(command.correlation_id, diff_content)
        try:
            served = await _infer_served(
                adapter,
                model_key=model_key,
                system_prompt=prompt.system_prompt,
                user_prompt=prompt.user_prompt,
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:  # boundary-ok: per-model degradation, not fatal
            error_diagnostic = repr(exc)
            _log.warning("review model %s failed: %s", model_key, error_diagnostic)
            return model_key, [], error_diagnostic, ModelInferenceProvenance()

        if not served.text.strip():
            # An engine that returned nothing did not review: the parser reads
            # empty text as a clean zero-finding SUCCESS, which would pass a
            # review no engine ran.
            return model_key, [], "route returned no review output", served.provenance
        parsed = await self._parse_response(
            command.correlation_id, model_key, served.text
        )
        if parsed.status != EnumParseStatus.SUCCESS:
            return (
                model_key,
                [],
                f"unparseable review output ({parsed.status.value}): "
                f"{parsed.error_message}",
                served.provenance,
            )
        if not parsed.findings and parsed.dropped_items:
            return (
                model_key,
                [],
                f"unparseable review output: none of {parsed.dropped_items} "
                "array item(s) is a finding",
                served.provenance,
            )
        return model_key, list(parsed.findings), None, served.provenance

    async def _build_prompt(
        self, correlation_id: UUID, diff_content: str
    ) -> ModelPromptBuilderOutput:
        output = await self._prompt_builder.handle(
            ModelReviewPromptBuilderRequest(
                correlation_id=correlation_id,
                prompt_template_id=_PROMPT_TEMPLATE_ID,
                context_content=diff_content,
                model_context_window=DEFAULT_MODEL_CONTEXT_WINDOW,
            )
        )
        result = output.result
        if not isinstance(result, ModelPromptBuilderOutput):
            raise TypeError("prompt builder returned an unexpected result type")
        return result

    async def _parse_response(
        self, correlation_id: UUID, model_key: str, raw_text: str
    ) -> ModelParseResult:
        output = await self._response_parser.handle(
            ModelReviewResponseParserRequest(
                correlation_id=correlation_id,
                raw_text=raw_text,
                source_model=model_key,
            )
        )
        result = output.result
        if not isinstance(result, ModelParseResult):
            raise TypeError("response parser returned an unexpected result type")
        return result

    async def _aggregate(
        self,
        correlation_id: UUID,
        per_model_findings: dict[str, list[ModelReviewFinding]],
    ) -> tuple[int, EnumReviewVerdict, tuple[ModelAggregatedFinding, ...]]:
        """Dispatch node_finding_aggregator_compute for dedup + verdict.

        Returns the total pre-dedup finding count, the verdict and the merged
        findings, all carried by the completed event for a gate to consume.
        """
        if not per_model_findings:
            return 0, EnumReviewVerdict.CLEAN, ()

        output = await self._aggregator.aggregate(
            correlation_id=correlation_id,
            findings_by_model={
                model_key: tuple(_finding_to_aggregator_dict(f) for f in findings)
                for model_key, findings in per_model_findings.items()
            },
        )
        verdict = _verdict_from_aggregated(output.verdict.value)
        _log.info(
            "hostile reviewer verdict=%s (correlation_id=%s, merged=%d)",
            verdict.value,
            correlation_id,
            output.total_merged_findings,
        )
        return (
            sum(len(f) for f in per_model_findings.values()),
            verdict,
            output.merged_findings,
        )


def _verdict_from_aggregated(aggregated_value: str) -> EnumReviewVerdict:
    """Map the aggregator's verdict vocabulary onto the review verdict enum."""
    mapping = {
        "clean": EnumReviewVerdict.CLEAN,
        "risks_noted": EnumReviewVerdict.RISKS_NOTED,
        "blocking_issue": EnumReviewVerdict.BLOCKING_ISSUE,
    }
    return mapping.get(aggregated_value, EnumReviewVerdict.RISKS_NOTED)


__all__: list[str] = ["HandlerHostileReviewerOrchestrator"]
